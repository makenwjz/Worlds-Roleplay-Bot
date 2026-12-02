# -*- coding: utf-8 -*-
"""用 GitHub API 找原神原始文本的数据仓库。"""
import json
import time

import httpx

API = "https://api.github.com"
H = {"User-Agent": "gi-corpus-research/1.0", "Accept": "application/vnd.github+json"}

QUERIES = [
    "genshin textmap",
    "genshin impact data dump",
    "AnimeGameData",
    "genshin-db",
    "原神 文本",
]


def show_repos(q):
    print("=" * 70)
    print("搜索：%s" % q)
    print("=" * 70)
    try:
        r = httpx.get(API + "/search/repositories",
                      params={"q": q, "sort": "stars", "order": "desc", "per_page": 6},
                      headers=H, timeout=30)
        if r.status_code != 200:
            print("  HTTP %s %s" % (r.status_code, r.text[:120]))
            return
        for it in r.json().get("items", []):
            print("  %-42s ★%-6d %s" % (it["full_name"], it["stargazers_count"],
                                        (it.get("description") or "")[:60]))
            print("      %s  默认分支=%s  更新=%s" % (it["html_url"], it["default_branch"],
                                                     it["updated_at"][:10]))
    except Exception as e:
        print("  失败：%s" % e)


for q in QUERIES:
    show_repos(q)
    time.sleep(2)   # 未认证的搜索接口限速较严

print()
print("=" * 70)
print("点名检查已知仓库")
print("=" * 70)
for repo in ("Dimbreath/GenshinData", "Dimbreath/AnimeGameData", "MadeBaruna/genshin-db",
             "theBowja/genshin-db", "Genshin-Impact-Data/GenshinData", "AilieValky/GenshinData",
             "Dimbreath/GenshinData-bin", "genshindev/genshin-data"):
    try:
        r = httpx.get(API + "/repos/" + repo, headers=H, timeout=25)
        if r.status_code == 200:
            j = r.json()
            print("  ✅ %-38s ★%-6d 默认分支=%-8s 体积=%s KB  更新=%s"
                  % (repo, j["stargazers_count"], j["default_branch"],
                     j.get("size"), j["updated_at"][:10]))
        else:
            print("  ❌ %-38s HTTP %s" % (repo, r.status_code))
    except Exception as e:
        print("  ❌ %-38s %s" % (repo, e))
    time.sleep(0.5)
