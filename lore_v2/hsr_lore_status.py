# -*- coding: utf-8 -*-
"""hsr_lore_status.py —— 崩铁剧情库现状盘点。

把库里崩铁的内容按「剧情 / 世界观 / 角色 / 机制」分类，量化剧情部分到底有多少，
以及还缺什么。
"""
from __future__ import annotations

import re
import sqlite3
import sys

DB = "/opt/qq-roleplay-bot/data/lore_v2/lore_v2.db"

# 按标题分类（wiki 层的标题最能说明页面性质）
PAT = [
    ("剧情·任务/开拓", re.compile(r"(开拓任务|冒险任务|任务$|任务[:：]|剧情|主线|间章|同行任务|支线)")),
    ("剧情·阅读物/短信", re.compile(r"^(《|「)?[^」》]{2,20}(》|」)?$")),
    ("机制·攻略养成", re.compile(r"(攻略|配队|强度|节奏榜|抽取建议|速刷|打法|阵容|满星|速通|材料|光锥|遗器|行迹|星魂|跃迁|祈愿|养成|面板|词条|队伍)")),
    ("机制·活动公告", re.compile(r"(活动|前瞻|更新专题|版本|公告|兑换|签到|激励|测试|卡池|概率公示)")),
    ("机制·图鉴一览", re.compile(r"(一览|列表|图鉴|总集|合集|表$)")),
    ("角色·语音资料", re.compile(r"(语音|资料|角色介绍|角色详情)")),
    ("世界观·势力地名", re.compile(r"(星神|命途|派系|公司|军团|学会|家族|列车|仙舟|星球|星球|世界|乐园|城|国|岛|站|舰)")),
]


def classify(title: str) -> str:
    t = title or ""
    for name, rx in PAT:
        if rx.search(t):
            return name
    return "其它"


def main() -> None:
    con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    print("=" * 74)
    print("一、崩铁总览（lore_v2.db 里 world='hsr'）")
    print("=" * 74)
    tot_d = tot_c = 0
    for kind, n, ch, ck in con.execute(
            "SELECT kind,COUNT(*),COALESCE(SUM(chars),0),"
            "(SELECT COUNT(*) FROM chunk c JOIN doc d2 ON d2.id=c.doc_id WHERE d2.kind=doc.kind AND d2.world='hsr')"
            " FROM doc WHERE world='hsr' GROUP BY kind ORDER BY 3 DESC"):
        print("   %-12s %6d 篇 %9d 字   %6d 片" % (kind, n, ch, ck))
        tot_d += n
        tot_c += ch
    print("   %-12s %6d 篇 %9d 字" % ("合计", tot_d, tot_c))

    print()
    print("=" * 74)
    print("二、wiki 层（%d 篇）按性质拆分" % con.execute(
        "SELECT COUNT(*) FROM doc WHERE world='hsr' AND kind='wiki'").fetchone()[0])
    print("=" * 74)
    from collections import Counter
    cnt, chs = Counter(), Counter()
    samples = {}
    for title, ch in con.execute(
            "SELECT title,chars FROM doc WHERE world='hsr' AND kind='wiki'"):
        k = classify(title)
        cnt[k] += 1
        chs[k] += ch or 0
        samples.setdefault(k, []).append(title)
    for k, n in cnt.most_common():
        print("   %-16s %5d 篇  %9d 字   e.g. %s" % (
            k, n, chs[k], " / ".join((samples[k] or [])[:3])[:56]))

    print()
    print("=" * 74)
    print("三、官方来源的剧情内容（非 wiki）")
    print("=" * 74)
    for kind, label in (("dialogue", "短信/对话剧情"), ("book", "游戏内书籍原文"),
                        ("character", "角色档案（官方故事+语音）"), ("relic", "遗器故事"),
                        ("lightcone", "光锥描述"), ("lore", "道具来历"), ("loading", "世界观术语")):
        r = con.execute("SELECT COUNT(*),COALESCE(SUM(chars),0) FROM doc WHERE world='hsr' AND kind=?",
                        (kind,)).fetchone()
        if r[0]:
            print("   %-26s %6d 篇 %9d 字" % (label, r[0], r[1]))

    print()
    print("=" * 74)
    print("四、剧情向抽样（看能不能真的回答剧情问题）")
    print("=" * 74)
    for q in ("翁法罗斯 剧情", "匹诺康尼 主线", "流萤 剧情", "星核猎手", "泰坦"):
        rows = con.execute(
            "SELECT d.title, d.kind, substr(c.text,1,88) FROM chunk c JOIN doc d ON d.id=c.doc_id"
            " WHERE d.world='hsr' AND (d.title LIKE ? OR c.text LIKE ?)"
            " ORDER BY (d.kind='wiki'), d.id LIMIT 2",
            ("%" + q.split()[0] + "%", "%" + q.split()[0] + "%")).fetchall()
        print("   【%s】" % q)
        for t, k, frag in rows:
            print("      [%s] %s" % (k, (t or "")[:26]))
            print("         %s…" % (frag or "").replace("\n", " ")[:80])
    con.close()


if __name__ == "__main__":
    main()
