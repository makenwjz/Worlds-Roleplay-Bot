# -*- coding: utf-8 -*-
"""测各下载源的实际速度，挑最快的（先拿一个 0.4MB 的小文件试）。"""
import time

import httpx

REPO = "DimbreathBot/AnimeGameData"
BRANCH = "main"
SMALL = "ExcelBinOutput/DocumentExcelConfigData.json"   # 约 0.4 MB
UA = {"User-Agent": "gi-corpus-archive/1.0"}

SOURCES = [
    ("raw.githubusercontent", "https://raw.githubusercontent.com/%s/%s/%s" % (REPO, BRANCH, SMALL)),
    ("gh-proxy.com", "https://gh-proxy.com/https://raw.githubusercontent.com/%s/%s/%s" % (REPO, BRANCH, SMALL)),
    ("ghfast.top", "https://ghfast.top/https://raw.githubusercontent.com/%s/%s/%s" % (REPO, BRANCH, SMALL)),
    ("ghproxy.net", "https://ghproxy.net/https://raw.githubusercontent.com/%s/%s/%s" % (REPO, BRANCH, SMALL)),
    ("jsdelivr", "https://cdn.jsdelivr.net/gh/%s@%s/%s" % (REPO, BRANCH, SMALL)),
]

print("小文件测速（DocumentExcelConfigData.json，约 0.4 MB）\n")
best = None
for name, url in SOURCES:
    t0 = time.time()
    try:
        with httpx.Client(timeout=60, headers=UA, follow_redirects=True) as c:
            r = c.get(url)
        dt = time.time() - t0
        if r.status_code != 200 or len(r.content) < 1000:
            print("  %-22s HTTP %s（%d 字节）%.1fs" % (name, r.status_code, len(r.content), dt))
            continue
        mbps = len(r.content) / 1024 / 1024 / max(dt, 0.01)
        print("  %-22s %6.2f MB  %.1fs  → %.2f MB/s" % (name, len(r.content) / 1024 / 1024, dt, mbps))
        if best is None or mbps > best[1]:
            best = (name, mbps)
    except Exception as e:
        print("  %-22s 失败 %s" % (name, type(e).__name__))
    time.sleep(0.5)

if best:
    print("\n最快：%s（%.2f MB/s）" % best)
    name, mbps = best
    for size in (47.6, 88.9):
        print("   按此速度，%.1f MB 约需 %.0f 秒" % (size, size / mbps))
