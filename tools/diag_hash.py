# -*- coding: utf-8 -*-
"""反查诊断：TextMap 里的角色名对应的键，和表里的 nameTextMapHash 是否一致。"""
import io
import json
import os

D = "/opt/qq-roleplay-bot/data/gi_assets"
tm = json.load(io.open(os.path.join(D, "TextMapCHS.json"), encoding="utf-8"))

# 1) 在 TextMap 里找「芙宁娜」「钟离」这些确定存在的名字
for target in ("芙宁娜", "钟离", "派蒙", "旅行者"):
    keys = [k for k, v in tm.items() if isinstance(v, str) and v.strip() == target]
    print("TextMap 中文本『%s』的键：%s" % (target, keys[:4] or "（没找到）"))

print()
av = json.load(io.open(os.path.join(D, "AvatarExcelConfigData.json"), encoding="utf-8"))
print("AvatarExcel 里 id / nameTextMapHash / descTextMapHash：")
for a in av[:6]:
    print("   id=%-10s name=%-12s desc=%s" % (a.get("id"), a.get("nameTextMapHash"),
                                              a.get("descTextMapHash")))
# 芙宁娜的 id
for a in av:
    if str(a.get("id")) == "10000089":
        print("   芙宁娜(10000089) name=%s desc=%s" % (a.get("nameTextMapHash"), a.get("descTextMapHash")))
        print("   这两个哈希在 TextMap 里：name=%r desc=%r"
              % (tm.get(str(a.get("nameTextMapHash"))), tm.get(str(a.get("descTextMapHash")))))

# 2) 哈希的数值范围对比
import statistics
tm_nums = [int(k) for k in list(tm.keys())[:20000] if k.isdigit()]
av_nums = [int(a["nameTextMapHash"]) for a in av if isinstance(a.get("nameTextMapHash"), int)]
print()
print("TextMap 键的位数分布：%s" % sorted({len(str(n)) for n in tm_nums}))
print("Avatar 哈希的位数分布：%s" % sorted({len(str(n)) for n in av_nums}))
print("TextMap 键最大值：%s" % max(tm_nums))
print("Avatar 哈希最大值：%s" % max(av_nums))

# 3) 看看这些 hash 是不是被异或/加密过（常见做法）
print()
print("Avatar 哈希是否出现在 TextMap 任何位置：", sum(1 for n in av_nums[:50] if str(n) in tm), "/50")
