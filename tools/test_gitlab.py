# -*- coding: utf-8 -*-
"""关键测试：改用 GitLab 官方源（Dimbreath/AnimeGameData），表和文本能不能对上？

线索：GenshinTextSearch 的 README 指向 gitlab.com/Dimbreath/AnimeGameData，
而我之前一直用 github.com/DimbreathBot/AnimeGameData（可能是不同处理的镜像）。
"""
import io
import json
import time

import httpx
import ijson

GL = "https://gitlab.com/Dimbreath/AnimeGameData/-/raw/main"
UA = {"User-Agent": "gi-corpus-research/1.0"}

TESTS = [
    ("TextMap/TextMapCHS.json", 40),
    ("ExcelBinOutput/AvatarExcelConfigData.json", 40),
]

got = {}
with httpx.Client(timeout=180, headers=UA, follow_redirects=True) as c:
    for path, _ in TESTS:
        url = "%s/%s" % (GL, path)
        t0 = time.time()
        try:
            r = c.get(url)
            print("  %-46s HTTP %-4s %10.1f MB  %.1fs" % (
                path, r.status_code, len(r.content) / 1024 / 1024, time.time() - t0))
            if r.status_code == 200 and len(r.content) > 1000:
                got[path] = r.content
        except Exception as e:
            print("  %-46s 失败 %s" % (path, type(e).__name__))
        time.sleep(0.5)

if "TextMap/TextMapCHS.json" not in got:
    print("\nGitLab 取不到，换 raw 域名试：")
    with httpx.Client(timeout=180, headers=UA, follow_redirects=True) as c:
        for host in ("https://gitlab.com",
                     "https://gitlab.com/api/v4/projects/Dimbreath%2FAnimeGameData/repository/files/TextMap%2FTextMapCHS.json/raw?ref=main"):
            pass

if len(got) == 2:
    tm = json.loads(got["TextMap/TextMapCHS.json"].decode("utf-8"))
    KEYS = set(tm.keys())
    print("\nGitLab TextMap %s 条" % format(len(KEYS), ","))

    av = json.loads(got["ExcelBinOutput/AvatarExcelConfigData.json"].decode("utf-8"))
    print("GitLab AvatarExcel %d 条" % len(av))

    hit = miss = 0
    samples = []
    for a in av:
        h = a.get("nameTextMapHash")
        if h in (None, 0):
            continue
        if str(h) in KEYS:
            hit += 1
            if len(samples) < 5:
                samples.append((a.get("id"), tm[str(h)]))
        else:
            miss += 1
    print("★★ 命中 %d / 未命中 %d ★★" % (hit, miss))
    for i, nm in samples:
        print("   id=%s → %r" % (i, nm))
else:
    print("\n只拿到 %d 个文件，无法测试" % len(got))
