# -*- coding: utf-8 -*-
"""下载 MIN-121/GI-Ebook（原神文本收集）整包。

为什么用它：官方 Excel 数据在 7.x 被加密/混淆，表和 TextMap 对不上；
而这个是**已经组装成可读文档**的文本集（books/ 157 本、characters/ 118 个、
weapons/、artifacts/），文件名就是中文标题 —— 灰眸引用时群友能看懂。
整包只有十几 MB，**一个 tarball 就是全部**。
"""
import io
import os
import tarfile
import time

import httpx

OUT = "/opt/qq-roleplay-bot/data/gi_assets"
REPO = "MIN-121/GI-Ebook"
UA = {"User-Agent": "gi-corpus-archive/1.0 (personal QQ bot lore database)"}
URLS = [
    "https://gh-proxy.com/https://github.com/%s/archive/refs/heads/main.tar.gz" % REPO,
    "https://ghproxy.net/https://github.com/%s/archive/refs/heads/main.tar.gz" % REPO,
    "https://codeload.github.com/%s/tar.gz/refs/heads/main" % REPO,
]


def main() -> None:
    data = None
    for url in URLS:
        t0 = time.time()
        try:
            with httpx.Client(timeout=300, headers=UA, follow_redirects=True) as c:
                r = c.get(url)
            if r.status_code == 200 and len(r.content) > 100000:
                print("  ✓ %s  %.1f MB  %.1fs" % (url.split("/")[2], len(r.content) / 1024 / 1024,
                                                  time.time() - t0))
                data = r.content
                break
            print("  ✗ %s HTTP %s (%d 字节)" % (url.split("/")[2], r.status_code, len(r.content)))
        except Exception as e:
            print("  ✗ %s %s" % (url.split("/")[2], type(e).__name__))
    if data is None:
        print("全部源都失败")
        return

    dst = "/opt/qq-roleplay-bot/data/gi_ebook"
    os.makedirs(dst, exist_ok=True)
    n = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        for m in tf.getmembers():
            if not m.isfile():
                continue
            # 去掉顶层目录名
            parts = m.name.split("/", 1)
            rel = parts[1] if len(parts) > 1 else parts[0]
            if not rel or rel.startswith("."):
                continue
            target = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as f:
                f.write(tf.extractfile(m).read())
            n += 1
    print("\n解包 %d 个文件 → %s" % (n, dst))

    # 概览
    for sub in ("books", "characters", "weapons", "artifacts"):
        p = os.path.join(dst, sub)
        if not os.path.isdir(p):
            continue
        fs = [f for f in os.listdir(p) if f.endswith(".md")]
        tot = sum(os.path.getsize(os.path.join(p, f)) for f in fs)
        print("   %-12s %3d 个 .md，%.1f MB" % (sub, len(fs), tot / 1024 / 1024))


if __name__ == "__main__":
    main()
