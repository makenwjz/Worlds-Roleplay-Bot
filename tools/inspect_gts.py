# -*- coding: utf-8 -*-
"""看 hugeBlack/GenshinTextSearch 是怎么把官方数据变成「可搜索文本」的
—— 它明确是给剧情考据/模型训练用的，方法值得借鉴。"""
import io
import tarfile
import time

import httpx

REPO = "hugeBlack/GenshinTextSearch"
OUT = "/opt/qq-roleplay-bot/data/gts"
URLS = [
    "https://gh-proxy.com/https://github.com/%s/archive/refs/heads/master.tar.gz" % REPO,
    "https://ghproxy.net/https://github.com/%s/archive/refs/heads/master.tar.gz" % REPO,
]

data = None
for url in URLS:
    try:
        with httpx.Client(timeout=180, headers={"User-Agent": "gi-corpus-archive/1.0"},
                          follow_redirects=True) as c:
            r = c.get(url)
        if r.status_code == 200 and len(r.content) > 50000:
            data = r.content
            print("下载 %s  %.1f MB" % (url.split("/")[2], len(r.content) / 1024 / 1024))
            break
    except Exception as e:
        print("  %s 失败 %s" % (url.split("/")[2], type(e).__name__))

if not data:
    raise SystemExit("下载失败")

import os
os.makedirs(OUT, exist_ok=True)
names = []
with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
    for m in tf.getmembers():
        if not m.isfile():
            continue
        parts = m.name.split("/", 1)
        rel = parts[1] if len(parts) > 1 else parts[0]
        if not rel or rel.startswith(".git"):
            continue
        tgt = os.path.join(OUT, rel)
        os.makedirs(os.path.dirname(tgt), exist_ok=True)
        open(tgt, "wb").write(tf.extractfile(m).read())
        names.append((rel, m.size))

print("\n文件清单（按大小）：")
for rel, sz in sorted(names, key=lambda x: -x[1])[:30]:
    print("   %-58s %8.1f KB" % (rel, sz / 1024))
