# -*- coding: utf-8 -*-
"""char_info.py —— 查这几个角色在官方源里的基础信息，用来决定进哪个角色库。

不调 LLM，只取 detail / fetter。
"""
from __future__ import annotations

import asyncio
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
from franchise.sources import SOURCES  # noqa: E402

TARGETS = [("genshin", "沃雅妮莎"), ("genshin", "薇斯纳"), ("hsr", "真珠"), ("zzz", "洛克茜")]


async def main() -> None:
    cache = {}
    for franchise, name in TARGETS:
        src = SOURCES[franchise]
        if franchise not in cache:
            cache[franchise] = await src.list_characters()
        c = src.find_character(cache[franchise], name)
        print("=" * 70)
        if not c:
            print("%s / %s → 源里找不到" % (franchise, name))
            continue
        d = await src.get_detail(c["id"])
        f = await src.get_fetter(c["id"])
        print("%s / %s  id=%s" % (franchise, name, c["id"]))
        print("  element   :", d.get("element"))
        print("  region    :", d.get("region"))
        ft = d.get("fetter") or {}
        print("  fetter.native :", ft.get("native"))
        print("  fetter.title  :", ft.get("title"))
        print("  官方简介  :", (ft.get("detail") or "")[:150])
        print("  故事段数  :", len(f.get("story") or {}), " 语音条数:", len(f.get("quotes") or {}))
        st = list((f.get("story") or {}).values())[:2]
        for s in st:
            if isinstance(s, dict):
                print("     【%s】%s…" % (s.get("title", ""), (s.get("text") or "")[:90].replace("\n", " ")))
        qs = list((f.get("quotes") or {}).values())[:3]
        for q in qs:
            if isinstance(q, dict):
                print("     语音[%s] %s" % (q.get("title", ""), (q.get("text") or "")[:70].replace("\n", " ")))


if __name__ == "__main__":
    asyncio.run(main())
