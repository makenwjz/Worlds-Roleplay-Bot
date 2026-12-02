# -*- coding: utf-8 -*-
"""verify_lore.py —— 新库覆盖度与检索效果验收。

对比基准（线上旧路径实测）：
    灰眸问「若娜瓦」注入 272,813 字符（≈15.2 万 tokens），最长单篇 97,809 字
    灰眸问「钟离」  注入  27,416 字符
    德谬歌问「翁法罗斯」注入 64,928 字符
本脚本对新库做同样的问题，输出：命中切片数、注入字符数、来源构成、每条切片片段。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, "/opt/qq-roleplay-bot")
import lore_lib as L  # noqa: E402
from core import lore_v2 as RT  # noqa: E402  检索效果必须测「运行时那条路径」

GI_Q = ["钟离", "若娜瓦", "至冬", "哥伦比娅", "天理", "胡桃", "枫丹"]
HSR_Q = ["流萤", "黄泉", "翁法罗斯", "星核猎手", "匹诺康尼", "三月七", "光锥"]


def coverage(con) -> None:
    print("=" * 78)
    print("一、覆盖度")
    print("=" * 78)
    s = L.stats(con)
    print("总：%d 篇 / %d 切片 / %d 字" % (s["docs"], s["chunks"], s["chars"]))
    for row in s["by_kind"]:
        print("   %-4s %-12s %6d 篇 %10d 字" % row)
    print()
    print("分来源：")
    for w, src, n, ch in con.execute(
            "SELECT world,source,COUNT(*),COALESCE(SUM(chars),0) FROM doc"
            " GROUP BY world,source ORDER BY 4 DESC"):
        print("   %-4s %-18s %6d 篇 %10d 字" % (w, src, n, ch))
    print()
    print("实体别名：")
    for w, n in con.execute("SELECT world,COUNT(DISTINCT name) FROM entity GROUP BY world"):
        print("   %-4s %d 个" % (w, n))


def bench(con, world: str, questions: list, budget: int = 5000) -> None:
    print()
    print("=" * 78)
    print("二、%s 检索实测（走运行时 core/lore_v2，预算 %d 字符）" % (
        "原神 / 灰眸" if world == "gi" else "崩铁 / 德谬歌", budget))
    print("=" * 78)
    total_chars = 0
    for q in questions:
        rows = RT.search(world, q, limit=8)
        used, kinds = 0, {}
        for r in rows:
            n = len(r.get("content") or "")
            if used + n > budget and used:
                break
            used += n
            kinds[r["type"]] = kinds.get(r["type"], 0) + 1
        total_chars += used
        print("\n【问】%s" % q)
        print("   命中 %d 片，注入 %d 字符　组成：%s" % (
            len(rows), used, "，".join("%s×%d" % (k, v) for k, v in sorted(kinds.items()))))
        for r in rows[:3]:
            print("     · [%s|%s] %s" % (r["type"], "官方" if r["official"] else "考据",
                                         (r["file"] or "")[:28]))
            print("       %s…" % (r["content"] or "").replace("\n", " ")[:88])
    if questions:
        print("\n平均每次注入 %d 字符（旧路径最坏 272,813 字符）" % (total_chars // len(questions)))


def sample_docs(con, world: str, kind: str, n: int = 3) -> None:
    print()
    print("--- %s / %s 抽样 ---" % (world, kind))
    for (t, ch, c) in con.execute(
            "SELECT d.title, d.chunks, c.text FROM doc d JOIN chunk c ON c.doc_id=d.id"
            " WHERE d.world=? AND d.kind=? ORDER BY d.id LIMIT ?", (world, kind, n)):
        print("   [%s] 切片%d 字：%s…" % ((t or "")[:26], ch, c.replace("\n", " ")[:110]))


def main() -> None:
    con = L.connect()
    coverage(con)
    bench(con, "gi", GI_Q)
    bench(con, "hsr", HSR_Q)
    print()
    print("=" * 78)
    print("三、官方条目抽样")
    print("=" * 78)
    for w, k in (("gi", "character"), ("gi", "dialogue"), ("gi", "book"),
                 ("hsr", "character"), ("hsr", "book"), ("hsr", "message"), ("hsr", "relic")):
        if con.execute("SELECT 1 FROM doc WHERE world=? AND kind=? LIMIT 1", (w, k)).fetchone():
            sample_docs(con, w, k)
    print()
    print("切片长度分布：")
    for r in con.execute(
            "SELECT CASE WHEN chars<300 THEN 'a <300' WHEN chars<600 THEN 'b 300-600'"
            " WHEN chars<900 THEN 'c 600-900' ELSE 'd >=900' END band,"
            " COUNT(*), ROUND(AVG(chars)) FROM chunk GROUP BY band ORDER BY band"):
        print("   %-12s %7d 片  均 %s 字" % r)
    con.close()


if __name__ == "__main__":
    main()
