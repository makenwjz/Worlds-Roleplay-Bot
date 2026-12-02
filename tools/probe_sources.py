# -*- coding: utf-8 -*-
"""探测：服务器能不能拿到「原神原始文本」的公开数据源。

思路：游戏数据仓库（TextMap / 数据 dump）在 GitHub 上，整包下载 = 1 次请求，
比爬第三方站点的 9.5 万次请求干净得多。
本机已知：github.com 可连、raw.githubusercontent.com 被墙、几个 gh 代理可用。
"""
import json
import sys
import time

import httpx

UA = {"User-Agent": "gi-corpus-research/1.0"}
TESTS = [
    ("GitHub API", "https://api.github.com/rate_limit"),
    ("github.com", "https://github.com"),
    ("codeload(官方打包)", "https://codeload.github.com/MadeBaruna/genshin-db/tar.gz/refs/heads/main"),
    ("gh-proxy 代理", "https://gh-proxy.com/https://raw.githubusercontent.com/MadeBaruna/genshin-db/main/README.md"),
    ("ghfast 代理", "https://ghfast.top/https://raw.githubusercontent.com/MadeBaruna/genshin-db/main/README.md"),
    ("ghproxy.net 代理", "https://ghproxy.net/https://raw.githubusercontent.com/MadeBaruna/genshin-db/main/README.md"),
    ("jsdelivr CDN", "https://cdn.jsdelivr.net/gh/MadeBaruna/genshin-db@main/README.md"),
    ("raw.githubusercontent", "https://raw.githubusercontent.com/MadeBaruna/genshin-db/main/README.md"),
]

with httpx.Client(timeout=25, headers=UA, follow_redirects=True) as c:
    for name, url in TESTS:
        t0 = time.time()
        try:
            r = c.get(url)
            dt = time.time() - t0
            print("%-22s HTTP %-4s %8d 字节  %.1fs" % (name, r.status_code, len(r.content), dt))
        except Exception as e:
            print("%-22s 失败：%s" % (name, type(e).__name__))
        time.sleep(0.3)
