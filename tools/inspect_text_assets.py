# -*- coding: utf-8 -*-
"""看向量化语料：Readable（书籍）/ Subtitle（字幕）/ Excel 任务对话表。"""
import time

import httpx

API = "https://api.github.com"
REPO = "DimbreathBot/AnimeGameData"
H = {"User-Agent": "gi-corpus-research/1.0", "Accept": "application/vnd.github+json"}


def ls(path, limit=12, label=""):
    r = httpx.get("%s/repos/%s/contents/%s" % (API, REPO, path), headers=H, timeout=40)
    if r.status_code != 200:
        print("   %s HTTP %s" % (label or path, r.status_code))
        return []
    items = r.json()
    if not isinstance(items, list):
        print("   %s → %s" % (path, str(items)[:100]))
        return []
    items.sort(key=lambda x: -x.get("size", 0))
    print("   %s：%d 项，合计 %.1f MB" % (path, len(items),
          sum(x.get("size", 0) for x in items) / 1024 / 1024))
    for it in items[:limit]:
        sz = it.get("size", 0)
        print("      %-3s %-56s %9s" % (it["type"][:3], it["name"],
                                        ("%.1f MB" % (sz / 1024 / 1024)) if sz > 1024 * 100 else ("%.0f KB" % (sz / 1024) if sz else "")))
    if len(items) > limit:
        print("      …还有 %d 项" % (len(items) - limit))
    return items


for p in ("Readable/CHS", "Subtitle", "Subtitle/CHS"):
    print("=" * 74)
    ls(p)
    print()
    time.sleep(1)

print("=" * 74)
print("ExcelBinOutput 里与任务/对话相关的表")
print("=" * 74)
items = ls("ExcelBinOutput", limit=200)
names = [x["name"] for x in items]
KEY = ("Dialog", "Quest", "Talk", "Npc", "Chat", "Story", "Chapter", "Fetter", "Book",
       "Weapon", "Relic", "Material", "Text", "Loading", "TalkSentence")
hit = [x for x in items if any(k.lower() in x["name"].lower() for k in KEY)]
print("\n   其中与文本/任务相关的 %d 个（按大小）：" % len(hit))
for x in hit[:25]:
    print("      %-58s %8.1f MB" % (x["name"], x.get("size", 0) / 1024 / 1024))
