# -*- coding: utf-8 -*-
"""灰眸本地库（智慧宫原神全量文本）的检索测试。

库由 tools/fetch_gi_corpus.py 抓取，抓完会建 FTS5(trigram) 索引。
本测试要覆盖两个阶段：
  · 抓取中：FTS 还没建 → 走 LIKE 退化路径也必须能搜到
  · 抓取后：FTS 可用 → 走 trigram 路径
以及灰眸依赖的字段是否齐全（path / file / content / line_range）。
"""
import asyncio
import os
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
os.chdir("/opt/qq-roleplay-bot")

from core import gi_corpus

PASS = FAIL = 0


def ok(cond, msg, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✓ %s" % msg)
    else:
        FAIL += 1
        print("  ✗ %s   → %s" % (msg, extra))


s = gi_corpus.stats()
print("══ 0. 本地库状态 ══")
print("   %s" % s)

if not s["ok"] or s["docs"] == 0:
    print("\n本地库还没有数据（抓取可能尚未开始），跳过后续断言。")
    print("结果：0 通过 / 0 失败（跳过）")
    sys.exit(0)

print()
print("══ 1. 基本检索 ══")
# 用库里一定有的词：随便取一篇文档的名字来搜
import sqlite3
con = sqlite3.connect("file:%s?mode=ro" % gi_corpus.DB, uri=True)
sample_name = con.execute(
    "select name from docs where status='ok' and length(name)>3 limit 1").fetchone()[0]
con.close()
print("   取样文档名：%s" % sample_name)

hits = gi_corpus.search(sample_name, limit=3)
ok(len(hits) > 0, "能搜到取样文档", len(hits))
if hits:
    h = hits[0]
    ok(bool(h.get("path")), "结果带 path")
    ok(bool(h.get("file")), "结果带 file（灰眸出处匹配要用）")
    ok(h.get("content") is not None, "结果带 content")
    ok(str(h.get("line_range", "")).startswith("1-"), "结果带 line_range", h.get("line_range"))
    ok(h.get("source_tags", {}).get("来源") is not None, "结果带来源标签")
    ok(h.get("world") == "gi", "world 标记为 gi")
    ok(h.get("hash") == "", "本地文档没有 pathHash（不该去上游重读）")

print()
print("══ 2. 两字查询必须能退化成 LIKE（trigram 要 ≥3 字）══")
two = sample_name[:2]
h2 = gi_corpus.search(two, limit=3)
ok(isinstance(h2, list), "两字查询不报错")
if len(two) < 3:
    ok(len(h2) > 0, "两字查询走 LIKE 也能命中", "%r → %d 条" % (two, len(h2)))

print()
print("══ 3. 边界 ══")
ok(gi_corpus.search("", limit=3) == [], "空查询返回空")
ok(gi_corpus.search("   ", limit=3) == [], "空白查询返回空")
ok(gi_corpus.search("绝不可能出现的乱码关键词ZZZQQQ", limit=3) == [], "无关键词返回空")
ok(gi_corpus.search('"', limit=3) == [] or isinstance(gi_corpus.search('"', limit=3), list),
   "引号等 FTS 特殊字符不会炸")
ok(gi_corpus.search("哥伦比娅 OR 钟离", limit=3) is not None, "FTS 语法词不会炸")

print()
print("══ 4. 读取原文 ══")
if hits:
    p = hits[0]["path"]
    content = gi_corpus.read(p)
    ok(bool(content), "read 能取到正文", len(content or ""))
    ok(gi_corpus.read("不存在的路径.md") is None, "不存在的路径返回 None")

print()
print("══ 5. 索引状态（抓完才算完成）══")
if s["fts"] == 0:
    print("   FTS 索引尚未建立（抓取结束后会自动建），当前走 LIKE —— 这是正常的中间状态")
else:
    ok(s["fts"] >= s["docs"] * 0.9,
       "FTS 索引覆盖了绝大多数文档（%d 索引 / %d 文档）" % (s["fts"], s["docs"]))

print()
print("═" * 52)
print("结果：%d 通过 / %d 失败" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
