# -*- coding: utf-8 -*-
"""用 git trees API 一次列全仓库文件（contents API 一个目录上限 1000 个，不够用）。"""
import json
import time

import httpx

API = "https://api.github.com"
REPO = "DimbreathBot/AnimeGameData"
H = {"User-Agent": "gi-corpus-research/1.0", "Accept": "application/vnd.github+json"}

t0 = time.time()
r = httpx.get("%s/repos/%s/git/trees/main" % (API, REPO),
              params={"recursive": "1"}, headers=H, timeout=120)
print("HTTP %s  %.1fs" % (r.status_code, time.time() - t0))
j = r.json()
tree = j.get("tree", [])
print("条目数：%s  truncated=%s\n" % (format(len(tree), ","), j.get("truncated")))

blobs = [x for x in tree if x["type"] == "blob"]
print("文件总数：%s，合计 %.1f GB\n" % (format(len(blobs), ","),
                                 sum(x.get("size", 0) for x in blobs) / 1024 ** 3))

# 顶层目录
tops = {}
for b in blobs:
    top = b["path"].split("/")[0]
    tops[top] = tops.get(top, 0) + b.get("size", 0)
print("══ 顶层目录 ══")
for k, v in sorted(tops.items(), key=lambda x: -x[1]):
    print("   %-24s %10.1f MB" % (k, v / 1024 / 1024))

# ExcelBinOutput 里的表
ex = [b for b in blobs if b["path"].startswith("ExcelBinOutput/")]
print("\n══ ExcelBinOutput：%d 张表，合计 %.0f MB ══" % (len(ex), sum(b.get("size", 0) for b in ex) / 1024 / 1024))

WANT = ["AvatarExcel", "NpcExcel", "ReadableExcel", "QuestTalkExcel", "TalkExcel",
        "TalkSentencesExcel", "BookExcel", "WeaponExcel", "ReliquaryExcel",
        "MaterialExcel", "FettersExcel", "FetterStoryExcel", "DocumentExcel",
        "ChapterExcel", "QuestExcel", "PlaceFetterExcel", "MapAreaExcel",
        "LoadingTipsExcel", "TutorialExcel", "AchievementExcel", "AvatarFettersExcel",
        "RelicExcel", "EquipExcel", "ItemExcel", "WeaponPromoteExcel", "TextMapHash"]
for w in WANT:
    hits = [b for b in ex if w.lower() in b["name"].lower()]
    for h in hits:
        print("   ✅ %-46s %8.2f MB" % (h["name"], h.get("size", 0) / 1024 / 1024))
    if not hits:
        print("   ❌ %-46s 不存在" % (w + ".json"))

# 文本类资产
print("\n══ 文本类资产（TextMap / Readable / Subtitle）══")
for pref in ("TextMap/", "Readable/CHS/", "Subtitle/CHS/"):
    sel = [b for b in blobs if b["path"].startswith(pref)]
    tot = sum(b.get("size", 0) for b in sel)
    print("   %-16s %5d 个文件  %8.1f MB" % (pref, len(sel), tot / 1024 / 1024))

json.dump({"blobs": [{"path": b["path"], "size": b.get("size", 0)} for b in blobs]},
          open("/opt/qq-roleplay-bot/data/gi_assets/_tree.json", "w"), ensure_ascii=False)
print("\n已保存文件清单到 data/gi_assets/_tree.json")
