# -*- coding: utf-8 -*-
"""下载「同一版本（6.7.0）」的整套官方数据，并验证表↔TextMap 的命中率。

之前失败的原因：仓库里各文件版本不一致（TextMap 7.1.0、DialogExcel 6.7.0），
而 7.x 的 Excel 还被混淆过。提交 82e74382e778 是 6.7.0，TextMap/Avatar/Dialog 都在这一版上。
"""
from __future__ import annotations

import io
import json
import os
import sys
import time

import httpx
import ijson

REF = "82e74382e778"          # CNRELWin6.7.0 一致版本
REPO = "DimbreathBot/AnimeGameData"
OUT = "/opt/qq-roleplay-bot/data/gi_assets_670"
UA = {"User-Agent": "gi-corpus-archive/1.0"}
TPL = [
    "https://gh-proxy.com/https://raw.githubusercontent.com/%s/%s/%s",
    "https://ghproxy.net/https://raw.githubusercontent.com/%s/%s/%s",
    "https://cdn.jsdelivr.net/gh/%s@%s/%s",
]

FILES = [
    "TextMap/TextMapCHS.json",
    "TextMap/TextMap_MediumCHS.json",
    "ExcelBinOutput/AvatarExcelConfigData.json",
    "ExcelBinOutput/FettersExcelConfigData.json",
    "ExcelBinOutput/FetterStoryExcelConfigData.json",
    "ExcelBinOutput/WeaponExcelConfigData.json",
    "ExcelBinOutput/ReliquaryExcelConfigData.json",
    "ExcelBinOutput/MaterialExcelConfigData.json",
    "ExcelBinOutput/QuestExcelConfigData.json",
    "ExcelBinOutput/ChapterExcelConfigData.json",
    "ExcelBinOutput/NpcExcelConfigData.json",
    "ExcelBinOutput/DocumentExcelConfigData.json",
]


def get(path):
    for tpl in TPL:
        url = tpl % (REPO, REF, path)
        try:
            with httpx.Client(timeout=300, headers=UA, follow_redirects=True) as c:
                r = c.get(url)
            if r.status_code == 200 and len(r.content) > 500:
                return r.content
        except Exception:
            pass
    return None


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    for p in FILES:
        name = os.path.basename(p)
        dst = os.path.join(OUT, name)
        if os.path.exists(dst) and os.path.getsize(dst) > 500:
            print("  跳过  %-40s %7.2f MB" % (name, os.path.getsize(dst) / 1024 / 1024))
            continue
        t0 = time.time()
        data = get(p)
        if data is None:
            print("  ✗     %-40s 取不到" % name)
            continue
        open(dst, "wb").write(data)
        print("  ✓     %-40s %7.2f MB  %.1fs" % (name, len(data) / 1024 / 1024, time.time() - t0))

    # ── 验证命中率 ──
    tm = json.load(io.open(os.path.join(OUT, "TextMapCHS.json"), encoding="utf-8"))
    KEYS = set(tm.keys())
    print("\n══ 6.7.0 一致版本的命中率（TextMap %s 条）══" % format(len(KEYS), ","))
    TESTS = [
        ("AvatarExcelConfigData.json", ["nameTextMapHash", "descTextMapHash"]),
        ("FettersExcelConfigData.json", ["voiceTitleTextMapHash", "voiceFileTextTextMapHash"]),
        ("WeaponExcelConfigData.json", ["nameTextMapHash", "descTextMapHash"]),
        ("ReliquaryExcelConfigData.json", ["nameTextMapHash"]),
        ("MaterialExcelConfigData.json", ["nameTextMapHash", "descTextMapHash"]),
        ("NpcExcelConfigData.json", ["nameTextMapHash"]),
        ("ChapterExcelConfigData.json", ["chapterTitleTextMapHash"]),
        ("DocumentExcelConfigData.json", ["titleTextMapHash"]),
    ]
    for fn, fields in TESTS:
        p = os.path.join(OUT, fn)
        if not os.path.exists(p):
            continue
        stats = {f: [0, 0] for f in fields}
        n = 0
        with io.open(p, "rb") as fh:
            for e in ijson.items(fh, "item"):
                n += 1
                if n > 400:
                    break
                for f in fields:
                    h = e.get(f)
                    if h in (None, 0, ""):
                        continue
                    (stats[f][0] if str(h) in KEYS else stats[f][1]).__class__  # noop
                    if str(h) in KEYS:
                        stats[f][0] += 1
                    else:
                        stats[f][1] += 1
        for f in fields:
            ok_n, bad_n = stats[f]
            tot = ok_n + bad_n
            rate = (100.0 * ok_n / tot) if tot else 0
            print("   %-38s %-30s %5.1f%%  %s" % (fn, f, rate, "★" if rate > 60 else ""))

    # 对话表单独测（89MB，流式）
    pd = os.path.join(OUT, "DialogExcelConfigData.json")
    if not os.path.exists(pd):
        pd = "/opt/qq-roleplay-bot/data/gi_assets/DialogExcelConfigData.json"
    if os.path.exists(pd):
        ok_n = bad_n = n = 0
        with io.open(pd, "rb") as fh:
            for e in ijson.items(fh, "item"):
                n += 1
                if n > 3000:
                    break
                h = e.get("talkContentTextMapHash")
                if h in (None, 0):
                    continue
                if str(h) in KEYS:
                    ok_n += 1
                else:
                    bad_n += 1
        print("   %-38s %-30s %5.1f%%" % ("DialogExcelConfigData.json", "talkContentTextMapHash",
                                          100.0 * ok_n / max(1, ok_n + bad_n)))


if __name__ == "__main__":
    main()
