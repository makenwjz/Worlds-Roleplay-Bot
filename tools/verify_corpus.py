# -*- coding: utf-8 -*-
"""抓取完成后的验收：库完整性、FTS 检索质量、灰眸是否真的走本地库。"""
import os
import sqlite3
import sys
import time

sys.path.insert(0, "/opt/qq-roleplay-bot")
os.chdir("/opt/qq-roleplay-bot")

from core import gi_corpus

DB = "/opt/qq-roleplay-bot/data/gi_corpus/gi_corpus.db"
print("══ 1. 库状态 ══")
s = gi_corpus.stats()
print("   已抓文档 %s 篇，%.1f MB，FTS 索引 %s 条" % (
    format(s["docs"], ","), s["bytes"] / 1024 / 1024, format(s["fts"], ",")))
print("   数据库文件 %.1f MB" % (os.path.getsize(DB) / 1024 / 1024))

con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
print("\n══ 2. 各来源抓取完成度 ══")
for src, ok, fail in con.execute(
        "select source, sum(status='ok'), sum(status='fail') from docs group by source order by 1"):
    print("   %-11s 成功 %6d  失败 %d" % (src, ok or 0, fail or 0))
tot_ok = con.execute("select count(*) from docs where status='ok'").fetchone()[0]
print("   合计成功 %s 篇" % format(tot_ok, ","))

print("\n══ 3. 检索质量（真实问题）══")
QUERIES = ["哥伦比娅", "钟离", "天理", "黄金城", "摩拉克斯", "坎瑞亚", "月矩力", "空月归乡"]
for q in QUERIES:
    hits = gi_corpus.search(q, limit=3)
    top = hits[0] if hits else None
    print("   %-8s → %2d 条  %s" % (
        q, len(hits),
        ("[%s] %s" % (top["type"], (top["name"] or "")[:34])) if top else "（无）"))

print("\n══ 4. 灰眸是否走本地库 ══")
import asyncio
import nonebot
nonebot.init()
from plugins.roleplay import huimou

kw = ["哥伦比娅"]
docs = huimou.collect_corpus(kw, 3)
print("   collect_corpus('哥伦比娅') → %d 篇" % len(docs))
for d in docs:
    print("      [%s] %s  %d 字" % (d["type"], d["path"][:56], len(d["content"])))

# 出处切取（本地库路径必须能切出原文）
async def t():
    ans = "1. 她是挪德卡莱的月神（出处：%s 第2行）。" % docs[0]["path"] if docs else ""
    q = await huimou.build_quotes(ans, docs, [], max_docs=2, max_lines=8)
    return q


if docs:
    q = asyncio.run(t())
    print("   本地库原文切取：%s" % ("成功，%d 行" % len(q[0]["lines"]) if q else "失败"))
    if q:
        print("      出处：%s  第 %s 行" % (q[0]["file"][:52], q[0]["range_text"]))
        print("      首行：%s" % (q[0]["lines"][0][:70] if q[0]["lines"] else ""))

print("\n══ 5. 人格导入核对 ══")
con2 = sqlite3.connect("/opt/qq-roleplay-bot/data/bot.db")
con2.row_factory = sqlite3.Row
n_site = con2.execute("select count(*) from personas where source='zhiyegongwen'").fetchone()[0]
n_all = con2.execute("select count(*) from personas").fetchone()[0]
n_bh3 = con2.execute("select count(*) from personas where library='崩坏3'").fetchone()[0]
print("   站点人格 %d 个；角色总数 %d；崩坏3 库 %d 个" % (n_site, n_all, n_bh3))
print("\n══ 6. 磁盘 ══")
os.system("df -h /opt | tail -1")
