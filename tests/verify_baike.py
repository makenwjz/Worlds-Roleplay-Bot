# -*- coding: utf-8 -*-
"""校验百科库：覆盖率不丢字 + 检索可用 + 至冬走 PDF。"""
from __future__ import annotations

import glob
import json
import os
import re
import sqlite3
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot/tools")
sys.path.insert(0, "/opt/qq-roleplay-bot")
from etl_baike import md_clean, html_text, SITE   # noqa

DB = "/opt/qq-roleplay-bot/data/gi_corpus/gi_corpus.db"
ok = bad = 0


def chk(name, cond, extra=""):
    global ok, bad
    if cond:
        ok += 1
        print("  [OK]   %s %s" % (name, extra))
    else:
        bad += 1
        print("  [FAIL] %s %s" % (name, extra))


def nz(s):
    return len(re.sub(r"\s", "", s or ""))


print("== 1. 基本完整性 ==")
c = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
c.row_factory = sqlite3.Row
nd = c.execute("select count(*) from docs").fetchone()[0]
nf = c.execute("select count(*) from docs_fts").fetchone()[0]
chk("docs == fts", nd == nf, "%d / %d" % (nd, nf))
paths = [r[0] for r in c.execute("select path from docs")]
chk("path 唯一", len(paths) == len(set(paths)), "%d unique" % len(set(paths)))
empty = [r[0] for r in c.execute("select path from docs where length(content)<60")]
chk("无空文档", not empty, str(empty[:5]))
badst = c.execute("select count(*) from docs where status<>'ok'").fetchone()[0]
chk("status 全 ok", badst == 0)

print()
print("== 2. 网页版覆盖率（不丢字） ==")
COUNTRIES = {"Mondstadt", "Liyue", "Inazuma", "Sumeru", "Fontaine", "Natlan",
             "Khaenriah", "Teyvathis"}
site_total = 0
for f in sorted(glob.glob(os.path.join(SITE, "md", "*.md"))):
    b = os.path.basename(f)
    if b == "Snezhnaya.md":
        continue
    src = nz(md_clean(open(f, encoding="utf-8", errors="ignore").read()))
    site_total += src
    cat = b[:-3]
    like = ("日月全事/网页版/%s/%%" % cat) if cat in COUNTRIES else ("日月全事/网页版/附录/%s/%%" % cat)
    rows = c.execute("select content from docs where path like ?", (like,)).fetchall()
    got = sum(nz(r[0]) for r in rows)
    ratio = got / src if src else 0
    chk("%-16s 覆盖 %.3f" % (cat, ratio), ratio >= 0.97, "源 %d 字 / 库 %d 字 / %d 篇"
        % (src, got, len(rows)))

print()
print("== 3. 至冬：必须用 PDF 定稿，不能混入网页版旧稿 ==")
site_snez = c.execute("select count(*) from docs where path like '%网页版/Snezhnaya%'").fetchone()[0]
chk("网页版 Snezhnaya 未入库", site_snez == 0, "%d 篇" % site_snez)
pdf_n = c.execute("select count(*) from docs where path like '日月全事/至冬史略一(Rev.1)/%'").fetchone()[0]
chk("PDF 至冬章篇数", pdf_n >= 40, "%d 篇" % pdf_n)
# Rev.1 独有的新版内容
for kw in ("苍星王廷", "白沙皇", "霜月之子"):
    n = c.execute("select count(*) from docs where content like ?", ("%" + kw + "%",)).fetchone()[0]
    chk("至冬关键词 %s" % kw, n > 0, "%d 篇" % n)

print()
print("== 4. 检索冒烟（走 gi_corpus.search 真实路径，含 2 字查询退化） ==")
from core import gi_corpus  # noqa
# want 现在是「备选归属地」：库里有两种正文——B站Wiki 抓取页（bwiki/，页面标题就是词条名）
# 和《日月全事》书籍层（日月全事/，按国家分章）。同名精确页应排第一；
# 若该词条没有独立页，则退而求其次必须命中一个内容确实相关的文档。
cases = [
    ("钟离", "Liyue"), ("温迪", "Mondstadt"), ("芙宁娜", "Fontaine"), ("纳西妲", "Sumeru"),
    ("雷电将军", "Inazuma"), ("玛薇卡", "Natlan"), ("戴因斯雷布", "Khaenriah"),
    ("葬火之战", "Teyvathis"), ("三月女神", "Sumeru"),
    ("亥珀波瑞亚", "至冬"), ("愚人众", None), ("神之眼", None),
    ("天理", None), ("派蒙", None), ("坎瑞亚", None), ("七圣召唤", None),
    ("若娜瓦", None),
]
for q, want in cases:
    hits = gi_corpus.search(q, limit=3)
    top = hits[0]["path"] if hits else ""
    name = hits[0]["name"] if hits else ""
    base = os.path.basename(top)[:-3] if top.endswith(".md") else ""
    body = (hits[0]["content"] or "")[:8000] if hits else ""
    related = bool(hits) and (
        base == q                       # B站Wiki 精确同名页
        or q in name                    # 书籍层的切页名带关键词
        or q in body                    # 起码正文里真的讲到这个词
        or (want and want.lower() in top.lower()))
    chk("搜 %-8s → %s" % (q, name[:22] if hits else "无"), related, "top=%s" % top[:72])

print()
print("== 4b. 精确同名页必须压过大的合订页（若娜瓦事故回归） ==")
for q in ("若娜瓦", "钟离", "芙宁娜", "纳西妲", "玛薇卡"):
    hits = gi_corpus.search(q, limit=5)
    top = os.path.basename(hits[0]["path"])[:-3] if hits else ""
    chk("  %-6s 首位是《%s》" % (q, top), top == q)

print()
print("== 5. 体积分布 ==")
sz = [r[0] for r in c.execute("select length(content) from docs")]
sz.sort()
print("   篇数 %d，中位 %d 字，均值 %d 字，最大 %d 字，总 %d 字"
      % (len(sz), sz[len(sz) // 2], sum(sz) // len(sz), sz[-1], sum(sz)))
tiny = sum(1 for x in sz if x < 300)
print("   <300 字的 %d 篇（%.0f%%）" % (tiny, 100.0 * tiny / len(sz)))
c.close()
print()
print("结果：%d 通过 / %d 失败" % (ok, bad))
sys.exit(1 if bad else 0)
