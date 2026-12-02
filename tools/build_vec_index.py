#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给语料库建向量索引 —— sqlite-vec + bge-small-zh-v1.5。

设计：
  · 向量表建在**同一个 .db 文件**里（docs_vec），不引入外部向量库
  · 用 path_hash 关联 docs 表，rowid 用 docs 的 rowid
  · 只索引 content 的前 1000 字 —— BGE 训练长度 512 token，
    再长的部分截断后语义贡献很小，反而拖慢回填

用法：
  python tools/build_vec_index.py --world gi
  python tools/build_vec_index.py --world gi --limit 500   # 试跑
  python tools/build_vec_index.py --world all
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import embed  # noqa: E402

WORLDS = {
    "gi": "/opt/qq-roleplay-bot/data/gi_corpus/gi_corpus.db",
    "hsr": "/opt/qq-roleplay-bot/data/hsr_corpus/hsr_corpus.db",
    "zzz": "/opt/qq-roleplay-bot/data/zzz_corpus/zzz_corpus.db",
}
MAX_CHARS = 1000


def log(m: str) -> None:
    print("[%s] %s" % (time.strftime("%H:%M:%S"), m), flush=True)


def build(world: str, limit: int = 0) -> None:
    db = WORLDS[world]
    if not os.path.exists(db):
        log("%s: 库不存在 %s" % (world, db))
        return

    import sqlite_vec
    con = sqlite3.connect(db, timeout=60)
    con.enable_load_extension(True)
    sqlite_vec.load(con)
    con.enable_load_extension(False)

    # 建表（已存在就复用）
    con.execute("""create virtual table if not exists docs_vec using vec0(
        embedding float[512]
    )""")
    # path ↔ vec id 映射表。
    # 为什么不用 docs.rowid：hsr 库的 rowid 是稀疏的（3~7698 只 4344 条），
    # 而 vec0 的 rowid 必须连续递增，直接用会撞 UNIQUE 约束。
    con.execute("""create table if not exists vec_map(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        path TEXT UNIQUE NOT NULL
    )""")
    con.commit()

    have = con.execute("select count(*) from docs_vec").fetchone()[0]
    total = con.execute("select count(*) from docs where status='ok'").fetchone()[0]
    log("%s: 库内 %d 篇，已有向量 %d 条" % (world, total, have))

    # 取还没索引的（path 不在 vec_map 里）
    sql = """select d.path, d.name, d.content from docs d
             where d.status='ok'
               and d.path not in (select path from vec_map)
             order by d.rowid"""
    if limit:
        sql += " limit %d" % limit
    rows = con.execute(sql).fetchall()
    if not rows:
        log("%s: 已全部索引" % world)
        con.close()
        return
    log("%s: 待索引 %d 篇" % (world, len(rows)))

    import struct
    t0 = time.time()
    done = 0
    BATCH = 32
    for i in range(0, len(rows), BATCH):
        chunk = rows[i:i + BATCH]
        # 标题 + 正文前 1000 字，标题权重靠前
        texts = [(str(n or "") + "。" + str(c or "")[:MAX_CHARS]) for _, n, c in chunk]
        try:
            vecs = embed.embed_batch(texts, batch_size=BATCH)
        except Exception as e:
            log("  embedding 失败 %s" % str(e)[:80])
            continue
        # 先登记 path → id，再写向量
        payload = []
        for (path, _n, _c), v in zip(chunk, vecs):
            cur = con.execute("insert or ignore into vec_map(path) values (?)", (path,))
            if cur.rowcount == 0:
                rid = con.execute("select id from vec_map where path=?", (path,)).fetchone()[0]
            else:
                rid = cur.lastrowid
            payload.append((rid, struct.pack("%df" % len(v), *v.tolist())))
        con.executemany("insert or replace into docs_vec(rowid, embedding) values (?, ?)", payload)
        con.commit()
        done += len(chunk)
        if done % 320 == 0 or done == len(rows):
            el = time.time() - t0
            rate = done / el if el else 0
            log("  %d/%d  %.0f 条/秒  已用 %.0fs" % (done, len(rows), rate, el))

    final = con.execute("select count(*) from vec_map").fetchone()[0]
    log("%s: 完成，向量 %d 条，用时 %.1f 分钟" % (world, final, (time.time() - t0) / 60))
    con.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--world", default="gi", choices=sorted(WORLDS) + ["all"])
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    if not embed.available():
        log("embedding 模型不可用：%s" % embed.ONNX_PATH)
        return
    worlds = list(WORLDS) if a.world == "all" else [a.world]
    for w in worlds:
        build(w, a.limit)


if __name__ == "__main__":
    main()