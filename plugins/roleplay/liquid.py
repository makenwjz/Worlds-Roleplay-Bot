# -*- coding: utf-8 -*-
"""「淹」特效插件 — 群里发"淹"并 @某位群友，把 TA 的头像做成"液体喷溅铺满"动图。

触发：群消息含"淹"字且 @了某位群友。
动作：下载被 @ 群友的 QQ 头像 → 生成液体喷溅铺满的 GIF → 发到群里。
"""
import asyncio
import base64
import logging

import httpx
from nonebot import on_message
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, MessageSegment
from nonebot.rule import Rule

from core import liquid

logger = logging.getLogger("liquid")


def _avatar_url(qq: str, size: int = 640) -> str:
    return f"https://q1.qlogo.cn/g?b=qq&nk={qq}&s={size}"


async def _is_flood(event) -> bool:
    if not isinstance(event, GroupMessageEvent):
        return False
    text = event.get_plaintext().strip()
    if "淹" not in text:
        return False
    return any(seg.type == "at" for seg in event.message)


flood = on_message(rule=Rule(_is_flood), priority=98, block=True)


@flood.handle()
async def _handle(bot: Bot, event: GroupMessageEvent):
    targets = [seg.data.get("qq") for seg in event.message if seg.type == "at"]
    targets = [str(t) for t in targets if t]
    if not targets:
        return
    qq = targets[0]

    # 下载头像
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            resp = await client.get(_avatar_url(qq))
            if resp.status_code != 200:
                await flood.finish("头像获取失败~")
            avatar_bytes = resp.content
    except Exception as e:
        logger.warning(f"[liquid] 头像下载失败: {e}")
        await flood.finish("头像获取失败~")

    # 生成液体喷溅动图（CPU 密集，放线程避免阻塞事件循环）
    try:
        gif = await asyncio.to_thread(liquid.make_liquid_splash, avatar_bytes)
    except Exception as e:
        logger.warning(f"[liquid] 动图生成失败: {e}")
        await flood.finish("动图生成失败~")

    await flood.finish(MessageSegment.image("base64://" + base64.b64encode(gif).decode("ascii")))
