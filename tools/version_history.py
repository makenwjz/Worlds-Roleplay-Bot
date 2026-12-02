# -*- coding: utf-8 -*-
"""取 TextMap 与 Excel 的版本提交历史，找出「同一版本」的提交点。"""
import time

import httpx

API = "https://api.github.com"
REPO = "DimbreathBot/AnimeGameData"
H = {"User-Agent": "gi-corpus-research/1.0", "Accept": "application/vnd.github+json"}

for path in ("TextMap/TextMapCHS.json", "ExcelBinOutput/AvatarExcelConfigData.json",
             "ExcelBinOutput/DialogExcelConfigData.json"):
    print("=" * 78)
    print(path)
    print("=" * 78)
    try:
        r = httpx.get("%s/repos/%s/commits" % (API, REPO),
                      params={"path": path, "per_page": 12}, headers=H, timeout=40)
        if r.status_code != 200:
            print("  HTTP %s" % r.status_code)
            continue
        for c in r.json():
            msg = c["commit"]["message"].split("\n")[0].strip()
            print("  %s  %s  %s" % (c["sha"][:12], c["commit"]["committer"]["date"][:10], msg[:60]))
    except Exception as e:
        print("  失败 %s" % e)
    print()
    time.sleep(1)
