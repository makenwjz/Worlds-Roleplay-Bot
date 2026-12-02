# -*- coding: utf-8 -*-
"""解包并检查 data_4.8.7z（官方数据建好的库）。"""
import os
import sqlite3
import sys

import py7zr

SRC = "/opt/qq-roleplay-bot/data/data_4.8.7z"
OUT = "/opt/qq-roleplay-bot/data/gts_data"
os.makedirs(OUT, exist_ok=True)

with py7zr.SevenZipFile(SRC, mode="r") as z:
    names = z.getnames()
    print("压缩包内 %d 个文件：" % len(names))
    for n in names[:20]:
        print("   %s" % n)
    z.extractall(path=OUT)

print("\n解包到 %s" % OUT)
for root, dirs, files in os.walk(OUT):
    for f in files:
        p = os.path.join(root, f)
        print("   %-56s %9.1f MB" % (p.replace(OUT + "/", ""), os.path.getsize(p) / 1024 / 1024))

# 如果是 sqlite，看看表结构
for root, dirs, files in os.walk(OUT):
    for f in files:
        p = os.path.join(root, f)
        try:
            con = sqlite3.connect("file:%s?mode=ro" % p, uri=True)
            tables = [r[0] for r in con.execute(
                "select name from sqlite_master where type='table'")]
            print("\n══ %s 的表 ══" % f)
            for t in tables:
                n = con.execute("select count(*) from %s" % t).fetchone()[0]
                cols = [r[1] for r in con.execute("pragma table_info(%s)" % t)]
                print("   %-16s %8s 行  列：%s" % (t, format(n, ","), ", ".join(cols)))
            con.close()
        except Exception as e:
            print("   %s 不是 sqlite（%s）" % (f, type(e).__name__))
