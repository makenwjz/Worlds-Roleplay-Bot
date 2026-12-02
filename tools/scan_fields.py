# -*- coding: utf-8 -*-
"""暴力扫描：AvatarExcel 每个字段的值能不能在 TextMap 里查到，查到的是什么内容。
用来识别「字段名被混淆后，真正的名字哈希藏在哪个字段」。"""
import io
import json
import os

D = "/opt/qq-roleplay-bot/data/gi_assets"
tm = json.load(io.open(os.path.join(D, "TextMapCHS.json"), encoding="utf-8"))
KEYS = set(tm.keys())

av = json.load(io.open(os.path.join(D, "AvatarExcelConfigData.json"), encoding="utf-8"))
print("AvatarExcel 共 %d 条\n" % len(av))

# 统计：每个字段在多少条记录里、有多少值能在 TextMap 查到
stat = {}
for e in av[:40]:
    for k, v in e.items():
        if isinstance(v, (int, str)) and str(v).isdigit() and len(str(v)) >= 6:
            s = stat.setdefault(k, [0, 0])
            s[0] += 1
            if str(v) in KEYS:
                s[1] += 1
stat = {k: v for k, v in stat.items() if v[0] >= 10}
print("%-34s %8s %8s" % ("字段", "出现", "命中TextMap"))
print("-" * 56)
for k, (n, hit) in sorted(stat.items(), key=lambda x: -x[1][1])[:20]:
    print("%-34s %8d %8d %s" % (k, n, hit, "★" if hit else ""))

# 找真正的名字：对第一个角色，看哪个字段查出来像名字
print("\n对 id=10000001 的每个数字字段做 TextMap 查询：")
e = av[0]
for k, v in e.items():
    if isinstance(v, (int, str)) and str(v).isdigit() and len(str(v)) >= 6:
        t = tm.get(str(v))
        if t:
            print("   %-32s %-22s → %r" % (k, v, t[:50]))

# 反查：TextMap 里『凯特』（id 10000001 的名字）的键，出现在哪些字段里
names = [k for k, v in tm.items() if isinstance(v, str) and v.strip() == "凯特"]
print("\nTextMap 中『凯特』的键：%s" % names[:5])
for k, v in e.items():
    if str(v) in names:
        print("   ★★ 字段 %s = %s 就是『凯特』的哈希！" % (k, v))
