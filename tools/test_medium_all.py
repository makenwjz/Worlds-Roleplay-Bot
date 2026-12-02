# -*- coding: utf-8 -*-
"""用 Medium 版 TextMap 重测所有官方表；并下载官方书籍原文（Readable/CHS）。

突破点：TextMap_MediumCHS.json 才是与 Excel 表配套的文本表（普通 TextMapCHS 是另一套哈希）。
"""
from __future__ import annotations

import io
import json
import os
import sqlite3
import time

import httpx
import ijson

D = "/opt/qq-roleplay-bot/data/gi_assets_670"
REF = "82e74382e778"
REPO = "DimbreathBot/AnimeGameData"
UA = {"User-Agent": "gi-corpus-archive/1.0"}
TPL = [
    "https://gh-proxy.com/https://raw.githubusercontent.com/%s/%s/%s",
    "https://ghproxy.net/https://raw.githubusercontent.com/%s/%s/%s",
]

TM = json.load(io.open(os.path.join(D, "TextMap_MediumCHS.json"), encoding="utf-8"))
KEYS = set(TM.keys())
print("Medium TextMap：%s 条\n" % format(len(KEYS), ","))

TABLES = [
    ("AvatarExcelConfigData.json", ["nameTextMapHash", "descTextMapHash"]),
    ("FettersExcelConfigData.json", ["voiceTitleTextMapHash", "voiceFileTextTextMapHash"]),
    ("FetterStoryExcelConfigData.json", ["storyTitleTextMapHash", "storyContextTextMapHash"]),
    ("WeaponExcelConfigData.json", ["nameTextMapHash", "descTextMapHash"]),
    ("ReliquaryExcelConfigData.json", ["nameTextMapHash", "descTextMapHash"]),
    ("MaterialExcelConfigData.json", ["nameTextMapHash", "descTextMapHash"]),
    ("NpcExcelConfigData.json", ["nameTextMapHash"]),
    ("ChapterExcelConfigData.json", ["chapterTitleTextMapHash"]),
    ("QuestExcelConfigData.json", ["stepDescTextMapHash", "guideTipsTextMapHash"]),
    ("DocumentExcelConfigData.json", ["titleTextMapHash"]),
]
print("══ 用 Medium 版重测全部官方表 ══")
print("%-40s %-30s %8s" % ("表", "字段", "命中率"))
print("-" * 84)
OK = {}
for fn, fields in TABLES:
    p = os.path.join(D, fn)
    if not os.path.exists(p):
        continue
    for f in fields:
        ok_n = bad_n = 0
        with io.open(p, "rb") as fh:
            for i, e in enumerate(ijson.items(fh, "item")):
                if i > 500:
                    break
                h = e.get(f)
                if h in (None, 0, ""):
                    continue
                if str(h) in KEYS:
                    ok_n += 1
                else:
                    bad_n += 1
        if ok_n + bad_n:
            rate = 100.0 * ok_n / (ok_n + bad_n)
            print("%-40s %-30s %7.1f%% %s" % (fn, f, rate, "★" if rate > 60 else ""))
            OK.setdefault(fn, {})[f] = rate

# 预制库的对话表也拿 Medium 试试
DB = "/opt/qq-roleplay-bot/data/gts_data/data.db"
con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
rows = [h for (h,) in con.execute("select textHash from dialogue where textHash is not null and textHash != 0 limit 5000")]
print("%-40s %-30s %7.1f%%" % ("data.db dialogue", "textHash",
                                100.0 * sum(1 for h in rows if str(h) in KEYS) / len(rows)))
for t, c in (("quest", "titleTextMapHash"), ("avatar", "nameTextMapHash"), ("npc", "textHash")):
    rr = [h for (h,) in con.execute("select %s from %s where %s is not null and %s != 0 limit 3000"
                                    % (c, t, c, c))]
    if rr:
        print("%-40s %-30s %7.1f%%" % ("data.db " + t, c,
                                       100.0 * sum(1 for h in rr if str(h) in KEYS) / len(rr)))
con.close()

# ── 下载官方书籍原文 ──
print("\n══ 下载官方 Readable/CHS（书籍原文）══")
OUT = "/opt/qq-roleplay-bot/data/gi_readable_chs"
os.makedirs(OUT, exist_ok=True)
API = "https://api.github.com"
H = {"User-Agent": "gi-corpus-research/1.0", "Accept": "application/vnd.github+json"}
r = httpx.get("%s/repos/%s/contents/Readable/CHS" % (API, REPO),
              params={"ref": REF}, headers=H, timeout=60)
items = r.json() if r.status_code == 200 else []
print("   目录里 %d 个文件，已有 %d 个" % (len(items), len(os.listdir(OUT))))
need = [it["name"] for it in items if it["type"] == "file"
        and not os.path.exists(os.path.join(OUT, it["name"]))]
print("   需要下载 %d 个" % len(need))
ok = fail = 0
t0 = time.time()
with httpx.Client(timeout=60, headers=UA, follow_redirects=True) as c:
    for i, name in enumerate(need, 1):
        for tpl in TPL:
            try:
                resp = c.get(tpl % (REPO, REF, "Readable/CHS/" + name))
                if resp.status_code == 200 and len(resp.content) > 20:
                    open(os.path.join(OUT, name), "wb").write(resp.content)
                    ok += 1
                    break
            except Exception:
                pass
        else:
            fail += 1
        if i % 100 == 0:
            print("   进度 %d/%d，用时 %.0fs" % (i, len(need), time.time() - t0))
print("   完成：成功 %d，失败 %d，用时 %.0fs" % (ok, fail, time.time() - t0))
tot = sum(os.path.getsize(os.path.join(OUT, f)) for f in os.listdir(OUT))
print("   本地共 %d 个文件，%.1f MB" % (len(os.listdir(OUT)), tot / 1024 / 1024))
