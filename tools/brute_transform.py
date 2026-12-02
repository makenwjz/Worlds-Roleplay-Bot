# -*- coding: utf-8 -*-
"""暴力测试常见数值变换：角色/NPC/章节/语音那几组哈希是否被 XOR/位移/字节序变换过。
若某个变换能让它们对上 TextMap，就等于破解了混淆，官方数据就能全量使用。"""
import io
import json
import sqlite3

TM = "/opt/qq-roleplay-bot/data/gi_assets/TextMapCHS.json"
DB = "/opt/qq-roleplay-bot/data/gts_data/data.db"

tm = json.load(io.open(TM, encoding="utf-8"))
KEYS = set(tm.keys())
con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)


def transforms():
    """返回 (名字, 变换函数) —— 注意是函数，不是值（第一版写错了）。"""
    return [
        ("原值", lambda h: h),
        ("去符号位", lambda h: h & 0x7FFFFFFF),
        ("取反", lambda h: (~h) & 0xFFFFFFFF),
        ("异或全1", lambda h: h ^ 0xFFFFFFFF),
        ("左移1", lambda h: (h << 1) & 0xFFFFFFFF),
        ("右移1", lambda h: h >> 1),
        ("字节交换", lambda h: int.from_bytes((h & 0xFFFFFFFF).to_bytes(4, "big"), "little")),
        ("低16位", lambda h: h & 0xFFFF),
        ("高16位", lambda h: h >> 16),
    ]


TESTS = [
    ("avatar", "nameTextMapHash", 115),
    ("npc", "textHash", 3000),
    ("chapter", "chapterTitleTextMapHash", 277),
    ("fetters", "voiceTitleTextMapHash", 3000),
    ("dialogue", "textHash", 3000),     # 对照组：已知 44% 能对上
]

for table, col, limit in TESTS:
    rows = [h for (h,) in con.execute(
        "select %s from %s where %s is not null and %s != 0 limit %d"
        % (col, table, col, col, limit))]
    if not rows:
        continue
    print("══ %s.%s（%d 个）══" % (table, col, len(rows)))
    best = []
    for name, fn in transforms():
        hits = sum(1 for h in rows if str(fn(h)) in KEYS)
        best.append((hits, name))
    best.sort(reverse=True)
    for hits, name in best[:4]:
        print("   %-10s 命中 %5d / %d  (%.1f%%)" % (name, hits, len(rows),
                                                     100.0 * hits / len(rows)))
    print()

# 再试：这些值会不会是「对话/任务」那种已命中哈希的某种关系
print("══ 交叉验证：avatar 的哈希是否出现在 dialogue/quest 里 ══")
av = [h for (h,) in con.execute("select nameTextMapHash from avatar where nameTextMapHash is not null")]
dl = set(h for (h,) in con.execute("select textHash from dialogue where textHash is not null limit 50000"))
qt = set(h for (h,) in con.execute("select titleTextMapHash from quest where titleTextMapHash is not null"))
print("   avatar 哈希出现在 dialogue.textHash 里的：%d / %d" % (
    sum(1 for h in av if h in dl), len(av)))
print("   avatar 哈希出现在 quest.titleTextMapHash 里的：%d / %d" % (
    sum(1 for h in av if h in qt), len(av)))
con.close()
