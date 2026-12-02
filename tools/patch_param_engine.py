# -*- coding: utf-8 -*-
"""为「德谬歌」（崩铁资料员）把灰眸那套引擎参数化。

只动三处，都不改灰眸的默认行为：
  1. huimou.plan(..., system=PLAN_SYSTEM)         —— 允许换判域提示词
  2. huimou.generate(..., persona=, persona_name=) —— 允许换人格
  3. huimou_render.build_html/render_png(..., brand=) —— 允许换卡片抬头
"""
from __future__ import annotations

import ast
import shutil
import sys
import time

H = "/opt/qq-roleplay-bot/plugins/roleplay/huimou.py"
R = "/opt/qq-roleplay-bot/core/huimou_render.py"
TS = time.strftime("%Y%m%d%H%M%S")
n = 0


def patch(path, pairs):
    global n
    src = open(path, encoding="utf-8").read()
    for old, new, tag in pairs:
        if new in src:
            print("  [skip] %s / %s 已打过" % (path.split('/')[-1], tag))
            continue
        if src.count(old) != 1:
            print("  [FAIL] %s / %s 锚点 %d 次" % (path.split('/')[-1], tag, src.count(old)))
            sys.exit(1)
        src = src.replace(old, new)
        n += 1
        print("  [ok]   %s / %s" % (path.split('/')[-1], tag))
    shutil.copy2(path, path + ".bak-%s" % TS)
    open(path, "w", encoding="utf-8").write(src)
    ast.parse(open(path, encoding="utf-8").read())


patch(H, [
    ('async def plan(question: str, sender: str, model: str) -> tuple[str, list[str]]:\n'
     '    """用便宜的小模型判断作品域并抽关键词。失败就退化成本地问句。"""\n'
     '    try:\n'
     '        data, _raw = await llm.chat_json(\n'
     '            PLAN_SYSTEM, question,',
     'async def plan(question: str, sender: str, model: str,\n'
     '               system: str = PLAN_SYSTEM) -> tuple[str, list[str]]:\n'
     '    """用便宜的小模型判断作品域并抽关键词。失败就退化成本地问句。\n\n'
     '    system 可替换 —— 「德谬歌」（崩铁）用自己那份判域提示词。\n'
     '    """\n'
     '    try:\n'
     '        data, _raw = await llm.chat_json(\n'
     '            system, question,',
     "plan 可换提示词"),

    ('async def generate(question: str, sender: str, history: list[dict], evidence: str,\n'
     '                   model: str, temperature: float, suffix: str) -> str:\n'
     '    return await llm.chat(\n'
     '        HUI_MOU_PERSONA, history, question,',
     'async def generate(question: str, sender: str, history: list[dict], evidence: str,\n'
     '                   model: str, temperature: float, suffix: str,\n'
     '                   persona: str = HUI_MOU_PERSONA, persona_name: str = "灰眸") -> str:\n'
     '    """persona / persona_name 可替换 —— 「德谬歌」（崩铁）走同一套引擎、换人格。"""\n'
     '    return await llm.chat(\n'
     '        persona, history, question,',
     "generate 可换人格"),

    ('        persona_name="灰眸",\n'
     '        user_name=sender,\n'
     '        extra_context=evidence,\n'
     '        system_suffix=suffix,\n'
     '    )',
     '        persona_name=persona_name,\n'
     '        user_name=sender,\n'
     '        extra_context=evidence,\n'
     '        system_suffix=suffix,\n'
     '    )',
     "persona_name 参数化"),
])

patch(R, [
    ('def build_html(question: str, answer: str, quotes: list[dict],\n'
     '               *, meta: str = "", footer: str = "") -> str:',
     'def build_html(question: str, answer: str, quotes: list[dict],\n'
     '               *, meta: str = "", footer: str = "",\n'
     '               brand: str = "灰眸 · AKASHA ARCHIVE") -> str:',
     "build_html 加 brand"),

    ('<div class="brand">灰眸 · AKASHA ARCHIVE</div>',
     '<div class="brand">{esc(brand)}</div>',
     "抬头用 brand"),

    ('async def render_png(question: str, answer: str, quotes: list[dict], *,\n'
     '                     meta: str = "", footer: str = "", width: int = WIDTH,\n'
     '                     scale: int = 2, timeout: float = 40.0) -> bytes | None:',
     'async def render_png(question: str, answer: str, quotes: list[dict], *,\n'
     '                     meta: str = "", footer: str = "", width: int = WIDTH,\n'
     '                     scale: int = 2, timeout: float = 40.0,\n'
     '                     brand: str = "灰眸 · AKASHA ARCHIVE") -> bytes | None:',
     "render_png 加 brand"),

    ('    html = build_html(question, answer, quotes, meta=meta, footer=footer or DEFAULT_FOOTER)',
     '    html = build_html(question, answer, quotes, meta=meta,\n'
     '                      footer=footer or DEFAULT_FOOTER, brand=brand)',
     "render_png 透传 brand"),
])

print("语法 OK" if n else "无需改动")
