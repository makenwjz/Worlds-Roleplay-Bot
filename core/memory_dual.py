# -*- coding: utf-8 -*-
"""双库记忆系统 —— 短期填表记忆 + 长期纪要记忆。

════════ 设计（用户 2026-10-30 要求）════════
「对一个群，分为三天的短期填表记忆库和长期的纪要记忆库」

════════ 两个库的分工 ════════

┌─ 短期填表记忆 mem_short_form（3 天滚动）─────────────────┐
│ 粒度：每群 × 每人                                       │
│ 形态：**结构化表单**（槽位填充），不是自由文本            │
│                                                          │
│   nickname      习惯称呼 / 自称                          │
│   recent_topics 最近在聊什么                             │
│   mood          情绪状态                                 │
│   recent_events 近期发生的事                             │
│   preferences   流露的喜好 / 雷点                        │
│   notes         其他要点                                 │
│                                                          │
│ 更新：增量（只喂新消息，用 last_msg_id 水位线）           │
│ 过期：filled_at + 3 天 → 不再注入（数据保留便于审计）     │
└──────────────────────────────────────────────────────────┘
                          ↓ 汇总
┌─ 长期纪要记忆 mem_minutes（永久）────────────────────────┐
│ 粒度：每群 × 每天                                       │
│ 形态：**叙事纪要**（会议记录风格）                        │
│                                                          │
│   title        一句话主题                                │
│   content      这天群里发生了什么、谁说了什么、气氛如何   │
│   participants 涉及成员                                  │
│                                                          │
│ 生成：当天结束时（或次日首次活动时）把当天短期记忆汇总    │
│ 保留：永久，可按日期检索                                 │
└──────────────────────────────────────────────────────────┘

════════ 为什么这样分 ════════
· 短期用**表单**：结构固定，不会越长越啰嗦，注入成本可控（每字段 1-2 行）
· 长期用**纪要**：叙事性强，能回答「上周聊了什么」「上次谁提到过 X」
· 3 天滚动：短期记忆只保留「当下状态」，过时的自动失效，避免干扰
· 纪要永久：长期历史不丢，且比原始聊天记录省 99% 的 token

════════ 注入策略 ════════
聊天时注入：
  ① 当前说话人的短期表单（如果未过期）
  ② 群里其他人的短期表单（简要，只名字+一句话）
  ③ 最近 3 天的纪要标题（不注入全文，太占地方）
"""
from __future__ import annotations

import json
import logging
import re
import time

import aiosqlite

logger = logging.getLogger("memory_dual")

# ══════════════════════════════════════════════════
# 配置
# ══════════════════════════════════════════════════
SHORT_TTL_DAYS = 3          # 短期记忆有效期
SHORT_MIN_MSGS = 8          # 每累积多少条新消息刷新一次表单
MINUTES_MIN_MSGS = 30       # 当天至少多少条消息才生成纪要


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def _expire_at(days: int = SHORT_TTL_DAYS) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() + days * 86400))


def _db_path() -> str:
    """数据库路径（延迟导入避免循环）。"""
    from . import database
    return database._db_path()


class _Conn:
    """轻量的连接包装：让 `async with _Conn() as db:` 可用。

    aiosqlite.connect() 本身是 async context manager，
    但直接写成 `async with await _db()` 会重复进入导致
    `threads can only be started once`。这里提供一个干净的工厂。
    """

    def __init__(self):
        self._cm = None
        self._db = None

    async def __aenter__(self):
        self._cm = aiosqlite.connect(_db_path())
        self._db = await self._cm.__aenter__()
        return self._db

    async def __aexit__(self, exc_type, exc, tb):
        if self._cm is not None:
            return await self._cm.__aexit__(exc_type, exc, tb)
        return False


def _db():
    """返回可直接用于 `async with` 的连接工厂。"""
    return _Conn()


# ══════════════════════════════════════════════════
# 短期填表记忆
# ══════════════════════════════════════════════════
FORM_FIELDS = ("nickname", "recent_topics", "mood", "recent_events", "preferences", "notes")

FIELD_CN = {
    "nickname": "称呼",
    "recent_topics": "最近话题",
    "mood": "情绪",
    "recent_events": "近期事件",
    "preferences": "喜好雷点",
    "notes": "其他",
}


async def get_form(group_id: str, user_id: str, allow_expired: bool = False) -> dict | None:
    """读某人在某群的短期表单。过期返回 None（除非 allow_expired）。"""
    try:
        async with _db() as db:
            cur = await db.execute(
                "SELECT user_name, nickname, recent_topics, mood, recent_events,"
                " preferences, notes, msg_count, last_msg_id, filled_at, expires_at"
                " FROM mem_short_form WHERE group_id=? AND user_id=?",
                (str(group_id), str(user_id)))
            r = await cur.fetchone()
        if not r:
            return None
        d = {
            "user_name": r[0], "nickname": r[1], "recent_topics": r[2], "mood": r[3],
            "recent_events": r[4], "preferences": r[5], "notes": r[6],
            "msg_count": r[7], "last_msg_id": r[8],
            "filled_at": r[9], "expires_at": r[10],
        }
        if not allow_expired and (d["expires_at"] or "") < _now():
            return None
        return d
    except Exception as e:
        logger.debug("[mem] 读表单失败：%s", e)
        return None


async def upsert_form(group_id: str, user_id: str, user_name: str, fields: dict,
                      msg_count: int = 0, last_msg_id: int = 0) -> None:
    """写入/更新短期表单。"""
    try:
        async with _db() as db:
            await db.execute(
                "INSERT INTO mem_short_form("
                " group_id, user_id, user_name, nickname, recent_topics, mood,"
                " recent_events, preferences, notes, msg_count, last_msg_id,"
                " filled_at, expires_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(group_id, user_id) DO UPDATE SET"
                " user_name=excluded.user_name, nickname=excluded.nickname,"
                " recent_topics=excluded.recent_topics, mood=excluded.mood,"
                " recent_events=excluded.recent_events, preferences=excluded.preferences,"
                " notes=excluded.notes, msg_count=excluded.msg_count,"
                " last_msg_id=excluded.last_msg_id, filled_at=excluded.filled_at,"
                " expires_at=excluded.expires_at",
                (str(group_id), str(user_id), user_name or "",
                 str(fields.get("nickname") or "")[:60],
                 str(fields.get("recent_topics") or "")[:300],
                 str(fields.get("mood") or "")[:100],
                 str(fields.get("recent_events") or "")[:300],
                 str(fields.get("preferences") or "")[:300],
                 str(fields.get("notes") or "")[:300],
                 int(msg_count), int(last_msg_id), _now(), _expire_at()))
            await db.commit()
    except Exception as e:
        logger.warning("[mem] 写表单失败：%s", e)


async def list_group_forms(group_id: str, limit: int = 20) -> list[dict]:
    """列出某群所有未过期的表单（供群像注入）。"""
    try:
        async with _db() as db:
            cur = await db.execute(
                "SELECT user_id, user_name, nickname, recent_topics, mood, filled_at"
                " FROM mem_short_form WHERE group_id=? AND expires_at > ?"
                " ORDER BY filled_at DESC LIMIT ?",
                (str(group_id), _now(), int(limit)))
            rows = await cur.fetchall()
        return [{"user_id": r[0], "user_name": r[1], "nickname": r[2],
                 "recent_topics": r[3], "mood": r[4], "filled_at": r[5]} for r in rows]
    except Exception as e:
        logger.debug("[mem] 列表单失败：%s", e)
        return []


# ══════════════════════════════════════════════════
# 长期纪要记忆
# ══════════════════════════════════════════════════
async def get_minutes(group_id: str, date: str = "") -> dict | None:
    """读某群某天的纪要。date 为空取最近一条。"""
    try:
        async with _db() as db:
            if date:
                cur = await db.execute(
                    "SELECT minutes_date, title, content, participants, msg_count"
                    " FROM mem_minutes WHERE group_id=? AND minutes_date=?",
                    (str(group_id), date))
            else:
                cur = await db.execute(
                    "SELECT minutes_date, title, content, participants, msg_count"
                    " FROM mem_minutes WHERE group_id=? ORDER BY minutes_date DESC LIMIT 1",
                    (str(group_id),))
            r = await cur.fetchone()
        if not r:
            return None
        return {"date": r[0], "title": r[1], "content": r[2],
                "participants": r[3], "msg_count": r[4]}
    except Exception as e:
        logger.debug("[mem] 读纪要失败：%s", e)
        return None


async def list_minutes(group_id: str, days: int = 7) -> list[dict]:
    """列最近 N 天的纪要（只取标题，供注入）。"""
    try:
        async with _db() as db:
            cur = await db.execute(
                "SELECT minutes_date, title, participants, msg_count"
                " FROM mem_minutes WHERE group_id=?"
                " ORDER BY minutes_date DESC LIMIT ?",
                (str(group_id), int(days)))
            rows = await cur.fetchall()
        return [{"date": r[0], "title": r[1], "participants": r[2], "msg_count": r[3]}
                for r in rows]
    except Exception as e:
        logger.debug("[mem] 列纪要失败：%s", e)
        return []


async def upsert_minutes(group_id: str, date: str, title: str, content: str,
                         participants: str = "", msg_count: int = 0) -> None:
    try:
        async with _db() as db:
            await db.execute(
                "INSERT INTO mem_minutes(group_id, minutes_date, title, content,"
                " participants, msg_count, created_at) VALUES(?,?,?,?,?,?,?)"
                " ON CONFLICT(group_id, minutes_date) DO UPDATE SET"
                " title=excluded.title, content=excluded.content,"
                " participants=excluded.participants, msg_count=excluded.msg_count",
                (str(group_id), date, title[:120], content, participants,
                 int(msg_count), _now()))
            await db.commit()
    except Exception as e:
        logger.warning("[mem] 写纪要失败：%s", e)


# ══════════════════════════════════════════════════
# 注入块（给 llm.chat 用）
# ══════════════════════════════════════════════════
async def build_inject_block(group_id: str, user_id: str, user_name: str = "") -> str:
    """构造注入到系统提示词里的记忆块。

    内容：
      ① 当前说话人的短期表单（详细）
      ② 群里其他人的短期表单（简要）
      ③ 最近纪要标题（不注入全文）
    """
    if not group_id:
        return ""
    parts = []

    # ① 当前说话人
    f = await get_form(group_id, user_id)
    if f:
        lines = []
        for k in FORM_FIELDS:
            v = (f.get(k) or "").strip()
            if v:
                lines.append("  · %s：%s" % (FIELD_CN[k], v))
        if lines:
            nm = f.get("user_name") or user_name or "这个人"
            parts.append(
                "[你最近对「%s」的了解（%s 更新，有效期内）]\n%s"
                % (nm, (f.get("filled_at") or "")[:10], "\n".join(lines)))
    elif user_name:
        # 没有表单时至少给个名字
        parts.append("[当前跟你说话的人] %s（你还没有对TA的近期印象）" % user_name)

    # ② 群像（其他人，简要）
    others = await list_group_forms(group_id, limit=12)
    others = [x for x in others if str(x.get("user_id")) != str(user_id)]
    if others:
        ls = []
        for x in others:
            nm = x.get("user_name") or "某人"
            nick = (x.get("nickname") or "").strip()
            topic = (x.get("recent_topics") or "").strip()[:40]
            mood = (x.get("mood") or "").strip()[:20]
            bits = [b for b in (nick and ("称呼" + nick), mood, topic) if b]
            ls.append("  · %s%s" % (nm, ("：" + "｜".join(bits)) if bits else ""))
        parts.append("[群里其他人最近的状态]\n" + "\n".join(ls))

    # ③ 最近纪要标题
    ms = await list_minutes(group_id, days=5)
    if ms:
        ls = ["  · %s：%s" % (m["date"], m["title"] or "（无题）") for m in ms]
        parts.append(
            "[这个群最近几天的纪要目录（想了解细节可以问，但你只记得标题）]\n"
            + "\n".join(ls))

    if not parts:
        return ""
    return "\n\n[群记忆]\n" + "\n\n".join(parts)


# ══════════════════════════════════════════════════
# 表单清理（过期数据）
# ══════════════════════════════════════════════════
async def purge_expired(keep_days: int = 7) -> int:
    """删除过期超过 keep_days 的表单（保留一段便于审计）。"""
    try:
        cutoff = time.strftime("%Y-%m-%d %H:%M:%S",
                               time.localtime(time.time() - keep_days * 86400))
        async with _db() as db:
            cur = await db.execute(
                "DELETE FROM mem_short_form WHERE expires_at < ?", (cutoff,))
            n = cur.rowcount
            await db.commit()
        if n:
            logger.info("[mem] 清理过期表单 %d 条", n)
        return n
    except Exception as e:
        logger.warning("[mem] 清理失败：%s", e)
        return 0
