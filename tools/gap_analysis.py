# -*- coding: utf-8 -*-
"""缺口盘点：官方数据里还有哪些文本没进库。

对照三处：
  1. 已下载的官方资产（data/gi_assets*，含各版本）
  2. 本地语料库现状
  3. 几个关键表对 Medium TextMap 的命中率（尤其 DialogExcel 6.7.0 —— 最大的那块）
"""
from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import time

import ijson

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import gi_corpus   # noqa: E402

D670 = "/opt/qq-roleplay-bot/data/gi_assets_670"
D710 = "/opt/qq-roleplay-bot/data/gi_assets"
READABLE = "/opt/qq-roleplay-bot/data/gi_readable_chs"

print("══ 1. 本地语料库现状 ══")
s = gi_corpus.stats()
print("   %d 篇 / %.1f MB" % (s["docs"], s["bytes"] / 1024 / 1024))
con = sqlite3.connect("file:%s?mode=ro" % gi_corpus.DB, uri=True)
for r in con.execute("select type, count(*) from docs group by type order by 2 desc"):
    print("      %-8s %6d" % (r[0] or "?", r[1]))
con.close()

print("\n══ 2. 已下载但还没入库的官方资产 ══")
for d, note in ((D670, "6.7.0 官方表"), (D710, "7.1.0 官方表"), (READABLE, "官方书籍原文")):
    if not os.path.isdir(d):
        continue
    fs = sorted(os.listdir(d))
    tot = sum(os.path.getsize(os.path.join(d, f)) for f in fs if os.path.isfile(os.path.join(d, f)))
    print("   %s（%s）：%d 个文件，%.1f MB" % (d.split("/")[-1], note, len(fs), tot / 1024 / 1024))
    if d in (D670, D710):
        for f in fs:
            if f.endswith(".json") and not f.startswith("_"):
                print("      %-40s %8.2f MB" % (f, os.path.getsize(os.path.join(d, f)) / 1024 / 1024))

print("\n══ 3. 关键：DialogExcel 6.7.0（89MB）对 Medium TextMap 的命中率 ══")
T = json.load(io.open(os.path.join(D670, "TextMap_MediumCHS.json"), encoding="utf-8"))
KEYS = set(T.keys())
p = os.path.join(D710, "DialogExcelConfigData.json")
if os.path.exists(p):
    ok_n = bad_n = n = 0
    samples = []
    t0 = time.time()
    with io.open(p, "rb") as f:
        for e in ijson.items(f, "item"):
            n += 1
            if n > 20000:
                break
            h = e.get("talkContentTextMapHash")
            if h in (None, 0):
                continue
            if str(h) in KEYS:
                ok_n += 1
                if len(samples) < 3:
                    samples.append(T[str(h)][:50])
            else:
                bad_n += 1
    tot = ok_n + bad_n
    print("   扫了 %s 条：命中 %d / %d = %.1f%%  用时 %.0fs"
          % (format(n, ","), ok_n, tot, 100.0 * ok_n / max(1, tot), time.time() - t0))
    for x in samples:
        print("      ✅ %r" % x)
else:
    print("   文件不在 %s" % p)

print("\n══ 4. 其它官方表（还没用过的）对 Medium 的命中率 ══")
for fn, fields in (("AchievementExcelConfigData.json", ["titleTextMapHash", "descTextMapHash"]),
                   ("TutorialExcelConfigData.json", ["titleTextMapHash", "detailTextMapHash"]),
                   ("LoadingTipsExcelConfigData.json", ["tipsTextMapHash"]),
                   ("QuestExcelConfigData.json", ["titleTextMapHash", "stepDescTextMapHash"]),
                   ("WeaponExcelConfigData.json", ["storyId"])):
    p = os.path.join(D670, fn)
    if not os.path.exists(p):
        continue
    for f in fields:
        ok_n = bad_n = 0
        with io.open(p, "rb") as fh:
            for i, e in enumerate(ijson.items(fh, "item")):
                if i > 400:
                    break
                h = e.get(f)
                if h in (None, 0, ""):
                    continue
                if str(h) in KEYS:
                    ok_n += 1
                else:
                    bad_n += 1
        if ok_n + bad_n:
            print("   %-40s %-26s %6.1f%%" % (fn, f, 100.0 * ok_n / (ok_n + bad_n)))

print("\n══ 5. 书籍原文的入库率 ══")
if os.path.isdir(READABLE):
    fs = [f for f in os.listdir(READABLE) if f.endswith(".txt")]
    sizes = sorted(os.path.getsize(os.path.join(READABLE, f)) for f in fs)
    print("   磁盘 %d 个，最小 %d / 中位 %d / 最大 %d 字节"
          % (len(fs), sizes[0], sizes[len(sizes) // 2], sizes[-1]))
    small = sum(1 for x in sizes if x < 120)
    print("   小于 120 字节被门槛过滤的：%d 个" % small)

print("\n══ 6. Subtitle（过场字幕）是否下载 ══")
sub = "/opt/qq-roleplay-bot/data/gi_subtitle"
print("   %s：%s" % (sub, "已下载" if os.path.isdir(sub) else "❌ 未下载（312 个 .srt）"))
