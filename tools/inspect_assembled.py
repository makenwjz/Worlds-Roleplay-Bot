# -*- coding: utf-8 -*-
"""看两个「已经组装好的文本」仓库里有什么：GI-Ebook 与 GenshinTextSearch。"""
import time

import httpx

API = "https://api.github.com"
H = {"User-Agent": "gi-corpus-research/1.0", "Accept": "application/vnd.github+json"}


def ls(repo, path="", branch="main", limit=25):
    r = httpx.get("%s/repos/%s/contents/%s" % (API, repo, path),
                  params={"ref": branch}, headers=H, timeout=40)
    if r.status_code != 200:
        print("   %s → HTTP %s" % (path or "/", r.status_code))
        return []
    items = r.json()
    if not isinstance(items, list):
        return []
    items.sort(key=lambda x: -x.get("size", 0))
    tot = sum(x.get("size", 0) for x in items)
    print("   [%s] %d 项，%.1f MB" % (path or "/", len(items), tot / 1024 / 1024))
    for it in items[:limit]:
        sz = it.get("size", 0)
        print("      %-3s %-52s %9s" % (it["type"][:3], it["name"],
                                        ("%.1f MB" % (sz / 1024 / 1024)) if sz > 1024 * 100 else ("%.0f KB" % (sz / 1024) if sz else "")))
    return items


print("=" * 76)
print("MIN-121/GI-Ebook（原神文本收集）")
print("=" * 76)
for p in ("", "books", "characters", "weapons", "artifacts"):
    ls("MIN-121/GI-Ebook", p)
    time.sleep(0.8)

print()
print("=" * 76)
print("hugeBlack/GenshinTextSearch")
print("=" * 76)
for p in ("", "server", "webui"):
    ls("hugeBlack/GenshinTextSearch", p, branch="master")
    time.sleep(0.8)
