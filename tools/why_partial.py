# -*- coding: utf-8 -*-
"""查清「为什么只有 44% 能对上」：是不是我这份 TextMap 不完整？
拿预制库里对不上的哈希，去其它 TextMap 变体/语言里找。"""
import io
import json
import os
import sqlite3

DB = "/opt/qq-roleplay-bot/data/gts_data/data.db"
con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)

# 取 3000 个对话哈希，分成命中/未命中
paths = {
    "CHS 7.1.0": "/opt/qq-roleplay-bot/data/gi_assets/TextMapCHS.json",
    "CHS 6.7.0": "/opt/qq-roleplay-bot/data/gi_assets_670/TextMapCHS.json",
    "CHS_Medium 6.7.0": "/opt/qq-roleplay-bot/data/gi_assets_670/TextMap_MediumCHS.json",
}
tms = {}
for k, p in paths.items():
    if os.path.exists(p):
        tms[k] = json.load(io.open(p, encoding="utf-8"))
        print("%-18s %s 条" % (k, format(len(tms[k]), ",")))

base = tms.get("CHS 7.1.0") or list(tms.values())[0]
KEYS = set(base.keys())

hashes = [h for (h,) in con.execute(
    "select textHash from dialogue where textHash is not null and textHash != 0 limit 30000")]
hitted = [h for h in hashes if str(h) in KEYS]
missed = [h for h in hashes if str(h) not in KEYS]
print("\n对话哈希：命中 %d，未命中 %d（%.1f%% 命中率）"
      % (len(hitted), len(missed), 100.0 * len(hitted) / max(1, len(hashes))))

print("\n样本未命中的哈希在各个 TextMap 变体里的存在情况（取前 2000 个）：")
sample = missed[:2000]
for k, tm in tms.items():
    n = sum(1 for h in sample if str(h) in tm)
    print("   %-18s %5d / %d" % (k, n, len(sample)))

print("\n未命中哈希的数值范围 vs 命中哈希：")
if hitted:
    print("   命中  ：min=%d max=%d" % (min(hitted), max(hitted)))
if missed:
    print("   未命中：min=%d max=%d" % (min(missed), max(missed)))
    print("   未命中样本：%s" % missed[:6])

print("\nTextMap 键的取值范围：")
nums = [int(k) for k in list(KEYS)[:50000] if k.isdigit()]
print("   min=%d max=%d" % (min(nums), max(nums)))
con.close()
