# -*- coding: utf-8 -*-
"""hsr_wiki_split.py —— 按内容特征给崩铁 wiki 层分类（上一版按标题分类不可靠）。"""
from __future__ import annotations

import random
import re
import sqlite3

DB = "/opt/qq-roleplay-bot/data/lore_v2/lore_v2.db"
DIALOG = re.compile(r"[「『][^」』]{4,}[」』]")
MECH = re.compile(r"(行迹|晋阶|星魂|遗器|光锥|属性|攻击力|生命值|防御力|速度|暴击|攻略|配队|抽取建议)")
QUEST = re.compile(r"(开拓任务|冒险任务|同行任务|任务描述|任务奖励|剧情简介|主线|间章)")


def main() -> None:
    con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    rows = con.execute(
        "SELECT title,chars,text FROM (SELECT d.title,d.chars,c.text FROM doc d"
        " JOIN chunk c ON c.doc_id=d.id WHERE d.world='hsr' AND d.kind='wiki'"
        " GROUP BY d.id)").fetchall()
    con.close()
    n = len(rows)
    a = b = c_ = d_ = 0
    ch = {"剧情向（有对白且任务标记）": 0, "剧情向（有对白）": 0, "机制向（数值/攻略）": 0, "其它": 0}
    for title, chars, text in rows:
        t = text or ""
        has_d = bool(DIALOG.search(t))
        has_m = bool(MECH.search(t))
        has_q = bool(QUEST.search(t))
        ch["剧情向（有对白且任务标记）" if (has_d and has_q) else
           "剧情向（有对白）" if has_d else
           "机制向（数值/攻略）" if has_m else "其它"] += chars or 0
        if has_q:
            a += 1
        elif has_d:
            b += 1
        elif has_m:
            c_ += 1
        else:
            d_ += 1
    print("崩铁 wiki 层共 %d 篇（每篇取首片做判定）" % n)
    print("\n按内容特征：")
    for k in ("剧情向（有对白且任务标记）", "剧情向（有对白）", "机制向（数值/攻略）", "其它"):
        cnt = {"剧情向（有对白且任务标记）": a, "剧情向（有对白）": b,
               "机制向（数值/攻略）": c_, "其它": d_}[k]
        print("   %-22s %5d 篇 %9d 字" % (k, cnt, ch[k]))

    print("\n随机抽 12 篇看实际是什么（标题 | 字数 | 首 70 字）：")
    random.seed(7)
    for title, chars, text in random.sample(rows, min(12, n)):
        print("   %-26s %6d  %s" % ((title or "")[:26], chars or 0,
                                    (text or "").replace("\n", " ")[:70]))


if __name__ == "__main__":
    main()
