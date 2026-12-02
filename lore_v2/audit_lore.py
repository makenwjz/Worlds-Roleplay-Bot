# -*- coding: utf-8 -*-
"""audit_lore.py —— 对自己建的库做一次批判性体检（不是报喜，是找问题）。

检查项：
  A 规模与结构（含版本、来源分布）
  B 脏数据：残留标记、HTML/wiki 语法、截断
  C 重复：完全重复的切片、同角色多来源、归一化后重名
  D 切片质量：纯元数据切片占比、重叠粘连、长度分布
  E 分类准确性：kind 与内容不符的抽样
  F 检索实测：一批真实问题，看 top-3 是否对口
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import sys
from collections import Counter

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import lore_v2 as RT  # noqa: E402

DB = "/opt/qq-roleplay-bot/data/lore_v2/lore_v2.db"

JUNK = [
    ("未发布/隐藏标记", re.compile(r"\$UNRELEASED|\$HIDDEN")),
    ("wiki 表格语法", re.compile(r"\{\||wikitable|\{\{\{|\}\}\}")),
    ("wiki 内链语法", re.compile(r"\[\[[^\]]{2,40}\]\]")),
    ("HTML 残留", re.compile(r"</?(div|span|table|p|br|align|font)[ >]|&nbsp;")),
    ("颜色标签残留", re.compile(r"<color=#|</color>|<unbreak>")),
    ("CSS/JS 片段", re.compile(r"class=[\"']|style=[\"']|function\s*\(|var\s+\w+\s*=")),
    ("站点维护噪声", re.compile(r"手机用户横屏|编辑本页|刷新缓存|本页面最后编辑")),
]

SAMPLES = {
    "gi": ["钟离", "若娜瓦", "至冬", "哥伦比娅", "坎瑞亚", "胡桃", "天理"],
    "hsr": ["流萤", "黄泉", "翁法罗斯", "匹诺康尼", "星核猎手", "真珠", "三月七"],
}


def pct(a, b):
    return "%5.1f%%" % (100.0 * a / max(1, b))


def main() -> None:
    con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    con.row_factory = sqlite3.Row

    print("=" * 78)
    print("A. 规模与结构")
    print("=" * 78)
    tot = con.execute("SELECT COUNT(*) FROM doc").fetchone()[0]
    ch = con.execute("SELECT COUNT(*), COALESCE(SUM(chars),0) FROM chunk").fetchone()
    print("  %d 篇 / %d 切片 / %.0f 万字" % (tot, ch[0], ch[1] / 10000))
    for r in con.execute("SELECT world, COUNT(*) n, SUM(chars) c FROM doc GROUP BY world"):
        print("     %-4s %6d 篇 %9.0f 万字" % (r["world"], r["n"], (r["c"] or 0) / 10000))
    print("\n  来源分布：")
    for r in con.execute("SELECT source, COUNT(*) n, SUM(chars) c FROM doc GROUP BY source ORDER BY 3 DESC"):
        print("     %-18s %6d 篇 %9.0f 万字" % (r["source"], r["n"], (r["c"] or 0) / 10000))
    print("\n  版本标记（canon_version）分布：")
    for r in con.execute("SELECT COALESCE(NULLIF(canon_version,''),'(空)') v, COUNT(*) n"
                         " FROM doc GROUP BY v ORDER BY 2 DESC LIMIT 10"):
        print("     %-22s %6d 篇" % (r["v"], r["n"]))

    print()
    print("=" * 78)
    print("B. 脏数据扫描（按切片匹配）")
    print("=" * 78)
    rows = con.execute("SELECT id, text FROM chunk").fetchall()
    print("  扫描 %d 个切片：" % len(rows))
    for label, rx in JUNK:
        hit = sum(1 for r in rows if rx.search(r["text"] or ""))
        print("     %-16s %7d 片  %s" % (label, hit, pct(hit, len(rows))))

    # 截断：整篇最后一片结尾不像句读
    print("\n  截断检查（整篇最后一个切片结尾不是句读）")
    trunc = 0
    checked = 0
    for r in con.execute(
            "SELECT d.id, (SELECT text FROM chunk c WHERE c.doc_id=d.id ORDER BY c.ord DESC LIMIT 1) t"
            " FROM doc d"):
        t = (r["t"] or "").rstrip()
        if not t:
            continue
        checked += 1
        if t[-1] not in "。！？…）】」』\"'*.!?:：；;、|>":
            trunc += 1
    print("     %d / %d 篇 %s" % (trunc, checked, pct(trunc, checked)))

    print()
    print("=" * 78)
    print("C. 重复检查")
    print("=" * 78)
    dup = con.execute("SELECT COUNT(*) FROM (SELECT text FROM chunk GROUP BY text HAVING COUNT(*)>1)").fetchone()[0]
    dup_rows = con.execute("SELECT COUNT(*) FROM chunk WHERE text IN"
                           " (SELECT text FROM chunk GROUP BY text HAVING COUNT(*)>1)").fetchone()[0]
    print("  完全重复的切片：%d 组 / 涉及 %d 片 %s" % (dup, dup_rows, pct(dup_rows, len(rows))))
    dupt = con.execute("SELECT COUNT(*) FROM (SELECT title FROM doc GROUP BY title HAVING COUNT(*)>1)").fetchone()[0]
    print("  同名文档（多来源并存）：%d 组" % dupt)
    print("  同名并列的例子：")
    for r in con.execute("SELECT title, GROUP_CONCAT(world||'/'||kind, ' + ') k, COUNT(*) n FROM doc"
                         " GROUP BY title HAVING n>1 ORDER BY n DESC LIMIT 6"):
        print("     %-20s %-56s %d 篇" % ((r["title"] or "")[:20], r["k"][:56], r["n"]))

    print()
    print("=" * 78)
    print("D. 切片质量")
    print("=" * 78)
    meta = sum(1 for r in rows if RT._meta_only(r["text"] or ""))
    print("  纯元数据切片（无正文）：%d 片 %s ← 占用了检索预算" % (meta, pct(meta, len(rows))))
    sizes = sorted(len(r["text"] or "") for r in rows)
    if sizes:
        import statistics
        print("  切片长度：min %d / 中位 %d / 均值 %.0f / max %d" % (
            sizes[0], sizes[len(sizes) // 2], statistics.mean(sizes), sizes[-1]))
    # 重叠粘连：键值行的值后面直接跟中文长句
    glue = re.compile(r"[：:][^\n：:]{1,24}[A-Za-z0-9_]{2,}[^\n]{28,}")
    gh = sum(1 for r in rows if glue.search(r["text"] or ""))
    print("  疑似重叠粘连的切片：%d 片 %s" % (gh, pct(gh, len(rows))))
    print("  分布：", dict(Counter(
        ("<300" if len(r["text"] or "") < 300 else "300-600" if len(r["text"] or "") < 600
         else "600-900" if len(r["text"] or "") < 900 else ">=900") for r in rows)))

    print()
    print("=" * 78)
    print("E. 分类准确性抽查（kind 与实际内容是否相符）")
    print("=" * 78)
    for kind in ("lore", "achievement", "document", "wiki", "npc"):
        r = con.execute("SELECT d.title, substr(c.text,1,110) t FROM doc d JOIN chunk c ON c.doc_id=d.id"
                        " WHERE d.kind=? ORDER BY RANDOM() LIMIT 2", (kind,)).fetchall()
        for x in r:
            print("  [%-11s] %-22s %s…" % (kind, (x["title"] or "")[:22], (x["t"] or "").replace("\n", " ")[:88]))

    print()
    print("=" * 78)
    print("F. 检索实测（top-3 是否对口）")
    print("=" * 78)
    for world, qs in SAMPLES.items():
        print("  ── %s ──" % ("原神" if world == "gi" else "崩铁"))
        for q in qs:
            docs = RT.search(world, q, limit=6)
            used = sum(len(d["content"]) for d in docs)
            tops = "、".join("%s(%s)" % ((d["file"] or "")[:12], d["type"]) for d in docs[:3])
            ok = "✓" if docs and q in (docs[0]["file"] or "") else ("~" if any(q in (d["file"] or "") for d in docs) else "✗")
            print("     %s %-8s %2d 片/%5d 字 → %s" % (ok, q, len(docs), used, tops))
    con.close()


if __name__ == "__main__":
    main()
