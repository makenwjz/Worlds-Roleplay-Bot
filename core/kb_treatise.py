# -*- coding: utf-8 -*-
"""小论文格式知识库的入库与检索支持。

════════ 需求（2026-10-29）════════
「对灰眸和德谬歌的数据库进行扩充，正文格式也换一下，改成小论文的格式，
  不需要在正文里有出处，且最好达到万字规模」
用户确认：新增几十篇小论文体文档（每篇几千字），带「摘要/引言/正文」学术结构，
正文无出处，总量 15~30 万字。

════════ 设计 ════════
1. 新增 kind = "treatise"（论著），_KIND_PRI 给 1
   —— 比 wiki(2) 高，比 dialogue(1) 同级；因为小论文是**综合解读**，
   应当排在碎片化对话之上，但低于角色档案（character/quest=0）。
2. 入库复用 lore_v2 的 doc/chunk/entity 三表，path 前缀 thesis/<world>/...
3. 分块：按「一、二、三」小节切开，每块 400~1200 字，heading 记小节名
4. entity 表：从标题 + 摘要里抽实体名（只抽标题与关键词，不抽正文任意片段
   —— 上次这么干污染过 entity 表）

════════ 为什么不改现有语料 ════════
现有 6 万篇是原始档案（对话/书籍/角色卡），改格式会破坏可追溯性，
且 117146 个切片全改工作量不现实。小论文是**新增一层**，
让「问综合问题」时有成篇的材料可用。
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3

logger = logging.getLogger("kb.treatise")

DB = "/opt/qq-roleplay-bot/data/lore_v2/lore_v2.db"

# ── 小论文的标准结构 ──
# 章节名按顺序，缺失的跳过
SECTIONS = ("摘要", "引言", "一", "二", "三", "四", "五", "六", "结语", "延伸")


def _split_sections(text: str, title: str) -> list[tuple[str, str]]:
    """把一篇小论文按小节切开，返回 [(heading, chunk_text)]。

    识别这些形式的小节标题：
      ## 摘要 / ### 摘要
      【摘要】
      一、xxx / 二、xxx
    """
    text = (text or "").strip()
    if not text:
        return []

    # 统一：把 ## / ### 转成「标题行」
    lines = text.split("\n")
    out_lines: list[str] = []
    for ln in lines:
        m = re.match(r"^#{2,4}\s+(.+)$", ln.strip())
        if m:
            out_lines.append("\x01" + m.group(1).strip())
        else:
            out_lines.append(ln)
    text = "\n".join(out_lines)

    # 【xxx】 形式也当小节
    text = re.sub(r"【([^】]{2,20})】", lambda m: "\x01" + m.group(1), text)

    chunks: list[tuple[str, str]] = []
    cur_head = title
    buf: list[str] = []

    def _flush():
        nonlocal buf
        body = "\n".join(buf).strip()
        if body:
            # 单块太长就再按段落切
            for seg in _split_long(body, cur_head):
                chunks.append(seg)
        buf = []

    for ln in text.split("\n"):
        if ln.startswith("\x01"):
            _flush()
            cur_head = ln[1:].strip()
        else:
            buf.append(ln)
    _flush()

    return chunks or [(title, text[:1200])]


def _split_long(text: str, heading: str, max_len: int = 1200) -> list[tuple[str, str]]:
    """超长小节按段落切成 <= max_len 的块。"""
    if len(text) <= max_len:
        return [(heading, text)]
    out: list[tuple[str, str]] = []
    buf: list[str] = []
    size = 0
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        if size + len(para) > max_len and buf:
            out.append((heading, "\n\n".join(buf)))
            buf, size = [], 0
        while len(para) > max_len:
            if buf:
                out.append((heading, "\n\n".join(buf)))
                buf, size = [], 0
            out.append((heading, para[:max_len]))
            para = para[max_len:]
        buf.append(para)
        size += len(para)
    if buf:
        out.append((heading, "\n\n".join(buf)))
    return out


def _entities_from(title: str, summary: str, limit: int = 10) -> list[str]:
    """只从标题和摘要里抽实体，**不从正文抽**（避免污染 entity 表）。

    规则：2~12 字的中文片段，且必须出现在标题里，或是摘要里以「」《》标出的专名。
    """
    names: list[str] = []
    t = (title or "").strip()
    if 2 <= len(t) <= 30:
        names.append(t)
    # 摘要里用「」《》括起来的专名最可信
    for m in re.finditer(r"[「《]([^」》]{2,16})[」》]", summary or ""):
        w = m.group(1).strip()
        if w and w not in names:
            names.append(w)
    return names[:limit]


def store_treatise(world: str, path: str, title: str, content: str,
                   *, summary: str = "", canon_version: str = "7.1.0",
                   source: str = "treatise-generated") -> dict:
    """入库一篇小论文。返回 {ok, doc_id, chunks, entities}。

    幂等：path 已存在则跳过（返回 ok=False, reason="exists"）。
    """
    if not (content or "").strip():
        return {"ok": False, "reason": "empty"}

    chunks = _split_sections(content, title)
    if not chunks:
        return {"ok": False, "reason": "no-chunk"}

    ent_names = _entities_from(title, summary)

    try:
        con = sqlite3.connect(DB, timeout=60)
        if con.execute("select 1 from doc where path=?", (path,)).fetchone():
            con.close()
            return {"ok": False, "reason": "exists"}

        cur = con.execute(
            "INSERT INTO doc (world, kind, source, canon_version, src_id, path, title,"
            " url, chars, chunks) VALUES (?,?,?,?,?,?,?, '', ?, ?)",
            (world, "treatise", source, canon_version, "", path, title,
             len(content), len(chunks)))
        doc_id = cur.lastrowid

        for ord_, (head, ctext) in enumerate(chunks):
            con.execute(
                "INSERT INTO chunk (doc_id, ord, heading, text, chars)"
                " VALUES (?,?,?,?,?)", (doc_id, ord_, head, ctext, len(ctext)))

        ent_n = 0
        for nm in ent_names:
            try:
                con.execute(
                    "INSERT INTO entity (name, world, kind, doc_id, chunk_id)"
                    " VALUES (?,?,?,?,0)", (nm, world, "treatise", doc_id))
                ent_n += 1
            except Exception:
                pass

        con.commit()
        con.close()
        logger.info("[treatise] 入库 %s：%d 块 %d 实体 %d 字",
                    title[:30], len(chunks), ent_n, len(content))
        return {"ok": True, "doc_id": doc_id, "chunks": len(chunks), "entities": ent_n}
    except Exception as e:
        logger.warning("[treatise] 入库失败 %s：%s: %s", title[:30], type(e).__name__, e)
        return {"ok": False, "reason": str(e)[:80]}


def rebuild_fts() -> bool:
    """重建 chunk_fts 索引（external content 表，需 rebuild）。"""
    try:
        con = sqlite3.connect(DB, timeout=120)
        con.execute("INSERT INTO chunk_fts(chunk_fts) VALUES('rebuild')")
        con.commit()
        con.close()
        logger.info("[treatise] chunk_fts 已重建")
        return True
    except Exception as e:
        logger.warning("[treatise] FTS 重建失败：%s", e)
        return False


def stats() -> dict:
    try:
        con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
        n = con.execute("select count(*) from doc where kind='treatise'").fetchone()[0]
        ch = con.execute("select count(*) from chunk c join doc d on c.doc_id=d.id"
                         " where d.kind='treatise'").fetchone()[0]
        wc = con.execute("select coalesce(sum(chars),0) from doc where kind='treatise'").fetchone()[0]
        by_w = con.execute("select world, count(*), coalesce(sum(chars),0) from doc"
                           " where kind='treatise' group by world").fetchall()
        con.close()
        return {"docs": n, "chunks": ch, "chars": wc,
                "by_world": {r[0]: {"docs": r[1], "chars": r[2]} for r in by_w}}
    except Exception as e:
        return {"docs": 0, "chunks": 0, "chars": 0, "by_world": {}, "err": str(e)[:60]}
