# -*- coding: utf-8 -*-
"""排查 NPC/章节/文档 产出过少（0/1/12）的原因。"""
import io
import json
import os

import ijson

D = "/opt/qq-roleplay-bot/data/gi_assets_670"
T = json.load(io.open(os.path.join(D, "TextMap_MediumCHS.json"), encoding="utf-8"))


def first(fn, n=2):
    p = os.path.join(D, fn)
    out = []
    with io.open(p, "rb") as f:
        for i, e in enumerate(ijson.items(f, "item")):
            out.append(e)
            if i + 1 >= n:
                break
    return out


for fn, keys in (("NpcExcelConfigData.json", ("nameTextMapHash", "textHash", "id")),
                 ("ChapterExcelConfigData.json", ("chapterTitleTextMapHash", "chapterNumTextMapHash", "id")),
                 ("DocumentExcelConfigData.json", ("titleTextMapHash", "id"))):
    print("=" * 74)
    print(fn)
    print("=" * 74)
    for e in first(fn, 2):
        print("  条目字段：")
        for k, v in e.items():
            s = str(v)[:60]
            extra = ""
            if isinstance(v, int) and v > 10000:
                t = T.get(str(v))
                if t:
                    extra = "   → TextMap: %r" % t[:40]
            print("     %-32s %-42s%s" % (k, s, extra))
        print()
