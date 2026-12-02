# -*- coding: utf-8 -*-
"""补齐 7.1.0 版本：下载 7.1.0 的 TextMap_MediumCHS.json，并重测全部 7.1.0 Excel 表。

之前的坑：我 7.1.0 的下载清单里漏了 Medium 版文本表（只有普通版），
而 Medium 才是与 Excel 表配套的那份 —— 所以 7.1.0 的表当时全是 0%。
"""
from __future__ import annotations

import io
import json
import os
import time

import httpx
import ijson

REF = "9587d1afbd9a"          # CNRELWin7.1.0
REPO = "DimbreathBot/AnimeGameData"
OUT = "/opt/qq-roleplay-bot/data/gi_assets"      # 7.1.0 目录
UA = {"User-Agent": "gi-corpus-archive/1.0"}
TPL = [
    "https://gh-proxy.com/https://raw.githubusercontent.com/%s/%s/%s",
    "https://ghproxy.net/https://raw.githubusercontent.com/%s/%s/%s",
    "https://cdn.jsdelivr.net/gh/%s@%s/%s",
]


def get(path, ref=REF):
    for tpl in TPL:
        url = tpl % (REPO, ref, path)
        try:
            with httpx.Client(timeout=300, headers=UA, follow_redirects=True) as c:
                r = c.get(url)
            if r.status_code == 200 and len(r.content) > 500:
                return r.content
        except Exception:
            pass
    return None


print("══ 下载 7.1.0 的 Medium 文本表 ══")
for rel in ("TextMap/TextMap_MediumCHS.json", "TextMap/TextMap_MediumCHT.json"):
    name = os.path.basename(rel)
    dst = os.path.join(OUT, name)
    if os.path.exists(dst) and os.path.getsize(dst) > 1000:
        print("   跳过 %s（已存在 %.2f MB）" % (name, os.path.getsize(dst) / 1024 / 1024))
        continue
    t0 = time.time()
    data = get(rel)
    if data is None:
        print("   ✗ %s 取不到" % name)
    else:
        open(dst, "wb").write(data)
        print("   ✓ %s  %.2f MB  %.1fs" % (name, len(data) / 1024 / 1024, time.time() - t0))

# ── 用 7.1.0 的 Medium 表重测 7.1.0 的各表 ──
p = os.path.join(OUT, "TextMap_MediumCHS.json")
if not os.path.exists(p):
    raise SystemExit("Medium 表没下到，无法继续")
TM = json.load(io.open(p, encoding="utf-8"))
KEYS = set(TM.keys())
print("\n7.1.0 Medium TextMap：%s 条\n" % format(len(KEYS), ","))

TABLES = [
    ("AvatarExcelConfigData.json", ["nameTextMapHash", "descTextMapHash"]),
    ("FettersExcelConfigData.json", ["voiceTitleTextMapHash", "voiceFileTextTextMapHash"]),
    ("FetterStoryExcelConfigData.json", ["storyTitleTextMapHash", "storyContextTextMapHash"]),
    ("WeaponExcelConfigData.json", ["nameTextMapHash", "descTextMapHash"]),
    ("ReliquaryExcelConfigData.json", ["nameTextMapHash", "descTextMapHash"]),
    ("MaterialExcelConfigData.json", ["nameTextMapHash", "descTextMapHash"]),
    ("NpcExcelConfigData.json", ["nameTextMapHash"]),
    ("ChapterExcelConfigData.json", ["chapterTitleTextMapHash"]),
    ("QuestExcelConfigData.json", ["titleTextMapHash", "stepDescTextMapHash"]),
    ("DocumentExcelConfigData.json", ["titleTextMapHash"]),
    ("TutorialExcelConfigData.json", ["titleTextMapHash", "detailTextMapHash"]),
    ("LoadingTipsExcelConfigData.json", ["tipsTextMapHash"]),
]
print("══ 7.1.0 各表 × 7.1.0 Medium 表 ══")
print("%-40s %-28s %8s" % ("表", "字段", "命中率"))
print("-" * 82)
for fn, fields in TABLES:
    fp = os.path.join(OUT, fn)
    if not os.path.exists(fp):
        continue
    for f in fields:
        ok_n = bad_n = 0
        with io.open(fp, "rb") as fh:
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
            rate = 100.0 * ok_n / (ok_n + bad_n)
            print("%-40s %-28s %7.1f%% %s" % (fn, f, rate, "★" if rate > 60 else ""))

# ── DialogExcel 也重测（它只有 6.7.0 版本，但用 7.1.0 的 Medium 试试）──
dp = os.path.join(OUT, "DialogExcelConfigData.json")
if os.path.exists(dp):
    ok_n = bad_n = n = 0
    with io.open(dp, "rb") as fh:
        for e in ijson.items(fh, "item"):
            n += 1
            if n > 10000:
                break
            h = e.get("talkContentTextMapHash")
            if h in (None, 0):
                continue
            if str(h) in KEYS:
                ok_n += 1
            else:
                bad_n += 1
    print("%-40s %-28s %7.1f%%" % ("DialogExcel(6.7版)", "talkContentTextMapHash",
                                   100.0 * ok_n / max(1, ok_n + bad_n)))
