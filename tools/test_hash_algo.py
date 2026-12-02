# -*- coding: utf-8 -*-
"""验证：表里的 nameTextMapHash 是不是「对文本算哈希」得到的？
如果是，就能用 TextMap 的文本反算出键，从而建立关联。"""
import io
import json
import os
import zlib

D = "/opt/qq-roleplay-bot/data/gi_assets"


def fnv1a32(data: bytes) -> int:
    h = 2166136261
    for b in data:
        h ^= b
        h = (h * 16777619) & 0xFFFFFFFF
    return h


def fnv132(data: bytes) -> int:
    h = 2166136261
    for b in data:
        h = (h * 16777619) & 0xFFFFFFFF
        h ^= b
    return h


def fnv1a32_16(data: bytes) -> int:
    """按 UTF-16LE 字节算 FNV-1a 32。"""
    h = 2166136261
    for b in data.decode("utf-8").encode("utf-16-le"):
        h ^= b
        h = (h * 16777619) & 0xFFFFFFFF
    return h


TARGETS = [
    ("芙宁娜", 2180900234),
    ("钟离", None),
    ("旅行者", None),
]

av = json.load(io.open(os.path.join(D, "AvatarExcelConfigData.json"), encoding="utf-8"))
by_id = {str(a.get("id")): a for a in av}
# 已知：芙宁娜 = 10000089
furina = by_id.get("10000089", {}).get("nameTextMapHash")
print("芙宁娜的 nameTextMapHash = %s" % furina)

cands = {
    "FNV-1a32(utf8)": lambda s: fnv1a32(s.encode("utf-8")),
    "FNV-1-32(utf8)": lambda s: fnv132(s.encode("utf-8")),
    "FNV-1a32(utf16le)": lambda s: fnv1a32_16(s),
    "CRC32(utf8)": lambda s: zlib.crc32(s.encode("utf-8")) & 0xFFFFFFFF,
    "CRC32(utf16le)": lambda s: zlib.crc32(s.encode("utf-16-le")) & 0xFFFFFFFF,
}

print("\n对『芙宁娜』试各种哈希：")
for name, fn in cands.items():
    v = fn("芙宁娜")
    print("   %-18s %10d  %s" % (name, v, "★ 命中！" if v == furina else ""))

# 换个角度：TextMap 里那些键，是不是哈希？
tm = json.load(io.open(os.path.join(D, "TextMapCHS.json"), encoding="utf-8"))
print("\nTextMap 里文本『芙宁娜』的键 vs 各种哈希：")
for k, v in tm.items():
    if v.strip() == "芙宁娜":
        print("   键=%s" % k)
        for name, fn in cands.items():
            if fn("芙宁娜") == int(k):
                print("      ★ 与 %s 吻合" % name)
        break

print("\n结论提示：若都不吻合，说明哈希带盐/种子，需要社区实现；")
print("那就可以退回「直接用 TextMap 全部文本」建库（不做表关联）。")
