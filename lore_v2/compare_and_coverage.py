# -*- coding: utf-8 -*-
"""compare_and_coverage.py —— 新旧检索对比 + 覆盖度验收。

三部分：
  一、新旧路径注入量对比（同一批问题走旧 gi_corpus/hsr_corpus 与新 lore_v2）
  二、首条命中正确性（问 A 是否返回 A 本人的档案）
  三、角色覆盖度（bot.db 里建过人设的角色，在新库里能不能查到官方档案）
"""
from __future__ import annotations

import sqlite3
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import gi_corpus, hsr_corpus, lore_v2  # noqa: E402

BOT_DB = "/opt/qq-roleplay-bot/data/bot.db"

QUESTIONS = {
    "gi": ["钟离", "若娜瓦", "至冬", "哥伦比娅", "天理", "胡桃", "枫丹", "纳塔",
           "深渊", "愚人众", "坎瑞亚", "天理维系者"],
    "hsr": ["流萤", "黄泉", "翁法罗斯", "星核猎手", "匹诺康尼", "三月七", "光锥",
            "星神", "毁灭", "记忆", "星际和平公司", "雅利洛"],
}


def old_search(world: str, q: str, max_docs: int = 6):
    mod = gi_corpus if world == "gi" else hsr_corpus
    try:
        return mod.search(q, limit=max_docs) or []
    except Exception:
        return []


def first_name(rows, keys=("name", "title", "file")):
    if not rows:
        return ""
    r = rows[0]
    for k in keys:
        v = r.get(k)
        if v:
            return str(v)
    return ""


def main() -> None:
    print("=" * 92)
    print("一、新旧路径对比（同一批问题；旧路径取 limit=6，与线上 huimou_max_docs 一致）")
    print("=" * 92)
    print("%-4s %-10s %10s %6s   %10s %6s   %s" % (
        "域", "问题", "旧字符", "旧篇", "新字符", "新片", "新路径首条"))
    print("-" * 92)
    stat = {"gi": [0, 0, 0], "hsr": [0, 0, 0]}
    for world, qs in QUESTIONS.items():
        for q in qs:
            old = old_search(world, q)
            new = lore_v2.search(world, q, limit=8)
            oc = sum(len(d.get("content") or "") for d in old)
            nc = sum(len(d.get("content") or "") for d in new)
            top = first_name(new)
            ok = "✓" if q in top else ("~" if any(q in str(d.get("file") or "") for d in new) else "✗")
            print("%-4s %-10s %10d %6d → %10d %6d   %s %s" % (
                world, q, oc, len(old), nc, len(new), ok, top[:26]))
            s = stat[world]
            s[0] += oc
            s[1] += nc
            s[2] += 1
    print("-" * 92)
    for world, (oc, nc, n) in stat.items():
        if n:
            print("%-4s 平均：旧 %d 字符 → 新 %d 字符（降 %.0f%%）" % (
                world, oc // n, nc // n, 100.0 * (oc - nc) / max(1, oc)))

    print()
    print("=" * 92)
    print("二、覆盖度：建过人设的角色，新库里有没有官方档案")
    print("=" * 92)
    con = sqlite3.connect("file:%s?mode=ro" % BOT_DB, uri=True)
    rows = con.execute(
        "SELECT name, source FROM personas WHERE source IN ('genshin','hsr','zzz')"
        " AND name IS NOT NULL AND name<>''").fetchall()
    con.close()
    if lore_v2.available():
        lc = sqlite3.connect("file:%s?mode=ro" % lore_v2.DB, uri=True)
        for src, world in (("genshin", "gi"), ("hsr", "hsr")):
            names = [n for n, s in rows if s == src]
            hit = 0
            miss = []
            for n in names:
                r = lc.execute(
                    "SELECT 1 FROM doc WHERE world=? AND (title=? OR title LIKE ?) LIMIT 1",
                    (world, n, "%" + n + "%")).fetchone()
                if r:
                    hit += 1
                else:
                    miss.append(n)
            print("  %-8s 人设 %3d 个 → 新库有档案 %3d 个（%.0f%%）%s" % (
                src, len(names), hit, 100.0 * hit / max(1, len(names)),
                ("  缺：" + "、".join(miss[:12])) if miss else ""))
        print()
        print("  各域内容构成：")
        for r in lc.execute(
                "SELECT world,kind,COUNT(*),COALESCE(SUM(chars),0) FROM doc"
                " GROUP BY world,kind ORDER BY 1,4 DESC"):
            print("     %-4s %-12s %6d 篇 %10d 字" % r)
        lc.close()

    print()
    print("=" * 92)
    print("三、预算验证：按线上预算渲染一次证据块")
    print("=" * 92)
    for world, q in (("gi", "钟离"), ("gi", "若娜瓦"), ("hsr", "流萤"), ("hsr", "翁法罗斯")):
        docs = lore_v2.search(world, q, limit=8)
        # 与插件一致的 5000 字预算
        used, keep = 0, []
        for d in docs:
            n = len(d.get("content") or "")
            if used + n > 5000 and keep:
                break
            used += n
            keep.append(d)
        print("  %-4s %-8s %d 片 / %d 字符（预算 5000）" % (world, q, len(keep), used))


if __name__ == "__main__":
    main()
