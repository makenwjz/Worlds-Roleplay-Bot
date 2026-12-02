# -*- coding: utf-8 -*-
"""核实已抓语料的质量：有没有截断、有没有半截内容、覆盖了哪些类型。"""
import json
import os
import sqlite3
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import gi_corpus   # noqa: E402

DB = gi_corpus.DB
print("本地库：", gi_corpus.stats())

con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
con.row_factory = sqlite3.Row

print("\n══ 1. 体量分布 ══")
rows = con.execute("select path, bytes, content from docs").fetchall()
sizes = sorted(r["bytes"] for r in rows)
if sizes:
    print("   %d 篇：最小 %d / 中位 %d / 最大 %d 字节" % (
        len(sizes), sizes[0], sizes[len(sizes) // 2], sizes[-1]))
big = [r for r in rows if r["bytes"] > 20000]
print("   超过 20KB 的大文档：%d 篇" % len(big))
for r in sorted(big, key=lambda x: -x["bytes"])[:5]:
    n = r["content"].count("\n") + 1
    print("      %-46s %6d 字节  %4d 行" % (r["path"][:46], r["bytes"], n))

print("\n══ 2. 截断检查 ══")
# 抓取时每篇最多读 4 段 × 400 行 = 1600 行，超了就静默截断
trunc = []
for r in rows:
    n = r["content"].count("\n") + 1
    tail = r["content"][-120:].strip()
    # 明显截断的特征：正好 1600 行，或结尾没有句读
    if n >= 1590 or (len(r["content"]) > 3000 and tail and tail[-1] not in "。！？）」』…\"'*|`】"):
        trunc.append((r["path"], n, tail[-40:]))
print("   疑似截断：%d 篇" % len(trunc))
for p, n, tail in trunc[:8]:
    print("      %-44s %4d 行  结尾：%s" % (p[:44], n, tail.replace("\n", " ")))

print("\n══ 3. 内容里有没有限流/垃圾标记 ══")
bad = con.execute("select count(*) from docs where content like '%喝杯茶%' or content like '%banned%' or length(content) < 20").fetchone()[0]
print("   可疑条目：%d（应为 0）" % bad)

print("\n══ 4. 类型与来源分布 ══")
for r in con.execute("select type, count(*) n, sum(bytes) b from docs group by type order by n desc limit 10"):
    print("   %-16s %4d 篇  %8.1f KB" % (r["type"] or "?", r["n"], (r["b"] or 0) / 1024))
for r in con.execute("""select substr(path,1,instr(path,'/')-1) src, count(*) n from docs
                        group by src order by n desc"""):
    print("   [来源族] %-12s %4d 篇" % (r["src"], r["n"]))

con.close()
