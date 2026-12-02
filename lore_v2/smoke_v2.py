# -*- coding: utf-8 -*-
"""smoke_v2.py —— 用运行时接口 core/lore_v2.py 冒烟测试切片检索。"""
import os
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import lore_v2  # noqa: E402

print("available:", lore_v2.available())
print("stats:", lore_v2.stats())
print()
for world, qs in (("hsr", ["流萤", "黄泉", "光锥", "匹诺康尼", "星核猎手", "三月七"]),
                  ("gi", ["钟离", "若娜瓦"])):
    print("=" * 70)
    print("world=%s" % world)
    print("=" * 70)
    for q in qs:
        docs = lore_v2.search(world, q, limit=8)
        total = lore_v2.total_chars(docs)
        print("\n【问】%s → %d 片 / %d 字符" % (q, len(docs), total))
        for d in docs[:4]:
            print("   · [%s|%s] %s" % (d["type"], "官方" if d["official"] else "考据",
                                       (d["file"] or "")[:30]))
            print("     %s…" % (d["content"] or "").replace("\n", " ")[:110])
