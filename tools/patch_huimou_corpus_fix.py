# -*- coding: utf-8 -*-
"""灰眸：修两处「本地百科库」的接线。

1) build_evidence 没收到 corpus_docs —— 本地库命中时 ak_docs 被置空，
   结果本地库内容根本没进提示词，模型只能凭记忆答，出图也永远切不到原文。
2) 本地库只有原神。world 判成 none 时也查一次，别让域判错把资料白丢了。
"""
from __future__ import annotations

import os
import shutil
import sys
import time

P = "/opt/qq-roleplay-bot/plugins/roleplay/huimou.py"

OLD1 = '    corpus_docs = collect_corpus(keywords, max_docs) if (use_corpus and world == "gi") else []'
NEW1 = ('    # 本地库是原神专用的（《日月全事》百科）：world 判成 none 时也查一次，\n'
        '    # 判错域不该让本地资料白白丢掉。\n'
        '    corpus_docs = collect_corpus(keywords, max_docs) if (use_corpus and world in ("gi", "none")) else []')

OLD2 = '    evidence = build_evidence(ak_docs, local_docs, upstream_ok=upstream_ok)'
NEW2 = ('    # 必须把 corpus_docs 一起传进去！本地库命中时 ak_docs 是空列表，\n'
        '    # 只传 ak_docs 等于本地库的内容压根没进提示词（模型只能凭记忆答，出图也切不到原文）。\n'
        '    evidence = build_evidence(corpus_docs + ak_docs, local_docs, upstream_ok=upstream_ok)')

src = open(P, encoding="utf-8").read()
changed = 0
for old, new, tag in ((OLD1, NEW1, "world-gate"), (OLD2, NEW2, "evidence")):
    if new.split("\n")[-1].strip() and new.split("\n")[-1] in src:
        print("  [skip] %s 已打过" % tag)
        continue
    if src.count(old) != 1:
        print("  [FAIL] %s 锚点出现 %d 次，不敢改" % (tag, src.count(old)))
        sys.exit(1)
    src = src.replace(old, new)
    changed += 1
    print("  [ok]   %s 已打" % tag)

if not changed:
    print("无需改动")
    sys.exit(0)

shutil.copy2(P, P + ".bak-%s" % time.strftime("%Y%m%d%H%M%S"))
open(P, "w", encoding="utf-8").write(src)

# 语法自检（语法过不代表语义对，但至少别写出跑不起来的东西）
import ast
ast.parse(open(P, encoding="utf-8").read())
print("语法 OK")

for probe in ('world in ("gi", "none")', "build_evidence(corpus_docs + ak_docs"):
    print("  核对：", probe, "→", probe in open(P, encoding="utf-8").read())
