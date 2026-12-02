# -*- coding: utf-8 -*-
"""查 FTS 索引重复：为什么 fts 行数比 docs 多 2.5 万。"""
import sqlite3
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import gi_corpus

con = sqlite3.connect("file:%s?mode=ro" % gi_corpus.DB, uri=True)
con.row_factory = sqlite3.Row

docs = con.execute("select count(*) from docs").fetchone()[0]
fts = con.execute("select count(*) from docs_fts").fetchone()[0]
uniq = con.execute("select count(distinct path) from docs_fts").fetchone()[0]
print("docs %d / fts %d / fts 去重 path %d" % (docs, fts, uniq))
print("→ 重复的 FTS 行：%d" % (fts - uniq))

print("\n重复最多的 path：")
for r in con.execute("""select path, count(*) n from docs_fts group by path
                        having n > 1 order by n desc limit 8"""):
    print("   %3d 次  %s" % (r["n"], r["path"][:60]))

print("\n按类型看重复：")
for r in con.execute("""
        select d.type, count(*) n from docs_fts f join docs d on d.path = f.path
        group by d.type order by n desc limit 8"""):
    print("   %-8s %7d" % (r["type"] or "?", r["n"]))
print("\n（上面是 fts 侧的行数；与 docs 数对比即可看出哪类重复）")
for r in con.execute("select type, count(*) n from docs group by type order by n desc limit 8"):
    print("   docs %-8s %7d" % (r["type"] or "?", r["n"]))
con.close()
