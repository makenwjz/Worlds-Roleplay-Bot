# -*- coding: utf-8 -*-
"""摸清这些数据文件的结构（注意内存：只完整加载 TextMap，其余只读开头）。"""
import io
import json
import os
import sys

D = "/opt/qq-roleplay-bot/data/gi_assets"


def mem():
    try:
        with open("/proc/meminfo") as f:
            d = {l.split(":")[0]: l.split()[1] for l in f if ":" in l}
        return int(d["MemAvailable"]) / 1024
    except Exception:
        return -1


print("可用内存：%.0f MB\n" % mem())

print("══ 1. TextMapCHS.json（全部游戏内文本）══")
t = json.load(io.open(os.path.join(D, "TextMapCHS.json"), encoding="utf-8"))
print("   类型=%s  条目数=%s" % (type(t).__name__, format(len(t), ",")))
items = list(t.items())[:6]
for k, v in items:
    print("      %-22s %s" % (k, str(v)[:70].replace("\n", " ")))
print("   加载后可用内存：%.0f MB" % mem())
del t
print()

print("══ 2. 各 Excel 表的结构（只读开头 1200 字节）══")
for name in ("DialogExcelConfigData.json", "QuestExcelConfigData.json",
             "FettersExcelConfigData.json", "FetterStoryExcelConfigData.json",
             "DocumentExcelConfigData.json", "ChapterExcelConfigData.json",
             "WeaponExcelConfigData.json", "MaterialExcelConfigData.json"):
    p = os.path.join(D, name)
    if not os.path.exists(p):
        print("   %-38s 缺失" % name)
        continue
    with io.open(p, encoding="utf-8") as f:
        head = f.read(1200)
    print("   %-38s %.1f MB" % (name, os.path.getsize(p) / 1024 / 1024))
    print("      %s" % head[:520].replace("\n", " "))
    print()

print("可用内存（结束）：%.0f MB" % mem())
