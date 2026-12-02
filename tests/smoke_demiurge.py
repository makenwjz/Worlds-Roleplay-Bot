# -*- coding: utf-8 -*-
"""德谬歌真跑：不桩任何模型，走 _handle 全链路（真检索 + 真出图）。"""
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

from core import akasha, huimou_render
from plugins.roleplay import demiurge

_real = huimou_render.render_png


async def cap(question, answer, quotes, **kw):
    print("   ── 模型正文（%d 字）──" % len(answer))
    print(answer)
    print("   ── 牌面 meta：%s ｜ brand：%s ｜ 原文块 %d" %
          (kw.get("meta"), kw.get("brand"), len(quotes or [])))
    png = await _real(question, answer, quotes, **kw)
    if png:
        p = "/tmp/demiu_%d.png" % int(time.time())
        open(p, "wb").write(png)
        print("   [出图] %s (%d 字节)" % (p, len(png)))
    else:
        print("   [出图] 失败")
    return png


huimou_render.render_png = cap
demiurge.huimou_render.render_png = cap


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
    message_id=1, user_id=999, message="x" and Message("x"), raw_message="", font=0,
    sender=Sender(user_id=999, nickname="测试员", card="测试员", role="member"),
    group_id=1072876404,
)


async def main():
    for q in (sys.argv[1:] or ["流萤的来历是什么？"]):
        print("=" * 76)
        print("问：", q)
        fm = Fake()
        saved = demiurge.demiu_cmd
        demiurge.demiu_cmd = fm
        try:
            await demiurge._handle(None, EV, Message(q))
        except FinishedException:
            pass
        except Exception:
            import traceback
            traceback.print_exc()
        finally:
            demiurge.demiu_cmd = saved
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
        await asyncio.sleep(1)
    print("akasha 配额：", akasha.quota_state())


asyncio.run(main())
