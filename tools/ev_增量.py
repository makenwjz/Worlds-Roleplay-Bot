#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""增量补建证据窗口 —— 可重复运行，幂等。

════ 为什么需要 ════

lore_v2.db 的证据层（ev_window / ev_source）是 2026-11-01 一次性建的。
之后每次爬虫入库只写 chunk，证据层不重建 —— 于是新内容对
evidence.search（走 ev_window join）**完全不可见**。

2026-11-24 首次发现：13165 / 161075 个 chunk 没有窗口（8.2%）。
当时手工补了一次，但这不解决根本问题：下次爬虫还会产生新的孤儿。

════ 本脚本做什么 ════

1. 扫 chunk LEFT JOIN ev_window WHERE w.chunk_id IS NULL
2. 缺 ev_source 的文档先补 ev_source（path → source_type 按 doc.source 映射）
3. 写 ev_window（text_sha256 = sha256(chunk.text)，与全库一致）
4. 更新 doc.fetched_at（原来停在 11-05，增量同步时间不可信）
5. 更新 ev_build_receipt 记录这次补建

幂等：重复运行只会补「还没有窗口」的 chunk，不会重复插入。

════ 用法 ════
    python tools/ev_增量.py            # 只报告，不写
    python tools/ev_增量.py --apply    # 真写（自动备份）
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import sys
import time

DB = os.environ.get("LORE_V2_DB", "/opt/qq-roleplay-bot/data/lore_v2/lore_v2.db")

# doc.source -> ev_source.source_type（从现有 59943 条统计得来）
SRC_TYPE = {
    "official-excel": "official",
    "official-yatta": "official",
    "official-curated": "official",
    "wiki-bwiki": "wiki",
    "wiki-riyue": "wiki",
    "wiki-moegirl": "wiki",
    "gi-corpus-import": "gi",
    "treatise-generated": "treatise",
}


def main() -> int:
    apply = "--apply" in sys.argv
    if not os.path.exists(DB):
        print("库不存在：%s" % DB)
        return 1

    con = sqlite3.connect(DB, timeout=60)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=60000")

    orphans = con.execute("""
        select c.id chunk_id, c.text, c.ord, d.path, d.world, d.source as doc_source,
               d.title, w.id as win_id, s.id as source_id
        from chunk c
        join doc d on d.id = c.doc_id
        left join ev_window w on w.chunk_id = c.id
        left join ev_source s on s.path = d.path
        where w.chunk_id is null
        order by c.id
    """).fetchall()

    print("=== 增量证据窗口 ===")
    print("  孤儿 chunk: %d" % len(orphans))
    if not orphans:
        print("  无需处理 ✅")
        con.close()
        return 0

    need_src = {}
    for r in orphans:
        if r["source_id"] is None:
            need_src.setdefault(r["path"], r)
    print("  需补 ev_source: %d 篇" % len(need_src))

    # 预生成 id 并查重（只查一次，避免 N 次查询）
    existing_ids = {r[0] for r in con.execute("select id from ev_window")}
    existing_pre = {r[0] for r in con.execute(
        "select substr(id,1,16) from ev_window")}

    rows = []
    for r in orphans:
        text = r["text"] or ""
        sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
        wid = hashlib.md5(("%s#%d" % (r["path"], r["chunk_id"])).encode()).hexdigest()
        salt = 0
        while wid in existing_ids or wid[:16] in existing_pre:
            salt += 1
            wid = hashlib.md5(
                ("%s#%d#%d" % (r["path"], r["chunk_id"], salt)).encode()).hexdigest()
        existing_ids.add(wid)
        existing_pre.add(wid[:16])
        rows.append({
            "id": wid, "chunk_id": r["chunk_id"], "path": r["path"],
            "world": r["world"], "doc_source": r["doc_source"],
            "source_id": r["source_id"], "text_sha256": sha,
        })

    print("  待写 ev_window: %d" % len(rows))
    if not apply:
        print()
        print("  DRY-RUN —— 加 --apply 才写入")
        con.close()
        return 0

    # 备份
    bak = DB + ".bak.ev_inc_" + time.strftime("%Y%m%d_%H%M%S")
    print()
    print("  备份 → %s" % bak)
    con.execute("VACUUM INTO ?", (bak,))

    now = time.strftime("%Y-%m-%d %H:%M:%S")
    n_src = n_win = 0
    try:
        con.execute("BEGIN IMMEDIATE")

        for path, r in need_src.items():
            sid = hashlib.md5(("source:" + path).encode()).hexdigest()
            con.execute(
                "insert or ignore into ev_source"
                " (id,path,world,source_type,sha256,byte_length,encoding,"
                "  line_count,fetched_at,built_at) values (?,?,?,?,?,?,?,?,?,?)",
                (sid, path, r["world"], SRC_TYPE.get(r["doc_source"] or "", "official"),
                 hashlib.sha256(path.encode()).hexdigest(), 0, "utf-8", 0, now, now))
            n_src += 1
            for x in rows:
                if x["path"] == path and not x["source_id"]:
                    x["source_id"] = sid

        batch = []
        for x in rows:
            if not x["source_id"]:
                continue
            batch.append((x["id"], x["chunk_id"], x["source_id"], 0, 0, 0, 0,
                          x["text_sha256"], "", None, 0, 0))
            if len(batch) >= 2000:
                con.executemany(
                    "insert or ignore into ev_window"
                    " (id,chunk_id,source_id,at_line,to_line,at_byte,to_byte,"
                    "  text_sha256,heading,raw_excerpt,raw_verified,raw_line)"
                    " values (?,?,?,?,?,?,?,?,?,?,?,?)", batch)
                n_win += len(batch)
                batch = []
        if batch:
            con.executemany(
                "insert or ignore into ev_window"
                " (id,chunk_id,source_id,at_line,to_line,at_byte,to_byte,"
                "  text_sha256,heading,raw_excerpt,raw_verified,raw_line)"
                " values (?,?,?,?,?,?,?,?,?,?,?,?)", batch)
            n_win += len(batch)

        # doc.fetched_at：原来停在 11-05，增量同步时间不可信
        con.execute(
            "update doc set fetched_at = ? where id in "
            "(select doc_id from chunk where id in (%s))"
            % ",".join("?" * len([x for x in rows if x["source_id"]])),
            [now] + [x["chunk_id"] for x in rows if x["source_id"]])

        con.execute(
            "update ev_build_receipt set built_at=?, source_count=?, window_count=?,"
            " note=note || ? where id=1",
            (now,
             con.execute("select count(*) from ev_source").fetchone()[0],
             con.execute("select count(*) from ev_window").fetchone()[0],
             "；%s 增量补 %d 窗口" % (now[:10], n_win)))
        con.execute("COMMIT")
    except Exception as e:
        con.execute("ROLLBACK")
        print("  失败已回滚：%s: %s" % (type(e).__name__, e))
        con.close()
        return 2

    remain = con.execute("""
        select count(*) from chunk c left join ev_window w on w.chunk_id=c.id
        where w.chunk_id is null""").fetchone()[0]
    print("  ev_source +%d, ev_window +%d" % (n_src, n_win))
    print("  剩余孤儿: %d %s" % (remain, "✅" if remain == 0 else "⚠️"))
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
