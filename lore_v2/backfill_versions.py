# -*- coding: utf-8 -*-
"""backfill_versions.py —— R4：把能确定的版本标记补上。

规则（只做有依据的，不猜）：
  1. "7.1.0/6.7.0" 这个兜底串：路径里带 dialogue 的是 6.7.0 对话表，其余是 7.1.0
  2. wiki 考据层没有游戏版本概念 → 标成抓取快照 wiki-snapshot-2026Q4
  3. 其余保持不动，最后报还剩多少没有版本
"""
from __future__ import annotations

import os
import sqlite3
import sys

DB = os.environ.get("LORE_DB") or "/opt/qq-roleplay-bot/data/lore_v2/lore_v2.db"
con = sqlite3.connect(DB, timeout=60)
print("目标库:", DB)

print("=== 处理前 ===")
for v, n in con.execute("SELECT COALESCE(NULLIF(canon_version,''),'(空)'), COUNT(*) FROM doc"
                        " GROUP BY 1 ORDER BY 2 DESC"):
    print("   %-22s %6d 篇" % (v, n))

# 1) 兜底串细化
n1 = con.execute(
    "UPDATE doc SET canon_version='6.7.0' WHERE canon_version='7.1.0/6.7.0'"
    " AND path LIKE '%dialogue%'").rowcount
n2 = con.execute(
    "UPDATE doc SET canon_version='7.1.0' WHERE canon_version='7.1.0/6.7.0'").rowcount
print("\n  兜底串细化：dialogue→6.7.0 %d 篇，其余→7.1.0 %d 篇" % (n1, n2))

# 2) wiki 考据层标快照
n3 = con.execute(
    "UPDATE doc SET canon_version='wiki-snapshot-2026Q4'"
    " WHERE COALESCE(canon_version,'')='' AND source LIKE 'wiki%'").rowcount
print("  wiki 考据层标快照：%d 篇" % n3)

# 3) 官方来源但没版本的，按来源标
n4 = con.execute(
    "UPDATE doc SET canon_version='yatta-gi' WHERE COALESCE(canon_version,'')=''"
    " AND source='official-yatta' AND world='gi'").rowcount
n5 = con.execute(
    "UPDATE doc SET canon_version='yatta-hsr' WHERE COALESCE(canon_version,'')=''"
    " AND source='official-yatta' AND world='hsr'").rowcount
print("  yatta 来源回填：gi %d 篇，hsr %d 篇" % (n4, n5))

con.commit()
print("\n=== 处理后 ===")
for v, n in con.execute("SELECT COALESCE(NULLIF(canon_version,''),'(空)'), COUNT(*) FROM doc"
                        " GROUP BY 1 ORDER BY 2 DESC"):
    print("   %-24s %6d 篇" % (v, n))
left = con.execute("SELECT COUNT(*) FROM doc WHERE COALESCE(canon_version,'')=''").fetchone()[0]
print("\n  仍无版本标记：%d 篇（%.1f%%）" % (left, 100.0 * left / max(1, con.execute(
    "SELECT COUNT(*) FROM doc").fetchone()[0])))
con.close()
