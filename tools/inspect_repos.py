# -*- coding: utf-8 -*-
"""看这几个候选仓库里到底装了什么、多大。"""
import time

import httpx

API = "https://api.github.com"
H = {"User-Agent": "gi-corpus-research/1.0", "Accept": "application/vnd.github+json"}

REPOS = [
    "DimbreathBot/AnimeGameData",
    "hugeBlack/GenshinTextSearch",
    "MIN-121/GI-Ebook",
    "Siianchan/genshin-quest-srt",
    "theBowja/genshin-db",
]


def tree(repo, branch, path="", depth=1):
    r = httpx.get("%s/repos/%s/contents/%s" % (API, repo, path),
                  params={"ref": branch}, headers=H, timeout=30)
    if r.status_code != 200:
        print("   HTTP %s" % r.status_code)
        return
    items = r.json()
    if not isinstance(items, list):
        print("   %s" % str(items)[:120])
        return
    for it in sorted(items, key=lambda x: -x.get("size", 0)):
        kind = "DIR " if it["type"] == "dir" else "    "
        size = it.get("size", 0)
        print("   %s%-42s %10s" % (kind, it["name"], ("%.1f MB" % (size / 1024 / 1024)) if size > 1024 * 100 else ("%.0f KB" % (size / 1024) if size else "")))


for repo in REPOS:
    print("=" * 72)
    print(repo)
    print("=" * 72)
    j = httpx.get("%s/repos/%s" % (API, repo), headers=H, timeout=25).json()
    branch = j.get("default_branch", "main")
    print("   默认分支=%s  仓库体积=%.0f MB  更新=%s" % (branch, (j.get("size") or 0) / 1024, j.get("updated_at", "")[:10]))
    tree(repo, branch)
    print()
    time.sleep(1)
