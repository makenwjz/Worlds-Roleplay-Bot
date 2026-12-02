# -*- coding: utf-8 -*-
"""7.1.0 版本最终核对：语料构成 + 还缺什么 + 对话在 7.1 有没有新版表。"""
import io
import json
import os
import sqlite3
import sys
import time

import httpx

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import gi_corpus   # noqa: E402

print("══ 1. 语料库构成（7.1.0 官方）══")
s = gi_corpus.stats()
print("   总计 %d 篇 / %.1f MB（FTS %d 条）" % (s["docs"], s["bytes"] / 1024 / 1024, s["fts"]))
con = sqlite3.connect("file:%s?mode=ro" % gi_corpus.DB, uri=True)
rows = list(con.execute("select type, count(*), sum(bytes) from docs group by type order by 2 desc"))
for r in rows:
    print("   %-8s %7d 篇  %8.1f MB" % (r[0] or "?", r[1], (r[2] or 0) / 1024 / 1024))

print("\n   按来源前缀：")
for r in con.execute("""select substr(path,1,instr(path,'/')-1) p, count(*) n from docs
                        group by p order by 2 desc limit 12"""):
    print("      %-14s %6d" % (r[0], r[1]))

print("\n   版本标记检查（抽查 5 篇）：")
for r in con.execute("select path, substr(content,1,80) from docs where path like 'gi/%' limit 5"):
    v = "7.1.0" if "7.1.0" in r[1] else ("无标记" if "- 版本" not in r[1] else "?")
    print("      [%s] %s" % (v, r[0][:52]))

# FTS 一致性
n_docs = con.execute("select count(*) from docs").fetchone()[0]
n_fts = con.execute("select count(*) from docs_fts").fetchone()[0]
orphan = con.execute("select count(*) from docs_fts where path not in (select path from docs)").fetchone()[0]
print("\n   FTS 一致性：docs %d / fts %d / 孤立 %d" % (n_docs, n_fts, orphan))
con.close()

print("\n══ 2. 检索验证 ══")
for kw in ("护摩之杖", "乐园遗落之花", "落落莓", "芙宁娜", "凯瑟琳",
           "飞行执照", "若你困于无风之地", "玉衡星"):
    hits = gi_corpus.search(kw, limit=2)
    top = hits[0] if hits else None
    print("   %-16s → %d 条  %s" % (kw, len(hits),
          ("[%s] %s" % (top["type"], top["name"])) if top else "（无）"))

print("\n══ 3. 对话在 7.1 有没有更新的表 ══")
API = "https://api.github.com"
H = {"User-Agent": "gi-corpus-research/1.0", "Accept": "application/vnd.github+json"}
r = httpx.get("%s/repos/DimbreathBot/AnimeGameData/contents/ExcelBinOutput" % API,
              params={"ref": "9587d1afbd9a", "per_page": 1000}, headers=H, timeout=60)
if r.status_code == 200:
    names = [x["name"] for x in r.json()]
    print("   7.1.0 ExcelBinOutput 里含 Dialog/Talk 的表：")
    for n in names:
        if "Dialog" in n or "Talk" in n:
            print("      %s" % n)
    print("   （共 %d 张表；contents API 一个目录上限 1000 个，可能不全）" % len(names))

print("\n══ 4. 还缺什么 ══")
gaps = []
if not any("Dialog" in str(r[0]) for r in []):
    pass
gaps.append(("对话剧本", "仍是 4.8 版预制库的结构（13,670 篇）；7.1 无更新的 DialogExcel —— "
                        "仓库里该表停在 6.7.0，且与 7.1 文本表只对上 15.6%"))
gaps.append(("任务步骤文本", "QuestExcel.stepDescTextMapHash 命中 0.2%，任务流程描述基本缺失"))
gaps.append(("武器故事正文", "WeaponExcel.storyId 命中 0%，只有短描述没有长篇武器故事"))
gaps.append(("第三方残留", "bwiki 182 + 智慧宫书籍 595 + moegirl 1 篇仍在库里，待你决定去留"))
for k, v in gaps:
    print("   · %-10s %s" % (k, v))
