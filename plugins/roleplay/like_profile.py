# -*- coding: utf-8 -*-
"""主页点赞 —— 有人 @机器人 时，给 TA 的 QQ 名片（个人主页）点赞。

【与消息表情的区别】
  ✗ set_msg_emoji_like —— 给「那条消息」贴表情反应（已废弃，用户不需要）
  ✓ send_like          —— 给「这个人」的主页/名片点赞（本插件）

实测确认（2026-10-24，SnowLuma 1.14.15-node）：
  · API: send_like {"user_id": int, "times": 1~20}
  · 成功 {"status":"ok","retcode":0}，连测 3 次全 ok
  · times 上限 20；50 → "OIDB error 1001: 点赞数无效"
  · times 缺省也可成功
  · 不存在 QQ → "failed to resolve UID for UIN xxx"
  · friend_profile_like / profile_like / internal_dolike_app = unknown action (不存在)

【通道选择】
  必须走 bot.call_api（OneBot 反向 WS）。
  NapCat 的 HTTP 3000 只绑容器内 127.0.0.1，宿主机（机器人以 admin 运行）连不上，
  所以**不做 HTTP 兜底**（实测 ReadError），只走 OneBot 通道。

设计：
  · priority 97（早于角色扮演 99），block=False —— 点完放行，不影响回复
  · 每人每天默认 1 次，冷却 1 小时
  · 失败静默：点赞是锦上添花，绝不能让对话挂掉
"""
from __future__ import annotations

import time

from nonebot import on_message
from nonebot.adapters.onebot.v11 import Bot, MessageEvent
from nonebot.rule import to_me

from core import database

from nonebot.log import logger  # noqa: E402  (标准 logging 被 root level=WARNING 过滤，改用 loguru)

_MAX_TIMES = 20

# 每人上次点赞时间 / 每日计数（内存态，重启归零；用量小可接受）
_last_like: dict[str, float] = {}
_daily_count: dict[str, dict[str, int]] = {}


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def _int(v, d):
    try:
        return int(float(v))
    except Exception:
        return d


async def _cfg() -> dict:
    return {
        "enabled": (await database.get_setting("like_enabled", "true")).lower() == "true",
        "times": max(1, min(_MAX_TIMES,
                            _int(await database.get_setting("like_times", "5"), 5))),
        "cooldown": max(0, _int(await database.get_setting("like_cooldown_sec", "3600"), 3600)),
        "daily": max(1, _int(await database.get_setting("like_daily_limit", "1"), 1)),
        # 点完是否在群里回报（默认开）
        "reply": (await database.get_setting("like_reply_enabled", "true")).lower() == "true",
    }


def _daily_used(uid: str) -> int:
    d = _today()
    if d not in _daily_count:
        _daily_count.clear()
        _daily_count[d] = {}
    return _daily_count[d].get(uid, 0)


def _bump_daily(uid: str) -> int:
    d = _today()
    if d not in _daily_count:
        _daily_count.clear()
        _daily_count[d] = {}
    m = _daily_count[d]
    m[uid] = m.get(uid, 0) + 1
    return m[uid]


# 点完后的群内回报文案 —— 重点是**明确说出点了几个赞**
_REPLY_TEMPLATES = (
    "已给你点了 {n} 个赞～",
    "主页赞已送达：{n} 个 👍",
    "点了 {n} 个赞，收好～",
    "顺手给你主页点了 {n} 个赞",
    "赞已到账 ×{n}",
)


def _reply_text(times: int) -> str:
    """生成回报文案，明确带数量。随机挑一种说法，避免每次一模一样。"""
    import random
    tpl = random.choice(_REPLY_TEMPLATES)
    return tpl.format(n=times)


# 画图/提示词命令前缀：这些消息不该触发点赞（否则画图时会多出一条点赞回复）
DRAW_CMD_PREFIXES = ("画：", "画:", "正向提示词：", "正向提示词:")


def _is_draw_command(event) -> bool:
    """判断这条消息是不是生图命令。"""
    try:
        text = (event.get_plaintext() or "").strip()
    except Exception:
        return False
    return any(text.startswith(p) for p in DRAW_CMD_PREFIXES)


like_react = on_message(rule=to_me(), priority=97, block=False)


@like_react.handle()
async def _like_profile(bot: Bot, event: MessageEvent):
    # 生图命令直接跳过：画图时不该顺带点赞，会多出一条无关回复
    if _is_draw_command(event):
        logger.debug("[like] 跳过：这是生图命令")
        return
    cfg = await _cfg()
    if not cfg["enabled"]:
        return

    uid = str(event.get_user_id())


    try:
        if str(event.self_id) == uid:      # 不给自己点
            logger.info("[like] 跳过：自己 @ 自己（uid={}）", uid)
            return
    except Exception:
        pass

    if _daily_used(uid) >= cfg["daily"]:
        logger.info("[like] {} 今日已达上限 {} 次，跳过", uid, cfg["daily"])
        return

    now = time.time()
    if now - _last_like.get(uid, 0.0) < cfg["cooldown"]:
        logger.info("[like] {} 冷却中，跳过", uid)
        return

    times = cfg["times"]
    try:
        ret = await bot.call_api("send_like", user_id=int(uid), times=times)
        # 判定规则（实测校准）：
        #   None  → 已下发成功（OneBot 对 NapCat 的 send_like 常无回包 data）
        #   dict  → 按 status / retcode 判定
        #   其它  → 视为成功
        if ret is None:
            ok = True
        elif isinstance(ret, dict):
            # 明确失败才判 False；没有 status/retcode 字段也视为成功
            if "status" in ret:
                ok = ret.get("status") == "ok"
            elif "retcode" in ret:
                ok = ret.get("retcode") == 0
            else:
                ok = True
        else:
            ok = True
        if ok:
            _last_like[uid] = now
            n = _bump_daily(uid)
            logger.info("[like] ✅ 已给 {} 的主页点 {} 个赞（今日第 {} 次）", uid, times, n)
            # 在聊天里回报，明确显示点了几个赞
            if cfg.get("reply"):
                try:
                    txt = _reply_text(times)
                    await like_react.send(txt)
                    logger.info("[like] 已在群内回报：{}", txt)
                except Exception as e2:
                    logger.debug("[like] 回报发送失败（忽略）：{}", str(e2)[:120])
        else:
            logger.warning("[like] send_like 明确失败：{}", str(ret)[:160])
    except Exception as e:
        # 点赞失败绝不打扰对话。
        # 常见失败原因（都不是 bug）：
        #   · "由于对方权限设置，点赞失败" —— 对方关了「允许被点赞」
        #   · "已达今日上限" —— QQ 侧限制
        #   · "failed to resolve UID" —— QQ 号不存在
        msg = str(e)
        if "权限设置" in msg or "点赞失败" in msg or "上限" in msg:
            logger.debug("[like] 对方侧限制，跳过：{}", msg[:120])
        else:
            logger.warning("[like] send_like 异常：{}: {}", type(e).__name__, msg[:200])
