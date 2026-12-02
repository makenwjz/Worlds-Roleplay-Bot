# -*- coding: utf-8 -*-
"""调试：为什么 ETL 一篇都没产出？查 TextMap 的键与表的哈希对不对得上。"""
import io
import json
import os

D = "/opt/qq-roleplay-bot/data/gi_assets"

tm = json.load(io.open(os.path.join(D, "TextMapCHS.json"), encoding="utf-8"))
print("TextMap 条目 %s" % format(len(tm), ","))
keys = list(tm.keys())[:5]
print("键样本：%s" % keys)
print("键类型：%s" % type(keys[0]).__name__)
vals = [tm[k] for k in keys]
print("值样本：%s" % [str(v)[:40] for v in vals])
print("值类型：%s" % type(vals[0]).__name__)
print()

av = json.load(io.open(os.path.join(D, "AvatarExcelConfigData.json"), encoding="utf-8"))
a = av[0]
print("Avatar 首条：id=%s nameTextMapHash=%r (%s)"
      % (a.get("id"), a.get("nameTextMapHash"), type(a.get("nameTextMapHash")).__name__))

h = a.get("nameTextMapHash")
print("  用 str(h) 查：%r" % tm.get(str(h)))
print("  用 h 直接查 ：%r" % tm.get(h))
print()

# 换个思路：反查 —— 文本里有没有「凯特」这类名字
hits = 0
for k, v in tm.items():
    if isinstance(v, str) and v.strip() == "凯特":
        print("  文本等于『凯特』的键：%s" % k)
        hits += 1
        if hits >= 3:
            break
if not hits:
    print("  TextMap 里没有『凯特』（可能该角色不在中文表里，或名字不同）")

# 统计：有多少 Avatar 的 nameTextMapHash 能在 TextMap 里查到
found = 0
for x in av:
    if str(x.get("nameTextMapHash")) in tm:
        found += 1
print("\nAvatar 共 %d 个，nameTextMapHash 能在 TextMap 查到的：%d" % (len(av), found))

# 顺便看 Weapon / Reliquary
for fn, field in (("WeaponExcelConfigData.json", "nameTextMapHash"),
                  ("ReliquaryExcelConfigData.json", "nameTextMapHash"),
                  ("MaterialExcelConfigData.json", "nameTextMapHash")):
    p = os.path.join(D, fn)
    if not os.path.exists(p):
        continue
    arr = json.load(io.open(p, encoding="utf-8"))
    f = sum(1 for x in arr if str(x.get(field)) in tm)
    print("%-34s %5d 条，%s 能查到：%d" % (fn, len(arr), field, f))
