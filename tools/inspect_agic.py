# -*- coding: utf-8 -*-
"""列 AnimeGameData 各子目录，找出「原神全部文本」到底在哪几个文件里、多大。"""
import time

import httpx

API = "https://api.github.com"
REPO = "DimbreathBot/AnimeGameData"
H = {"User-Agent": "gi-corpus-research/1.0", "Accept": "application/vnd.github+json"}


def ls(path, limit=None):
    r = httpx.get("%s/repos/%s/contents/%s" % (API, REPO, path), headers=H, timeout=40)
    if r.status_code != 200:
        print("   HTTP %s" % r.status_code)
        return []
    items = r.json()
    if not isinstance(items, list):
        return []
    items.sort(key=lambda x: -x.get("size", 0))
    for it in items[:limit]:
        sz = it.get("size", 0)
        print("   %-4s %-58s %10s" % (it["type"][:3], it["name"],
                                      ("%.1f MB" % (sz / 1024 / 1024)) if sz > 1024 * 100 else ("%.1f KB" % (sz / 1024) if sz else "")))
    rest = sum(x.get("size", 0) for x in items[limit:]) if limit else 0
    if limit and len(items) > limit:
        print("   …另外 %d 个（合计 %.1f MB）" % (len(items) - limit, rest / 1024 / 1024))
    return items


for path in ("TextMap", "Readable", "Subtitle"):
    print("=" * 76)
    print("%s/" % path)
    print("=" * 76)
    items = ls(path)
    tot = sum(x.get("size", 0) for x in items)
    print("   共 %d 个文件，%.2f GB" % (len(items), tot / 1024 / 1024 / 1024))
    print()
    time.sleep(1)

print("=" * 76)
print("ExcelBinOutput/（任务与对话表在这里）")
print("=" * 76)
items = ls("ExcelBinOutput", limit=15)
tot = sum(x.get("size", 0) for x in items)
print("   目录内合计（前 15 项）%.1f MB" % (tot / 1024 / 1024))
