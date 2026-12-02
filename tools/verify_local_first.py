# -*- coding: utf-8 -*-
"""验证灰眸确实优先走本地库：挑几个已在库里的条目来问，看是否跳过上游。"""
import asyncio
import logging
import os
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
os.chdir("/opt/qq-roleplay-bot")

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

import nonebot
nonebot.init()

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message
from nonebot.adapters.onebot.v11.event import Sender
from nonebot.exception import FinishedException

from core import gi_corpus
from plugins.roleplay import huimou

print("本地库：%s\n" % gi_corpus.stats())

# 看看库里有哪些条目可以做题目
import sqlite3
con = sqlite3.connect("file:%s?mode=ro" % gi_corpus.DB, uri=True)
names = [r[0] for r in con.execute(
    "select name from docs where type in ('Bwiki','书籍','角色','阅读物') and length(name)>=2 limit 12")]
con.close()
print("库里可用的题目素材（部分）：%s\n" % "、".join(names[:12]))


class FakeMatcher:
    def __init__(self):
        self.sent = []

    async def send(self, m):
        self.sent.append(m)

    async def finish(self, m=None):
        if m:
            self.sent.append(m)
        raise FinishedException


async def main():
    for name in names[:3]:
        q = "%s是什么？" % name
        print("=" * 66)
        print("问：%s" % q)
        # 直接调 collect_corpus 看是否命中
        hits = huimou.collect_corpus([name], 3)
        print("  本地库命中：%d 篇" % len(hits))
        for h in hits[:3]:
            print("     [%s] %s  %d 字" % (h["type"], h["path"][:52], len(h["content"])))
        if not hits:
            print("  （未命中，会走上游）")


asyncio.run(main())

print()
print("=" * 66)
print("完整链路：真跑一次 /灰眸（观察日志里是否出现「本地库命中…跳过上游检索」）")
print("=" * 66)


async def full():
    fm = FakeMatcher()
    saved = huimou.huimou_cmd
    huimou.huimou_cmd = fm
    ev = GroupMessageEvent(
        time=0, self_id=1, post_type="message", message_type="group", sub_type="normal",
        message_id=1, user_id=999, message=Message("x"), raw_message="", font=0,
        sender=Sender(user_id=999, nickname="测试员", card="测试员", role="member"),
        group_id=987654321,
    )
    try:
        await huimou._handle(None, ev, Message("%s是什么？" % names[0]))
    except FinishedException:
        pass
    finally:
        huimou.huimou_cmd = saved
    kinds = [(getattr(m, "type", None) or "text") for m in fm.sent]
    print("  发出 %d 条，类型 %s" % (len(fm.sent), kinds))
    for m in fm.sent:
        if (getattr(m, "type", None) or "text") == "text":
            print("  %s" % str(m)[:200])


asyncio.run(full())
