# -*- coding: utf-8 -*-
"""多群人物追踪引擎 —— 以 QQ 号（user_id）为核心，实时追踪用户在所有群及私聊的状态。

职责：
1. group_directory：同步并缓存 OneBot 已加入群的群名；
2. user_group_presence：按 (user_id, group_id) 实时记录昵称、发言数、最新消息与活跃时间；
3. 热缓存 + 在线状态判定（活跃中 / 刚冒过泡 / 近期在线 / 潜水 / 离线较久）；
4. build_cross_group_block()：向对话模型注入克制、自然的跨群熟人感知（绝不报群号、不显监控感）。
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta

import aiosqlite
import httpx

from . import config, database

logger = logging.getLogger("user_tracker")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS group_directory (
    group_id    TEXT PRIMARY KEY,
    group_name  TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS user_group_presence (
    user_id         TEXT NOT NULL,
    group_id        TEXT NOT NULL,
    group_name      TEXT NOT NULL DEFAULT '',
    nickname        TEXT NOT NULL DEFAULT '',
    msg_count       INTEGER NOT NULL DEFAULT 0,
    last_msg        TEXT NOT NULL DEFAULT '',
    last_active_at  TEXT NOT NULL DEFAULT '',
    first_seen_at   TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (user_id, group_id)
);

CREATE INDEX IF NOT EXISTS idx_ugp_uid_time ON user_group_presence (user_id, last_active_at DESC);
CREATE INDEX IF NOT EXISTS idx_ugp_time ON user_group_presence (last_active_at DESC);
CREATE INDEX IF NOT EXISTS idx_group_msgs_uid_time ON group_messages (user_id, created_at DESC);
"""

# 群名内存缓存：{group_id: group_name}
_GROUP_NAMES: dict[str, str] = {}
_GROUP_SYNC_TS: float = 0.0

# 实时活跃热缓存：{user_id: {group_id: {"nick": ..., "msg": ..., "ts": float, "time_str": ...}}}
_HOT_PRESENCE: dict[str, dict[str, dict]] = {}


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _status_from_dt(last_active_at: str) -> tuple[str, int]:
    """根据最后活跃时间判定状态，返回 (中文状态, 距今分钟数)。"""
    if not last_active_at:
        return "未知", 999999
    try:
        dt = datetime.strptime(last_active_at[:19], "%Y-%m-%d %H:%M:%S")
        mins = max(0, int((datetime.now() - dt).total_seconds() // 60))
    except Exception:
        return "未知", 999999
    if mins <= 5:
        return "活跃中", mins
    if mins <= 30:
        return "刚冒过泡", mins
    if mins <= 180:
        return "近期在线", mins
    if mins <= 1440:
        return "今日潜水", mins
    return "较久未见", mins


async def init_tracker_tables() -> None:
    """建表并预热群名目录。"""
    async with database._connect() as db:
        await db.executescript(_SCHEMA)
        cur = await db.execute("SELECT group_id, group_name FROM group_directory")
        for gid, gname in await cur.fetchall():
            if gname:
                _GROUP_NAMES[str(gid)] = str(gname)
        await db.commit()


async def sync_group_directory(force: bool = False) -> int:
    """从 OneBot HTTP /get_group_list 同步群名目录（30 分钟节流）。"""
    global _GROUP_SYNC_TS
    now = time.monotonic()
    if not force and _GROUP_SYNC_TS and (now - _GROUP_SYNC_TS) < 1800:
        return len(_GROUP_NAMES)
    _GROUP_SYNC_TS = now
    try:
        port = (await database.get_setting("napcat_http_port", "3000") or "3000").strip()
        tok = (await database.get_setting("napcat_http_token", "") or "").strip()
        hdrs = {"Authorization": f"Bearer {tok}"} if tok else {}
        async with httpx.AsyncClient(timeout=5) as cli:
            r = await cli.get(f"http://127.0.0.1:{port}/get_group_list", headers=hdrs)
            if r.status_code != 200:
                return len(_GROUP_NAMES)
            groups = (r.json().get("data") or [])
    except Exception as e:
        logger.debug("[tracker] 同步群名失败（忽略）：%s", e)
        return len(_GROUP_NAMES)

    if not groups:
        return len(_GROUP_NAMES)

    ts = _now_str()
    async with database._connect() as db:
        for g in groups:
            gid = str(g.get("group_id") or "").strip()
            gname = str(g.get("group_name") or "").strip()
            if not gid:
                continue
            if gname:
                _GROUP_NAMES[gid] = gname
            await db.execute(
                """INSERT INTO group_directory (group_id, group_name, updated_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(group_id) DO UPDATE SET group_name = excluded.group_name, updated_at = excluded.updated_at""",
                (gid, gname, ts),
            )
            if gname:
                await db.execute(
                    "UPDATE user_group_presence SET group_name = ? WHERE group_id = ? AND (group_name = '' OR group_name != ?)",
                    (gname, gid, gname),
                )
        await db.commit()
    logger.info("[tracker] 已同步 %d 个群名称目录", len(groups))
    return len(groups)


async def record_activity(user_id: str, group_id: str, nickname: str, text: str) -> None:
    """在群消息 / 私聊消息到达时实时更新该 QQ 号的跨群状态。"""
    uid = str(user_id or "").strip()
    gid = str(group_id or "").strip()
    if not uid or not gid or uid in ("system", "0"):
        return
    nick = (nickname or "").strip()[:60]
    snippet = " ".join((text or "").split())[:160]
    ts_str = _now_str()
    gname = "私聊" if gid == "private" else _GROUP_NAMES.get(gid, "")

    # 1) 立即写入内存热缓存（0ms 可供跨群对话感知）
    u_map = _HOT_PRESENCE.setdefault(uid, {})
    u_map[gid] = {
        "group_name": gname,
        "nickname": nick,
        "last_msg": snippet,
        "ts": time.time(),
        "last_active_at": ts_str,
    }
    if len(_HOT_PRESENCE) > 3000:
        for old_k in list(_HOT_PRESENCE.keys())[:500]:
            _HOT_PRESENCE.pop(old_k, None)

    # 2) 异步落库
    try:
        async with database._connect() as db:
            await db.execute(
                """INSERT INTO user_group_presence
                   (user_id, group_id, group_name, nickname, msg_count, last_msg, last_active_at, first_seen_at)
                   VALUES (?, ?, ?, ?, 1, ?, ?, ?)
                   ON CONFLICT(user_id, group_id) DO UPDATE SET
                     group_name = CASE WHEN excluded.group_name != '' THEN excluded.group_name ELSE group_name END,
                     nickname = CASE WHEN excluded.nickname != '' THEN excluded.nickname ELSE nickname END,
                     msg_count = msg_count + 1,
                     last_msg = CASE WHEN excluded.last_msg != '' THEN excluded.last_msg ELSE last_msg END,
                     last_active_at = excluded.last_active_at""",
                (uid, gid, gname, nick, snippet, ts_str, ts_str),
            )
            await db.commit()
    except Exception as e:
        logger.debug("[tracker] record_activity 失败 %s@%s: %s", uid, gid, e)


async def backfill_from_group_messages() -> int:
    """用历史 group_messages 一次性回填 user_group_presence（幂等，耗时 < 2s）。"""
    await init_tracker_tables()
    await sync_group_directory(force=True)
    async with database._connect() as db:
        cur = await db.execute(
            """SELECT gm.user_id, gm.group_id,
                      COUNT(*) AS cnt,
                      MIN(gm.created_at) AS first_at,
                      MAX(gm.created_at) AS last_at,
                      MAX(gm.id) AS max_id
               FROM group_messages gm
               WHERE gm.user_id != '' AND gm.group_id != ''
               GROUP BY gm.user_id, gm.group_id"""
        )
        aggs = await cur.fetchall()
        if not aggs:
            return 0
        # 批量查最新一条消息的 sender_name & content
        max_ids = [r[5] for r in aggs if r[5]]
        latest_map: dict[int, tuple[str, str]] = {}
        CHUNK = 400
        for i in range(0, len(max_ids), CHUNK):
            part = max_ids[i:i + CHUNK]
            ph = ",".join("?" * len(part))
            c2 = await db.execute(f"SELECT id, sender_name, content FROM group_messages WHERE id IN ({ph})", part)
            for mid, sname, cont in await c2.fetchall():
                latest_map[mid] = ((sname or "")[:60], " ".join((cont or "").split())[:160])

        for uid, gid, cnt, first_at, last_at, max_id in aggs:
            sname, cont = latest_map.get(max_id, ("", ""))
            gname = _GROUP_NAMES.get(str(gid), "")
            await db.execute(
                """INSERT INTO user_group_presence
                   (user_id, group_id, group_name, nickname, msg_count, last_msg, last_active_at, first_seen_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(user_id, group_id) DO UPDATE SET
                     group_name = CASE WHEN excluded.group_name != '' THEN excluded.group_name ELSE group_name END,
                     nickname = CASE WHEN excluded.nickname != '' THEN excluded.nickname ELSE nickname END,
                     msg_count = MAX(msg_count, excluded.msg_count),
                     last_msg = CASE WHEN excluded.last_active_at >= last_active_at AND excluded.last_msg != '' THEN excluded.last_msg ELSE last_msg END,
                     last_active_at = MAX(last_active_at, excluded.last_active_at),
                     first_seen_at = CASE WHEN first_seen_at = '' OR excluded.first_seen_at < first_seen_at THEN excluded.first_seen_at ELSE first_seen_at END""",
                (str(uid), str(gid), gname, sname, int(cnt), cont, str(last_at or ""), str(first_at or "")),
            )
        await db.commit()
    return len(aggs)


async def get_user_presence(user_id: str) -> list[dict]:
    """返回该 QQ 号在所有群/私聊的足迹列表（按最近活跃倒序）。"""
    uid = str(user_id or "").strip()
    if not uid:
        return []
    async with database._connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            """SELECT p.user_id, p.group_id,
                      COALESCE(NULLIF(g.group_name,''), p.group_name, p.group_id) AS group_name,
                      p.nickname, p.msg_count, p.last_msg, p.last_active_at, p.first_seen_at
               FROM user_group_presence p
               LEFT JOIN group_directory g ON g.group_id = p.group_id
               WHERE p.user_id = ?
               ORDER BY p.last_active_at DESC""",
            (uid,),
        )
        rows = [dict(r) for r in await cur.fetchall()]
    for r in rows:
        st, mins = _status_from_dt(r.get("last_active_at") or "")
        r["status"] = st
        r["idle_minutes"] = mins
    return rows


async def build_cross_group_block(user_id: str, current_group_id: str = "", current_nick: str = "") -> str:
    """构造克制、自然的跨群熟人感知块注入给角色（绝不泄露天机/不报群号/不像监控器）。"""
    uid = str(user_id or "").strip()
    if not uid:
        return ""
    try:
        rows = await get_user_presence(uid)
    except Exception:
        return ""
    if not rows:
        return ""

    cur_gid = str(current_group_id or "").strip()
    others = [r for r in rows if r["group_id"] != cur_gid and r["group_id"] != "private"]
    if not others:
        return ""

    total_groups = len([r for r in rows if r["group_id"] != "private"])
    if total_groups < 2:
        return ""

    # 收集对方在别的群使用的不同马甲/昵称
    other_nicks = []
    for r in others:
        n = (r.get("nickname") or "").strip()
        if n and n != (current_nick or "").strip() and n not in other_nicks:
            other_nicks.append(n)

    # 找出最近 3 小时内在别的群刚活跃过的痕迹（最多 2 条）
    recent_other = [r for r in others if (r.get("idle_minutes") or 99999) <= 180 and (r.get("last_msg") or "").strip()][:2]

    lines = [f"- 这个人在你所在的 {total_groups} 个群里都活跃过，是跨群熟面孔。"]
    if other_nicks:
        lines.append(f"- TA 在别的群也用过「{' / '.join(other_nicks[:3])}」这类群名片。")
    for r in recent_other:
        mins = r.get("idle_minutes", 0)
        when = "刚刚" if mins <= 10 else (f"约{mins}分钟前" if mins < 60 else f"约{mins // 60}小时前")
        snippet = (r.get("last_msg") or "")[:60]
        lines.append(f"- TA {when}在隔壁群刚聊过：「{snippet}」")

    return (
        "\n\n[跨群熟人印象（心里有数即可，切忌像监控器一样主动报群名/群号/精确时间）]\n"
        + "\n".join(lines)
        + "\n只有话题刚好撞上或对方自己提起来时，才像真人一样随口接一句（比如「刚好像在隔壁看见你冒泡」）；"
        + "平时完全不必刻意提起。"
    )


async def get_recent_group_ambiance(group_id: str, exclude_text: str = "", limit: int = 8, max_age_min: int = 20) -> str:
    """获取同群最近 20 分钟内其他群友的几条真实对话，让机器人像一直在看群的活人一样接上话茬。"""
    gid = str(group_id or "").strip()
    if not gid:
        return ""
    cutoff = (datetime.now() - timedelta(minutes=max_age_min)).strftime("%Y-%m-%d %H:%M:%S")
    try:
        async with database._connect() as db:
            cur = await db.execute(
                """SELECT sender_name, content, created_at
                   FROM group_messages
                   WHERE group_id = ? AND created_at >= ? AND TRIM(COALESCE(content,'')) != ''
                   ORDER BY id DESC LIMIT ?""",
                (gid, cutoff, limit + 2),
            )
            rows = list(reversed(await cur.fetchall()))
    except Exception:
        return ""

    ex = (exclude_text or "").strip()
    lines = []
    for sname, content, created_at in rows:
        c = " ".join((content or "").split())
        if not c or (ex and c == ex):
            continue
        hhmm = (created_at or "")[11:16]
        lines.append(f"[{hhmm}] {sname or '群友'}: {c[:90]}")
    lines = lines[-limit:]
    if not lines:
        return ""
    return (
        "\n\n[群里刚才大家在聊（最近几句现场氛围，帮你理解上下文，不要机械复述）]\n"
        + "\n".join(lines)
    )
