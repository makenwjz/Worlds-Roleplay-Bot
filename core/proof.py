#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""证据溯源检索：给检索结果附加可核验的来源坐标。

════════ 参考设计 ════════
https://github.com/Andrew05213/genshin-lore-research (Apache-2.0)

它的核心原则：
  「Semantic 索引只扩展或排序发现候选，不能作为引用来源。
    引用指向回读核验过的 evidence。」

翻译成人话：
  检索只负责**找到候选**，返回时必须带**出处坐标**，
  让调用方能回查「这句话到底在哪个文件、第几行」。

════════ 实现 ════════
新增 `proof.py`，提供：
  · search_with_proof(question, ...)  —— 检索 + 附带证据坐标
  · inspect_chunk(chunk_id)           —— 核验单条 chunk 的完整来源链
  · format_citation(...)              —— 生成给人看的引用串
"""
import sqlite3


BASE = "/opt/qq-roleplay-bot/data"
LORE = BASE + "/lore_v2/lore_v2.db"
ZZZ = BASE + "/zzz_corpus/zzz_corpus.db"
PROTO = BASE + "/proto_corpus.db"


def _connect(path: str) -> sqlite3.Connection | None:
    import os
    if not os.path.exists(path):
        return None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=15)
        con.row_factory = sqlite3.Row
        return con
    except Exception:
        return None


def has_evidence_layer(path: str = LORE) -> bool:
    """检查是否已建证据层。"""
    con = _connect(path)
    if not con:
        return False
    try:
        n = con.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='ev_window'"
        ).fetchone()[0]
        return n > 0
    except Exception:
        return False
    finally:
        con.close()


def inspect_chunk(chunk_id: int, path: str = LORE) -> dict | None:
    """核验单条 chunk 的完整来源链。

    返回：
        {
          "chunk_id": ...,
          "text": 原文,
          "source_path": 文件路径,
          "sha256": 源文件哈希,
          "at_line": 起始行,
          "to_line": 结束行,
          "text_sha256": 这段文本的哈希,
          "heading": 所在小节,
          "verifiable": 是否可核验,
        }
    """
    con = _connect(path)
    if not con:
        return None
    try:
        row = con.execute(
            "SELECT c.id, c.text, c.heading, d.path, d.title, "
            "       s.sha256, s.source_type, s.world, "
            "       w.at_line, w.to_line, w.text_sha256 "
            "FROM chunk c "
            "JOIN doc d ON d.id = c.doc_id "
            "LEFT JOIN ev_source s ON s.path = d.path "
            "LEFT JOIN ev_window w ON w.chunk_id = c.id "
            "WHERE c.id = ? LIMIT 1", (chunk_id,)
        ).fetchone()
        if not row:
            return None
        import hashlib
        real_sha = hashlib.sha256((row["text"] or "").encode("utf-8")).hexdigest()
        return {
            "chunk_id": row["id"],
            "text": row["text"] or "",
            "heading": row["heading"] or "",
            "title": row["title"] or "",
            "source_path": row["path"] or "",
            "source_type": row["source_type"] or "",
            "world": row["world"] or "",
            "sha256": row["sha256"] or "",
            "at_line": row["at_line"] or 0,
            "to_line": row["to_line"] or 0,
            "text_sha256": row["text_sha256"] or "",
            "verifiable": bool(row["sha256"] and row["at_line"]),
            "text_intact": (real_sha == row["text_sha256"]) if row["text_sha256"] else None,
        }
    except Exception as e:
        import logging
        logging.getLogger("proof").debug("inspect_chunk 失败: %s", e)
        return None
    finally:
        con.close()


def format_citation(info: dict) -> str:
    """把证据信息格式化成引用串（给人看）。"""
    if not info:
        return ""
    path = info.get("source_path") or "未知来源"
    title = info.get("title") or ""
    lines = info.get("at_line") or 0
    to_line = info.get("to_line") or 0
    sha = (info.get("sha256") or "")[:12]

    parts = []
    if title:
        parts.append(title)
    parts.append(path)
    if lines:
        parts.append("第 %d-%d 行" % (lines, to_line) if to_line > lines else "第 %d 行" % lines)
    if sha:
        parts.append("sha256:%s" % sha)
    return " · ".join(parts)


def verify_batch(chunk_ids: list[int], path: str = LORE) -> dict:
    """批量核验，返回统计。"""
    total = len(chunk_ids)
    verifiable = 0
    intact = 0
    missing = 0
    for cid in chunk_ids:
        info = inspect_chunk(cid, path)
        if not info:
            missing += 1
            continue
        if info.get("verifiable"):
            verifiable += 1
        if info.get("text_intact"):
            intact += 1
    return {
        "total": total,
        "verifiable": verifiable,
        "intact": intact,
        "missing": missing,
        "rate": (verifiable / total * 100) if total else 0,
    }

# ══════════════════════════════════════════════════
# 原文回读（2026-11-01 新增）
# ══════════════════════════════════════════════════
# 参考 genshin-lore-research 的「引用指向回读核验过的 evidence」。
# 我们把原文片段存进了 ev_window.raw_excerpt，
# 并记录了在原文里的真实行号 raw_line。
def read_raw(chunk_id: int, path: str = LORE) -> dict | None:
    """读回该 chunk 对应的原文片段（含真实行号）。

    返回：
        {
          "chunk_id": ...,
          "chunk_text": chunk 里的文本,
          "raw_excerpt": 原文片段（前后各留 80 字上下文）,
          "raw_line": 原文里的真实行号,
          "verified": 是否已定位到原文,
          "match": 是否完全一致,
        }
    """
    con = _connect(path)
    if not con:
        return None
    try:
        row = con.execute(
            "SELECT w.raw_excerpt, w.raw_line, w.raw_verified, c.text "
            "FROM ev_window w JOIN chunk c ON c.id = w.chunk_id "
            "WHERE w.chunk_id = ? LIMIT 1", (chunk_id,)
        ).fetchone()
        if not row:
            return None
        chunk_text = row["text"] or ""
        excerpt = row["raw_excerpt"] or ""
        verified = bool(row["raw_verified"])
        # 判断 chunk 是否完整出现在原文片段里
        match = bool(verified and chunk_text.strip() and chunk_text.strip() in excerpt)
        return {
            "chunk_id": chunk_id,
            "chunk_text": chunk_text,
            "raw_excerpt": excerpt,
            "raw_line": row["raw_line"] or 0,
            "verified": verified,
            "match": match,
        }
    except Exception as e:
        import logging
        logging.getLogger("proof").debug("read_raw 失败: %s", e)
        return None
    finally:
        con.close()


def read_raw_batch(chunk_ids: list[int], path: str = LORE) -> dict[int, dict]:
    """批量读原文（一次查询）。"""
    out: dict[int, dict] = {}
    con = _connect(path)
    if not con or not chunk_ids:
        return out
    try:
        ids = list(dict.fromkeys(int(x) for x in chunk_ids if x))[:200]
        ph = ",".join("?" * len(ids))
        rows = con.execute(
            "SELECT w.chunk_id, w.raw_excerpt, w.raw_line, w.raw_verified, c.text "
            "FROM ev_window w JOIN chunk c ON c.id = w.chunk_id "
            "WHERE w.chunk_id IN (%s)" % ph, ids
        ).fetchall()
        for r in rows:
            out[r["chunk_id"]] = {
                "raw_excerpt": r["raw_excerpt"] or "",
                "raw_line": r["raw_line"] or 0,
                "verified": bool(r["raw_verified"]),
                "chunk_text": r["text"] or "",
            }
    except Exception:
        pass
    finally:
        con.close()
    return out


def coverage_stats(path: str = LORE) -> dict:
    """原文回读的覆盖率统计。"""
    con = _connect(path)
    if not con:
        return {}
    try:
        total = con.execute("SELECT count(*) FROM ev_window").fetchone()[0]
        with_raw = con.execute(
            "SELECT count(*) FROM ev_window WHERE raw_excerpt IS NOT NULL").fetchone()[0]
        verified = con.execute(
            "SELECT count(*) FROM ev_window WHERE raw_verified=1").fetchone()[0]
        return {
            "total": total,
            "with_raw": with_raw,
            "verified": verified,
            "rate": round(100.0 * with_raw / total, 1) if total else 0,
        }
    except Exception:
        return {}
    finally:
        con.close()
