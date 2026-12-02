# -*- coding: utf-8 -*-
"""德谬歌的本地数据库：B站Wiki（崩坏：星穹铁道WIKI）全量条目。

为什么本地化：不给本地库的话，德谬歌每问一次就得打一次上游（每天 400 次配额），
而且只能拿到前 160 行片段。B站Wiki 是 MediaWiki 1.37，api.php 放行，
一次请求能取 50 页 wikitext —— 全量 7000 多条目也就一百多次请求。

数据库结构与 core/gi_corpus.py 完全一致（同一套 search/read/store 接口），
这样德谬歌和灰眸能共用同一份调用代码。
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3

logger = logging.getLogger("demiu.corpus")

DB = "/opt/qq-roleplay-bot/data/hsr_corpus/hsr_corpus.db"
_TRIGRAM_MIN = 3


def available() -> bool:
    """有库且里面有文档就算可用（和 gi_corpus 一样，不看文件大小）。"""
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
        logger.warning("hsr corpus stats 失败：%s", e)
        return {"ok": False, "docs": 0, "bytes": 0, "fts": 0}


def _clean(q: str) -> str:
    return '"' + (q or "").replace('"', '""').strip() + '"'


_DEMOTE_TITLE = ("官方视频", "☆WORLD", "WORLD", "一览", "合集", "总集")


def _rank(rows, q: str, limit: int) -> list:
    """按「标题贴不贴 + 正文长不长」重排。

    两次踩坑：
      · 一开始 LIKE 回退按 `length(content)` **升序**，问「流萤」先蹦出「流萤的预算」（109 字）；
      · 改成降序后又反过来，长聚合页（官方视频、活动总集）把正条目挤掉了。
    所以现在是：标题完全一致 > 标题前缀 > 标题包含 > 只在正文出现；
    同级里正文长的优先（wiki 里长页=正条目、短页=小物件），但明显是聚合页的降一档。
    """
    ql = (q or "").lower()

    def tier_of(name: str, in_name: bool) -> int:
        n = (name or "").lower()
        if any(d in name for d in _DEMOTE_TITLE):
            return 4
        if in_name:
            if n == ql:
                return 0
            if n.startswith(ql):
                return 1
            return 2
        return 3

    def key(r):
        n = (r["name"] or "").lower()
        in_name = ql in n
        return (tier_of(r["name"] or "", in_name), -len(r["content"] or ""), n)

    return sorted(rows, key=key)[:limit]


def _candidates(con, q: str, cap: int) -> list:
    """先要「标题命中」的，再用「正文命中」补齐。

    只发一条 SQL 会漏：标题命中页未必排在正文命中的前面，
    `limit 24` 一截就把「流萤/资料」这种正条目截掉了。
    """
    like = "%" + q + "%"
    rows, seen = [], set()
    sql = ("select path, name, type, category, content, 0 as score "
           "from docs where status='ok' and %s limit ?")
    for clause in ("name like ?", "content like ?"):
        if len(rows) >= cap:
            break
        for r in con.execute(sql % clause, (like, cap)):
            if r["path"] in seen:
                continue
            seen.add(r["path"])
            rows.append(r)
    return rows


# 已知的「字段名」后缀 —— 问句里常和人名连写（「流萤角色定位」）
_FIELD_NAMES = ("角色故事", "角色详细", "角色定位", "卷首语",
                "神之眼", "命之座", "角色介绍", "代理人档案")


def _split_de(q: str) -> list[str]:
    """把问句拆成更精确的检索串。

    两种拆法：
      1. 「X的Y」→ 「X·Y」    （「钟离的角色故事」）
      2. 「X<字段>」→ 「X·<字段>」（「流萤角色定位」，不带「的」的连写）

    实测：
      「钟离的角色故事」整串 LIKE 命中不了「钟离·角色故事5」
      「流萤角色定位」 整串命中不了「流萤·角色定位」
    拆开后都能精确命中。同时保留裸字段名，覆盖不带人名的问法。
    """
    out = [q]
    if "的" in q:
        a, _, b = q.partition("的")
        a, b = a.strip(), b.strip()
        if a and b:
            out.append("%s·%s" % (a, b))
            out.append(b)
        return out

    # 无「的」：试剥离已知字段名
    for fld in _FIELD_NAMES:
        if q.endswith(fld) and len(q) > len(fld):
            prefix = q[: -len(fld)].strip()
            if prefix:
                out.append("%s·%s" % (prefix, fld))
                out.append(fld)
            break
    return out


def search(query: str, limit: int = 5, _depth: int = 0) -> list[dict]:
    """按关键词检索本地库，返回 [{path,name,type,category,content,score}]。"""
    q = (query or "").strip()
    if not q or not available():
        return []

    # 「X的Y」→ 多串检索后合并（见 _split_de）。只拆一层，避免递归。
    if _depth == 0:
        variants = _split_de(q)
        if len(variants) > 1:
            # 变体按精确度重排：X·Y（加「·」的）> 原句 > 裸词
            def _prec(v):
                if "·" in v:
                    return 0
                if v == q:
                    return 1
                return 2
            merged, seen_p = [], set()
            for v in sorted(variants, key=_prec):
                for d in search(v, limit=limit, _depth=1):
                    k = d.get("path") or d.get("name") or ""
                    if k and k not in seen_p:
                        merged.append(d)
                        seen_p.add(k)
            return merged[:limit]
    rows = []
    cap = max(limit * 12, 60)
    try:
        con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
        con.row_factory = sqlite3.Row
        fts = []
        if len(q) >= _TRIGRAM_MIN:
            try:
                fts = con.execute("""
                    select d.path, d.name, d.type, d.category, d.content,
                           bm25(docs_fts, 1.0, 4.0) as score
                    from docs_fts f join docs d on d.path = f.path
                    where docs_fts match ?
                    order by score limit ?""", (_clean(q), cap)).fetchall()
            except Exception as e:
                logger.debug("FTS 查询失败，退化 LIKE：%s", e)
                fts = []
        rows = _candidates(con, q, cap)
        if fts:
            seen = {r["path"] for r in rows}
            rows += [f for f in fts if f["path"] not in seen]
        con.close()
    except Exception as e:
        logger.warning("hsr corpus 检索失败：%s", e)
        return []

    # ── 向量召回 + RRF 融合（2026-11-08 新增）─────────────────
    # 与 gi_corpus 同一套逻辑：字面检索管精确匹配，向量检索管语义近似，
    # RRF 按排名融合（不调权重，免疫量纲差异）。
    lex = _rank(rows, q, max(limit * 4, 20))
    try:
        from . import vecsearch
        if vecsearch.available(DB):
            sem = vecsearch.search_vec(DB, q, limit=max(limit * 4, 20))
            if sem:
                fused = vecsearch.rrf_fuse(lex, sem, limit=limit)
                if fused:
                    out = []
                    for r in fused:
                        content = r.get("content") or ""
                        lines = content.count("\n") + 1
                        out.append({
                            "path": r.get("path") or "",
                            "file": os.path.basename(r.get("path") or ""),
                            "name": r.get("name") or "",
                            "type": r.get("type") or "",
                            "category": r.get("category") or "",
                            "content": content,
                            "line_range": "1-%d" % lines,
                            "total_lines": lines,
                            "source_tags": {"来源": r.get("type") or "B站Wiki",
                                            "文件目录": r.get("category") or ""},
                            "hash": "",
                            "world": "hsr",
                            "local": True,
                            "score": r.get("rrf", 0.0),
                            "vec_score": r.get("vec_score"),
                        })
                    return out
    except Exception as e:
        logger.debug("向量检索失败，退化为纯字面：%s", e)

    out = []
    for r in _rank(rows, q, limit):
        content = r["content"] or ""
        lines = content.count("\n") + 1
        out.append({
            "path": r["path"],
            "file": os.path.basename(r["path"] or ""),
            "name": r["name"] or "",
            "type": r["type"] or "",
            "category": r["category"] or "",
            "content": content,
            "line_range": "1-%d" % lines,
            "total_lines": lines,
            "source_tags": {"来源": r["type"] or "B站Wiki", "文件目录": r["category"] or ""},
            "hash": "",
            "world": "hsr",
            "local": True,
            "score": r["score"],
        })
    return out


def read(path: str) -> str | None:
    if not path or not available():
        return None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
        row = con.execute("select content from docs where path=?", (path,)).fetchone()
        con.close()
        return row[0] if row else None
    except Exception as e:
        logger.warning("hsr corpus 读取失败：%s", e)
        return None


_BAD_MARKERS = ("喝杯茶", "操作过快", '"banned"')


def _ensure_schema(con: sqlite3.Connection) -> None:
    con.execute("""CREATE TABLE IF NOT EXISTS docs (
        path TEXT PRIMARY KEY, path_hash TEXT, name TEXT, type TEXT, category TEXT,
        source TEXT, content TEXT, bytes INTEGER DEFAULT 0, status TEXT DEFAULT 'ok',
        err TEXT, fetched_at TEXT, total_lines INTEGER DEFAULT 0, complete INTEGER DEFAULT 1)""")
    con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5("
                "content, name, path UNINDEXED, path_hash UNINDEXED, tokenize='trigram')")


def store(path: str, content: str, *, name: str = "", type_: str = "",
          category: str = "", path_hash: str = "", total_lines: int = 0,
          complete: bool = True) -> bool:
    """把一篇文档存进本地库（已存在则跳过）。内容不可信时拒绝入库。"""
    if not path or not content:
        return False
    s = content.strip()
    if len(s) < 20 or any(m in s for m in _BAD_MARKERS):
        return False
    try:
        con = sqlite3.connect(DB, timeout=15)
        _ensure_schema(con)
        if con.execute("select 1 from docs where path=?", (path,)).fetchone():
            con.close()
            return False
        con.execute("INSERT INTO docs (path, path_hash, name, type, category, source, content,"
                    " bytes, status, fetched_at, total_lines, complete)"
                    " VALUES (?,?,?,?,?,?,?,?, 'ok', datetime('now'), ?, ?)",
                    (path, path_hash, name, type_, category, str(path).split("/")[0], content,
                     len(content.encode("utf-8")), int(total_lines or 0), 1 if complete else 0))
        con.execute("insert into docs_fts (content,name,path,path_hash) values (?,?,?,?)",
                    (content, name, path, path_hash))
        con.commit()
        con.close()
        return True
    except Exception as e:
        logger.warning("hsr corpus 入库失败：%s: %s" % (type(e).__name__, e))
        return False


def drop(path: str) -> bool:
    try:
        con = sqlite3.connect(DB, timeout=15)
        con.execute("delete from docs where path=?", (path,))
        con.execute("delete from docs_fts where path=?", (path,))
        con.commit()
        con.close()
        return True
    except Exception as e:
        logger.warning("hsr corpus 删除失败：%s", e)
        return False


if __name__ == "__main__":
    print("本地库：%s" % stats())
    for kw in ("流萤", "星神", "翁法罗斯"):
        hits = search(kw, limit=3)
        print("\n查询 %r → %d 条" % (kw, len(hits)))
        for h in hits:
            print("   [%s] %s  %s  %d 字" % (h["type"], h["name"][:30], h["path"][:60], len(h["content"])))
