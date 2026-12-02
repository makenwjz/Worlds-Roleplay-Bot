# -*- coding: utf-8 -*-
"""补齐 7.1.0 版本的其余官方资产：书籍原文(Readable/CHS)、过场字幕(Subtitle/CHS)、成就表等。"""
from __future__ import annotations

import io
import os
import tarfile
import time

import httpx

REF = "9587d1afbd9a"                # CNRELWin7.1.0
REPO = "DimbreathBot/AnimeGameData"
API = "https://api.github.com"
UA = {"User-Agent": "gi-corpus-archive/1.0"}
GH = {"User-Agent": "gi-corpus-machine/1.0", "Accept": "application/vnd.github+json"}
RAW = [
    "https://gh-proxy.com/https://raw.githubusercontent.com/%s/%s/%s",
    "https://ghproxy.net/https://raw.githubusercontent.com/%s/%s/%s",
]

DATA = "/opt/qq-roleplay-bot/data"


def raw(path):
    for tpl in RAW:
        try:
            with httpx.Client(timeout=120, headers=UA, follow_redirects=True) as c:
                r = c.get(tpl % (REPO, REF, path))
            if r.status_code == 200 and len(r.content) > 20:
                return r.content
        except Exception:
            pass
    return None


def ls(path):
    r = httpx.get("%s/repos/%s/contents/%s" % (API, REPO, path),
                  params={"ref": REF, "per_page": 1000}, headers=GH, timeout=60)
    if r.status_code != 200:
        print("   列表失败 HTTP %s" % r.status_code)
        return []
    items = r.json()
    return [x for x in items if x.get("type") == "file"]


def grab_dir(repo_path, out_dir, exts=(".txt",)):
    os.makedirs(out_dir, exist_ok=True)
    items = [x for x in ls(repo_path) if x["name"].endswith(exts)]
    have = set(os.listdir(out_dir))
    need = [x["name"] for x in items if x["name"] not in have]
    print("   %s：目录 %d 个文件，已有 %d，需下载 %d"
          % (repo_path, len(items), len(have), len(need)))
    ok = fail = 0
    t0 = time.time()
    with httpx.Client(timeout=60, headers=UA, follow_redirects=True) as c:
        for i, name in enumerate(need, 1):
            done = False
            for tpl in RAW:
                try:
                    r = c.get(tpl % (REPO, REF, repo_path + "/" + name))
                    if r.status_code == 200 and len(r.content) > 10:
                        open(os.path.join(out_dir, name), "wb").write(r.content)
                        ok += 1
                        done = True
                        break
                except Exception:
                    pass
            if not done:
                fail += 1
            if i % 150 == 0:
                print("      进度 %d/%d  %.0fs" % (i, len(need), time.time() - t0))
    total = sum(os.path.getsize(os.path.join(out_dir, f)) for f in os.listdir(out_dir))
    print("      完成 成功 %d 失败 %d，共 %d 个 / %.2f MB，用时 %.0fs"
          % (ok, fail, len(os.listdir(out_dir)), total / 1024 / 1024, time.time() - t0))


print("══ 1. 官方书籍原文 7.1.0（Readable/CHS）══")
grab_dir("Readable/CHS", os.path.join(DATA, "gi_readable_chs_710"))

print("\n══ 2. 过场字幕 7.1.0（Subtitle/CHS）══")
grab_dir("Subtitle/CHS", os.path.join(DATA, "gi_subtitle_chs_710"), exts=(".srt",))

print("\n══ 3. 补下表（成就等）══")
for rel in ("ExcelBinOutput/AchievementExcelConfigData.json",
            "ExcelBinOutput/TutorialExcelConfigData.json",
            "ExcelBinOutput/LoadingTipsExcelConfigData.json",
            "ExcelBinOutput/QuestExcelConfigData.json",
            "ExcelBinOutput/AvatarExcelConfigData.json",
            "ExcelBinOutput/WeaponExcelConfigData.json",
            "ExcelBinOutput/ReliquaryExcelConfigData.json",
            "ExcelBinOutput/MaterialExcelConfigData.json",
            "ExcelBinOutput/NpcExcelConfigData.json",
            "ExcelBinOutput/ChapterExcelConfigData.json",
            "ExcelBinOutput/DocumentExcelConfigData.json",
            "ExcelBinOutput/FettersExcelConfigData.json",
            "ExcelBinOutput/FetterStoryExcelConfigData.json"):
    name = os.path.basename(rel)
    dst = os.path.join(DATA, "gi_assets", name)
    if os.path.exists(dst) and os.path.getsize(dst) > 1000:
        print("   跳过 %-40s %.2f MB" % (name, os.path.getsize(dst) / 1024 / 1024))
        continue
    data = raw(rel)
    if data:
        open(dst, "wb").write(data)
        print("   ✓ %-40s %.2f MB" % (name, len(data) / 1024 / 1024))
    else:
        print("   ✗ %-40s 取不到" % name)
