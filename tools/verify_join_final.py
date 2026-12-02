# -*- coding: utf-8 -*-
"""决定性验证：预制库（4.8 结构）的 textHash 能不能用我的 TextMapCHS 查到文本？
能对上，就意味着「官方结构 + 官方文本」可以拼起来，全面使用官方数据就成立了。"""
import io
import json
import os
import sqlite3

DB = "/opt/qq-roleplay-bot/data/gts_data/data.db"
TM_670 = "/opt/qq-roleplay-bot/data/gi_assets_670/TextMapCHS.json"
TM_710 = "/opt/qq-roleplay-bot/data/gi_assets/TextMapCHS.json"

con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)

for label, p in (("6.7.0", TM_670), ("7.1.0", TM_710)):
    if not os.path.exists(p):
        print("%s 的 TextMap 不存在" % label)
        continue
    tm = json.load(io.open(p, encoding="utf-8"))
    KEYS = set(tm.keys())
    print("══ 用 %s 的 TextMap（%s 条）去对预制库 ══" % (label, format(len(KEYS), ",")))

    for table, col, limit in (("dialogue", "textHash", 3000),
                              ("avatar", "nameTextMapHash", 115),
                              ("chapter", "chapterTitleTextMapHash", 277),
                              ("quest", "titleTextMapHash", 900),
                              ("npc", "textHash", 2000),
                              ("fetters", "voiceTitleTextMapHash", 2000)):
        rows = con.execute("select %s from %s where %s is not null and %s != 0 limit %d"
                           % (col, table, col, col, limit)).fetchall()
        if not rows:
            continue
        hit = sum(1 for (h,) in rows if str(h) in KEYS)
        rate = 100.0 * hit / len(rows)
        print("   %-12s.%-26s %5.1f%%  (%d/%d) %s"
              % (table, col, rate, hit, len(rows), "★" if rate > 60 else ""))
    print()

# 抽几个命中的看内容
tm = json.load(io.open(TM_710, encoding="utf-8"))
print("══ 命中的样例（对话）══")
n = 0
for did, th, tt, tid in con.execute(
        "select dialogueId, textHash, talkerType, talkId from dialogue "
        "where textHash is not null and textHash != 0 limit 4000"):
    t = tm.get(str(th))
    if t:
        print("   dialogueId=%-10s talker=%-8s talkId=%-8s → %r" % (did, tt, tid, t[:60]))
        n += 1
        if n >= 5:
            break
con.close()
