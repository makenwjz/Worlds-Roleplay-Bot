# -*- coding: utf-8 -*-
"""重做版好感度与关系系统 —— 以 (persona_id, user_id) 隔离角色情感、以 QQ 号跨群打通身份。

双速有机演化机制：
1. 即时层（on_interaction，0ms 无额外 LLM 开销）：
   · 每次互动即时落库（交互次数 / 认识天数 / 连续互动），彻底告别表空卡死 50；
   · 识别明显冒犯辱骂（即时扣分 + 记入短期情绪）、冲突后诚恳道歉（温和缓和）、
     以及有诚意的温暖交流（带 3 分钟防刷冷却 + 每日正向加分上限 + 高分段边际递减）。
2. 深度层（maybe_deep_eval，后台异步低价模型）：
   · 每累积 6 次同角色互动（跨全群+私聊聚合该 QQ 号与本角色的近期对话），
     用 memory_analyze_model 评估真实情感变化、第一人称心里话（attitude）、
     当下情绪印象（mood_note）、重要里程碑（milestone）与稳定个人事实（fact）。
3. 完整审计轨迹（favorability_logs）：
   · 每次有意义的变动都记录原因、前后分值与来源群，供 /好感 与网页后台查看。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import date, datetime, timedelta

import aiosqlite
import httpx

from . import database

logger = logging.getLogger("favorability")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS favorability_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    persona_id  INTEGER NOT NULL,
    user_id     TEXT    NOT NULL,
    delta       INTEGER NOT NULL,
    before_val  INTEGER NOT NULL,
    after_val   INTEGER NOT NULL,
    reason      TEXT    NOT NULL DEFAULT '',
    source      TEXT    NOT NULL DEFAULT 'fast',
    group_id    TEXT    NOT NULL DEFAULT '',
    created_at  TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fav_logs_pu ON favorability_logs (persona_id, user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_fav_logs_u ON favorability_logs (user_id, id DESC);
"""

# 7 档自然关系阶段
STAGES = [
    (0,   0,  "冰封",     "彻底不想理对方。除非对方非常诚恳地道歉并表现出真实悔意，否则冷漠拒绝对话。"),
    (1,  20,  "反感",     "心里对TA有明显抵触或膈应。语气冷淡、惜字如金、不配合玩笑，懒得深聊。"),
    (21, 39,  "疏离",     "对TA有些戒备或不太对付。保持礼貌距离，就事论事，不会主动分享私事。"),
    (40, 57,  "初识",     "普通群友/点头之交。自然随意、平和聊天，不刻意讨好也不装很熟。"),
    (58, 74,  "熟络",     "聊得来的熟人。可以自然接梗、互相调侃吐槽，语气更放松自在。"),
    (75, 89,  "亲近",     "很信任的朋友。愿意袒露真实情绪、关心对方近况，说话带点独有的偏心与默契。"),
    (90, 100, "心照不宣", "极高信任与默契的特别存在。会记住TA的小习惯和在意的事，自然流露偏爱与松弛感（但依然是独立有脾气的活人，不是无脑迎合）。"),
]


def stage_for(score: int) -> tuple[str, str]:
    s = max(0, min(100, int(score)))
    for lo, hi, name, guide in STAGES:
        if lo <= s <= hi:
            return name, guide
    return "初识", STAGES[3][3]


def render_bar(score: int, width: int = 10) -> str:
    s = max(0, min(100, int(score)))
    filled = round(s * width / 100)
    return "█" * filled + "░" * (width - filled)


# 即时情感规则（严格防误伤）
_SEVERE_ABUSE_RE = re.compile(
    r"(滚蛋|滚开|你妈|草泥马|操你|去死|傻逼|煞笔|智障|脑残|贱货|婊子|废物东西|恶心死了|闭嘴吧你|纯蠢货)",
    re.I,
)
_MILD_RUDE_RE = re.compile(
    r"(你好烦|真烦人|真蠢|有病吧|难看死了|讨厌你|不想理你|垃圾ai|人工智障|真无聊|少废话)",
    re.I,
)
_APOLOGY_RE = re.compile(
    r"(对不起|抱歉|不好意思|我错了|别生气|消消气|原谅我|刚才是我不对|跟你道歉|sorry)",
    re.I,
)
_WARM_RE = re.compile(
    r"(谢谢你|多谢|辛苦了|真可爱|好喜欢你|晚安|早安|注意休息|照顾好自己|别太累|陪你|抱抱|请你喝|请你吃|夸夸|太好了|帮大忙|安慰|开心|心疼)",
    re.I,
)

# 防刷状态（内存节流）
_LAST_POS_TS: dict[tuple[int, str], float] = {}
_DAILY_POS: dict[tuple[int, str, str], int] = {}
_DEEP_RUNNING: set[tuple[int, str]] = set()
_LAST_DEEP_TS: dict[tuple[int, str], float] = {}


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


async def init_favorability_tables() -> None:
    """幂等建表与补充 persona_user_memory 扩展列。"""
    async with database._connect() as db:
        await db.executescript(_SCHEMA)
        cols = {r[1] for r in await (await db.execute("PRAGMA table_info(persona_user_memory)")).fetchall()}
        for col, ddl in [
            ("interaction_count", "INTEGER NOT NULL DEFAULT 0"),
            ("streak_days", "INTEGER NOT NULL DEFAULT 0"),
            ("last_interact_date", "TEXT NOT NULL DEFAULT ''"),
            ("mood_note", "TEXT NOT NULL DEFAULT ''"),
            ("last_eval_at", "TEXT NOT NULL DEFAULT ''"),
            ("last_eval_count", "INTEGER NOT NULL DEFAULT 0"),
        ]:
            if col not in cols:
                await db.execute(f"ALTER TABLE persona_user_memory ADD COLUMN {col} {ddl}")
        await db.commit()


def _apply_diminishing(old_fb: int, raw_delta: int) -> int:
    """高分段正向加分边际递减，避免轻松刷到 100；负向扣分不打折。"""
    if raw_delta <= 0:
        return raw_delta
    if old_fb >= 90:
        return 1 if raw_delta >= 4 else 0
    if old_fb >= 80:
        return max(1, raw_delta // 2) if raw_delta >= 2 else (1 if raw_delta >= 2 else 0)
    if old_fb >= 70:
        return max(1, int(raw_delta * 0.7))
    return raw_delta


async def _log_change(db, persona_id: int, user_id: str, before_v: int, after_v: int,
                      reason: str, source: str = "fast", group_id: str = "") -> None:
    delta = after_v - before_v
    if delta == 0:
        return
    await db.execute(
        """INSERT INTO favorability_logs
           (persona_id, user_id, delta, before_val, after_val, reason, source, group_id, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (persona_id, str(user_id), delta, before_v, after_v, reason[:120], source, str(group_id or ""), _now_str()),
    )


async def on_interaction(
    persona_id: int,
    persona_name: str,
    user_id: str,
    user_name: str,
    user_text: str,
    assistant_reply: str = "",
    group_id: str = "",
) -> dict:
    """每次对话完成后的即时层更新：落库互动计数 + 有机即时情绪微调 + 按节奏触发深度评估。"""
    uid = str(user_id or "").strip()
    if not persona_id or not uid or uid in ("system", "0"):
        return {}

    today = date.today().isoformat()
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    now_str = _now_str()
    key = (int(persona_id), uid)

    async with database._connect() as db:
        db.row_factory = aiosqlite.Row
        # 同步维护 user_profiles 基础名片（供列表展示）
        await db.execute(
            """INSERT INTO user_profiles (user_id, name, msg_count, updated_at)
               VALUES (?, ?, 1, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                 name = CASE WHEN excluded.name != '' THEN excluded.name ELSE name END,
                 msg_count = msg_count + 1,
                 updated_at = excluded.updated_at""",
            (uid, (user_name or uid)[:60], now_str),
        )

        cur = await db.execute(
            "SELECT * FROM persona_user_memory WHERE persona_id = ? AND user_id = ?",
            (persona_id, uid),
        )
        row = await cur.fetchone()
        if row:
            old_fb = max(0, min(100, int(row["favorability"] if row["favorability"] is not None else 50)))
            icnt = int(row["interaction_count"] or 0) + 1
            last_d = str(row["last_interact_date"] or "")
            streak = int(row["streak_days"] or 0)
            if last_d == today:
                streak = max(1, streak)
            elif last_d == yesterday:
                streak = streak + 1
            else:
                streak = 1
            mood_note = str(row["mood_note"] or "")
            last_eval_cnt = int(row["last_eval_count"] or 0)
        else:
            old_fb = 50
            icnt = 1
            streak = 1
            mood_note = ""
            last_eval_cnt = 0

        txt = (user_text or "").strip()
        raw_delta = 0
        reason = ""
        now_mono = time.monotonic()
        day_key = (int(persona_id), uid, today)
        daily_pos = _DAILY_POS.get(day_key, 0)
        last_pos = _LAST_POS_TS.get(key, 0.0)

        # ① 严重辱骂（即时明显扣分，不受防刷限制）
        if _SEVERE_ABUSE_RE.search(txt):
            raw_delta = -7
            reason = "言语冒犯辱骂"
            mood_note = "刚才对方说话很难听，心里很不痛快"
        # ② 明显不耐烦/讽刺贬损
        elif _MILD_RUDE_RE.search(txt):
            raw_delta = -3
            reason = "态度敷衍带刺"
            mood_note = "刚才对方语气有点冲"
        # ③ 冲突后诚恳道歉
        elif (old_fb <= 48 or "难听" in mood_note or "冲" in mood_note) and _APOLOGY_RE.search(txt):
            if now_mono - last_pos >= 120:
                raw_delta = 4 if old_fb > 0 else 8
                reason = "诚恳道歉缓和关系"
                mood_note = "对方道了歉，气消了一点"
        # ④ 温暖真诚互动（带 3 分钟冷却 + 每日 +8 上限）
        elif len(txt) >= 6 and _WARM_RE.search(txt):
            if (now_mono - last_pos >= 180) and daily_pos < 8:
                raw_delta = 2 if len(txt) >= 16 else 1
                reason = "温暖贴心的互动"
                mood_note = "聊得挺舒心"
        # ⑤ 正常有实质内容的持续闲聊（偶发细水长流 +1，严格冷却 8 分钟）
        elif len(txt) >= 18 and old_fb < 70 and (now_mono - last_pos >= 480) and daily_pos < 6:
            raw_delta = 1
            reason = "日常自然交流增进熟悉"

        delta = _apply_diminishing(old_fb, raw_delta)
        new_fb = max(0, min(100, old_fb + delta))
        if delta < 0:
            _LAST_POS_TS.pop(key, None)
        elif delta > 0:
            _LAST_POS_TS[key] = now_mono
            _DAILY_POS[day_key] = daily_pos + delta

        stage_name, _ = stage_for(new_fb)

        await db.execute(
            """INSERT INTO persona_user_memory
               (persona_id, user_id, favorability, relationship_stage, interaction_count,
                streak_days, last_interact_date, mood_note, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(persona_id, user_id) DO UPDATE SET
                 favorability = excluded.favorability,
                 relationship_stage = excluded.relationship_stage,
                 interaction_count = excluded.interaction_count,
                 streak_days = excluded.streak_days,
                 last_interact_date = excluded.last_interact_date,
                 mood_note = CASE WHEN excluded.mood_note != '' THEN excluded.mood_note ELSE mood_note END,
                 updated_at = excluded.updated_at""",
            (persona_id, uid, new_fb, stage_name, icnt, streak, today, mood_note, now_str),
        )
        if delta != 0:
            await _log_change(db, persona_id, uid, old_fb, new_fb, reason, "fast", group_id)
        await db.commit()

    # 达到 6 次新互动且距上次深度评估 >= 10 分钟 → 后台触发一次深度 AI 情感与里程碑评估
    need_deep = (icnt - last_eval_cnt) >= 6 and (time.monotonic() - _LAST_DEEP_TS.get(key, 0.0) >= 600)
    if need_deep and key not in _DEEP_RUNNING:
        asyncio.create_task(
            maybe_deep_eval(persona_id, persona_name, uid, user_name, group_id=group_id)
        )

    return {
        "favorability": new_fb,
        "delta": delta,
        "stage": stage_name,
        "interaction_count": icnt,
        "streak_days": streak,
    }


async def maybe_deep_eval(
    persona_id: int,
    persona_name: str,
    user_id: str,
    user_name: str,
    group_id: str = "",
) -> None:
    """后台异步深度好感评估：聚合该 QQ 号在全群+私聊中与本角色的近期对话，更新心里话/里程碑/事实。"""
    uid = str(user_id or "").strip()
    key = (int(persona_id), uid)
    if key in _DEEP_RUNNING:
        return
    _DEEP_RUNNING.add(key)
    _LAST_DEEP_TS[key] = time.monotonic()

    try:
        # 1) 检查记忆分析配置与低价模型
        enabled = (await database.get_setting("memory_analyze_enabled", "true") or "true").lower() == "true"
        if not enabled:
            return
        base = (await database.get_setting("llm_api_base", "") or "").strip().rstrip("/")
        api_key = (await database.get_setting("llm_api_key", "") or "").strip()
        model = (await database.get_setting("memory_analyze_model", "") or "agy-gemini-2.5-flash-lite").strip()
        if not base or not api_key or not model:
            return

        # 2) 拉取该 QQ 号跨全群+私聊与本角色的最近 16 条对话片段
        async with database._connect() as db:
            db.row_factory = aiosqlite.Row
            pm = await (await db.execute(
                "SELECT * FROM persona_user_memory WHERE persona_id = ? AND user_id = ?",
                (persona_id, uid),
            )).fetchone()
            cur_fb = max(0, min(100, int(pm["favorability"] if pm and pm["favorability"] is not None else 50)))
            cur_att = str(pm["attitude"] or "") if pm else ""
            cur_icnt = int(pm["interaction_count"] or 0) if pm else 0

            # 拉取该用户与该角色的最近对话（跨 session_id 按 user_id 聚合！）
            c_rows = await (await db.execute(
                """SELECT session_id, role, content, created_at
                   FROM conversations
                   WHERE persona_id = ? AND user_id = ?
                   ORDER BY id DESC LIMIT 16""",
                (persona_id, uid),
            )).fetchall()

        if len(c_rows) < 4:
            return

        dialog_lines = []
        for r in reversed(c_rows):
            who = user_name if r["role"] == "user" else persona_name
            where = "私聊" if str(r["session_id"]).startswith("private_") else "群聊"
            dialog_lines.append(f"[{where}] {who}: {str(r['content'] or '').replace('|||', ' / ')[:140]}")

        prompt = f"""你正在以角色「{persona_name}」的内心视角，评估你对用户「{user_name}」（QQ:{uid}）的真实好感度变化与印象。
当前好感度：{cur_fb}/100（{stage_for(cur_fb)[0]}）
此前对TA的印象：{cur_att or '初次建立印象'}

以下是最近你们的真实互动记录（可能跨群或私聊）：
{chr(10).join(dialog_lines)}

请严格输出合法 JSON（不要 markdown 代码块或多余文字）：
{{
  "delta": 整数（-10 到 +8；普通闲聊给 0 到 +2；真诚关心/共鸣/帮忙给 +3 到 +6；冷漠敷衍/冒犯/惹人不快给 -3 到 -10；80分以上很难继续涨）,
  "attitude": "第一人称写 1~2 句对TA的真实心里话（40~90字，带角色性格，像真人内心吐槽或认可，禁止套话）",
  "mood_note": "当下对TA的一句话短期印象（<=20字）",
  "milestone": "只有真的发生值得铭记的转折/约定/共同经历时写1句（<=45字），普通闲聊留空字符串",
  "fact": "关于TA的客观长期事实（如作息/喜好/职业/宠物等，<=35字），没有则留空字符串"
}}"""

        async with httpx.AsyncClient(timeout=35) as cli:
            resp = await cli.post(
                f"{base}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "temperature": 0.3,
                    "max_tokens": 500,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            if resp.status_code != 200:
                logger.debug("[favor] 深度评估 HTTP %d", resp.status_code)
                return
            raw = (((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()

        m = re.search(r"\{[\s\S]*\}", raw)
        if not m:
            return
        data = json.loads(m.group(0))
        raw_delta = max(-10, min(8, int(data.get("delta") or 0)))
        delta = _apply_diminishing(cur_fb, raw_delta)
        new_fb = max(0, min(100, cur_fb + delta))
        new_att = str(data.get("attitude") or "").strip()[:220] or cur_att
        mood_note = str(data.get("mood_note") or "").strip()[:50]
        milestone = str(data.get("milestone") or "").strip()[:80]
        fact = str(data.get("fact") or "").strip()[:70]
        stage_name, _ = stage_for(new_fb)
        now_str = _now_str()

        async with database._connect() as db:
            await db.execute(
                """UPDATE persona_user_memory
                   SET favorability = ?, relationship_stage = ?, attitude = ?,
                       mood_note = CASE WHEN ? != '' THEN ? ELSE mood_note END,
                       last_eval_at = ?, last_eval_count = ?, updated_at = ?
                   WHERE persona_id = ? AND user_id = ?""",
                (new_fb, stage_name, new_att, mood_note, mood_note, now_str, cur_icnt, now_str, persona_id, uid),
            )
            if delta != 0:
                await _log_change(db, persona_id, uid, cur_fb, new_fb, mood_note or "阶段性互动情感评估", "ai_eval", group_id)
            await db.commit()

        if milestone:
            await database.add_persona_milestone(persona_id, uid, milestone)
        if fact:
            await database.add_persona_user_facts(persona_id, uid, [{"category": "印象", "fact": fact, "weight": 2}])

        logger.info("[favor] 深度评估完成 %s×%s: %d -> %d (%+d, %s)",
                    persona_name, user_name or uid, cur_fb, new_fb, delta, stage_name)
    except Exception as e:
        logger.debug("[favor] 深度评估异常（忽略）：%s", e)
    finally:
        _DEEP_RUNNING.discard(key)


async def admin_set_favorability(
    persona_id: int,
    user_id: str,
    favorability: int,
    attitude: str | None = None,
    mood_note: str | None = None,
    reason: str = "管理员手动调整",
) -> dict:
    """管理员/指令手动设定好感度（同步写入阶段与日志）。"""
    uid = str(user_id or "").strip()
    val = max(0, min(100, int(favorability)))
    stage_name, _ = stage_for(val)
    now_str = _now_str()

    async with database._connect() as db:
        db.row_factory = aiosqlite.Row
        row = await (await db.execute(
            "SELECT favorability, attitude, mood_note FROM persona_user_memory WHERE persona_id = ? AND user_id = ?",
            (persona_id, uid),
        )).fetchone()
        old_fb = int(row["favorability"]) if row and row["favorability"] is not None else 50
        final_att = attitude if attitude is not None else (str(row["attitude"] or "") if row else "")
        final_mood = mood_note if mood_note is not None else (str(row["mood_note"] or "") if row else "")

        await db.execute(
            """INSERT INTO persona_user_memory
               (persona_id, user_id, favorability, relationship_stage, attitude, mood_note, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(persona_id, user_id) DO UPDATE SET
                 favorability = excluded.favorability,
                 relationship_stage = excluded.relationship_stage,
                 attitude = excluded.attitude,
                 mood_note = excluded.mood_note,
                 updated_at = excluded.updated_at""",
            (persona_id, uid, val, stage_name, final_att, final_mood, now_str),
        )
        if val != old_fb:
            await _log_change(db, persona_id, uid, old_fb, val, reason, "admin", "")
        await db.commit()
    return {"persona_id": persona_id, "user_id": uid, "favorability": val, "stage": stage_name}


async def get_recent_logs(persona_id: int, user_id: str, limit: int = 5) -> list[dict]:
    async with database._connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            """SELECT delta, before_val, after_val, reason, source, created_at
               FROM favorability_logs
               WHERE persona_id = ? AND user_id = ?
               ORDER BY id DESC LIMIT ?""",
            (persona_id, str(user_id), limit),
        )
        return [dict(r) for r in await cur.fetchall()]


async def format_favor_card(persona_id: int, persona_name: str, user_id: str, display_name: str) -> str:
    """生成高可读性的 /好感 查询卡片文本。"""
    pm = await database.get_persona_user_memory(persona_id, user_id) or {}
    fb = max(0, min(100, int(pm.get("favorability") if pm.get("favorability") is not None else 50)))
    stage, _ = stage_for(fb)
    bar = render_bar(fb)
    icnt = int(pm.get("interaction_count") or 0)
    streak = int(pm.get("streak_days") or 0)
    att = (pm.get("attitude") or "").strip()
    mood = (pm.get("mood_note") or "").strip()
    mls = await database.get_persona_milestones(persona_id, user_id, limit=2)
    logs = await get_recent_logs(persona_id, user_id, limit=3)

    lines = [
        f"「{display_name}」×「{persona_name}」",
        f"好感度：{bar} {fb}/100（{stage}）",
    ]
    if icnt > 0:
        lines.append(f"互动：{icnt} 次" + (f" · 连续 {streak} 天" if streak > 1 else ""))
    if att:
        lines.append(f"心里话：{att}")
    if mood:
        lines.append(f"近期印象：{mood}")
    if mls:
        lines.append("共同记忆：" + " / ".join(mls[:2]))
    if logs:
        l_txt = "；".join(f"{'+' if x['delta']>0 else ''}{x['delta']}({x['reason']})" for x in logs)
        lines.append(f"近期变动：{l_txt}")
    return "\n".join(lines)
