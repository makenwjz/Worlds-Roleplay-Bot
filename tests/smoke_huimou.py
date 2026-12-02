# -*- coding: utf-8 -*-
"""灰眸真实冒烟：不桩任何模型，真跑规划→检索→作答→发送。"""
import asyncio
import os
import re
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
from core import akasha, huimou_render

# 把渲染出来的图存一份到服务器上，方便下载下来肉眼检查
_real_render = huimou_render.render_png


async def _capture_render(question, answer, quotes, **kw):
    png = await _real_render(question, answer, quotes, **kw)
    if png:
        path = "/tmp/huimou_live_%d.png" % int(time.time())
        with open(path, "wb") as f:
            f.write(png)
        print("   [出图] %s（%d 字节，原文块 %d 个）" % (path, len(png), len(quotes or [])))
    else:
        print("   [出图] 失败")
    return png


huimou_render.render_png = _capture_render
huimou.huimou_render.render_png = _capture_render


class FakeMatcher:
    def __init__(self):
        self.sent = []

    async def send(self, msg):
        self.sent.append(msg)

    async def finish(self, msg=None):
        if msg:
            self.sent.append(msg)
        raise FinishedException


QUESTIONS = sys.argv[1:] or [
    "哥伦比娅是什么来历？",
    "崩铁的流萤是谁？她经历过什么？",
]

EV = GroupMessageEvent(
    time=0, self_id=1, post_type="message", message_type="group", sub_type="normal",
    message_id=1, user_id=999, message=Message("x"), raw_message="", font=0,
    sender=Sender(user_id=999, nickname="测试员", card="测试员", role="member"),
    group_id=987654321,
)


async def main():
    for i, q in enumerate(QUESTIONS, 1):
        print("=" * 70)
        print("【问题 %d】%s" % (i, q))
        print("=" * 70)
        fm = FakeMatcher()
        saved = huimou.huimou_cmd
        huimou.huimou_cmd = fm
        try:
            await huimou._handle(None, EV, Message(q))
        except FinishedException:
            pass
        except Exception as e:
            print("  !! 异常：%s: %s" % (type(e).__name__, e))
        finally:
            huimou.huimou_cmd = saved

        print("发出 %d 条：" % len(fm.sent))
        for j, m in enumerate(fm.sent, 1):
            kind = getattr(m, "type", None) or "text"
            if kind == "image":
                print("--- 消息 %d：图片消息 ---" % j)
                continue
            s = str(m)
            print("--- 消息 %d（%d 字）---" % (j, len(s)))
            print(s)
        print()
        print("检查：")
        kinds = [(getattr(m, "type", None) or "text") for m in fm.sent]
        print("   消息类型             :", kinds)
        joined = "".join(str(m) for m in fm.sent if (getattr(m, "type", None) or "text") == "text")
        if joined:
            print("   含出处（出处：）      :", "（出处：" in joined or "(出处" in joined)
            print("   含 ||| 残留          :", "|||" in joined)
            print("   含表外标记 [图:      :", "[图:" in joined)
            md = []
            if re.search(r"^#{1,6}\s", joined, re.M):
                md.append("标题#")
            if "**" in joined:
                md.append("加粗**")
            if "`" in joined:
                md.append("反引号")
            print("   Markdown 痕迹        :", md or "无")
        print()
        await asyncio.sleep(1)

    print("=" * 70)
    print("akasha 配额：", akasha.quota_state())


asyncio.run(main())
