# -*- coding: utf-8 -*-
"""灰眸引用质量三改：
1) 证据正文加行号 —— 模型不擅长数行，加了它才能把「第X行」写准，
   否则切出来的原文块是错的，等于贴假证据。
2) _find_doc 先精确匹配再后缀匹配 —— 否则列表里靠前的文档会因为后缀
   碰巧相同而抢先命中，把出处挂错。
3) 提示词里说明行号怎么用。
"""
from __future__ import annotations

import ast
import shutil
import sys
import time

P = "/opt/qq-roleplay-bot/plugins/roleplay/huimou.py"
src = open(P, encoding="utf-8").read()
n0 = 0

# ── 1. 加 _numbered + 证据正文带行号 ────────────────────────────
OLD_BE = '''def build_evidence(ak_docs: list[dict], local_docs: list[dict], *, upstream_ok: bool) -> str:
    lines = ["[本次检索到的资料]", ""]'''
NEW_BE = '''def _numbered(text: str) -> str:
    """给正文每行左边加行号。

    模型不会数行。原先把正文裸着塞进去，它只能猜「第X行」，
    结果 build_quotes 按猜的行号切出来的原文块是错的 —— 那等于贴假证据。
    行号直接印在正文里，它就只需要照抄。
    """
    ls = (text or "").split("\\n")
    w = len(str(len(ls)))
    return "\\n".join("%*d| %s" % (w, i, ln) for i, ln in enumerate(ls, 1))


def build_evidence(ak_docs: list[dict], local_docs: list[dict], *, upstream_ok: bool) -> str:
    lines = ["[本次检索到的资料]", ""]'''
if NEW_BE in src:
    print("  [skip] _numbered 已存在")
elif src.count(OLD_BE) == 1:
    src = src.replace(OLD_BE, NEW_BE)
    n0 += 1
    print("  [ok]   _numbered 已加")
else:
    print("  [FAIL] build_evidence 锚点 %d 次" % src.count(OLD_BE))
    sys.exit(1)

OLD_A = '''        lines.append(d.get("content") or "")
        lines.append("")
    for j, d in enumerate(local_docs, 1):'''
NEW_A = '''        lines.append(_numbered(d.get("content") or ""))
        lines.append("")
    for j, d in enumerate(local_docs, 1):'''
if src.count(OLD_A) == 1:
    src = src.replace(OLD_A, NEW_A)
    n0 += 1
    print("  [ok]   资料正文带行号")
else:
    print("  [FAIL] 资料正文锚点 %d 次" % src.count(OLD_A))
    sys.exit(1)

OLD_B = '''        lines.append(d.get("content") or "")
        lines.append("")
    if not upstream_ok:'''
NEW_B = '''        lines.append(_numbered(d.get("content") or ""))
        lines.append("")
    if not upstream_ok:'''
if src.count(OLD_B) == 1:
    src = src.replace(OLD_B, NEW_B)
    n0 += 1
    print("  [ok]   本地资料正文带行号")
else:
    print("  [FAIL] 本地资料锚点 %d 次" % src.count(OLD_B))
    sys.exit(1)

# ── 2. _find_doc 两段式匹配 ────────────────────────────────────
OLD_F = '''    base = name.split("/")[-1]
    for d in ak_docs:
        p = str(d.get("path") or "")
        if p == name or p.endswith(name) or (d.get("file") or "") == base:
            return d, "akasha"'''
NEW_F = '''    base = name.split("/")[-1]
    # 先精确：path 全等或 file 全等
    for d in ak_docs:
        p = str(d.get("path") or "")
        if p == name or (d.get("file") or "") == base:
            return d, "akasha"
    # 再退到后缀匹配（模型常省略目录）
    for d in ak_docs:
        p = str(d.get("path") or "")
        if p.endswith(name):
            return d, "akasha"'''
if src.count(OLD_F) == 1:
    src = src.replace(OLD_F, NEW_F)
    n0 += 1
    print("  [ok]   _find_doc 两段式匹配")
else:
    print("  [FAIL] _find_doc 锚点 %d 次" % src.count(OLD_F))
    sys.exit(1)

# ── 3. 提示词说明行号 ──────────────────────────────────────────
OLD_R = '''- 出处统一写成「（出处：文件名 第X行）」，写清文件名和行号。'''
NEW_R = '''- 出处统一写成「（出处：文件名 第X行）」，写清文件名和行号。
- 资料正文**每行左边已经印好了行号**（形如「12| 正文」）。引用时照抄那个行号，
  不要自己数行 —— 数错会导致贴出来的原文和你的结论对不上。'''
if NEW_R in src:
    print("  [skip] 提示词已说明行号")
elif src.count(OLD_R) == 1:
    src = src.replace(OLD_R, NEW_R)
    n0 += 1
    print("  [ok]   提示词已说明行号")
else:
    print("  [FAIL] 提示词锚点 %d 次" % src.count(OLD_R))
    sys.exit(1)

if not n0:
    sys.exit(0)
shutil.copy2(P, P + ".bak-%s" % time.strftime("%Y%m%d%H%M%S"))
open(P, "w", encoding="utf-8").write(src)
ast.parse(open(P, encoding="utf-8").read())
print("语法 OK")
