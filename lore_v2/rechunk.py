# -*- coding: utf-8 -*-
"""rechunk.py —— R1+R2+R3：重建全部切片。

R1 抬头片并入正文 + 重叠按行对齐（消除 40% 无正文首片、13% 重复片、11% 粘连）
R2 MediaWiki 语法清洗（表格结构/CSS 残留/内链）
R3 剔除 wiki 考据层里的机制内容（模拟宇宙/玩法/数值表）

做法：从现有 chunk 无损还原原文（老代码的重叠是精确的末 80 字符，剥离即可），
清洗后按修好的切片器重新切片，替换 chunk 并重建 FTS 索引。**不需要重抓网络。**

用法：
    python rechunk.py --limit 200      # 试跑
    python rechunk.py                  # 全量
"""
from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lore_lib as L  # noqa: E402

OVERLAP = 80


def reconstruct(rows) -> str:
    """从切片还原原文：剥掉精确的重叠前缀，并在标题变化处补回 markdown 标题。"""
    out, prev_stored, prev_head = [], None, None
    for _cid, _ord, heading, text in rows:
        t = text or ""
        if prev_stored is not None:
            tail = prev_stored[-OVERLAP:]
            if tail and t.startswith(tail):
                t = t[len(tail):]
        if heading and heading != prev_head:
            out.append("# %s" % heading)
            out.append("")
        out.append(t)
        out.append("")
        prev_stored = text or ""
        prev_head = heading
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-backup", action="store_true")
    args = ap.parse_args()

    if not args.no_backup and not args.limit:
        dst = L.DB_PATH + ".pre-rechunk"
        print("备份数据库 → %s" % dst, flush=True)
        for suf in ("", "-wal", "-shm"):
            if os.path.exists(L.DB_PATH + suf):
                shutil.copy2(L.DB_PATH + suf, dst + suf)
        print("  备份完成 %.0f MB" % (os.path.getsize(dst) / 1e6), flush=True)

    con = L.connect()
    docs = con.execute("SELECT id, world, kind, source, title FROM doc ORDER BY id").fetchall()
    if args.limit:
        docs = docs[: args.limit]
    total = len(docs)
    print("待重建 %d 篇文档" % total, flush=True)

    t0 = time.time()
    old_c = new_c = drop_mech = empty_docs = 0
    for i, (did, world, kind, source, title) in enumerate(docs, 1):
        rows = con.execute("SELECT id, ord, heading, text FROM chunk WHERE doc_id=? ORDER BY ord",
                           (did,)).fetchall()
        if not rows:
            continue
        old_c += len(rows)
        text = L.clean_wikitext(reconstruct(rows))
        parts = L.split_chunks(text)
        if source.startswith("wiki"):
            keep = [p for p in parts if not L.is_mechanism_chunk(p[1])]
            drop_mech += len(parts) - len(keep)
            parts = keep
        if not parts:
            con.execute("DELETE FROM chunk WHERE doc_id=?", (did,))
            con.execute("UPDATE doc SET chunks=0, chars=0 WHERE id=?", (did,))
            continue
        # 全文只有自动抬头、没有正文的「名条」（如只有名字+ID 的材料/成就/文档）：
        # 它提供不了任何证据，但名字还有索引价值 —— 所以删切片、留 doc 记录，
        # 检索时（join chunk）自然不会再冒出来。
        if all(L.meta_like(p[1]) for p in parts):
            con.execute("DELETE FROM chunk WHERE doc_id=?", (did,))
            con.execute("UPDATE doc SET chunks=0, chars=0 WHERE id=?", (did,))
            empty_docs += 1
            continue
        con.execute("DELETE FROM chunk WHERE doc_id=?", (did,))
        for ord_, (heading, ctext) in enumerate(parts):
            con.execute("INSERT INTO chunk(doc_id,ord,heading,text,chars) VALUES(?,?,?,?,?)",
                        (did, ord_, heading[:200], ctext, len(ctext)))
        new_c += len(parts)
        con.execute("UPDATE doc SET chunks=?, chars=? WHERE id=?",
                    (len(parts), sum(len(p[1]) for p in parts), did))
        if i % 2000 == 0:
            con.commit()
            print("   %d/%d　旧片 %d → 新片 %d（剔机制 %d）　%.0fs"
                  % (i, total, old_c, new_c, drop_mech, time.time() - t0), flush=True)
    con.commit()
    print("\n重建完成：旧片 %d → 新片 %d，剔掉机制片 %d，名条降为无切片 %d 篇，用时 %.0fs"
          % (old_c, new_c, drop_mech, empty_docs, time.time() - t0), flush=True)

    print("重建 FTS 索引…", flush=True)
    t1 = time.time()
    con.execute("INSERT INTO chunk_fts(chunk_fts) VALUES('rebuild')")
    con.commit()
    print("  FTS 重建完成 %.0fs" % (time.time() - t1), flush=True)

    con.execute("DELETE FROM chunk_fts WHERE rowid NOT IN (SELECT id FROM chunk)")
    con.commit()
    L.log(con, "rechunk", "旧 %d → 新 %d，剔机制 %d" % (old_c, new_c, drop_mech))
    con.commit()
    s = L.stats(con)
    print("库：docs=%s chunks=%s chars=%s" % (s["docs"], s["chunks"], s["chars"]))
    con.close()


if __name__ == "__main__":
    main()
