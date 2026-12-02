# -*- coding: utf-8 -*-
"""查 TextMap 与 Excel 表的最后一次提交时间，判断是不是版本不匹配。"""
import time

import httpx

API = "https://api.github.com"
REPO = "DimbreathBot/AnimeGameData"
H = {"User-Agent": "gi-corpus-research/1.0", "Accept": "application/vnd.github+json"}

PATHS = [
    "TextMap/TextMapCHS.json",
    "TextMap/TextMap_MediumCHS.json",
    "ExcelBinOutput/DialogExcelConfigData.json",
    "ExcelBinOutput/AvatarExcelConfigData.json",
    "ExcelBinOutput/FettersExcelConfigData.json",
    "README.md",
]
for p in PATHS:
    try:
        r = httpx.get("%s/repos/%s/commits" % (API, REPO),
                      params={"path": p, "per_page": 1}, headers=H, timeout=30)
        if r.status_code != 200:
            print("%-46s HTTP %s" % (p, r.status_code))
            continue
        j = r.json()
        if not j:
            print("%-46s 无提交记录" % p)
            continue
        c = j[0]
        print("%-46s %s  %s" % (p, c["commit"]["committer"]["date"][:19],
                                c["commit"]["message"].split("\n")[0][:40]))
    except Exception as e:
        print("%-46s 失败 %s" % (p, e))
    time.sleep(0.6)

print("\n══ 仓库分支 ══")
try:
    r = httpx.get("%s/repos/%s/branches" % (API, REPO), params={"per_page": 20},
                  headers=H, timeout=30)
    for b in r.json():
        print("   %s" % b["name"])
except Exception as e:
    print("   失败 %s" % e)

print("\n══ README 摘录（了解它发布的是什么）══")
try:
    r = httpx.get("https://gh-proxy.com/https://raw.githubusercontent.com/%s/main/README.md" % REPO,
                  timeout=40, headers={"User-Agent": "x"})
    print(r.text[:1500])
except Exception as e:
    print("   失败 %s" % e)
