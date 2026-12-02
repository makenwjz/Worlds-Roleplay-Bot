# -*- coding: utf-8 -*-
"""找 GenshinTextSearch 发布的预制数据库 data.db（README 提到可在 release 页下载）。"""
import time

import httpx

API = "https://api.github.com"
H = {"User-Agent": "gi-corpus-research/1.0", "Accept": "application/vnd.github+json"}

for repo in ("hugeBlack/GenshinTextSearch", "MIN-121/GI-Ebook", "Siianchan/genshin-quest-srt"):
    print("=" * 76)
    print("%s 的 releases" % repo)
    print("=" * 76)
    try:
        r = httpx.get("%s/repos/%s/releases" % (API, repo), headers=H, timeout=40)
        if r.status_code != 200:
            print("   HTTP %s" % r.status_code)
            continue
        rels = r.json()
        if not rels:
            print("   （没有 release）")
        for rel in rels[:6]:
            print("   %-24s %s  %s" % (rel["tag_name"], rel["published_at"][:10],
                                       (rel.get("name") or "")[:40]))
            for a in rel.get("assets", []):
                print("      📦 %-42s %8.1f MB  下载 %d 次" % (
                    a["name"], a["size"] / 1024 / 1024, a.get("download_count", 0)))
                print("         %s" % a["browser_download_url"])
    except Exception as e:
        print("   失败 %s" % e)
    print()
    time.sleep(1)
