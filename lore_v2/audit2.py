# -*- coding: utf-8 -*-
"""audit2.py —— 补充度量：元数据切片在哪、实际检索里占多少、官方 vs 考据的检索占比。"""
from __future__ import annotations

import sqlite3
import sys
from collections import Counter

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import lore_v2 as RT  # noqa: E402

QS = {
    "gi": ["钟离", "若娜瓦", "至冬", "哥伦比娅", "坎瑞亚", "胡桃", "天理", "纳塔",
           "深渊", "愚人众", "枫丹", "挪德卡莱", "魔女会", "五罪人"],
    "hsr": ["流萤", "黄泉", "翁法罗斯", "匹诺康尼", "星核猎手", "真珠", "三月七",
            "毁灭", "记忆", "公司", "泰坦", "岁阳", "丰饶", "巡猎"],
}


def main() -> None:
    con = sqlite3.connect("file:%s?mode=ro" % RT.DB, uri=True)
    print("=== 1) 元数据切片分布（按来源/类目）===")
    cnt = Counter()
    tot = Counter()
    for kind, src, text in con.execute(
            "SELECT d.kind, d.source, c.text FROM chunk c JOIN doc d ON d.id=c.doc_id"):
        key = "%s / %s" % (kind, src)
        tot[key] += 1
        if RT._meta_only(text or ""):
            cnt[key] += 1
    for k, n in tot.most_common(12):
        print("   %-30s %6d 片，其中纯元数据 %6d（%4.0f%%）" % (k, n, cnt[k], 100.0 * cnt[k] / n))

    print("\n=== 2) 实际检索里，top-8 有多少是纯元数据 / 多少来自考据层 ===")
    meta_hit = off_hit = tot_hit = 0
    for world, qs in QS.items():
        line = []
        for q in qs:
            docs = RT.search(world, q, limit=8)
            m = sum(1 for d in docs if RT._meta_only(d.get("content") or ""))
            o = sum(1 for d in docs if d.get("official"))
            meta_hit += m
            off_hit += o
            tot_hit += len(docs)
            line.append("%s:%d/%d" % (q, m, len(docs)))
        print("   %-4s 元数据片/总片 → %s" % (world, " ".join(line)))
    print("\n   合计：返回 %d 片，其中纯元数据 %d 片（%.0f%%），官方来源 %d 片（%.0f%%）" % (
        tot_hit, meta_hit, 100.0 * meta_hit / max(1, tot_hit),
        off_hit, 100.0 * off_hit / max(1, tot_hit)))

    print("\n=== 3) 完全重复的切片：都是谁和谁重复 ===")
    rows = con.execute(
        "SELECT c.text, GROUP_CONCAT(d.source||':'||d.kind, ' | ') srcs, COUNT(*) n"
        " FROM chunk c JOIN doc d ON d.id=c.doc_id"
        " GROUP BY c.text HAVING n>1 ORDER BY n DESC LIMIT 6").fetchall()
    for text, srcs, n in rows:
        print("   ×%-3d %-70s" % (n, (srcs or "")[:70]))
        print("        %s…" % (text or "").replace("\n", " ")[:80])
    dup_src = Counter()
    for text, srcs, n in con.execute(
            "SELECT c.text, d.source, COUNT(*) n FROM chunk c JOIN doc d ON d.id=c.doc_id"
            " WHERE c.text IN (SELECT text FROM chunk GROUP BY text HAVING COUNT(*)>1)"
            " GROUP BY c.text, d.source"):
        dup_src[srcs] += n
    print("\n   重复切片按来源：" + "，".join("%s=%d" % kv for kv in dup_src.most_common(6)))

    print("\n=== 4) 考据层里的机制噪声（wiki 里的数值表/玩法）===")
    pats = {"数值表": "属性3LV", "攻略": "攻略", "模拟宇宙": "模拟宇宙",
            "活动玩法": "活动期间", "跃迁": "跃迁", "材料": "合成材料"}
    for label, p in pats.items():
        n = con.execute("SELECT COUNT(*) FROM chunk c JOIN doc d ON d.id=c.doc_id"
                        " WHERE d.source LIKE 'wiki%' AND c.text LIKE ?", ("%" + p + "%",)).fetchone()[0]
        print("   wiki 层含「%s」的切片：%d" % (label, n))
    con.close()


if __name__ == "__main__":
    main()
