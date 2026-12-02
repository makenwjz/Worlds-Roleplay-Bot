# -*- coding: utf-8 -*-
"""全面命中率测试：每张表的文本哈希有多少能对上 TextMap，决定 ETL 能用哪些表。"""
import io
import json
import os

import ijson

D = "/opt/qq-roleplay-bot/data/gi_assets"
tm = json.load(io.open(os.path.join(D, "TextMapCHS.json"), encoding="utf-8"))
KEYS = set(tm.keys())
print("TextMap %s 条\n" % format(len(KEYS), ","))

# (文件, 要检查的哈希字段)
TABLES = [
    ("DialogExcelConfigData.json", ["talkContentTextMapHash", "talkTitleTextMapHash",
                                    "talkRoleNameTextMapHash"]),
    ("AvatarExcelConfigData.json", ["nameTextMapHash", "descTextMapHash"]),
    ("FettersExcelConfigData.json", ["voiceTitleTextMapHash", "voiceFileTextTextMapHash"]),
    ("FetterStoryExcelConfigData.json", ["storyTitleTextMapHash", "storyContextTextMapHash"]),
    ("WeaponExcelConfigData.json", ["nameTextMapHash", "descTextMapHash"]),
    ("ReliquaryExcelConfigData.json", ["nameTextMapHash", "descTextMapHash"]),
    ("MaterialExcelConfigData.json", ["nameTextMapHash", "descTextMapHash",
                                      "effectDescTextMapHash"]),
    ("NpcExcelConfigData.json", ["nameTextMapHash"]),
    ("ChapterExcelConfigData.json", ["chapterTitleTextMapHash"]),
    ("QuestExcelConfigData.json", ["stepDescTextMapHash", "guideTipsTextMapHash"]),
    ("DocumentExcelConfigData.json", ["titleTextMapHash"]),
]

SAMPLES = 500
print("%-40s %-30s %8s %8s %7s" % ("文件", "字段", "命中", "未命中", "命中率"))
print("-" * 98)
for fn, fields in TABLES:
    p = os.path.join(D, fn)
    if not os.path.exists(p):
        print("%-40s %s" % (fn, "缺失"))
        continue
    stats = {f: [0, 0] for f in fields}
    n = 0
    try:
        with io.open(p, "rb") as fh:
            for e in ijson.items(fh, "item"):
                n += 1
                if n > SAMPLES:
                    break
                for f in fields:
                    h = e.get(f)
                    if h in (None, 0, ""):
                        continue
                    if str(h) in KEYS:
                        stats[f][0] += 1
                    else:
                        stats[f][1] += 1
    except Exception as ex:
        print("%-40s 读取失败 %s" % (fn, ex))
        continue
    for f in fields:
        ok_n, bad_n = stats[f]
        tot = ok_n + bad_n
        rate = (100.0 * ok_n / tot) if tot else 0
        flag = "★" if rate > 60 else ("~" if rate > 5 else "✗")
        print("%-40s %-30s %8d %8d %6.1f%% %s" % (fn, f, ok_n, bad_n, rate, flag))
    print()
