#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""索引增量维护（修正版）。

════ 上一版的错误 ════
用「chunk 里不在索引表中的 id」当待补清单。
但有些切片内容只有 1 个字（实测是「…」「·」这类），
bigram 从物理上切不出来（需要 >= 2 字），
于是它们永远留在「缺失」里，每次跑都报一遍，却永远补不上。

════ 现在 ════
把「插不进去」的和「真缺失」的分开：
    pending = 有内容、能切出 token、但还没索引
    skipped = 内容太短（<2 字），无法建索引 —— 单独报告，不算失败
"""
from __future__ import annotations

import os
import sqlite3
import sys
import time

DB = os.environ.get("LORE_V2_DB", "/opt/qq-roleplay-bot/data/lore_v2/lore_v2.db")


def bigrams(s: str) -> str:
    s = "".join(ch for ch in (s or "") if ch.strip())
    if len(s) < 2:
        return ""
    return " ".join(s[i:i + 2] for i in range(len(s) - 1))


def pinyin_tokens(text: str, max_chars: int = 3000) -> str:
    try:
        from pypinyin import lazy_pinyin
    except Exception:
        return ""
    s = (text or "")[:max_chars]
    keep = [ch for ch in s if ch.isalnum() or "\u4e00" <= ch <= "\u9fff"]
    if not keep:
        return ""
    return " ".join(p for p in lazy_pinyin("".join(keep)) if p and p.isalnum())


def main() -> int:
    apply = "--apply" in sys.argv
    if not os.path.exists(DB):
        print("库不存在：%s" % DB)
        return 1

    con = sqlite3.connect(DB, timeout=120)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=120000")

    n_total = con.execute("select count(*) from chunk").fetchone()[0]
    print("=== 索引增量维护 ===")
    print("  chunk 总数: %d" % n_total)

    plan = {}
    for table, col, fn in (
        ("chunk_bigram", "tok", bigrams),
        ("chunk_pinyin", "py", pinyin_tokens),
    ):
        if con.execute("select 1 from sqlite_master where type='table' and name=?",
                       (table,)).fetchone() is None:
            print("  %s 表不存在 —— 需先全量构建" % table)
            continue
        rows = con.execute(
            "select id, text from chunk where id not in "
            "(select rowid from %s) order by id" % table).fetchall()
        pending, short = [], []
        for r in rows:
            tok = fn(r["text"] or "")
            (pending if tok else short).append((r["id"], tok))
        plan[table] = (col, pending, short)
        print("  %-14s 待补 %d 片，内容过短跳过 %d 片" % (table, len(pending), len(short)))

    total = sum(len(p) for _, p, _ in plan.values())
    if total == 0:
        print("  无需处理 ✅")
        con.close()
        return 0

    if not apply:
        print()
        print("  DRY-RUN —— 加 --apply 才写入")
        con.close()
        return 0

    t_all = time.time()
    for table, (col, pending, short) in plan.items():
        if not pending:
            continue
        print()
        print("  补 %s：%d 片" % (table, len(pending)))
        t0 = time.time()
        batch = []
        done = 0
        for cid, tok in pending:
            batch.append((cid, tok))
            if len(batch) >= 500:
                con.executemany(
                    "insert into %s(rowid, %s) values (?, ?)" % (table, col), batch)
                done += len(batch)
                batch = []
        if batch:
            con.executemany(
                "insert into %s(rowid, %s) values (?, ?)" % (table, col), batch)
            done += len(batch)
        con.commit()
        con.execute("insert into %s(%s) values('optimize')" % (table, table))
        con.commit()
        print("    写入 %d 片, %.1fs" % (done, time.time() - t0))

    print()
    print("  总耗时 %.1fs" % (time.time() - t_all))

    print()
    print("=== 复核 ===")
    for table, (col, pending, short) in plan.items():
        left = con.execute(
            "select count(*) from chunk where id not in "
            "(select rowid from %s)" % table).fetchone()[0]
        ok = (left == len(short))
        print("  %-14s 未索引 %d 片（其中内容过短 %d 片）%s"
              % (table, left, len(short), "✅" if ok else "⚠️"))
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())