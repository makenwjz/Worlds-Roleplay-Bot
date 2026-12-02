# -*- coding: utf-8 -*-
"""重建 FTS 索引（消除重复行）。

起因：ETL 里对 docs 和 docs_fts 都做了 DELETE 再重建，但 FTS 侧的删除没生效，
导致重建过的那几类文档在索引里有 2 份 —— 检索会返回重复结果。
最稳的修法是**整表重建**：清空 docs_fts，从 docs 重新灌一遍。
"""
import io
import sqlite3
import sys
import time

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import gi_corpus

t0 = time.time()
con = sqlite3.connect(gi_corpus.DB, timeout=60)
con.execute("drop table if exists docs_fts")
con.commit()
print("已删除旧索引")

gi_corpus._ensure_schema(con)
n = 0
buf = []
cur = con.execute("select path, name, content, path_hash from docs where content is not null")
for path, name, content, ph in cur:
    buf.append((content or "", name or "", path, ph or ""))
    if len(buf) >= 1000:
        con.executemany("insert into docs_fts (content,name,path,path_hash) values (?,?,?,?)", buf)
        con.commit()
        n += len(buf)
        buf = []
        print("  已索引 %d 篇  %.0fs" % (n, time.time() - t0), flush=True)
if buf:
    con.executemany("insert into docs_fts (content,name,path,path_hash) values (?,?,?,?)", buf)
    con.commit()
    n += len(buf)

con.execute("INSERT INTO docs_fts(docs_fts) VALUES('optimize')")
con.commit()

docs = con.execute("select count(*) from docs").fetchone()[0]
fts = con.execute("select count(*) from docs_fts").fetchone()[0]
uniq = con.execute("select count(distinct path) from docs_fts").fetchone()[0]
print("\n重建完成：索引 %d 行，用时 %.0fs" % (n, time.time() - t0))
print("一致性：docs %d / fts %d / 去重 path %d  →  %s"
      % (docs, fts, uniq, "✓ 一致" if fts == uniq == docs else "✗ 仍不一致"))
con.execute("pragma wal_checkpoint(TRUNCATE)")
con.close()
