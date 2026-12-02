# -*- coding: utf-8 -*-
"""记忆分析配置与水位线（批量分析的基础设施）。

════════ 设计目标 ════════
用户要求：用低价 AI（gemini-2.5-flash-lite）+ 积累很多条再分析。

════════ 实测依据（2026-10-30）════════
三个模型在同样 40 条消息上做记忆分析，质量无明显差距：
  · agy-gemini-2.5-flash-lite  18.0s / 207字分析 / 情感准确
  · deepseek-v4-flash（定价0） 13.3s / 198字分析 / 情感准确
  · agy-gemini-2.5-flash       17.8s / 216字分析 / 情感准确
→ 选最便宜的，质量够用。

════════ 关键改进 ════════
① **批量阈值**：每 5 条 → 每 20 条（可配）
   减少 75% 的 LLM 调用；20 条消息对性格分析信息量更充足
② **水位线**（watermark）：记录「分析到第几条消息」
   避免每次把同样 40 条重新分析一遍
   → 每次只分析「上次之后的新消息」
③ **全群开启**：原来 analyze_groups 为空导致永远不分析
   改为「默认全开，可用黑名单排除」
④ **独立模型**：记忆分析固定用低价模型，不占用聊天模型额度
⑤ **并发保护**：同一用户同时只跑一个分析任务

════════ 表结构 ════════
新增 user_analyze_state：
  user_id    TEXT PRIMARY KEY
  analyzed_upto INTEGER   已分析到的消息序号（全局自增 id）
  last_run   TEXT         上次分析时间
  fail_count INTEGER      连续失败次数（用于退避）
"""
from __future__ import annotations

import logging
import time

import aiosqlite

logger = logging.getLogger("memory_state")


# ══════════════════════════════════════════════════
# 配置读取
# ══════════════════════════════════════════════════
DEFAULTS = {
    "memory_analyze_threshold": "20",     # 累积多少条新消息触发分析
    "memory_analyze_model": "agy-gemini-2.5-flash-lite",   # 分析用的低价模型
    "memory_analyze_enabled": "true",     # 总开关
    "memory_analyze_blacklist": "",       # 不分析的群（逗号分隔）
    "memory_max_new_msgs": "80",          # 单次最多分析多少条（防止一次喂太多）
    "memory_min_interval_sec": "600",     # 同一用户两次分析最小间隔（10分钟）
}


async def cfg(key: str) -> str:
    """读配置，带默认值。"""
    from . import database
    try:
        v = (await database.get_setting(key, DEFAULTS.get(key, "")) or "").strip()
        return v or DEFAULTS.get(key, "")
    except Exception:
        return DEFAULTS.get(key, "")


async def threshold() -> int:
    return max(3, int(await cfg("memory_analyze_threshold") or 20))


async def analyze_model() -> str:
    return await cfg("memory_analyze_model") or DEFAULTS["memory_analyze_model"]


async def max_new_msgs() -> int:
    return max(10, int(await cfg("memory_max_new_msgs") or 80))


async def min_interval() -> int:
    return max(0, int(await cfg("memory_min_interval_sec") or 600))


async def should_analyze_group(group_id: str) -> bool:
    """该群要不要做记忆分析。

    原实现：只在 analyze_groups 白名单里才分析，而那个配置是空的 → 永远不分析。
    现改为：**默认全开**，用 memory_analyze_blacklist 排除。
    """
    if (await cfg("memory_analyze_enabled")).lower() not in ("true", "1", "on", "yes"):
        return False
    black = await cfg("memory_analyze_blacklist")
    if not black:
        return True
    blocked = {s.strip() for s in black.split(",") if s.strip()}
    return str(group_id) not in blocked


# ══════════════════════════════════════════════════
# 水位线（记录分析到哪条消息）
# ══════════════════════════════════════════════════
async def get_watermark(user_id: str, persona_id: int = 0) -> int:
    """返回该用户（在该角色下）已分析到的消息 id。0 = 从未分析。"""
    from . import database
    try:
        async with aiosqlite.connect(database._db_path()) as db:
            cur = await db.execute(
                "SELECT analyzed_upto FROM user_analyze_state WHERE user_id=? AND persona_id=?",
                (str(user_id), int(persona_id)))
            row = await cur.fetchone()
            return int(row[0]) if row else 0
    except Exception as e:
        logger.debug("[memory] 读水位线失败：%s", e)
        return 0


async def set_watermark(user_id: str, persona_id: int, upto: int, ok: bool = True) -> None:
    """更新水位线。失败时累加 fail_count。"""
    from . import database
    try:
        async with aiosqlite.connect(database._db_path()) as db:
            if ok:
                await db.execute(
                    "INSERT INTO user_analyze_state(user_id, persona_id, analyzed_upto, last_run, fail_count)"
                    " VALUES(?,?,?,?,0)"
                    " ON CONFLICT(user_id, persona_id) DO UPDATE SET"
                    " analyzed_upto=excluded.analyzed_upto, last_run=excluded.last_run, fail_count=0",
                    (str(user_id), int(persona_id), int(upto),
                     time.strftime("%Y-%m-%d %H:%M:%S")))
            else:
                await db.execute(
                    "INSERT INTO user_analyze_state(user_id, persona_id, analyzed_upto, last_run, fail_count)"
                    " VALUES(?,?,?,?,1)"
                    " ON CONFLICT(user_id, persona_id) DO UPDATE SET"
                    " last_run=excluded.last_run, fail_count=fail_count+1",
                    (str(user_id), int(persona_id), int(upto),
                     time.strftime("%Y-%m-%d %H:%M:%S")))
            await db.commit()
    except Exception as e:
        logger.warning("[memory] 写水位线失败：%s", e)


async def get_state(user_id: str, persona_id: int = 0) -> dict:
    from . import database
    try:
        async with aiosqlite.connect(database._db_path()) as db:
            cur = await db.execute(
                "SELECT analyzed_upto, last_run, fail_count FROM user_analyze_state"
                " WHERE user_id=? AND persona_id=?",
                (str(user_id), int(persona_id)))
            row = await cur.fetchone()
            if row:
                return {"upto": int(row[0] or 0), "last_run": row[1] or "", "fail": int(row[2] or 0)}
    except Exception:
        pass
    return {"upto": 0, "last_run": "", "fail": 0}


def ensure_schema_sql() -> str:
    """建表 SQL（幂等）。"""
    return """
    CREATE TABLE IF NOT EXISTS user_analyze_state (
        user_id       TEXT    NOT NULL,
        persona_id    INTEGER NOT NULL DEFAULT 0,
        analyzed_upto INTEGER NOT NULL DEFAULT 0,
        last_run      TEXT    NOT NULL DEFAULT '',
        fail_count    INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, persona_id)
    )
    """
