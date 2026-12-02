# -*- coding: utf-8 -*-
"""清掉替换字符（U+FFFD）。

真跑时看到过「愚人众��崛起」——上游模型偶尔会吐出一个已经坏掉的字符。
编码层面那个字已经丢了，留着只会让群友看到两个黑方块，直接删掉更干净。
"""
from __future__ import annotations

import ast
import shutil
import sys
import time

P = "/opt/qq-roleplay-bot/plugins/roleplay/huimou.py"
src = open(P, encoding="utf-8").read()

OLD = '''    t = _CHARCOUNT_RE.sub("", t)                   # 模型自报字数的痕迹
    t = re.sub(r"\\n{3,}", "\\n\\n", t)               # 压缩过多空行'''
NEW = '''    t = _CHARCOUNT_RE.sub("", t)                   # 模型自报字数的痕迹
    # 上游偶尔吐出一个已经坏掉的字符（U+FFFD）——编码层面那个字已经丢了，
    # 留着只会让群友看到「女皇��崛起」这样的黑方块，直接删掉更干净。
    t = t.replace("\\ufffd", "")
    t = re.sub(r"\\n{3,}", "\\n\\n", t)               # 压缩过多空行'''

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
print("  [ok]   clean_answer 清 U+FFFD；语法 OK")
