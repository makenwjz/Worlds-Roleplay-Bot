#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lore_v2 第三步回填：hsr 空 wiki 从 hsr_corpus 同步。

════ 现状 ════
lore_v2 里 hsr 有 354 篇 wiki 空文档。其中 85 篇的正文
**已经在 hsr_corpus.db 里**（同名条目），只是当年没同步过去。
剩下的 269 篇本地没有，需要联网补抓。

════ 策略 ════
按 title == docs.name 精确匹配，把 hsr_corpus.content 写回 lore_v2。
只处理 chars 为空或 0 的行，不覆盖已有正文。
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
import time
from datetime import datetime

BASE = "/opt/qq-roleplay-bot"
LORE_DB = os.path.join(BASE, "data/lore_v2/lore_v2.db")
HSR_DB = os.path.join(BASE, "data/hsr_corpus/hsr_corpus.db")
ZZZ_DB = os.path.join(BASE, "data/zzz_corpus/zzz_corpus.db")


def log(msg: str) -> None:
    print(msg, flush=True)


def split_chunks(text: str, max_chars: int = 1200) -> list[tuple[str, str]]:
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out: list[tuple[str, str]] = []
    for p in paras:
        while len(p) > max_chars:
            cut = p.rfind("。", 0, max_chars)
            if cut < max_chars // 2:
                cut = max_chars
            out.append(("", p[: cut + 1]))
            p = p[cut + 1 :].strip()
        if p:
            out.append(("", p))
    return out


def sync_world(world: str, src_db: str, apply: bool) -> tuple[int, int]:
    """从 src_db.docs 同步正文到 lore_v2 的 world/wiki 空文档。"""
    if not os.path.exists(src_db):
        log(f"  {world}: 源库不存在 {src_db}")
        return 0, 0
    s = sqlite3.connect(src_db, timeout=60)
    l = sqlite3.connect(LORE_DB if apply else f"file:{LORE_DB}?mode=ro", uri=not apply, timeout=60)

    src = {}
    for name, content in s.execute(
        "select name, content from docs where content is not null and length(content)>0"
    ):
        if name:
            src[name.strip()] = content

    rows = l.execute(
        """select id, title, path from doc
           where world=? and kind='wiki' and (chars is null or chars=0)""",
        (world,),
    ).fetchall()

    filled = 0
    t0 = time.time()
    for did, title, path in rows:
        body = src.get((title or "").strip())
        if not body or len(body) < 20:
            continue
        chunks = split_chunks(body)
        if not chunks:
            continue
        if apply:
            cur = l.cursor()
            cur.execute(
                "update doc set chars=?, chunks=? where id=?",
                (len(body), len(chunks), did),
            )
            cur.execute("delete from chunk where doc_id=?", (did,))
            for ord_, (heading, text) in enumerate(chunks):
                cur.execute(
                    "insert into chunk(doc_id, ord, heading, text, chars) values (?,?,?,?,?)",
                    (did, ord_, heading, text, len(text)),
                )
        filled += 1
    if apply:
        l.commit()
    log(f"  {world:5s} 空 wiki={len(rows):4d} 源库={len(src):5d} 回填={filled:4d}  {time.time()-t0:.1f}s")
    s.close()
    l.close()
    return filled, len(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rebuild-fts", action="store_true")
    args = ap.parse_args()

    log("=" * 68)
    log(f"lore_v2 hsr wiki 同步  {'【写库】' if args.apply else '【演练】'}")
    log("=" * 68)

    total = 0
    for world, db in [("hsr", HSR_DB), ("zzz", ZZZ_DB)]:
        f, _ = sync_world(world, db, args.apply)
        total += f

    log(f"\n合计回填 {total} 篇")

    if args.apply:
        l = sqlite3.connect(LORE_DB, timeout=60)
        left = l.execute(
            "select count(*) from doc where chars is null or chars=0"
        ).fetchone()[0]
        log(f"剩余空文档 {left} 篇")
        l.execute(
            "insert into build_log(ts, step, detail) values (?,?,?)",
            (datetime.now().isoformat(timespec="seconds"),
             "sync_hsr_zzz_wiki", f"filled={total} remaining={left}"),
        )
        if args.rebuild_fts:
            log("重建 chunk_fts ...")
            l.execute("insert into chunk_fts(chunk_fts) values('rebuild')")
        l.commit()
        l.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
