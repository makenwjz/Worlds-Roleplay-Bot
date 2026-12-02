# -*- coding: utf-8 -*-
"""补下 ETL 需要的关联表（按路径直接取，不依赖目录列举）。"""
import os
import time

import httpx

OUT = "/opt/qq-roleplay-bot/data/gi_assets"
REPO = "DimbreathBot/AnimeGameData"
BRANCH = "main"
UA = {"User-Agent": "gi-corpus-archive/1.0"}
TPL = [
    "https://gh-proxy.com/https://raw.githubusercontent.com/%s/%s/%s",
    "https://ghproxy.net/https://raw.githubusercontent.com/%s/%s/%s",
    "https://cdn.jsdelivr.net/gh/%s@%s/%s",
]

CANDIDATES = [
    "ExcelBinOutput/AvatarExcelConfigData.json",
    "ExcelBinOutput/NpcExcelConfigData.json",
    "ExcelBinOutput/ReadableExcelConfigData.json",
    "ExcelBinOutput/QuestTalkExcelConfigData.json",
    "ExcelBinOutput/TalkExcelConfigData.json",
    "ExcelBinOutput/BookExcelConfigData.json",
    "ExcelBinOutput/WeaponExcelConfigData.json",
    "ExcelBinOutput/RelicExcelConfigData.json",
    "ExcelBinOutput/ReliquaryExcelConfigData.json",
    "ExcelBinOutput/AvatarFettersExcelConfigData.json",
    "ExcelBinOutput/PlaceFetterExcelConfigData.json",
    "ExcelBinOutput/MapAreaExcelConfigData.json",
    "ExcelBinOutput/TutorialExcelConfigData.json",
    "ExcelBinOutput/LoadingTipsExcelConfigData.json",
    "ExcelBinOutput/TextMapHashExcelConfigData.json",
]


def get(path):
    for tpl in TPL:
        url = tpl % (REPO, BRANCH, path)
        try:
            with httpx.Client(timeout=120, headers=UA, follow_redirects=True) as c:
                r = c.get(url)
            if r.status_code == 200 and len(r.content) > 500:
                return r.content
        except Exception:
            pass
    return None


os.makedirs(OUT, exist_ok=True)
for path in CANDIDATES:
    name = os.path.basename(path)
    dst = os.path.join(OUT, name)
    if os.path.exists(dst) and os.path.getsize(dst) > 500:
        print("  跳过  %-40s %.2f MB" % (name, os.path.getsize(dst) / 1024 / 1024))
        continue
    data = get(path)
    if data is None:
        print("  ✗     %-40s 取不到（可能名字不同）" % name)
    else:
        with open(dst, "wb") as f:
            f.write(data)
        print("  ✓     %-40s %8.2f MB" % (name, len(data) / 1024 / 1024))
    time.sleep(0.4)

print("\n══ 现有资产 ══")
tot = 0
for f in sorted(os.listdir(OUT)):
    p = os.path.join(OUT, f)
    if os.path.isfile(p) and f.endswith(".json"):
        tot += os.path.getsize(p)
        print("   %-40s %8.2f MB" % (f, os.path.getsize(p) / 1024 / 1024))
print("   合计 %.1f MB" % (tot / 1024 / 1024))
