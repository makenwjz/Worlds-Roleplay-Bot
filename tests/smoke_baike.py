# -*- coding: utf-8 -*-
"""灰眸真跑：走 _handle 全链路，并把模型正文、解析到的出处、切到的原文块都打出来。"""
import asyncio
import os
import sys
import time

sys.path.insert(0, "/opt/qq-roleplay-bot")
os.chdir("/opt/qq-roleplay-bot")
import nonebot

nonebot.init()

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message
from nonebot.adapters.onebot.v11.event import Sender
from nonebot.exception import FinishedException

from plugins.roleplay import huimou
from core import huimou_render

_real = huimou_render.render_png


async def cap(question, answer, quotes, **kw):
    print("   ── 模型正文（%d 字）──" % len(answer))
    print(answer)
    print("   ── 解析到的出处 ──")
    for c in huimou.parse_citations(answer):
        print("      ", c[0], c[1])
    print("   ── 切到的原文块 %d ──" % len(quotes or []))
    for q in (quotes or []):
        print("      ", q["file"], q["range_text"])
        print("        ", " / ".join((x.strip()[:60] for x in q["lines"][:4])))
    png = await _real(question, answer, quotes, **kw)
    if png:
        p = "/tmp/huimou_baike_%d.png" % int(time.time())
        open(p, "wb").write(png)
        print("   [出图] %s (%d 字节)" % (p, len(png)))
    return png


huimou_render.render_png = cap
huimou.huimou_render.render_png = cap


class Fake:
    def __init__(self):
        self.sent = []

    async def send(self, m):
        self.sent.append(m)

    async def finish(self, m=None):
        if m:
            self.sent.append(m)
        raise FinishedException


EV = GroupMessageEvent(
    time=0, self_id=1, post_type="message", message_type="group", sub_type="normal",
    message_id=1, user_id=999, message=Message("x"), raw_message="", font=0,
    sender=Sender(user_id=999, nickname="测试员", card="测试员", role="member"),
    group_id=987654321,
)


async def main():
    for q in (sys.argv[1:] or ["钟离是什么来历？"]):
        print("=" * 76)
        print("问：", q)
        fm = Fake()
        saved = huimou.huimou_cmd
        huimou.huimou_cmd = fm
        try:
            await huimou._handle(None, EV, Message(q))
        except FinishedException:
            pass
        except Exception as e:
            import traceback
            traceback.print_exc()
            print("!! 异常 %s: %s" % (type(e).__name__, e))
        finally:
            huimou.huimou_cmd = saved
        print("发出消息类型：", [getattr(m, "type", "text") for m in fm.sent])
        for j, m in enumerate(fm.sent, 1):
            kind = getattr(m, "type", None) or "text"
            if kind != "text":
                print("--- 消息 %d：非文字（%s）---" % (j, kind))
                continue
            s = str(m)
            print("--- 消息 %d（%d 字）---" % (j, len(s)))
            print(s)
        print()


asyncio.run(main())
