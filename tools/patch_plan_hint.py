# -*- coding: utf-8 -*-
"""planner 提示词补一条：别被字面骗（「白沙皇」被打成古籍）。

本地百科库现在不怕判错域了（命中就直接纠正），但判错仍会白白跑去查一遍古籍库，
而且一旦本地没命中，上游给回来的就是《白沙语录》那类完全无关的东西。所以顺手把
规划器提示词也说清楚。
"""
from __future__ import annotations

import ast
import shutil
import sys
import time

P = "/opt/qq-roleplay-bot/plugins/roleplay/huimou.py"
src = open(P, encoding="utf-8").read()

OLD = '''- 如果问的是关系或对比，用两个核心实体名各作为关键词。"""'''
NEW = '''- 如果问的是关系或对比，用两个核心实体名各作为关键词。
- **判域时别被字面骗**：人名、地名、组织名、事件名先当成是游戏作品里的专名。
  例子：「白沙皇」是《原神》至冬的初代冰神，属 gi —— 不要因为有「白沙」二字
  就判成 guji（古籍里那本《白沙语录》是明代陈献章的书，跟游戏无关）。
  拿不准时优先 gi / none，不要往 guji 上靠。"""'''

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
print("  [ok]   PLAN_SYSTEM 补了判域提醒；语法 OK")
