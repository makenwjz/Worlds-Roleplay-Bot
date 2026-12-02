# -*- coding: utf-8 -*-
"""按哈希数值大小分组统计命中率 —— 区分「真 TextMapHash」和「别的 ID」。"""
import io
import json
import sqlite3

DB = "/opt/qq-roleplay-bot/data/gts_data/data.db"
TM = "/opt/qq-roleplay-bot/data/gi_assets/TextMapCHS.json"

tm = json.load(io.open(TM, encoding="utf-8"))
KEYS = set(tm.keys())
con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)

print("TextMap 键的位数分布：")
from collections import Counter
c = Counter(len(k) for k in list(KEYS)[:100000])
for k in sorted(c, key=int):
    print("   %s 位：%d" % (k, c[k]))
print()

for table, col in (("dialogue", "textHash"), ("quest", "titleTextMapHash"),
                   ("npc", "textHash"), ("fetters", "voiceTitleTextMapHash"),
                   ("chapter", "chapterTitleTextMapHash"), ("avatar", "nameTextMapHash")):
    rows = [h for (h,) in con.execute(
        "select %s from %s where %s is not null and %s != 0 limit 20000"
        % (col, table, col, col))]
    if not rows:
        continue
    big = [h for h in rows if h >= 10_000_000]
    small = [h for h in rows if h < 10_000_000]
    hit_big = sum(1 for h in big if str(h) in KEYS)
    hit_small = sum(1 for h in small if str(h) in KEYS)
    print("%-10s.%-26s" % (table, col))
    if big:
        print("   大数(≥1e7) %6d 个，命中 %6d  → %.1f%% ★" % (
            len(big), hit_big, 100.0 * hit_big / len(big)))
    if small:
        print("   小数(<1e7) %6d 个，命中 %6d  → %.1f%%" % (
            len(small), hit_small, 100.0 * hit_small / len(small)))
con.close()
