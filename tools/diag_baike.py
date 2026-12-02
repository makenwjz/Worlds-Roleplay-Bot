# -*- coding: utf-8 -*-
"""诊断：灰眸对百科库的真实取用链路（真跑模型，不桩）。"""
import asyncio
import logging
import os
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
os.chdir("/opt/qq-roleplay-bot")
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")

import nonebot

nonebot.init()

from plugins.roleplay import huimou  # noqa
from core import database, huimou_render  # noqa


async def one(q: str):
    print("=" * 78)
    print("问：", q)
    lite = (await database.get_setting("huimou_lite_model", "gcli-gemini-3.1-flash-lite-nothinking") or "").strip()
    main = (await database.get_setting("huimou_model", "") or "").strip()
    t = float(await database.get_setting("huimou_temperature", "0.3") or 0.3)
    max_docs = int(float(await database.get_setting("huimou_max_docs", "3") or 3))
    print("lite=%r main=%r max_docs=%d" % (lite, main, max_docs))

    world, kws = await huimou.plan(q, "测试员", lite)
    print("规划：world=%s keywords=%s" % (world, kws))

    docs = huimou.collect_corpus(kws, max_docs)
    print("本地库命中 %d 篇：" % len(docs))
    for d in docs:
        print("    [%s] %s  (%d 字)" % (d["name"][:34], d["path"][:80], len(d["content"])))

    ev = huimou.build_evidence(docs + [], [], upstream_ok=True)
    print("证据 %d 字" % len(ev))
    print("--- 证据开头 ---")
    print(ev[:900])
    print("--- 证据结尾 ---")
    print(ev[-300:])

    ans = await huimou.generate(q, "测试员", [], ev, main, t, huimou.OUTPUT_RULES)
    text = huimou.clean_answer(ans)
    print("--- 回答（%d 字）---" % len(text))
    print(text)

    cites = huimou.parse_citations(text)
    print("--- 解析到出处 %d 条 ---" % len(cites))
    for c in cites:
        print("    ", c[0], c[1])

    quotes = await huimou.build_quotes(text, docs + [], [], max_docs=3, max_lines=14)
    print("--- 切到原文块 %d 个 ---" % len(quotes))
    for qq in quotes:
        print("    ", qq["file"], qq["range_text"], "|", qq["lines"][:1])
    if quotes:
        html = huimou_render.build_html(q, text, quotes, meta="diag")
        import re as _re
        body = _re.sub(r"(?s)<style.*?</style>", "", html)
        # 只打印引文区
        i = body.find("原文")
        print("--- 卡片引文区 HTML ---")
        print(_re.sub(r"<[^>]+>", " ", body[i:i + 2500])[:1800] if i > 0 else body[:800])
    print()


async def main():
    qs = sys.argv[1:] or ["钟离是什么来历？"]
    for q in qs:
        await one(q)


asyncio.run(main())
