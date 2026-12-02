# -*- coding: utf-8 -*-
"""清掉模型偶尔漏出来的 Markdown。

群里和卡片都是纯文本渲染，`## 结论` 会原样露成两个井号。
灰眸和德谬歌共用这个函数，所以在这里一次处理干净：
  · `## 标题` / `**标题**` 单独成行 → 换成【标题】
  · 行内 `**加粗**` → 去掉星号
  · 行内反引号 → 去掉
"""
from __future__ import annotations

import ast
import shutil
import sys
import time

P = "/opt/qq-roleplay-bot/plugins/roleplay/huimou.py"
src = open(P, encoding="utf-8").read()

OLD = '''    # 上游偶尔吐出一个已经坏掉的字符（U+FFFD）——编码层面那个字已经丢了，
    # 留着只会让群友看到「女皇��崛起」这样的黑方块，直接删掉更干净。
    t = t.replace("\\ufffd", "")'''

NEW = '''    # 上游偶尔吐出一个已经坏掉的字符（U+FFFD）——编码层面那个字已经丢了，
    # 留着只会让群友看到「女皇��崛起」这样的黑方块，直接删掉更干净。
    t = t.replace("\\ufffd", "")
    # 提示词里写了不许用 Markdown，模型还是会偶尔漏出来（实测德谬歌会写
    # 「## 结论」）。群里和卡片都是纯文本渲染，不处理就会原样露成两个井号。
    t = re.sub(r"(?m)^\\s{0,3}#{1,6}\\s+(.+?)\\s*#*\\s*$", r"【\\1】", t)
    t = re.sub(r"(?m)^\\s{0,3}\\*\\*(.+?)\\*\\*\\s*$", r"【\\1】", t)
    t = re.sub(r"\\*\\*(.+?)\\*\\*", r"\\1", t)
    t = t.replace("`", "")'''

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
print("  [ok]   clean_answer 清 Markdown；语法 OK")
