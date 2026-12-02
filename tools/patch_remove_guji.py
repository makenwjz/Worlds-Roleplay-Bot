# -*- coding: utf-8 -*-
"""古籍整体下线（用户 2026-09-26 指令：「把古籍全删了，我们不需要古籍」）。

灰眸只做米哈游作品的资料检索。guji 域从 akasha 的世界列表里去掉之后：
  · planner 即使输出 guji，plan() 也会因为不在 WORLDS 里而强制回落成 none
  · collect_akasha 再也不会拿 guji 去打上游
  · 缓存预热也不再预取古籍的 skill

顺带把 planner 的判域提示、示例命令里跟古籍有关的部分一起清掉。
"""
from __future__ import annotations

import ast
import shutil
import sys
import time

A = "/opt/qq-roleplay-bot/core/akasha.py"
H = "/opt/qq-roleplay-bot/plugins/roleplay/huimou.py"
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
            print("  [FAIL] %s / %s 锚点出现 %d 次" % (path.split('/')[-1], tag, src.count(old)))
            sys.exit(1)
        src = src.replace(old, new)
        n += 1
        print("  [ok]   %s / %s" % (path.split('/')[-1], tag))
    shutil.copy2(path, path + ".bak-%s" % TS)
    open(path, "w", encoding="utf-8").write(src)
    ast.parse(open(path, encoding="utf-8").read())


patch(A, [
    ('域（world）：gi 原神 / hsr 崩坏星穹铁道 / bh3 崩坏3 / guji 华夏古籍',
     '域（world）：gi 原神 / hsr 崩坏星穹铁道 / bh3 崩坏3',
     "docstring"),
    ('WORLDS = ("gi", "hsr", "bh3", "guji")\n'
     'WORLD_NAMES = {"gi": "原神", "hsr": "崩坏：星穹铁道", "bh3": "崩坏3", "guji": "华夏古籍"}',
     '# 只留米哈游作品。古籍（guji）已整体下线：灰眸不做古籍检索 ——\n'
     '# 而且正是它把「白沙皇」匹配成了明代陈献章的《白沙语录》。\n'
     'WORLDS = ("gi", "hsr", "bh3")\n'
     'WORLD_NAMES = {"gi": "原神", "hsr": "崩坏：星穹铁道", "bh3": "崩坏3"}',
     "WORLDS"),
])

patch(H, [
    ('- bh3  崩坏3\n'
     '- guji 华夏古籍（古代典籍、书名、古代人物）\n'
     '- none 上述都不属于（例如绝区零，或与游戏剧情无关的闲聊）',
     '- bh3  崩坏3\n'
     '- none 上述都不属于（例如绝区零、华夏古籍，或与游戏剧情无关的闲聊）\n'
     '  ⚠️「古籍」不是可选项：本系统不检索古籍，古书名、古代人物一律判 none。',
     "PLAN_SYSTEM 域列表"),
    ('- **判域时别被字面骗**：人名、地名、组织名、事件名先当成是游戏作品里的专名。\n'
     '  例子：「白沙皇」是《原神》至冬的初代冰神，属 gi —— 不要因为有「白沙」二字\n'
     '  就判成 guji（古籍里那本《白沙语录》是明代陈献章的书，跟游戏无关）。\n'
     '  拿不准时优先 gi / none，不要往 guji 上靠。"""',
     '- **判域时别被字面骗**：人名、地名、组织名、事件名先当成是游戏作品里的专名。\n'
     '  例子：「白沙皇」是《原神》至冬的初代冰神，属 gi。\n'
     '  拿不准时优先 gi，其次 none。"""',
     "PLAN_SYSTEM 判域提醒"),
    ('PLAN_SCHEMA = """world: 字符串，取值 gi / hsr / bh3 / guji / none',
     'PLAN_SCHEMA = """world: 字符串，取值 gi / hsr / bh3 / none',
     "PLAN_SCHEMA"),
    ('    "　　/灰眸 《论语》里收录了哪些篇章\\n"',
     '    "　　/灰眸 芙宁娜的真实身份是什么\\n"',
     "USAGE 示例"),
    ('    # 实测（2026-09-26 「白沙皇」）：planner 判成 guji（古籍里真有《白沙语录》），',
     '    # 实测（2026-09-26 「白沙皇」）：planner 判成古籍（《白沙语录》），',
     "注释"),
])

if not n:
    print("无需改动")
else:
    print("语法 OK")
