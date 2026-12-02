# -*- coding: utf-8 -*-
"""现实原型知识库 —— 神秘学 / 宗教 / 神话 / 历史 / 文化 / 文学 / 哲学 / 科学。

════════ 为什么建这个 ════════
灰眸/德谬歌/Fairy 的语料只有**游戏内文本**，回答不了
「这个设定是原创，还是来自现实原型」这类问题。
之前靠联网搜索，但联网有三个问题：配额、结果不稳定、摘要太短不够讲清楚。

所以建一个本地「现实原型库」，作为检索的**第三轨**（第一轨游戏原文、第二轨社区考据）。

════════ 设计要点 ════════
1. **以游戏引用为索引**：每条目都带 `game_refs` 字段，写明它对应哪个游戏概念。
   这样检索可以双向工作：
     · 用户问游戏概念 → 反查现实原型
     · 用户问现实概念 → 找到游戏里哪些设定用了它
   例：诺斯替主义条目里写「对应：原神的三月女神/天理四影/七执政、法涅斯」，
       用户问「三四七是原创吗」时能直接捞到。

2. **标注确定度**：
   · `certain` —— 学界有定论的事实（如「诺斯替主义源自公元 1-2 世纪」）
   · `debatable` —— 学界有争议或流行说法（如「塔罗源于卡巴拉」实为 18 世纪附会）
   · `speculation` —— 游戏与现实的对应关系属推测（这是本库最常见的）
   人格要求模型引用时标〔推测〕，所以库里的 `certainty` 会传给证据层。

3. **领域/时代分类**：便于按域检索（问历史就查历史条目）。

4. 复用 zzz_corpus 的形态：FTS5(trigram) + path 主键 + 幂等入库。
   中文检索不依赖分词，与项目其它语料一致。
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3

logger = logging.getLogger("proto.corpus")

DB = "/opt/qq-roleplay-bot/data/proto_corpus/proto_corpus.db"
_TRIGRAM_MIN = 3

# 领域枚举（用于按域检索与展示）
DOMAINS = (
    "神秘学", "宗教", "神话", "历史", "文化",
    "文学", "哲学", "科学", "艺术", "民俗",
)

# 标题里出现这些词，说明是索引/目录页，检索时降权
_DEMOTE_TITLE = ("索引", "目录", "一览", "总表", "列表")


def available() -> bool:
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
        return {"ok": False, "docs": 0, "bytes": 0}
    try:
        con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
        n = con.execute("select count(*) from docs").fetchone()[0]
        b = con.execute("select coalesce(sum(bytes),0) from docs").fetchone()[0]
        con.close()
        return {"ok": True, "docs": n, "bytes": b}
    except Exception:
        return {"ok": False, "docs": 0, "bytes": 0}


def _clean(q: str) -> str:
    return '"' + (q or "").replace('"', '""').strip() + '"'


def _candidates(con, q: str, cap: int) -> list:
    """找出候选条目。

    ════ 踩过的坑（2026-10-25 扩充到 184 条后暴露）════
    · 「二十四节气」name 完全一致却 0 条 —— FTS trigram 对长中文串不稳
    · 「汉服」name 以它开头却 0 条 —— 只靠 FTS 会漏
    · 「科举」落到了《唐诗》（正文提到科举），没落到《科举制度》
    所以现在：**名称/别名/game_refs 的 LIKE 优先，FTS 只作补充**。
    """
    q = (q or "").strip()
    if not q:
        return []

    rows: list = []
    seen: set = set()

    def _add(sql, params):
        try:
            for r in con.execute(sql, params).fetchall():
                if r[0] not in seen:
                    seen.add(r[0])
                    rows.append(r)
        except Exception:
            pass

    like = "%" + q + "%"

    # ① 名称精确 / 前缀 / 包含（最可靠）
    _add("select path, name, content from docs where name = ? limit ?", (q, cap))
    _add("select path, name, content from docs where name like ? limit ?", ("%s%%" % q, cap))
    _add("select path, name, content from docs where name like ? limit ?", (like, cap))

    # ② 别名命中
    _add("select path, name, content from docs where aliases like ? limit ?", (like, cap))

    # ③ game_refs 命中（游戏侧说法 → 现实条目）
    _add("select path, name, content from docs where game_refs like ? limit ?", (like, cap))

    # ④ FTS（补充）
    if len(q) >= _TRIGRAM_MIN:
        try:
            cur = con.execute(
                "select d.path, d.name, d.content from docs_fts f"
                " join docs d on d.path=f.path"
                " where docs_fts match ? limit ?", (_clean(q), cap))
            for r in cur.fetchall():
                if r[0] not in seen:
                    seen.add(r[0])
                    rows.append(r)
        except Exception:
            pass

    # ⑤ 正文 LIKE（兜底，只在候选不足时）
    if len(rows) < max(4, cap // 2):
        _add("select path, name, content from docs where content like ? limit ?", (like, cap))

    return rows[:cap * 2]



def _rank(rows, q: str, limit: int) -> list:
    scored = []
    for r in rows:
        path, name, content = r[0], r[1] or "", r[2] or ""
        n = len(content)
        score = 0.0
        # 标题命中分三档，越精确分越高：完全相等 > 前缀 > 包含
        if q and name == q:
            score += 50.0
        elif q and name.startswith(q):
            score += 30.0
        elif q and q in name:
            score += 18.0
        cnt = content.count(q) if q else 0
        score += min(cnt, 6) * 1.0
        if 200 <= n <= 6000:
            score += 3.0
        elif n < 120:
            score -= 4.0
        if any(t in name for t in _DEMOTE_TITLE):
            score -= 6.0
        scored.append((score, r))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [r for _, r in scored[:limit]]


def search(query: str, limit: int = 4) -> list[dict]:
    """检索现实原型库。返回 [{path,name,domain,certainty,game_refs,content}]。"""
    if not available():
        return []
    q = (query or "").strip()
    if len(q) < 2:
        return []
    try:
        con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
        con.row_factory = sqlite3.Row
        rows = _candidates(con, q, cap=max(limit * 8, 32))
        ranked = _rank(rows, q, limit)
        out = []
        for path, name, content in ranked:
            meta = con.execute(
                "select domain, era, certainty, game_refs, aliases from docs where path=?",
                (path,)).fetchone()
            out.append({
                "path": path,
                "name": name or "",
                "content": content or "",
                "chars": len(content or ""),
                "domain": (meta["domain"] if meta else "") or "",
                "era": (meta["era"] if meta else "") or "",
                "certainty": (meta["certainty"] if meta else "speculation") or "speculation",
                "game_refs": (meta["game_refs"] if meta else "") or "",
                "aliases": (meta["aliases"] if meta else "") or "",
                "official": False,        # 现实原型永远不是「游戏官方」
                "source": "proto-corpus",
            })
        con.close()
        return out
    except Exception as e:
        logger.warning("proto corpus 检索失败：%s", e)
        return []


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
        path TEXT PRIMARY KEY,
        name TEXT, aliases TEXT, domain TEXT, era TEXT, certainty TEXT,
        game_refs TEXT, content TEXT, bytes INTEGER DEFAULT 0,
        fetched_at TEXT DEFAULT (datetime('now')))""")
    try:
        con.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts
            USING fts5(content, name, path UNINDEXED, tokenize='trigram')""")
    except Exception:
        pass


def store(path: str, name: str, content: str, *, aliases: str = "",
          domain: str = "", era: str = "", certainty: str = "speculation",
          game_refs: str = "") -> bool:
    """入库一条原型条目（path 已存在则跳过）。"""
    if not path or not name or not content:
        return False
    try:
        con = sqlite3.connect(DB, timeout=15)
        _ensure_schema(con)
        if con.execute("select 1 from docs where path=?", (path,)).fetchone():
            con.close()
            return False
        con.execute(
            "INSERT INTO docs (path,name,aliases,domain,era,certainty,game_refs,content,bytes)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (path, name, aliases, domain, era, certainty, game_refs, content,
             len(content.encode("utf-8"))))
        # ★ 索引文本 = 名称 + 别名 + 游戏引用 + 正文
        #   用户问的是游戏侧说法（三四七 / 少女 / 假面愚者），
        #   条目名却是现实侧说法（西方数秘术 / 意大利即兴喜剧 / 面具与狂欢）。
        #   只索引现实侧名字，等于要求用户先知道答案才能搜到。
        idx = " ".join(x for x in (name, aliases, game_refs, content) if x)
        try:
            con.execute("insert into docs_fts (content,name,path) values (?,?,?)",
                        (idx, name, path))
        except Exception:
            pass
        con.commit()
        con.close()
        return True
    except Exception as e:
        logger.warning("proto corpus 入库失败：%s: %s", type(e).__name__, e)
        return False


def by_domain(domain: str, limit: int = 50) -> list[dict]:
    """按领域列条目（用于统计和按域检索）。"""
    if not available():
        return []
    try:
        con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "select path,name,domain,era,certainty,game_refs from docs"
            " where domain=? limit ?", (domain, limit)).fetchall()
        con.close()
        return [dict(r) for r in rows]
    except Exception:
        return []
