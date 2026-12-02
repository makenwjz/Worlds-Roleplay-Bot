# -*- coding: utf-8 -*-
"""fairy 的本地数据库：B站Wiki「绝区零」全量文本。

════════ 为什么要单独建 ════════
灰眸查原神、德谬歌查崩铁，前者走本地 gi_corpus + lore_v2，后者走 lore_v2。
绝区零**两边都没有**：
  · akasha 上游只支持 gi / hsr / bh3（实测 core/akasha.py 的 WORLDS）
  · lore_v2 里 world 只有 gi / hsr，没有 zzz
  · 现有 80 个绝区零人设只有 system_prompt，没有任何世界观语料
所以 fairy 必须有自己的语料库。

════════ 数据来源 ════════
B站Wiki 绝区零分站（https://wiki.biligame.com/zzz/api.php）
实测可用：siteinfo 正常、search 正常、单页 wikitext 10783 字（妮可页）。
抓取器复用 tools/fetch_bwiki.py（加一个 zzz 站点配置）。

════════ 设计 ════════
完全照抄 core/gi_corpus.py 的接口与表结构，这样 fairy 可以复用灰眸那套
检索逻辑（_collect_v2 的同类实现），不引入新的查询范式。
- FTS5(trigram) 中文子串检索，无需分词依赖
- path 是主键，重复入库自动跳过（幂等）
- available() 同时检查「文件存在 + 有文档」，避免空库误判为可用
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3

logger = logging.getLogger("fairy.corpus")

DB = "/opt/qq-roleplay-bot/data/zzz_corpus/zzz_corpus.db"
_TRIGRAM_MIN = 3

# 明显不是正文的标记（同 gi_corpus 的 _BAD_MARKERS 思路）
_BAD_MARKERS = (
    "此页面目前处于未被翻译的状态",
    "本页面为占位页",
    "该页面尚未创建",
)


def available() -> bool:
    """有库且里面有文档才算可用。只看文件大小会被空库骗。"""
    if not os.path.exists(DB):
        return False
    if os.path.getsize(DB) < 4096:
        return False
    try:
        con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
        n = con.execute("select count(*) from docs").fetchone()[0]
        con.close()
        return n > 0
    except Exception:
        return False


def stats() -> dict:
    if not available():
        return {"ok": False, "docs": 0, "bytes": 0, "fts": 0}
    try:
        con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
        docs = con.execute("select count(*) from docs where status='ok'").fetchone()[0]
        byt = con.execute("select coalesce(sum(bytes),0) from docs where status='ok'").fetchone()[0]
        try:
            fts = con.execute("select count(*) from docs_fts").fetchone()[0]
        except Exception:
            fts = 0
        con.close()
        return {"ok": True, "docs": docs, "bytes": byt, "fts": fts}
    except Exception as e:
        logger.warning("zzz corpus stats 失败：%s", e)
        return {"ok": False, "docs": 0, "bytes": 0, "fts": 0}


def _clean(q: str) -> str:
    """FTS5 查询串要转义：双引号包裹整体，内部引号翻倍。"""
    return '"' + (q or "").replace('"', '""').strip() + '"'


# 标题含这些词的条目通常是导航/汇总页，检索时降权
_DEMOTE_TITLE = ("一览", "合集", "总集", "导航", "图鉴", "大全", "列表")

# ── 内容价值判据（2026-10-25 实测后加）──
# 问题：搜「妮可」返回的全是手办广告（"新品情报丨GSC...手办"），
#       真正的角色档案排不上来。手办广告标题含关键词、正文重复多次，纯靠
#       关键词密度排序会被它们占领。
# 对策：按标题前缀分类 —— 广告/周边/活动/公告降权，档案/设定/剧情加权。
_DEMOTE_PREFIX = (
    "新品情报", "周边", "手办", "预售", "开售", "发售", "商品", "联动",
    "活动说明", "活动介绍", "活动上线", "网页活动", "签到", "兑换",
    "更新公告", "维护", "停服", "预下载", "调频概率", "概率公示",
    "问卷", "招募", "获奖名单", "壁纸", "头像", "生日快乐", "相册",
    "礼包", "预约", "上架", "答谢", "通知", "FAQ", "指引",
    # 实测漏网的（2026-10-25 审计）：
    "集结委托", "网页活动", "表情包", "公测", "创作笔记", "应用信息",
    "充值", "云游戏", "测试", "触觉反馈", "常见问题", "答疑",
)
# 注意：这里**不能**放「情报」—— 会把「新品情报」（商品广告）加权上来。
# 实测过：-9 的降权被「情报」的 +6 抵消成 -3，广告照样排第一。
_BOOST_PREFIX = (
    "代理人档案", "世界观", "设定", "剧情", "档案",
    "指南", "新艾利都", "空洞", "邦布", "强敌", "BOSS",
    "独家探访", "面对面", "访谈", "名词", "词条", "故事",
)


def _rank(rows, q: str, limit: int) -> list:
    """把 FTS 结果重排：标题命中、正文命中密度、篇幅适中者优先。

    gi_corpus 的经验：纯靠 bm25 排序，长页面（导航页）会盖过真正的条目。
    """
    scored = []
    for r in rows:
        # r 可能是 3 元组（旧）或 4 元组（带 siku），统一按前 3 列取值
        path, name, content = r[0], r[1] or "", r[2] or ""
        n = len(content)
        score = 0.0
        # 标题命中权重最高（双向，空格无关）
        #   q in name：查询是标题的一部分（「妮可」→「妮可·德玛拉1/7手办」）
        #   name in q：标题是查询的一部分（「妮可·德玛拉」→ 标题「妮可」）
        # 归一化：官方标题常在「·」后带空格（「可琳· 威克斯」），
        # 用户不会照抄那个空格，所以比较前两侧都去掉空白字符。
        qn = re.sub(r"\s+", "", q or "")
        nn = re.sub(r"\s+", "", name or "")
        if qn and nn and qn in nn:
            score += 10.0
        elif qn and nn and nn in qn:
            score += 12.0        # 标题完全是查询的一部分，是最精确的条目
        # 正文里出现次数（密度）
        cnt = content.count(q) if q else 0
        score += min(cnt, 8) * 1.2
        # 篇幅：太短没内容，太长多半是汇总页
        if 300 <= n <= 12000:
            score += 3.0
        elif n < 120:
            score -= 4.0
        # 标题像导航页的降权
        if any(t in name for t in _DEMOTE_TITLE):
            score -= 5.0
        # ★ 广告/周边/活动/公告：**布尔硬降级**
        #   实测教训：之前用 -9 降权 + 「情报」+6 加权，净 -3，广告照样第一。
        #   改成布尔标记后，在排序键里直接压到同层最后。
        # 窗口放宽到 30 字：实测 name[:12] 会漏掉「1.4版本「星流霆击」**预约**活动」
        # 这种广告词出现在第 12 字之后的标题
        is_ad = any(name.startswith(p) or p in name[:30] for p in _DEMOTE_PREFIX)
        if is_ad:
            score -= 60.0
        # 档案/设定/剧情加权（与广告互斥，避免互相抵消）
        elif any(p in name for p in _BOOST_PREFIX):
            score += 6.0
        scored.append((score, r))
    scored.sort(key=lambda x: x[0], reverse=True)
    # 只返回前 3 列（path, name, content）——
    # rows 可能带第 4 列 siku（四库标记），但外层是按 3 个解包的
    return [tuple(r[:3]) for _, r in scored[:limit]]


def _candidates(con, q: str, cap: int) -> list:
    """找出候选文档：FTS + 查询变体的 name/content LIKE，全部合并。

    ════ 踩过的坑（2026-10-25）════
    · 「妮可」2 字 < trigram 最小 3 字 → 只能走 LIKE，
      而 LIKE 按 rowid 取前 N 条，真名条目靠后时会被 cap 截断漏掉。
    · 「可琳·威克斯」6 字 → 走 FTS 有结果 → **原来直接 return**，
      于是永远跑不到变体搜索；而正确条目标题是「可琳· 威克斯」
      （· 后带一个空格，官方排版），只有变体能匹配。
    所以现在：FTS 结果先收，之后**无论如何**都再跑一遍变体 name LIKE 并合并。
    """
    q = (q or "").strip()
    if not q:
        return []

    rows: list = []
    seen: set[str] = set()

    def _add(sql, params):
        try:
            for r in con.execute(sql, params).fetchall():
                if r[0] not in seen:
                    seen.add(r[0])
                    rows.append(r)
        except Exception:
            pass

    # ① FTS（查询串 >= 3 字才可用）
    if len(q) >= _TRIGRAM_MIN:
        try:
            cur = con.execute(
                "select d.path, d.name, d.content, coalesce(d.siku,'') from docs_fts f"
                " join docs d on d.path = f.path"
                " where docs_fts match ? limit ?", (_clean(q), cap))
            for r in cur.fetchall():
                if r[0] not in seen:
                    seen.add(r[0])
                    rows.append(r)
        except Exception:
            pass

    # ② 查询变体（· 后空格 / 无空格 等写法差异）
    variants = [q]
    squeezed = q.replace("· ", "·").replace(" ·", "·").replace("·　", "·")
    if squeezed != q:
        variants.append(squeezed)
    spaced = q.replace("·", "· ")
    if spaced != q and spaced not in variants:
        variants.append(spaced)
    nospace = re.sub(r"\s+", "", q)
    if nospace and nospace not in variants:
        variants.append(nospace)

    for v in variants:
        _add("select path, name, content, coalesce(siku,'') from docs where name like ? limit ?",
             ("%" + v + "%", cap))

    # ③ 正文 LIKE 兜底（FTS 不可用或结果太少时）
    if len(rows) < cap:
        for v in variants:
            _add("select path, name, content, coalesce(siku,'') from docs where content like ? limit ?",
                 ("%" + v + "%", cap))
            if len(rows) >= cap * 2:
                break

    return rows[:cap * 2]



def search(query: str, limit: int = 5, siku_hint: str = "") -> list[dict]:
    """检索本地语料，返回 [{path, name, content, chars}]，按相关性排序。"""
    if not available():
        return []
    q = (query or "").strip()
    if len(q) < 2:
        return []
    try:
        con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
        rows = _candidates(con, q, cap=max(limit * 8, 40))
        # ★ 名称前缀回退：含「·」的全名（妮可·德玛拉 / 比利·奇德）额外用
        #   第一段检索 —— 因为角色简介的标题常常只写简称（「妮可」137 字），
        #   正文里不含全名，纯全名检索召回不到。
        if "·" in q:
            head = q.split("·")[0].strip()
            if len(head) >= 2:
                try:
                    extra = _candidates(con, head, cap=max(limit * 4, 20))
                except Exception:
                    extra = []
                seen = {r[0] for r in rows}
                for r in extra:
                    if r[0] not in seen:
                        seen.add(r[0])
                        rows.append(r)
        con.close()
    except Exception as e:
        logger.warning("zzz corpus 检索失败：%s", e)
        return []
    # ── 四库优先：命中意图库的先排，其余后补 ──
    # 说明：zzz 语料 1621 篇，rank 打分（标题/密度/篇幅/广告降权）保持不变，
    # 四库只在分组层面起作用，因此不会破坏原有排序质量。
    try:
        from core import siku_rank as _sk
        _want = (siku_hint or "").strip() or _sk.detect_siku(q)
        if _want:
            _hit = [r for r in rows if len(r) > 3 and (r[3] or "") == _want]
            _rest = [r for r in rows if not (len(r) > 3 and (r[3] or "") == _want)]
            if _hit:
                rows = _hit + _rest
    except Exception:
        pass

    # ── 向量召回 + RRF 融合（2026-11-08 新增）─────────────────
    # zzz 的返回结构与其他两库不同（无 line_range/source_tags），
    # 所以这里按它自己的字段来，保持调用方不变。
    lex = _rank(rows, q, max(limit * 4, 20))
    try:
        from . import vecsearch
        if vecsearch.available(DB):
            sem = vecsearch.search_vec(DB, q, limit=max(limit * 4, 20))
            if sem:
                fused = vecsearch.rrf_fuse(
                    [{"path": p, "name": n, "content": c} for p, n, c in lex],
                    sem, limit=limit)
                if fused:
                    out = []
                    for r in fused:
                        content = r.get("content") or ""
                        out.append({
                            "path": r.get("path") or "",
                            "name": r.get("name") or "",
                            "content": content,
                            "chars": len(content),
                            "official": False,
                            "source": "bwiki-zzz",
                            "score": r.get("rrf", 0.0),
                            "vec_score": r.get("vec_score"),
                        })
                    return out
    except Exception as e:
        logger.debug("向量检索失败，退化为纯字面：%s", e)

    out = []
    for path, name, content in _rank(rows, q, limit):
        out.append({
            "path": path,
            "name": name or "",
            "content": content or "",
            "chars": len(content or ""),
            "official": False,          # B站Wiki 是社区整理，非官方原文
            "source": "bwiki-zzz",
        })
    return out


def read(path: str) -> str | None:
    if not path:
        return None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
        r = con.execute("select content from docs where path=?", (path,)).fetchone()
        con.close()
        return r[0] if r else None
    except Exception:
        return None


def _ensure_schema(con: sqlite3.Connection) -> None:
    con.execute("""CREATE TABLE IF NOT EXISTS docs (
        path TEXT PRIMARY KEY, path_hash TEXT, name TEXT, type TEXT, category TEXT,
        source TEXT, content TEXT, bytes INTEGER DEFAULT 0, status TEXT DEFAULT 'ok',
        err TEXT, fetched_at TEXT, total_lines INTEGER DEFAULT 0, complete INTEGER DEFAULT 1)""")
    try:
        con.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts
            USING fts5(content, name, path UNINDEXED, path_hash UNINDEXED, tokenize='trigram')""")
    except Exception:
        pass        # 已存在


def store(path: str, content: str, *, name: str = "", type_: str = "",
          category: str = "", path_hash: str = "", total_lines: int = 0,
          complete: bool = True) -> bool:
    """把一篇文档存进本地库（已存在则跳过）。

    content 太短或含占位标记时拒绝入库 —— 宁缺毋滥，
    垃圾文档进了库会污染检索排序。
    """
    if not path or not content:
        return False
    s = content.strip()
    if len(s) < 20 or any(m in s for m in _BAD_MARKERS):
        return False
    try:
        con = sqlite3.connect(DB, timeout=10)
        _ensure_schema(con)
        if con.execute("select 1 from docs where path=?", (path,)).fetchone():
            con.close()
            return False
        src = str(path).split("/")[0]
        con.execute(
            "INSERT INTO docs (path, path_hash, name, type, category, source, content,"
            " bytes, status, fetched_at, total_lines, complete)"
            " VALUES (?,?,?,?,?,?,?,?, 'ok', datetime('now'), ?, ?)",
            (path, path_hash, name, type_, category, src, content,
             len(content.encode("utf-8")), int(total_lines or 0), 1 if complete else 0))
        try:
            con.execute("insert into docs_fts (content,name,path,path_hash) values (?,?,?,?)",
                        (content, name, path, path_hash))
        except Exception:
            pass
        con.commit()
        con.close()
        logger.info("[zzz-corpus] 已入库：%s（%d 字）", path, len(content))
        return True
    except Exception as e:
        logger.warning("zzz corpus 入库失败：%s: %s", type(e).__name__, e)
        return False


def drop(path: str) -> bool:
    if not path:
        return False
    try:
        con = sqlite3.connect(DB, timeout=10)
        con.execute("delete from docs where path=?", (path,))
        try:
            con.execute("delete from docs_fts where path=?", (path,))
        except Exception:
            pass
        con.commit()
        con.close()
        return True
    except Exception:
        return False
