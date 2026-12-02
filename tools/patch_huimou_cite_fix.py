# -*- coding: utf-8 -*-
"""修出处的解析：文件名里带全角括号时会被截断，行号整段丢掉。

现象：本地《日月全事》的文档名形如「（四）钟离斩魔.md」，模型也照实引用了
      （出处：（四）钟离斩魔.md 第26行、第33行）
旧正则 `[（(]\\s*出处[：:]\\s*([^）)]+)[）)]` 里的 `[^）)]+` 遇到第一个「）」就停，
于是 group(1) 被截成「（四」，行号和文件名全丢 —— build_quotes 拿不到行号、
_find_doc 也对不上，结果出了图却没有一个原文块。
"""
from __future__ import annotations

import ast
import shutil
import sys
import time

P = "/opt/qq-roleplay-bot/plugins/roleplay/huimou.py"

OLD = '''_CITE_RE = re.compile(r"[（(]\\s*出处[：:]\\s*([^）)]+)[）)]")
_MD_RE = re.compile(r"([^\\s（）()；;，,]+\\.md)")'''

NEW = '''# ⚠️ 收尾括号不能用「[^）)]+」硬切：本地《日月全事》的文档名自带全角括号
# （（一）（二）（四）…）。旧写法遇到「（出处：（四）钟离斩魔.md 第26行）」
# 会把文件名截成「（四」，行号整段丢掉 → 出图永远切不到原文。
# 改成：从「出处：」往后扫，取**第一个让内容看起来像出处的右括号**。
_CITE_START_RE = re.compile(r"[（(]\\s*出处[：:]")
# 旧正则留着只为兼容外部引用，parse_citations 已不再用它
_CITE_RE = re.compile(r"[（(]\\s*出处[：:]\\s*([^）)]+)[）)]")
_MD_RE = re.compile(r"([^\\s；;，,]+?\\.md)")


def _cite_bodies(text: str) -> list[str]:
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

OLD2 = '''    out = []
    for m in _CITE_RE.finditer(answer or ""):
        for part in re.split(r"[；;]", m.group(1)):'''
NEW2 = '''    out = []
    for seg in _cite_bodies(answer):
        for part in re.split(r"[；;]", seg):'''

src = open(P, encoding="utf-8").read()
changed = 0
for old, new, tag in ((OLD, NEW, "cite-split"), (OLD2, NEW2, "parse-citations")):
    if new.split("\n")[0] in src and tag == "cite-split":
        print("  [skip] %s 已打过" % tag)
        continue
    if src.count(old) != 1:
        print("  [FAIL] %s 锚点出现 %d 次" % (tag, src.count(old)))
        sys.exit(1)
    src = src.replace(old, new)
    changed += 1
    print("  [ok]   %s 已打" % tag)

if not changed:
    sys.exit(0)

shutil.copy2(P, P + ".bak-%s" % time.strftime("%Y%m%d%H%M%S"))
open(P, "w", encoding="utf-8").write(src)
ast.parse(open(P, encoding="utf-8").read())
print("语法 OK")
