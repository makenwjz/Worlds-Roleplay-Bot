# -*- coding: utf-8 -*-
"""私聊纪要：生成 + 读写 + 注入。

════════ 职责 ════════
① make_private_minutes —— 把某人前一天/最近一段的私聊压缩成一条纪要
② get / list            —— 读取
③ build_inject          —— 生成给 LLM 的注入块

════════ 触发方式 ════════
和群纪要一样：跨天时检查，昨天没生成过就生成。

════════ 内容侧重 ════════
一对一私聊和群聊不同，重点不是「谁说了什么」，而是：
  · 这个人最近的状态（心情、在忙什么）
  · 聊过的话题（便于下次接话）
  · 有什么约定或承诺（"明天别再吃泡面"这种）
所以内容里加了 mood 和 topics 两个独立字段。
"""
from __future__ import annotations

import time

import aiosqlite

from . import memory_dual as MD

logger = None
try:
    from nonebot.log import logger as _nb_logger
    logger = _nb_logger
except Exception:
    import logging
    logger = logging.getLogger("private_mem")

DB = "/opt/qq-roleplay-bot/data/bot.db"

MINUTES_PROMPT = """你在给「和某人的私聊」写一份简短纪要，供以后回忆用。

## 输出格式（严格 JSON）
{{
  "title": "一句话概括这次聊天的主题（20 字以内）",
  "content": "纪要正文，80-150 字。写清楚：聊了什么、TA 提到什么事、有没有约定或承诺",
  "mood": "TA 的情绪状态（几个词，如 疲惫/开心/平常）",
  "topics": "聊到的话题，逗号分隔（如 晚饭,工作,游戏）"
}}

## 要求
1. 客观陈述，不煽情，不评价
2. 具体：写清楚 TA 说了什么、答应了什么
3. 不要编造没发生的事
4. 如果内容零碎没有主题，title 写「日常闲聊」

## 日期
{date}

## 对方
{user_name}

## 聊天记录（{msg_count} 条）
{transcript}"""


async def _connect():
    """返回可直接用于 async with 的连接。"""
    class _Conn:
        def __init__(self):
            self._cm = None

        async def __aenter__(self):
            self._cm = aiosqlite.connect(DB)
            self._db = await self._cm.__aenter__()
            self._db.row_factory = aiosqlite.Row
            return self._db

        async def __aexit__(self, et, e, tb):
            if self._cm is not None:
                return await self._cm.__aexit__(et, e, tb)
            return False

    return _Conn()


# ══════════════════════════════════════════════════
# 读
# ══════════════════════════════════════════════════
async def get_minutes(user_id: str, date: str = "") -> dict | None:
    """读某人某天的纪要。date 为空取最近一条。"""
    try:
        async with await _connect() as db:
            if date:
                cur = await db.execute(
                    "SELECT * FROM private_minutes WHERE user_id=? AND minutes_date=?",
                    (user_id, date))
            else:
                cur = await db.execute(
                    "SELECT * FROM private_minutes WHERE user_id=?"
                    " ORDER BY minutes_date DESC LIMIT 1", (user_id,))
            row = await cur.fetchone()
            return dict(row) if row else None
    except Exception as e:
        logger.warning("[priv-mem] 读取失败 {}: {}", user_id, e)
        return None


async def list_minutes(user_id: str, days: int = 7) -> list[dict]:
    """列某人最近 N 天的纪要（只取标题和要点）。"""
    try:
        async with await _connect() as db:
            cur = await db.execute(
                "SELECT minutes_date, title, mood, topics, msg_count"
                " FROM private_minutes WHERE user_id=?"
                " ORDER BY minutes_date DESC LIMIT ?", (user_id, days))
            return [dict(r) for r in await cur.fetchall()]
    except Exception:
        return []


async def upsert_minutes(user_id: str, date: str, title: str, content: str,
                         mood: str = "", topics: str = "", msg_count: int = 0,
                         user_name: str = "", persona_id: int = 0) -> None:
    try:
        async with await _connect() as db:
            await db.execute(
                "INSERT INTO private_minutes(user_id, user_name, minutes_date, title,"
                " content, mood, topics, msg_count, persona_id, created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(user_id, minutes_date) DO UPDATE SET"
                " title=excluded.title, content=excluded.content,"
                " mood=excluded.mood, topics=excluded.topics,"
                " msg_count=excluded.msg_count, user_name=excluded.user_name",
                (user_id, user_name, date, title, content, mood, topics,
                 msg_count, persona_id, time.strftime("%Y-%m-%d %H:%M:%S")))
            await db.commit()
    except Exception as e:
        logger.warning("[priv-mem] 写入失败: {}", e)


# ══════════════════════════════════════════════════
# 生成
# ══════════════════════════════════════════════════
async def make_private_minutes(user_id: str, user_name: str = "",
                               date: str = "", persona_id: int = 0) -> dict | None:
    """把当天（或最近）的私聊压缩成一条纪要。"""
    from . import llm, memory_state

    date = date or time.strftime("%Y-%m-%d")

    # 读当天对话
    session_id = "private_" + user_id
    transcript = ""
    msg_count = 0
    try:
        async with aiosqlite.connect(DB, timeout=20) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT role, content FROM conversations"
                " WHERE session_id=? AND created_at LIKE ?"
                " ORDER BY id LIMIT 100",
                (session_id, date + "%"))
            rows = await cur.fetchall()
            if rows:
                lines = []
                for r in rows:
                    role_cn = "TA" if r["role"] == "user" else "我"
                    txt = (r["content"] or "").replace("\n", " ")[:150]
                    lines.append("%s: %s" % (role_cn, txt))
                transcript = "\n".join(lines)
                msg_count = len(rows)
    except Exception as e:
        logger.warning("[priv-mem] 读对话失败: {}", e)
        return None

    if msg_count < 4:
        return None      # 太少不生成

    model = ""
    try:
        model = await memory_state.analyze_model()
    except Exception:
        pass

    prompt = MINUTES_PROMPT.format(
        date=date, user_name=user_name or user_id,
        msg_count=msg_count, transcript=transcript)

    try:
        data, raw = await llm.chat_json(
            model=model or None,
            system_prompt="你是私人助理，只输出 JSON。",
            user_message=prompt,
            temperature=0.3,
            retries=1,
            inject_global_lore=False,
            internal=True,
        )
    except Exception as e:
        logger.warning("[priv-mem] 生成失败: {}", e)
        return None

    if not data or not (data.get("content") or "").strip():
        return None

    title = str(data.get("title") or "").strip()[:120]
    content = str(data.get("content") or "").strip()
    mood = str(data.get("mood") or "").strip()[:60]
    topics = str(data.get("topics") or "").strip()[:200]

    await upsert_minutes(user_id, date, title, content, mood, topics,
                         msg_count, user_name, persona_id)
    logger.info("[priv-mem] {} 的纪要已生成: {}", user_id, title[:40])
    return {"date": date, "title": title, "content": content,
            "mood": mood, "topics": topics}


# ══════════════════════════════════════════════════
# 注入
# ══════════════════════════════════════════════════
async def build_inject(user_id: str, days: int = 5) -> str:
    """生成给 LLM 的私聊记忆注入块。"""
    items = await list_minutes(user_id, days=days)
    if not items:
        return ""

    lines = ["", "", "[和这个人的过往]"]
    for it in items:
        d = it.get("minutes_date") or ""
        t = it.get("title") or ""
        mood = it.get("mood") or ""
        topics = it.get("topics") or ""
        seg = "· %s：%s" % (d, t)
        extra = []
        if mood:
            extra.append("当时情绪 " + mood)
        if topics:
            extra.append("聊到 " + topics)
        if extra:
            seg += "（%s）" % "｜".join(extra)
        lines.append(seg)

    lines.append("（这些是之前聊天的要点，接话时可以自然带出来，但不要生硬复述）")
    return "\n".join(lines)
