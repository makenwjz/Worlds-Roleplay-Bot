# -*- coding: utf-8 -*-
"""sample_gi_test.py —— 用归档官方库的样本，在独立测试库里验证原神侧切片质量。

不写主库（正式导入按 path 去重，试跑若写主库会挡住重导），只在 /tmp 建临时库。
"""
from __future__ import annotations

import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lore_lib as L  # noqa: E402
from build_gi import ARCHIVE, TYPE_MAP, guess_version  # noqa: E402

TEST_DB = "/tmp/lore_test_gi.db"
PER_TYPE = 25


def main() -> None:
    for f in (TEST_DB, TEST_DB + "-wal", TEST_DB + "-shm"):
        if os.path.exists(f):
            os.remove(f)
    con = L.connect(TEST_DB)
    src = sqlite3.connect("file:%s?mode=ro" % ARCHIVE, uri=True)

    seen = {}
    made = 0
    for path, name, typ, content in src.execute("SELECT path,name,type,content FROM docs"):
        t = typ or ""
        if seen.get(t, 0) >= PER_TYPE:
            continue
        seen[t] = seen.get(t, 0) + 1
        kind, source, minc = TYPE_MAP.get(t, ("lore", "official-excel", 60))
        wiki = kind == "wiki"
        head = "# %s\n\n- 类别：原神%s\n- 来源：%s\n\n" % (
            name or path, ("考据" if wiki else "官方数据"), t)
        n = L.add_doc(con, world="gi", kind=kind, source=source,
                      canon_version=guess_version(content, "7.1.0/6.7.0"),
                      src_id=path, path=("gi/wiki/%s" if wiki else "gi/archive/%s") % path,
                      title=name or path, text=head + content, min_chars=minc,
                      entities=[name] if name else [])
        made += 1 if n else 0
        if all(seen.get(k, 0) >= PER_TYPE for k in TYPE_MAP):
            break
    src.close()
    con.commit()
    print("样本入库 %d 篇，各类型：%s" % (made, seen))
    print()
    print("=== 切片长度分布 ===")
    for r in con.execute("SELECT CASE WHEN chars<300 THEN 'a <300' WHEN chars<600 THEN 'b 300-600'"
                         " WHEN chars<900 THEN 'c 600-900' ELSE 'd >=900' END band,"
                         " COUNT(*), ROUND(AVG(chars)) FROM chunk GROUP BY band ORDER BY band"):
        print("   %-10s %5d 片  均 %s 字" % r)
    print()
    print("=== 抽查：各样例类型的切片内容 ===")
    for kind in ("character", "dialogue", "book", "subtitle", "npc", "lore", "wiki"):
        row = con.execute(
            "SELECT d.title, c.heading, c.text FROM doc d JOIN chunk c ON c.doc_id=d.id"
            " WHERE d.kind=? ORDER BY c.id LIMIT 1", (kind,)).fetchone()
        if not row:
            continue
        print("  --- %s --- %s | heading=%r" % (kind, (row[0] or "")[:40], (row[1] or "")[:20]))
        print("      %s…" % row[2].replace("\n", " ")[:200])
    print()
    print("=== 检索抽查（trigram + LIKE） ===")
    for q in ("钟离", "若娜瓦", "至冬", "黄金城", "若陀龙王"):
        rows = []
        if len(q) >= 3:
            try:
                rows = con.execute(
                    "SELECT d.title, c.text FROM chunk_fts JOIN chunk c ON c.id=chunk_fts.rowid"
                    " JOIN doc d ON d.id=c.doc_id WHERE chunk_fts MATCH ? ORDER BY bm25(chunk_fts)"
                    " LIMIT 3", ('"' + q + '"',)).fetchall()
            except Exception as e:
                print("   %s FTS 失败: %s" % (q, e))
        if not rows:
            rows = con.execute(
                "SELECT d.title, c.text FROM chunk c JOIN doc d ON d.id=c.doc_id"
                " WHERE c.text LIKE ? OR d.title LIKE ? LIMIT 3", ("%" + q + "%", "%" + q + "%")).fetchall()
        tot = sum(len(r[1]) for r in rows)
        print("  【%s】%d 片 / %d 字符 → %s" % (
            q, len(rows), tot, "、".join((r[0] or "")[:14] for r in rows)))
        if rows:
            print("      %s…" % rows[0][1].replace("\n", " ")[:150])
    con.close()


if __name__ == "__main__":
    main()
