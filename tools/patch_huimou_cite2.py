# -*- coding: utf-8 -*-
"""出处解析再修一处：一条出处里用分号并列多篇文档时，后面那篇带着「（五）」
这种成对括号，会被当成收尾括号，前一篇的文件名把后半段吞掉。

改法：扫描时维护括号深度，深度归零的那个右括号才算收尾；
仍找不到就退回「第一个让内容看起来像出处的右括号」。
"""
from __future__ import annotations

import ast
import shutil
import sys
import time

P = "/opt/qq-roleplay-bot/plugins/roleplay/huimou.py"

OLD = '''def _cite_bodies(text: str) -> list[str]:
    """把答案里每处「（出处：……）」的正文切出来（能容忍文件名里的括号）。"""
    out: list[str] = []
    for m in _CITE_START_RE.finditer(text or ""):
        start = m.end()
        window = text[start:start + 400]
        for cm in re.finditer(r"[）)]", window):
            body = window[:cm.start()]
            if ".md" in body or re.search(r"\\d+\\s*行", body):
                out.append(body.strip())
                break
    return out'''

NEW = '''def _looks_like_cite(body: str) -> bool:
    return (".md" in body) or bool(re.search(r"\\d+\\s*行", body))


def _cite_bodies(text: str) -> list[str]:
    """把答案里每处「（出处：……）」的正文切出来。

    收尾括号要按**括号深度**找：一条出处里常用分号并列多篇文档，
    后面那篇的文件名本身带成对括号（（五）愚人众.md），
    简单「遇到第一个右括号就收」会把前一篇的文件名连后半段一起吞掉。
    """
    out: list[str] = []
    for m in _CITE_START_RE.finditer(text or ""):
        start = m.end()
        window = text[start:start + 400]
        depth = 0
        body = None
        for i, ch in enumerate(window):
            if ch in "（(":
                depth += 1
            elif ch in "）)":
                if depth == 0 and _looks_like_cite(window[:i]):
                    body = window[:i]
                    break
                depth = max(0, depth - 1)
        if body is None:                      # 括号不成对时退一步
            for cm in re.finditer(r"[）)]", window):
                if _looks_like_cite(window[:cm.start()]):
                    body = window[:cm.start()]
                    break
        if body is not None:
            out.append(body.strip())
    return out'''

src = open(P, encoding="utf-8").read()
if NEW in src:
    print("  [skip] 已打过")
    sys.exit(0)
if src.count(OLD) != 1:
    print("  [FAIL] 锚点 %d 次" % src.count(OLD))
    sys.exit(1)
src = src.replace(OLD, NEW)
shutil.copy2(P, P + ".bak-%s" % time.strftime("%Y%m%d%H%M%S"))
open(P, "w", encoding="utf-8").write(src)
ast.parse(open(P, encoding="utf-8").read())
print("  [ok]   _cite_bodies 改为括号深度配对；语法 OK")
