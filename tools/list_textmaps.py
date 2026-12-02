# -*- coding: utf-8 -*-
"""列出 TextMap 目录全部文件，并测「多个 TextMap 取合集」能否提高命中率。"""
import time

import httpx

API = "https://api.github.com"
REPO = "DimbreathBot/AnimeGameData"
H = {"User-Agent": "gi-corpus-research/1.0", "Accept": "application/vnd.github+json"}

for ref, tag in (("82e74382e778", "6.7.0"), ("9587d1afbd9a", "7.1.0")):
    print("=" * 76)
    print("TextMap 目录 @ %s (%s)" % (ref[:12], tag))
    print("=" * 76)
    r = httpx.get("%s/repos/%s/contents/TextMap" % (API, REPO),
                  params={"ref": ref}, headers=H, timeout=60)
    if r.status_code != 200:
        print("  HTTP %s" % r.status_code)
        continue
    items = r.json()
    for it in sorted(items, key=lambda x: -x.get("size", 0)):
        if "CHS" in it["name"] or "CHT" in it["name"] or "Medium" in it["name"]:
            print("   %-44s %8.2f MB" % (it["name"], it.get("size", 0) / 1024 / 1024))
    print("   （共 %d 个语言文件）" % len(items))
    print()
    time.sleep(1)
