# -*- coding: utf-8 -*-
"""从「官方发布数据仓库」下载原神原始文本（DimbreathBot/AnimeGameData）。

为什么换这个源：
  · 这是游戏的**官方发布数据**（TextMap = 全部游戏内文本；ExcelBinOutput = 对话/任务/角色故事表），
    不是第三方整理，权威性和完整度都更高；
  · 核心文件只有几个，**几次请求**就能拿全，不必对第三方站点打 9.5 万次请求；
  · 仓库每天更新（本机实测 updated=2026-09-25）。

下载到 /opt/qq-roleplay-bot/data/gi_assets/，保留原始文件，后面再跑 ETL 组装成灰眸的库。
"""
from __future__ import annotations

import json
import os
import sys
import time

import httpx

OUT = "/opt/qq-roleplay-bot/data/gi_assets"
REPO = "DimbreathBot/AnimeGameData"
BRANCH = "main"
UA = {"User-Agent": "gi-corpus-archive/1.0 (personal QQ bot lore database)"}

# 先拿最核心的几个：全部文本 + 对话表 + 角色故事/语音 + 书籍文档表 + 武器圣遗物
FILES = [
    ("TextMap/TextMapCHS.json", "TextMapCHS.json"),
    ("ExcelBinOutput/DialogExcelConfigData.json", "DialogExcelConfigData.json"),
    ("ExcelBinOutput/FettersExcelConfigData.json", "FettersExcelConfigData.json"),
    ("ExcelBinOutput/FetterStoryExcelConfigData.json", "FetterStoryExcelConfigData.json"),
    ("ExcelBinOutput/DocumentExcelConfigData.json", "DocumentExcelConfigData.json"),
    ("ExcelBinOutput/WeaponExcelConfigData.json", "WeaponExcelConfigData.json"),
    ("ExcelBinOutput/ReliquaryExcelConfigData.json", "ReliquaryExcelConfigData.json"),
    ("ExcelBinOutput/MaterialExcelConfigData.json", "MaterialExcelConfigData.json"),
    ("ExcelBinOutput/QuestExcelConfigData.json", "QuestExcelConfigData.json"),
    ("ExcelBinOutput/ChapterExcelConfigData.json", "ChapterExcelConfigData.json"),
]

# 依次尝试的下载地址，**按实测速度排序**（本机实测）：
#   gh-proxy.com 0.54 MB/s  > ghproxy.net 0.33 > jsdelivr 0.26 > ghfast.top 0.20
#   而 raw.githubusercontent.com 直接 ReadTimeout（第一次下载卡了 600 秒就是它），放最后且给短超时
URL_TEMPLATES = [
    "https://gh-proxy.com/https://raw.githubusercontent.com/%s/%s/%s" % ("%s", BRANCH, "%s"),
    "https://ghproxy.net/https://raw.githubusercontent.com/%s/%s/%s" % ("%s", BRANCH, "%s"),
    "https://cdn.jsdelivr.net/gh/%s@%s/%s" % ("%s", BRANCH, "%s"),
    "https://ghfast.top/https://raw.githubusercontent.com/%s/%s/%s" % ("%s", BRANCH, "%s"),
    "https://raw.githubusercontent.com/%s/%s/%s" % ("%s", BRANCH, "%s"),
]


def fetch(path: str, timeout: float = 600.0):
    """返回 (内容字节, 用的哪个源)。"""
    last = ""
    for i, tpl in enumerate(URL_TEMPLATES):
        url = tpl % (REPO, path)
        t = 25.0 if "raw.githubusercontent" in url else timeout   # 直连已知会超时，别耗太久
        try:
            with httpx.Client(timeout=t, headers=UA, follow_redirects=True) as c:
                r = c.get(url)
                if r.status_code == 200 and len(r.content) > 200:
                    tag = url.split("/")[2]
                    return r.content, tag
                last = "HTTP %s (%d 字节)" % (r.status_code, len(r.content))
        except Exception as e:
            last = "%s: %s" % (type(e).__name__, str(e)[:60])
    raise RuntimeError(last)


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    only = sys.argv[1:] if len(sys.argv) > 1 else None
    total = 0
    for repo_path, name in FILES:
        if only and name not in only:
            continue
        dst = os.path.join(OUT, name)
        if os.path.exists(dst) and os.path.getsize(dst) > 200:
            print("  跳过（已存在）%-34s %.1f MB" % (name, os.path.getsize(dst) / 1024 / 1024))
            total += os.path.getsize(dst)
            continue
        t0 = time.time()
        try:
            data, tag = fetch(repo_path)
        except Exception as e:
            print("  ✗ %-34s 失败：%s" % (name, e))
            continue
        with open(dst, "wb") as f:
            f.write(data)
        dt = time.time() - t0
        total += len(data)
        print("  ✓ %-34s %8.1f MB  %.1fs  (%.1f MB/s)  来自 %s"
              % (name, len(data) / 1024 / 1024, dt, len(data) / 1024 / 1024 / max(dt, 0.1), tag))
    print("\n合计 %.1f MB → %s" % (total / 1024 / 1024, OUT))


if __name__ == "__main__":
    main()
