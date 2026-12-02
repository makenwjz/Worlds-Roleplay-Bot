# -*- coding: utf-8 -*-
"""灰眸 / 德谬歌 的本地剧情-世界观库 v2（切片级检索）。

为什么要有 v2：
    旧路径把**整篇** wiki 页面塞进提示词 —— 实测问「若娜瓦」一次注入 272,813 字符
    （≈15.2 万 token），最长单篇 97,809 字。检索单位错了，再全的库也答不好。
v2 的做法：
    文档切成 400~900 字的切片（相邻重叠 80 字），FTS5(trigram) 建在切片上，
    检索只回 6~8 片、硬预算 5000 字符；每条都带 kind/source/出处，可按
    「官方 / 考据」区分并降权。

与旧接口的兼容：返回的 dict 沿用 huimou.build_evidence 认识的字段
（file / path / line_range / source_tags / content），插件侧几乎不用改。
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3

logger = logging.getLogger("huimou.lore_v2")

# 四库（经史子集）排序层。模块缺失时完全退化为原行为，绝不影响检索。
try:
    from core import siku_rank as _siku_rank
    _SIKU_ON = True
except Exception:
    _siku_rank = None
    _SIKU_ON = False

DB = "/opt/qq-roleplay-bot/data/lore_v2/lore_v2.db"

# 官方来源优先；wiki 考据降权（排序时后置）
_OFFICIAL = ("official-excel", "official-yatta", "official-curated")
_KIND_CN = {
    "quest": "任务剧情", "dialogue": "剧情对话", "character": "角色档案", "book": "书籍原文",
    "subtitle": "过场字幕", "document": "游戏内文档", "chapter": "任务章节",
    "npc": "NPC", "faction": "势力", "place": "地区", "lightcone": "光锥故事",
    "relic": "遗器故事", "weapon": "武器故事", "loading": "世界观提示",
    "achievement": "成就", "lore": "世界观条目", "wiki": "考据", "bbs": "官方公告",
}


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def available() -> bool:
    if not os.path.exists(DB) or os.path.getsize(DB) < 4096:
        return False
    try:
        con = _connect()
        n = con.execute("SELECT COUNT(*) FROM chunk").fetchone()[0]
        con.close()
        return n > 0
    except Exception:
        return False


def stats() -> dict:
    if not available():
        return {"ok": False}
    try:
        con = _connect()
        d = con.execute("SELECT COUNT(*) FROM doc").fetchone()[0]
        c = con.execute("SELECT COUNT(*) FROM chunk").fetchone()[0]
        ch = con.execute("SELECT COALESCE(SUM(chars),0) FROM chunk").fetchone()[0]
        con.close()
        return {"ok": True, "docs": d, "chunks": c, "chars": ch}
    except Exception as e:
        logger.warning("lore_v2 stats 失败：%s", e)
        return {"ok": False}


_SEL = ("SELECT c.id,c.doc_id,c.heading,c.text,d.world,d.kind,d.source,"
        " d.title,d.path,d.canon_version, d.siku, %s AS score FROM chunk c JOIN doc d ON d.id=c.doc_id")


# 同分时的类目优先级：叙事类 > 设定类 > 元数据（材料/成就/文档这类只有名字和数值的）
_KIND_PRI = {
    "character": 0, "quest": 0, "dialogue": 1, "book": 1, "subtitle": 2, "wiki": 2,
    # 从 gi_corpus 批量导入的任务剧情：内容量大但多为对话流水碎片，
    # 优先级低于角色档案（实测不加这条会把「天使长」的首片挤成任务碎片）
    "quest_bulk": 2,
    # 小论文式综合解读：比碎片化 wiki 更完整，但低于角色档案/任务原文。
    # 值 1 与 dialogue 同级（都是有内容的叙述性材料）
    "treatise": 1,
    "relic": 3, "lightcone": 3, "weapon": 3, "loading": 3, "bbs": 3,
    "chapter": 4, "lore": 4, "document": 5, "achievement": 5, "npc": 5, "faction": 3, "place": 3,
}


_KEYLINE = re.compile(r"^[-*]\s*[^：:]{1,14}[：:]")
_DIALOG = re.compile(r"^[-*]?\s*\*\*[^*]{1,24}\*\*\s*[：:]")


def _meta_only(text: str) -> bool:
    """判断一个切片是不是「只有元数据、没有正文」。

    官方条目的开头都有一段「- 版本：… / - 类别：… / - avatarId：…」抬头，
    切片后会单独成为一片。它不含任何剧情/世界观信息，却会占掉 8 个槽位之一。

    判据用「有没有一行像样的非键值文本」——不能只看行长：
    钟离的「角色简介」自身只有 40 字左右，按行长判会把正文也误判成元数据。

    ⚠️ 关键坑（自审时发现的）：对话行是 `**旁白**：这里是…` 这种格式，
    一开始按「以 * 开头就算键值行」处理，把 30,608 片官方对话全判成了元数据，
    导致官方对话被系统性降权、检索结果里考据层压过官方层。
    所以 `**说话人**：台词` 必须判为正文。
    """
    lines = [ln.strip() for ln in (text or "").split("\n") if ln.strip()]
    if not lines:
        return True
    content_chars = 0
    for ln in lines:
        if ln.startswith("#"):
            continue
        m = _DIALOG.match(ln)
        if m:                         # `**说话人**：台词` / `- **说话人**：台词`（短信格式）
            body = ln[m.end():].strip()
            if len(body) >= 12:
                return False
            content_chars += len(body)
            continue
        if _KEYLINE.match(ln):        # `- 键：值` 这类元数据行
            continue
        if len(ln) >= 15:             # 单行成句即算正文（圣遗物/材料的描述只有 20 来字）
            return False
        content_chars += len(ln)
    # 多行短句（字幕/诗句/短信，每行 5~15 字）累计够 60 字也算正文；
    # 只按单行长度判会把整篇原神字幕丢成空文档。
    return content_chars < 60


def _is_step_list(text: str) -> int:
    """判断是不是「任务步骤流水」——大量 `- 前往XX` 这种。

    返回 1 表示是流水，0 表示不是。
    任务文档里「安瓦蒂尼尔湖」每步都提一次，词频高但没内容，
    会把真正的考据条目挤掉。
    """
    t = (text or "")[:1200]
    if not t:
        return 0
    lines = [x.strip() for x in t.split("\n") if x.strip()]
    if not lines:
        return 0
    step = sum(1 for x in lines if x.startswith(("-", "·", "•"))
               or x.startswith("前往") or x.startswith("与") and "对话" in x)
    ratio = step / max(1, len(lines))
    # 超过一半是步骤行 → 判定为流水
    return 1 if ratio > 0.5 else 0


def _rank_key(r: dict, q: str, want_siku: str = "", terms: list | None = None):
    """相关性分层：标题全等 > 标题多词命中 > 小节标题全等 > 实体命中 > 标题包含 > 正文命中。

    两个字的角色名（流萤/黄泉/钟离）走不了 trigram，只能靠这套分层 +
    实体表命中，否则会按插入顺序返回，答出来就是别人。
    层内再按「类目优先级 → 是否纯元数据 → 官方优先」排序：问「至冬」时，
    考据专页要排在恰好也叫「至冬」的牌背（材料条目）前面；纯抬头切片沉底。

    2026-11-04：加 terms 参数。多词查询时标题命中任一/多个词都该升层，
    否则「至冬」这种短标题永远排在「不存在的国土」这类任务后面。
    """
    ql = q.lower()
    title = (r.get("title") or "").lower()
    head = (r.get("heading") or "").lower()
    official = 0 if r.get("source") in _OFFICIAL else 1

    # 多词命中统计
    tlist = [t.lower() for t in (terms or []) if t]
    title_hits = sum(1 for t in tlist if t and t in title)
    head_hits = sum(1 for t in tlist if t and t in head)

    if title == ql:
        tier = 0
    elif title_hits >= 2:
        tier = 1          # 标题命中多个查询词 → 专门条目，最优先
    elif head == ql:
        tier = 2
    elif title_hits >= 1:
        tier = 3          # 标题命中一个词
    elif r.get("_entity"):
        tier = 4
    elif head_hits >= 1:
        tier = 5          # 小节标题命中
    elif title.startswith(ql) or ql in title:
        tier = 6
    elif ql in head:
        tier = 7
    else:
        tier = 8
    meta = 1 if _meta_only(r.get("text") or r.get("content") or "") else 0
    score = r.get("score")
    score = score if isinstance(score, (int, float)) else 0.0
    # 末位用「更长的切片优先」兜底：同层同官方时，纯抬头（~90 字）自然排在
    # 带正文的切片（几百字）后面，不用把判定规则写得越来越复杂。
    nchars = len(r.get("text") or r.get("content") or "")
    # 四库层：问什么就给什么库优先。want 为空或缺标签时恒为 0，行为与原来一致。
    sk = _siku_rank.siku_bonus(r.get("siku") or "", want_siku) if want_siku else 0
    # 2026-11-04：任务步骤流水降权。
    # 任务文档里关键词每步都提一遍，词频高但没内容，
    # 会把真正的考据条目（故事叙述）挤掉。
    steps = _is_step_list(r.get("text") or r.get("content") or "")
    return (tier, steps, sk, _KIND_PRI.get(r.get("kind") or "", 6),
            meta, official, -nchars, score)


# ══════════════════════════════════════════════════
# 证据溯源（2026-11-01，参考 genshin-lore-research）
# ══════════════════════════════════════════════════
def _proof_for(con, chunk_id: int) -> dict:
    """查单条 chunk 的证据（**必须在 con 关闭前调用**）。"""
    try:
        row = con.execute(
            "SELECT w.at_line, w.to_line, w.text_sha256, s.source_type, s.sha256 "
            "FROM ev_window w "
            "LEFT JOIN ev_source s ON s.id = w.source_id "
            "WHERE w.chunk_id = ? LIMIT 1", (chunk_id,)).fetchone()
        if not row:
            return {}
        return {
            "at_line": row["at_line"] or 0,
            "to_line": row["to_line"] or 0,
            "text_sha256": row["text_sha256"] or "",
            "source_type": row["source_type"] or "",
            "src_sha256": row["sha256"] or "",
        }
    except Exception as e:
        logger.debug("_proof_for(%s) 失败: %s", chunk_id, e)
        return {}


def _proof_prefetch(con, chunk_ids: list[int]) -> dict:
    """批量预取证据（一次查询，比逐条查快百倍）。

    必须在 con.close() 之前调用。
    """
    out: dict[int, dict] = {}
    if not chunk_ids:
        return out
    try:
        ids = list(dict.fromkeys(int(x) for x in chunk_ids if x))
        placeholders = ",".join("?" * len(ids))
        rows = con.execute(
            "SELECT w.chunk_id, w.at_line, w.to_line, w.text_sha256, "
            "       s.source_type, s.sha256 "
            "FROM ev_window w "
            "LEFT JOIN ev_source s ON s.id = w.source_id "
            "WHERE w.chunk_id IN (%s)" % placeholders, ids
        ).fetchall()
        for row in rows:
            out[row["chunk_id"]] = {
                "at_line": row["at_line"] or 0,
                "to_line": row["to_line"] or 0,
                "text_sha256": row["text_sha256"] or "",
                "source_type": row["source_type"] or "",
                "src_sha256": row["sha256"] or "",
            }
    except Exception as e:
        logger.debug("_proof_prefetch 失败: %s", e)
    return out


# 停用词：这些词不进检索（问句里的虚词）
_STOP = set("""
的 了 是 在 有 和 与 及 或 也 都 就 还 又 很 太 更 最 不 没 别 假 真
什么 为什么 怎么 怎么样 如何 哪些 哪个 多少 是否 是不是 有没有
吗 呢 吧 啊 呀 哦 嘛 哈 嗯 请 帮我 告诉 说说 讲讲 一下
故事 剧情 内容 资料 介绍 背景 设定 来历 起源 详细 具体
原神 游戏 玩家 任务 角色 人物 世界 提瓦特 版本 更新
""".split())


def _split_terms(q: str) -> list:
    """把查询串拆成检索词元。

    「安瓦蒂尼尔湖 天使长 的故事」→ [安瓦蒂尼尔湖, 天使长]
    「天使长为什么被罚」→ [天使长, 罚]
    """
    import re as _re
    # 按空白和标点切
    parts = _re.split(r"[\s，。？！,.?!、;；:：()（）\[\]【】「」『』]+", q or "")
    out = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if p in _STOP:
            continue
        # 长词再按停用词剥一次（「天使长为什么被罚」→ 剥「为什么」）
        for w in ("为什么", "怎么样", "是什么", "有什么", "怎么", "什么"):
            p = p.replace(w, " ")
        for seg in p.split():
            seg = seg.strip()
            # 2026-11-04：剥掉前后助词（「的故事」→「故事」，「关于XX」→「XX」）
            seg = _re.sub(r"^[的地得了着关于]+", "", seg)
            seg = _re.sub(r"[的地得了着]+$", "", seg)
            if len(seg) >= 2 and seg not in _STOP:
                out.append(seg)
    # 去重保序
    seen = set()
    uniq = []
    for t in out:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    return uniq


# ═════════════════════════════════════════════════
# 索引召回（2026-11-24）
# ═════════════════════════════════════════════════
# 一张表并发不到底怎么办：三张表各管一种长度的查询。
# 每条都是 FTS5 **短语查询**（token 必须连续），等价于子串匹配。
_INDEX_TABLES = ("chunk_fts", "chunk_bigram", "chunk_pinyin")
_INDEX_CACHE: dict = {}


def _indexable(con, name: str) -> bool:
    if name in _INDEX_CACHE:
        return _INDEX_CACHE[name]
    ok = False
    try:
        ok = con.execute(
            "select 1 from sqlite_master where type=\'table\' and name=?",
            (name,)).fetchone() is not None
    except Exception:
        ok = False
    _INDEX_CACHE[name] = ok
    return ok


def _bg_tokens(s: str) -> list:
    s = "".join(ch for ch in (s or "") if ch.strip())
    return [s[i:i + 2] for i in range(len(s) - 1)] if len(s) >= 2 else []


def _py_tokens(s: str) -> list:
    try:
        from pypinyin import lazy_pinyin
    except Exception:
        return []
    keep = [ch for ch in (s or "") if ch.isalnum() or "\u4e00" <= ch <= "\u9fff"]
    if not keep:
        return []
    return [p for p in lazy_pinyin("".join(keep)) if p and p.isalnum()]


def _phrase(tokens: list) -> str:
    safe = [t.replace(BAR2, BAR2 * 2) for t in tokens if t]
    return '"%s"' % " ".join(safe) if safe else ""


BAR2 = chr(34)


def _recall_by_index(con, q: str, world: str, cap: int):
    """返回 (chunk_id 列表, 命中方式)。命中方式：trigram / bigram / pinyin。"""
    q = (q or "").strip()
    if not q:
        return [], ""
    order = []
    if len(q) >= 3:
        order.append("trigram")
    if len(q) == 2:
        order.append("bigram")
    order.append("pinyin")            # 任何长度都可以用拼音兜底

    for mode in order:
        if mode == "trigram":
            table, toks = "chunk_fts", [q]
        elif mode == "bigram":
            table, toks = "chunk_bigram", _bg_tokens(q)
        else:
            table, toks = "chunk_pinyin", _py_tokens(q)
        if not toks or not _indexable(con, table):
            continue
        expr = _phrase(toks)
        if not expr:
            continue
        try:
            ids = [r[0] for r in con.execute(
                "select rowid from %s where %s match ? limit ?" % (table, table),
                (expr, cap))]
        except Exception:
            ids = []
        if ids:
            return ids, mode
    return [], ""


def search(world: str, query: str, limit: int = 8, kinds: list[str] | None = None,
           siku_hint: str = "") -> list[dict]:
    """切片级检索。world: gi | hsr。返回按相关性排序的切片。"""
    q = (query or "").strip()
    if not q or not available():
        return []
    rows: list[dict] = []
    seen: set = set()

    # 2026-11-04：支持多词查询。原串先试（保精度），再逐词元（保召回）
    terms = _split_terms(q)
    query_terms = [q] + [t for t in terms if t != q]

    try:
        con = _connect()

        for _qi, qt in enumerate(query_terms):
            # 原串只做「完整匹配」，词元做「精确 + 包含」
            is_primary = (_qi == 0)
            if is_primary and len(terms) > 1:
                # 多词时原串只走标题 LIKE，不走 entity/FTS（必然为空）
                like = "%" + qt + "%"
                try:
                    for r in con.execute(
                            _SEL % "0.0" + " WHERE d.world=? AND d.title LIKE ? LIMIT ?",
                            (world, like, max(limit * 2, 8))).fetchall():
                        d = dict(r)
                        if d["id"] not in seen:
                            seen.add(d["id"])
                            rows.append(d)
                except Exception:
                    pass
                continue

            # 1) 实体表精确命中
            # 2026-11-04 修：原来取 "该文档前 2 个 chunk"（ORDER BY ord LIMIT 2），
            # 但关键词可能在第 29 个 chunk —— 那样永远取不到。
            # 改成：优先取**真正含该词**的 chunk。
            try:
                for (did,) in con.execute(
                        "SELECT DISTINCT doc_id FROM entity WHERE name=? AND world=? LIMIT 8",
                        (qt,)).fetchall():
                    got = 0
                    # ① 先找含该词的 chunk
                    try:
                        for r in con.execute(
                                _SEL % "0.0" + " WHERE c.doc_id=? AND c.text LIKE ?"
                                " ORDER BY c.ord LIMIT 3",
                                (did, "%" + qt + "%")).fetchall():
                            d = dict(r)
                            d["_entity"] = True
                            if d["id"] not in seen:
                                seen.add(d["id"])
                                rows.append(d)
                                got += 1
                    except Exception:
                        pass
                    # ② 补 1 个文档开头（作为上下文）
                    if got == 0:
                        try:
                            for r in con.execute(
                                    _SEL % "0.0" + " WHERE c.doc_id=? ORDER BY c.ord LIMIT 1",
                                    (did,)).fetchall():
                                d = dict(r)
                                d["_entity"] = True
                                if d["id"] not in seen:
                                    seen.add(d["id"])
                                    rows.append(d)
                        except Exception:
                            pass
            except Exception as e:
                logger.debug("lore_v2 entity 失败：%s", e)

            # 2) 标题/小节标题包含（同时补该文档里含词的正文块）
            like = "%" + qt + "%"
            try:
                for r in con.execute(
                        _SEL % "0.0" + " WHERE d.world=? AND (d.title LIKE ? OR c.heading LIKE ?)"
                        " ORDER BY d.id LIMIT ?",
                        (world, like, like, max(limit * 3, 20))).fetchall():
                    d = dict(r)
                    if d["id"] not in seen:
                        seen.add(d["id"])
                        rows.append(d)
            except Exception:
                pass

            # 3) 正文索引召回（2026-11-24 重写）
            #
            # 旧写法：`if len(qt) >= 3` 才走 chunk_fts，2 字词直接没走索引。
            # 实测 FTS('钟离')=0 但 LIKE=1489 —— trigram 最小 3 字符，这是库属性，不是 bug。
            # 但为了两字词另写拆词补丁是错的，应该建对应的索引。
            #
            # 现在：>=3 走 trigram，==2 走 bigram，都空时走 pinyin 容错。
            _hit_mode = ""
            try:
                _ids, _hit_mode = _recall_by_index(con, qt, world,
                                                   max(limit * 4, 24))
            except Exception as e:
                _ids, _hit_mode = [], ""
                logger.debug("lore_v2 索引召回失败：%s", e)

            if _ids:
                try:
                    ph = ",".join("?" * len(_ids))
                    for r in con.execute(
                            _SEL % "0.0" + " WHERE c.id IN (%s)" % ph, _ids).fetchall():
                        d = dict(r)
                        if d["id"] not in seen:
                            seen.add(d["id"])
                            # 同音命中单独标记：库里写的可能不是这个字
                            if _hit_mode == "pinyin":
                                d["_pinyin_hit"] = qt
                            rows.append(d)
                except Exception as e:
                    logger.debug("lore_v2 索引取片失败：%s", e)

            # 够用了就停（避免逐词元扫太多）
            if len(rows) >= limit * 4:
                break

        # 4) 兜底 LIKE
        if len(rows) < limit and terms:
            for t in terms[:3]:
                like = "%" + t + "%"
                try:
                    for r in con.execute(
                            _SEL % "0.0" + " WHERE d.world=? AND c.text LIKE ? LIMIT ?",
                            (world, like, max(limit * 2, 12))).fetchall():
                        d = dict(r)
                        if d["id"] not in seen:
                            seen.add(d["id"])
                            rows.append(d)
                except Exception:
                    pass
        # ═══ 证据预取：必须在 close 之前！═══
        _proof_map = _proof_prefetch(con, [r.get("id") for r in rows])
        con.close()
    except Exception as e:
        logger.warning("lore_v2 检索失败：%s", e)
        return []

    # ═══ 文档级多词命中加权（2026-11-04）═══
    # 「天使长」和「安瓦蒂尼尔」可能在不同 chunk 里，
    # 但它们同属一个文档时，合起来才是完整答案。
    # 所以先统计每个 doc 命中几个查询词，命中多的 doc 整体加分。
    if terms and len(terms) >= 2:
        try:
            doc_hits: dict = {}
            for r in rows:
                did = r.get("doc_id")
                if did is None:
                    continue
                blob = (r.get("text") or "") + " " + (r.get("title") or "")
                n = sum(1 for t in terms if t and t in blob)
                if n > doc_hits.get(did, 0):
                    doc_hits[did] = n
            for r in rows:
                did = r.get("doc_id")
                n = doc_hits.get(did, 0)
                if n >= 2:
                    # 每多命中一个词，分数提升（score 是负数，越小越好）
                    r["score"] = r.get("score", 0.0) - (n - 1) * 6.0
                    r["_multi_hit"] = n
        except Exception as e:
            logger.debug("lore_v2 多词加权失败：%s", e)

    # 四库意图：问「是谁」→经，问「发生了什么」→史，问「文本/道具」→子，问「攻略」→集
    # 有外部 hint（来自原始问句）就优先用它；否则自己从 query 判
    want_siku = ""
    if _SIKU_ON:
        want_siku = (siku_hint or "").strip() or _siku_rank.detect_siku(q)
    rows.sort(key=lambda r: _rank_key(r, q, want_siku, terms))
    if kinds:
        rows.sort(key=lambda r: (0 if r["kind"] in kinds else 1,
                                 *_rank_key(r, q, want_siku, terms)))
    # 标题命中查询词 → 优先（专门条目比正文片段更该排前面）
    try:
        if terms:
            for r in rows:
                ttl = (r.get("title") or "")
                if any(t and t in ttl for t in terms):
                    r["score"] = r.get("score", 0.0) - 8.0
            rows.sort(key=lambda r: _rank_key(r, q, want_siku, terms))
    except Exception:
        pass

    # 同文档最多 2 片，避免整篇重复注入
    out, per_doc = [], {}
    for r in rows:
        n = per_doc.get(r["doc_id"], 0)
        if n >= 2:
            continue
        per_doc[r["doc_id"]] = n + 1
        official = r["source"] in _OFFICIAL
        # 证据溯源：从预取字典取（2026-11-01）
        _pf = _proof_map.get(r["id"], {})
        _at = _pf.get("at_line") or 0
        _to = _pf.get("to_line") or 0
        _lr = ("%d-%d" % (_at, _to)) if (_at and _to > _at) else (str(_at) if _at else "1")
        out.append({
            "file": r["title"] or r["path"],
            "path": "%s#c%d" % (r["path"], r["id"]),
            "name": r["title"] or "",
            "type": _KIND_CN.get(r["kind"], r["kind"]),
            "category": r["canon_version"] or "",
            "content": (("%s\n" % r["heading"]) if r["heading"] else "") + r["text"],
            "line_range": _lr,
            "total_lines": _to or 1,
            "text_sha256": _pf.get("text_sha256") or "",
            "source_type": _pf.get("source_type") or "",
            "source_tags": {
                "来源": ("官方数据" if official else "社区考据") + " · " + r["kind"],
                "文件目录": r["canon_version"] or "",
            },
            "hash": (_pf.get("text_sha256") or "")[:16],
            # 2026-11-24：同音命中透传。
            # 上面在 rows 里打了 _pinyin_hit，但这里重新构造了 dict，
            # 不显式拿过来就丢了。
            "_pinyin_hit": r.get("_pinyin_hit") or "",
            "world": r["world"],
            "local": True,
            "official": official,
            "lore_v2": True,
            "score": r.get("score") or 0,
        })
        if len(out) >= limit:
            break
    return out



# ── 实体名匹配（给检索规划兜底）─────────────────────────────────
# 规划器一挂，关键词就空，于是本地库按关键词查不到任何东西 —— 整个档案员变瞎。
# 这里退一步：直接把问句里的子串拿去和库里**真实存在**的实体名比，
# 命中就用它当关键词。数据来自 entity 表（建库时从标题/正文抽的实体）。
_ENTITY_CACHE: dict[str, list[str]] = {}


def entity_names(world: str) -> list[str]:
    """该域所有 2~8 字的实体名（进程内缓存一次）。"""
    if world in _ENTITY_CACHE:
        return _ENTITY_CACHE[world]
    names: list[str] = []
    try:
        con = _connect()
        names = [r[0] for r in con.execute(
            "select distinct name from entity"
            " where world=? and length(name) between 2 and 8", (world,)).fetchall()]
        con.close()
    except Exception as e:
        logger.debug("lore_v2 实体表读取失败：%s", e)
    _ENTITY_CACHE[world] = names
    return names


def _doc_quality(docs: list[dict], keyword: str = "") -> float:
    """给一次检索的结果打分：越像「能回答问题的资料」分越高。

    2026-10-25 修：原来只看文档长度，导致『天使』(928字) 打败『天使长』(940字)，
    但『天使』查回的是同名【角色】条目，跟"天使长"这个【职务】完全无关。
    现在加「关键词是否真的在正文里作为完整词出现」的加权。

    实测依据：
      search("天使")   → 3篇都含「天使」，但是角色条目   → 中分
      search("天使长") → 3篇都含「天使长」，是职务/任务  → 应更高
    """
    if not docs:
        return -100.0
    score = 0.0
    kw = (keyword or "").strip()
    for d in docs:
        c = d.get("content") or ""
        n = len(c)
        score += min(n, 1200) / 200.0          # 长文更有可能是事件/角色页
        # 明确的物品/材料元信息 → 重罚
        if "类别：材料" in c or "类别：物品" in c or "材料/物品" in c:
            score -= 8.0
        if "道具" in c and n < 200:
            score -= 3.0
        # ★ 关键词命中加权：完整词出现在正文才算
        if kw:
            hits = c.count(kw)
            if hits:
                score += min(hits, 3) * 2.0     # 每命中一次 +2，最多 +6
                # 出现得很靠前（前 200 字内）说明是该文档的主题，再加分
                first = c.find(kw)
                if 0 <= first < 200:
                    score += 2.0
    return score / max(1, len(docs)) + min(len(docs), 3) * 0.5


def match_entities(world: str, text: str, limit: int = 3) -> list[str]:
    """从问句里挑出库里真实存在、且检索质量好的实体名。

    ════ 踩过的坑（2026-10-25）════
    问「天使长是什么」：实体表里同时有「天使」，也有更具体的检索命中「天使长」。
    原逻辑按检索质量排序，『天使』(928字角色条目) 得分 4.7 高于
    『天使长』(940字职务/任务条目) 3.7 → 选了错的短词。
    但「天使」是【角色名】，「天使长」是【职务】——详解完全不同。

    修法：**长词保护** —— 若长词是短词的超集（天使 ⊂ 天使长），
    且长词自己也有检索命中，则长词优先（更具体）。
    """
    t = (text or "").strip()
    if not t:
        return []
    hits = [n for n in entity_names(world) if n and n in t]
    if not hits:
        return []

    hits = [n for n in hits if not n.endswith(".md")] or hits
    hits.sort(key=lambda n: (t.find(n), -len(n)))
    cands = hits[:12]

    scored: list[tuple[float, str]] = []
    for n in cands:
        try:
            docs = search(world, n, limit=2)
        except Exception:
            docs = []
        q = _doc_quality(docs, n)
        pos_bonus = max(0.0, 3.0 - t.find(n) / 8.0) if t.find(n) >= 0 else 0.0
        scored.append((q + pos_bonus, n))

    scored.sort(key=lambda x: x[0], reverse=True)

    # ★ 长词保护：如果某个「更长的候选」包含当前选中的「短词」，
    #   且那个长词自己也检索到了东西 → 长词更具体，优先
    picked: list[str] = []
    for _, n in scored:
        # 检查是否有更长的候选包含 n 且在候选池里
        longer = [c for c in cands if c != n and n in c and len(c) > len(n)]
        use = n
        if longer:
            # 长词有检索命中就换成它
            for lc in sorted(longer, key=len, reverse=True):
                try:
                    if search(world, lc, limit=1):
                        use = lc
                        break
                except Exception:
                    continue
        if any(use in k or k in use for k in picked):
            continue
        picked.append(use)
        if len(picked) >= limit:
            break
    return picked




# 问句里常见的连接词/语气词 —— 拼候选词时不要它们


def total_chars(docs: list[dict]) -> int:
    return sum(len(d.get("content") or "") for d in docs)
