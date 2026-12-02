# -*- coding: utf-8 -*-
"""再加一道闸：上游返回的东西如果正文里一个关键词都没有，就判为未命中。

实测（2026-09-26 麦卡恩 /灰眸 白沙皇）：
  planner 判成 guji → 上游古籍库做**子串**匹配 → 返回
  《白沙语录》《陈白沙集》（明·陈献章）《沙州记》。
  这三本书被 akasha.read 读回来当「资料」，而《白沙语录》第 5 行就是
  `author: '[明]陈献章'` —— 模型一开篇就看到「明·陈献章」，
  于是把「白沙皇」答成了明代陈献章。

上游是子串匹配，这种同字不同义的垃圾还会再来。加一道闸：
读回来的正文里只要**一个关键词都没出现**，就整批丢掉，让模型老老实实说「没查到」。
"""
from __future__ import annotations

import ast
import shutil
import sys
import time

P = "/opt/qq-roleplay-bot/plugins/roleplay/huimou.py"
src = open(P, encoding="utf-8").read()

OLD = '''        # 顺手落进本地库：用真实使用量慢慢积累，减少以后对上游的重复请求
        if world == "gi" and doc.get("content"):
            try:
                gi_corpus.store(doc.get("path") or d.get("hash"), doc["content"],
                                name=d.get("file") or "", type_=(d.get("tags") or {}).get("来源") or "",
                                category=(d.get("tags") or {}).get("文件目录") or "",
                                path_hash=d.get("hash") or "")
            except Exception as e:
                logger.debug("[灰眸] 本地缓存失败：%s", e)
    return picked, ok'''

NEW = '''        # 顺手落进本地库：用真实使用量慢慢积累，减少以后对上游的重复请求
        if world == "gi" and doc.get("content"):
            try:
                gi_corpus.store(doc.get("path") or d.get("hash"), doc["content"],
                                name=d.get("file") or "", type_=(d.get("tags") or {}).get("来源") or "",
                                category=(d.get("tags") or {}).get("文件目录") or "",
                                path_hash=d.get("hash") or "")
            except Exception as e:
                logger.debug("[灰眸] 本地缓存失败：%s", e)

    # 上游是**子串匹配**，同字不同义的垃圾很常见：问「白沙皇」，古籍库会返回
    # 《白沙语录》《陈白沙集》（明·陈献章）。那种资料喂进去只会得到一篇错答案。
    # 所以：读回来的正文里一个关键词都没出现，就整批判为未命中 —— 宁可让模型
    # 直接说「没查到」，也不要让它拿着无关资料硬答。
    hit = False
    for kw in keywords or []:
        if kw and any(kw in (d.get("content") or "") for d in picked):
            hit = True
            break
    if picked and not hit:
        logger.info("[灰眸] 上游返回 %d 篇，正文里却没有任何关键词 → 判为未命中，丢弃"
                    % len(picked))
        return [], True

    return picked, ok'''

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
print("  [ok]   上游未命中判定已加；语法 OK")
