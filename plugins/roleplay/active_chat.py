"""主动搭话 v2 —— 事件驱动 + 四层时间判断 + 信号打分。

────────────────────────────────────────────────────────
旧版实测出来的问题
    750 次触发 / 49 天。按小时分布几乎是平的：凌晨 0-6 点占 26%，4 点还有 24 次
    中位间隔 37.6 分钟（等于「每 40 分钟准时冒一句」），88 次间隔 < 10 分钟
    Top10 高频回复全是逐字重复，最多的一条出现 5 次
    单群最近 7 天 95 次 ≈ 每 1.7 小时一次
    说的是「你们的台词已经没法听了」「又是这些毫无意义的复读」
    —— 它在对着聊天记录做元评论，不是参与对话

根因三条
    1. 触发条件是「100 条里有人发了 ≥20 条」→ 这是刷屏检测器，不是「值得我插话」检测器。
       它最容易被「一个人自说自话」触发（而那恰恰最不该插话）；
       健康的多人对话（5 人各 4 条）永远不触发。
    2. 完全没有时间感：无作息、无「群现在活跃吗」、无每日配额，只有冷却。
       而冷却本身还有两个洞：重启后 gid 不在 _last_active 会整个跳过冷却；
       elapsed ≥ max_cooldown 时无条件触发。
    3. prompt 让它在「看群聊」而不是「在群里」，且上下文里没有它自己刚说过什么。

────────────────────────────────────────────────────────
本版
    架构：收到消息 → 给该群排一个「可能开口时机」（延迟 20~300 秒）→ 到点重新判定。
          不再定时轮询；天然带新鲜度；每群独立排队，公平；延迟可控（像「想了一下才开口」）。

    四层时间
        ① 作息      静默时段不说话（默认 23:30-08:00），支持按角色覆盖
        ② 活跃窗口  距最后一条真人发言超过 max_idle 就放弃（话题散了）
        ③ 低概率节奏 每次时机只有 reply_chance 概率真开口（默认 0.02），
                     并随当日已说次数线性衰减 —— 不会一早上把配额用光
        ④ 每日配额  每群每天硬上限（默认 15）

    信号打分：p = reply_chance × (1 + 被点名×9 + 关键词×4 + 有人发问×2) × 衰减
        被点名最高；其次命中角色设定关键词；其次有人提问；
        什么都没有时也保留基础概率，「就是想说一句」也是真人行为。

    防复读：上下文里明确列出「你刚才在这个群里说过什么」，并要求接**最新**那条。

    状态全部走 DB（每日次数、上次发言时间从 conversations 表查），重启不丢。

所有参数都在后台 settings 表里，改完即时生效（有 10 秒缓存）。
设 active_chat_dry_run=true 可以只观察不发言，用来调参。
"""
import re
import json
import random
import asyncio
from datetime import datetime, timedelta
from collections import defaultdict

from nonebot import on_message, get_bot, get_driver
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, Message, MessageSegment
from nonebot.rule import Rule
from nonebot.log import logger   # 用 nonebot 的 loguru：stdlib logging 的 INFO 会被拦截掉看不见

from core import database, llm

# 主动搭话在 conversations 里的标记（与 core/database.py 保持一致）
MARK = getattr(database, "PROACTIVE_MARK", "[机器人主动加入群聊]")

# 群消息记录任务引用表（防 GC）
_record_tasks: set = set()
IMG_RE = re.compile(r"\[图[:：]\s*(.+?)\s*\]")

# ── 运行态 ──────────────────────────────────────────────────
# {group_id: [{"name","uid","text","at","bot"}, ...]}
_msg_buffer: dict[str, list] = defaultdict(list)
BUFFER_SIZE = 100

# 每群最多一个待定的「可能开口时机」
_pending: dict[str, asyncio.Task] = {}

# 每日次数 / 上次发言时间的缓存（真值在 DB，这里只为少查几次）
_stats_cache: dict[str, tuple] = {}
STATS_TTL = 30

# settings 读取缓存：_capture 对每条群消息都会读配置，不缓存会每条消息查十几次 DB
_cfg_cache: dict = {"at": None, "cfg": None}
CFG_TTL = 10

DEFAULTS = {
    "active_chat_enabled": "true",
    # ① 作息
    "active_chat_quiet_start": "23:30",
    "active_chat_quiet_end": "08:00",
    "active_chat_persona_quiet": "",       # JSON: {"角色名": ["23:00","09:00"]}，留空用全局
    # ② 排期与活跃窗口
    "active_chat_delay_min_sec": "20",
    "active_chat_delay_max_sec": "300",
    "active_chat_min_idle_sec": "0",       # >0 表示只在有停顿时才插话
    "active_chat_max_idle_sec": "300",     # 超过这么久说明话题散了，放弃
    # ③ 节奏
    "active_chat_reply_chance": "0.02",
    "active_chat_min_gap_min": "20",
    # ④ 配额
    "active_chat_daily_cap": "15",
    # 信号权重
    "active_chat_signal_named": "9",
    "active_chat_signal_keyword": "4",
    "active_chat_signal_question": "2",
    # 上下文
    "active_chat_scan_recent": "20",
    # 作用域（本次按要求保持不变：black = 列出的群不参与）
    "active_chat_group_mode": "off",
    "active_chat_groups": "",
    # 观察模式
    "active_chat_dry_run": "false",
}


def _truthy(v) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "on")


# 按群的活跃模式覆盖（2026-11-02）
# {gid: {"active_chat_reply_chance": 0.55, ...}} —— 只存该群被覆盖的键
_GROUP_OVERRIDE: dict = {}

# 覆盖值如何写回 cfg 字段（键名 → cfg 字段 + 转换）
_OVERRIDE_FIELDS = {
    "active_chat_reply_chance": ("chance", float),
    "active_chat_min_gap_min": ("min_gap", lambda v: int(float(v)) * 60),
    "active_chat_daily_cap": ("cap", int),
    "active_chat_delay_min_sec": ("delay_min", int),
    "active_chat_delay_max_sec": ("delay_max", int),
    "active_chat_quiet_start": ("quiet_start", str),
    "active_chat_quiet_end": ("quiet_end", str),
    "active_chat_signal_named": ("w_named", float),
    "active_chat_signal_keyword": ("w_keyword", float),
    "active_chat_signal_question": ("w_question", float),
    "active_chat_min_idle_sec": ("min_idle", int),
    "active_chat_max_idle_sec": ("max_idle", int),
}


def _apply_group_override(base: dict, gid: str) -> dict:
    """把该群的活跃覆盖叠加到基础配置上。返回新 dict（不改原对象）。"""
    ov = _GROUP_OVERRIDE.get(gid)
    if not ov:
        return base
    cfg = dict(base)
    for key, val in ov.items():
        field_info = _OVERRIDE_FIELDS.get(key)
        if not field_info:
            continue
        field, conv = field_info
        try:
            cfg[field] = conv(val)
        except Exception:
            continue
    # delay_max 不能小于 delay_min
    if cfg.get("delay_max", 0) < cfg.get("delay_min", 0):
        cfg["delay_max"] = cfg["delay_min"]
    # max_idle 不能小于 min_idle
    if cfg.get("max_idle", 0) < cfg.get("min_idle", 0):
        cfg["max_idle"] = cfg["min_idle"] + 1
    return cfg


async def _get_cfg(force: bool = False, gid: str = "") -> dict:
    """读配置。带 10 秒缓存 —— _capture 对每条群消息都调用它。

    2026-11-02：加了 gid 参数，支持**按群覆盖**（活跃模式用）。
    不带 gid 时返回纯全局配置。
    """
    now = datetime.now()
    if not force and _cfg_cache["cfg"] is not None and _cfg_cache["at"] \
            and (now - _cfg_cache["at"]).total_seconds() < CFG_TTL:
        base = _cfg_cache["cfg"]
        # 缓存命中也要叠加该群的覆盖（覆盖在内存里，变了要立刻生效）
        return _apply_group_override(base, gid) if gid else base

    g = database.get_setting

    async def num(key):
        raw = await g(key, DEFAULTS[key])
        try:
            return float(str(raw).strip() or DEFAULTS[key])
        except Exception:
            return float(DEFAULTS[key])

    cfg = {
        "enabled": _truthy(await g("active_chat_enabled", DEFAULTS["active_chat_enabled"])),
        "quiet_start": (await g("active_chat_quiet_start", DEFAULTS["active_chat_quiet_start"])).strip(),
        "quiet_end": (await g("active_chat_quiet_end", DEFAULTS["active_chat_quiet_end"])).strip(),
        "w_named": await num("active_chat_signal_named"),
        "w_keyword": await num("active_chat_signal_keyword"),
        "w_question": await num("active_chat_signal_question"),
        "chance": min(1.0, max(0.0, await num("active_chat_reply_chance"))),
        "dry_run": _truthy(await g("active_chat_dry_run", DEFAULTS["active_chat_dry_run"])),
    }

    cfg["delay_min"] = max(1, int(await num("active_chat_delay_min_sec")))
    cfg["delay_max"] = max(cfg["delay_min"], int(await num("active_chat_delay_max_sec")))
    cfg["min_idle"] = max(0, int(await num("active_chat_min_idle_sec")))
    cfg["max_idle"] = max(cfg["min_idle"] + 1, int(await num("active_chat_max_idle_sec")))
    cfg["min_gap"] = max(0, int(await num("active_chat_min_gap_min"))) * 60
    cfg["cap"] = max(1, int(await num("active_chat_daily_cap")))
    cfg["scan"] = max(5, int(await num("active_chat_scan_recent")))

    groups_raw = (await g("active_chat_groups", DEFAULTS["active_chat_groups"])).strip()
    mode = (await g("active_chat_group_mode", DEFAULTS["active_chat_group_mode"])).strip().lower()
    ids = {s.strip() for s in groups_raw.split(",") if s.strip()}
    cfg["allow"], cfg["deny"] = None, set()
    if ids:
        if mode in ("white", "whitelist"):
            cfg["allow"] = ids
        elif mode in ("black", "blacklist"):
            cfg["deny"] = ids

    pq = {}
    raw_pq = (await g("active_chat_persona_quiet", DEFAULTS["active_chat_persona_quiet"])).strip()
    if raw_pq:
        try:
            pq = json.loads(raw_pq)
        except Exception:
            logger.warning("[active-chat] active_chat_persona_quiet 不是合法 JSON，已忽略")
    cfg["persona_quiet"] = pq

    _cfg_cache["at"], _cfg_cache["cfg"] = now, cfg
    return _apply_group_override(cfg, gid) if gid else cfg


def _in_scope(gid: str, cfg: dict) -> bool:
    """白名单（allow 非空时仅名单内）/ 黑名单（deny 排除名单内）/ 全开。"""
    if cfg.get("allow") is not None:
        return gid in cfg["allow"]
    return gid not in (cfg.get("deny") or set())


# ── 时间层① 作息 ────────────────────────────────────────────

def _hm(s: str):
    try:
        h, m = str(s).split(":")
        h, m = int(h), int(m)
        if 0 <= h < 24 and 0 <= m < 60:
            return h * 60 + m
    except Exception:
        pass
    return None


def _in_quiet(now: datetime, start: str, end: str) -> bool:
    a, b = _hm(start), _hm(end)
    if a is None or b is None or a == b:
        return False
    t = now.hour * 60 + now.minute
    if a > b:            # 跨零点，例如 23:30 - 08:00
        return t >= a or t < b
    return a <= t < b


def _is_quiet(now: datetime, cfg: dict, persona) -> bool:
    """角色级作息优先于全局。"""
    pname = ((persona or {}).get("name") or "").strip()
    pq = cfg.get("persona_quiet") or {}
    win = pq.get(pname) if pname else None
    if isinstance(win, (list, tuple)) and len(win) >= 2:
        return _in_quiet(now, win[0], win[1])
    return _in_quiet(now, cfg["quiet_start"], cfg["quiet_end"])


# ── 状态（走 DB，重启安全）──────────────────────────────────

async def _stats(session_id: str) -> dict:
    now = datetime.now()
    hit = _stats_cache.get(session_id)
    if hit and (now - hit[0]).total_seconds() < STATS_TTL:
        return hit[1]
    try:
        st = await database.get_proactive_stats(session_id, today_prefix=now.strftime("%Y-%m-%d"))
    except Exception:
        st = {"today": 0, "last_at": None}
    _stats_cache[session_id] = (now, st)
    return st


def _parse_ts(s):
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(str(s)[:26], fmt)
        except Exception:
            continue
    return None


def _last_human_at(msgs):
    for m in reversed(msgs):
        if not m.get("bot"):
            return m.get("at")
    return None


# ── 信号打分 ────────────────────────────────────────────────

def _signal_score(cfg: dict, persona: dict, recent: list):
    """返回 (加分, 命中信号名列表)。最终概率 = chance × (1 + 加分)。

    被点名按远近分档：最近 4 条内点到名字算全分，更早（仍在扫描窗口内）算半分 ——
    「刚才有人叫我」和「20 条前聊到过我」不是一回事。
    """
    score, hits = 0.0, []

    names = [(persona.get(k) or "").strip() for k in ("name", "nickname")]
    names = [n for n in names if len(n) >= 2]
    human = [m for m in recent if not m.get("bot")]
    blob = "\n".join(m.get("text", "") for m in human)
    near = "\n".join(m.get("text", "") for m in human[-4:])

    if names:
        hit_near = [n for n in names if n in near]
        if hit_near:
            score += cfg["w_named"]
            hits.append("刚被点名(%s)" % hit_near[0])
        else:
            hit_old = [n for n in names if n in blob]
            if hit_old:
                score += cfg["w_named"] * 0.5
                hits.append("聊到过我(%s)" % hit_old[0])

    try:
        kws = json.loads(persona.get("lore_keywords") or "[]")
    except Exception:
        kws = []
    kws = [str(k).strip() for k in kws if len(str(k).strip()) >= 2]
    mk = [k for k in kws if k in near] or [k for k in kws if k in blob]
    if mk:
        score += cfg["w_keyword"]
        hits.append("关键词(%s)" % "、".join(mk[:3]))

    tail = human[-1] if human else None
    if tail:
        t = tail.get("text", "")
        if ("?" in t or "？" in t) and any(
                w in t for w in ("吗", "呢", "什么", "怎么", "为什么", "谁", "哪", "多少", "如何", "是不是")):
            score += cfg["w_question"]
            hits.append("有人提问")

    return score, hits




# ══════════════════════════════════════════════════
# 活跃模式（2026-11-02 新增）
# ══════════════════════════════════════════════════
# /活跃 → 在这个群高强度参与，像正常群友一样说话
# /停止 → 恢复
# 1 小时后自动结束
#
# 实现：临时覆盖 active_chat 的配置，复用已有的全部主动聊天逻辑
# （活跃窗口、信号评分、上下文构造、防复读都不用重写）

_ACTIVE_MODE: dict = {}          # {gid: {"until": datetime, "task": Task, "saved": dict}}
ACTIVE_DURATION_SEC = 3600       # 1 小时

_ACTIVE_OVERRIDE = {
    "active_chat_enabled": "true",
    "active_chat_reply_chance": "0.55",      # 正常 0.02 → 高得多
    "active_chat_min_gap_min": "2",          # 正常 20 分钟 → 2 分钟
    "active_chat_daily_cap": "999",          # 正常 15 → 几乎不限
    "active_chat_delay_min_sec": "8",        # 正常 20 → 8 秒
    "active_chat_delay_max_sec": "45",       # 正常 300 → 45 秒
    "active_chat_quiet_start": "00:00",      # 绕过安静时段
    "active_chat_quiet_end": "00:00",
    "active_chat_signal_named": "14",        # 被点名更容易接话
    "active_chat_signal_keyword": "8",
    "active_chat_signal_question": "5",
    "active_chat_min_idle_sec": "0",         # 不需要停顿
    "active_chat_max_idle_sec": "600",       # 话题窗口放宽到 10 分钟
}

_SAVE_KEYS = tuple(_ACTIVE_OVERRIDE.keys())


def _active_remaining(gid: str) -> int:
    """剩余秒数，0 = 未开启。"""
    info = _ACTIVE_MODE.get(gid)
    if not info:
        return 0
    left = (info["until"] - datetime.now()).total_seconds()
    return max(0, int(left))


async def _active_start(gid: str) -> tuple[bool, int]:
    """开启活跃模式。返回 (是否新开启, 剩余秒数)。"""
    if gid in _ACTIVE_MODE:
        _ACTIVE_MODE[gid]["until"] = datetime.now() + timedelta(seconds=ACTIVE_DURATION_SEC)
        return False, ACTIVE_DURATION_SEC

    # ═══ 2026-11-02：按群隔离 —— 只写内存，不碰全局 settings ═══
    _GROUP_OVERRIDE[gid] = dict(_ACTIVE_OVERRIDE)
    written = list(_ACTIVE_OVERRIDE.keys())

    # 清该群统计缓存（配额从今天算起）
    _stats_cache.pop(gid, None)

    # 马上排一次开口时机
    _schedule(gid, random.randint(8, 20))

    task = asyncio.create_task(_active_auto_stop(gid))
    _ACTIVE_MODE[gid] = {
        "until": datetime.now() + timedelta(seconds=ACTIVE_DURATION_SEC),
        "task": task,
    }
    logger.warning("[活跃] 群 {} 开启活跃模式（写入 {} 项配置），{} 秒后自动停止",
                   gid, len(written), ACTIVE_DURATION_SEC)
    return True, ACTIVE_DURATION_SEC


async def _active_stop(gid: str) -> dict | None:
    """关闭活跃模式，恢复原配置。"""
    info = _ACTIVE_MODE.pop(gid, None)
    if not info:
        return None

    t = info.get("task")
    if t and not t.done():
        t.cancel()

    p = _pending.pop(gid, None)
    if p and not p.done():
        p.cancel()

    # 按群隔离：删掉本群的覆盖即可，全局配置从未被改动
    _GROUP_OVERRIDE.pop(gid, None)
    _stats_cache.pop(gid, None)

    logger.warning("[活跃] 群 {} 关闭活跃模式", gid)
    return info


async def _active_auto_stop(gid: str) -> None:
    """到时间自动停止并播报。"""
    try:
        await asyncio.sleep(ACTIVE_DURATION_SEC)
    except asyncio.CancelledError:
        return
    info = await _active_stop(gid)
    if not info:
        return
    try:
        bot = get_bot()
        await bot.call_api("send_group_msg", group_id=int(gid),
                           message="（活跃模式结束啦，我先潜水去～）")
    except Exception as e:
        logger.debug("[活跃] 播报失败: {}", e)


# ── 命令 ──────────────────────────────────────────────
from nonebot import on_command

active_cmd = on_command("活跃", priority=9, block=True)


@active_cmd.handle()
async def _cmd_active(bot: Bot, event: GroupMessageEvent):
    gid = str(event.group_id)
    is_new, dur = await _active_start(gid)
    left = _active_remaining(gid)
    mins = max(1, left // 60)
    if is_new:
        await active_cmd.finish(
            "好，我现在开始活跃～\n"
            "会像正常群友一样接话，想停就说「/停止」\n"
            "（%d 分钟后自动结束）" % mins)
    else:
        await active_cmd.finish("活跃模式已经开着啦，帮你续到 %d 分钟后" % mins)


stop_cmd = on_command("停止", aliases={"闭嘴", "安静"}, priority=9, block=True)


@stop_cmd.handle()
async def _cmd_stop(bot: Bot, event: GroupMessageEvent):
    gid = str(event.group_id)
    info = await _active_stop(gid)
    if info:
        await stop_cmd.finish("好，我潜水了～")
    else:
        await stop_cmd.finish("（现在本来就没在活跃）")


active_status_cmd = on_command("活跃状态", priority=9, block=True)


@active_status_cmd.handle()
async def _cmd_active_status(bot: Bot, event: GroupMessageEvent):
    gid = str(event.group_id)
    left = _active_remaining(gid)
    if left:
        await active_status_cmd.finish("活跃中，还剩 %d 分 %d 秒" % (left // 60, left % 60))
    else:
        await active_status_cmd.finish("没在活跃模式")


# ── 捕获 + 排期 ─────────────────────────────────────────────

async def _is_group_msg(event) -> bool:
    return isinstance(event, GroupMessageEvent)


all_msg = on_message(rule=Rule(_is_group_msg), priority=101, block=False)


# 生图命令前缀：这些不该进入「活跃聊天」的日程池，否则会被当聊天素材处理
_DRAW_PREFIXES = ("画：", "画:", "正向提示词：", "正向提示词:")


@all_msg.handle()
async def _capture(event: GroupMessageEvent):
    text = event.get_plaintext().strip()
    if not text or text.startswith("/"):
        return
    # 生图命令跳过（不参与主动聊天判定，也不做总结素材）
    if any(text.startswith(p) for p in _DRAW_PREFIXES):
        return

    gid = str(event.group_id)
    sender = event.sender
    name = sender.card or sender.nickname or str(event.user_id)

    # 所有群的群消息都持久化（供群聊总结用），不受作用域限制
    # 注意：不能把 ensure_future 包在 try 里 —— 异步任务的异常不在调用点抛出，
    # except 抓不到。改成持有引用 + done_callback 里记录失败。
    async def _rec_both():
        await database.record_group_message(gid, str(event.user_id), name, text)
        from core import user_tracker as _ut
        await _ut.record_activity(str(event.user_id), gid, name, text)

    _t = asyncio.ensure_future(_rec_both())
    _record_tasks.add(_t)

    def _on_record_done(task):
        _record_tasks.discard(task)
        if not task.cancelled() and task.exception():
            logger.debug("[active] 记录群消息失败：%s", task.exception())

    _t.add_done_callback(_on_record_done)

    try:
        cfg = await _get_cfg(gid=gid)
    except Exception:
        return
    if not _in_scope(gid, cfg):
        return

    buf = _msg_buffer[gid]
    buf.append({"name": name, "uid": str(event.user_id),
                "text": text, "at": datetime.now(), "bot": False})
    if len(buf) > BUFFER_SIZE:
        del buf[:len(buf) - BUFFER_SIZE]

    # 排一个「可能开口的时机」；该群已有待定时机就不重复排
    if cfg["enabled"] and gid not in _pending:
        _schedule(gid, random.randint(cfg["delay_min"], cfg["delay_max"]))


def _schedule(gid: str, delay: int):
    t = asyncio.create_task(_fire_later(gid, delay))
    _pending[gid] = t
    t.add_done_callback(lambda _t: _pending.pop(gid, None))


async def _fire_later(gid: str, delay: int):
    try:
        await asyncio.sleep(delay)
    except asyncio.CancelledError:
        return
    try:
        await _maybe_speak(gid)
    except Exception as e:
        logger.warning(f"[active-chat] 判定异常 {gid}: {e}")


# ── 到点判定 ────────────────────────────────────────────────

async def _maybe_speak(gid: str):
    now = datetime.now()
    cfg = await _get_cfg(gid=gid)
    if not cfg["enabled"] or not _in_scope(gid, cfg):
        return

    msgs = _msg_buffer.get(gid) or []
    if len(msgs) < 3:
        return

    last_at = _last_human_at(msgs)
    if not last_at:
        return
    idle = (now - last_at).total_seconds()

    # ② 活跃窗口
    if idle > cfg["max_idle"]:
        return                                   # 话题散了；等新消息重新排期
    if cfg["min_idle"] and idle < cfg["min_idle"]:
        return                                   # 刚有人说完，可能还在打字

    session_id = "group_%s" % gid

    try:
        if await database.get_special_state(session_id):
            return
    except Exception:
        pass

    persona = await database.get_current_persona(session_id)
    if not persona:
        return

    # ① 作息
    if _is_quiet(now, cfg, persona):
        return

    st = await _stats(session_id)

    # ④ 每日配额
    if st["today"] >= cfg["cap"]:
        return

    # 最短间隔
    last_speak = _parse_ts(st["last_at"])
    if last_speak and (now - last_speak).total_seconds() < cfg["min_gap"]:
        return

    recent = msgs[-cfg["scan"]:]
    score, hits = _signal_score(cfg, persona, recent)

    # ③ 低概率 + 向配额平滑衰减（避免一早上把 15 次用光）
    taper = max(0.05, 1.0 - st["today"] / cfg["cap"])
    p = min(1.0, cfg["chance"] * (1.0 + score) * taper)
    roll = random.random()
    if roll >= p:
        return

    await _speak(gid, session_id, persona, recent, hits, st, p, roll, cfg)


# ── 真正发言 ────────────────────────────────────────────────

async def _speak(gid, session_id, persona, recent, hits, st, p, roll, cfg):
    chat_log = "\n".join(
        "[%s] %s: %s" % (m["at"].strftime("%H:%M"), m["name"], m["text"]) for m in recent)

    # 明确给出「你刚说过什么」—— 治逐字复读的关键，旧版上下文里完全没有
    try:
        mine = await database.get_recent_proactive_replies(session_id, limit=3)
    except Exception:
        mine = []
    mine_block = ""
    if mine:
        mine_block = ("\n你刚才在这个群里已经说过这些了：\n"
                      + "\n".join("- " + t.replace("|||", " ")[:120] for t in mine)
                      + "\n不要再重复上面这些内容或说法。\n")

    tail = next((m for m in reversed(recent) if not m.get("bot")), None)
    last_uid = tail["uid"] if tail else ""
    last_name = tail["name"] if tail else "某人"

    context = (
        "你就在这个群里，和大家一起聊天。下面是大家刚才说的话（按时间顺序）：\n\n"
        + chat_log + "\n"
        + mine_block + "\n"
        + "现在自然地接一句。要求：\n"
        + "- 接住最新那条消息（%s 说的），不要接更早的\n" % last_name
        + "- 就像群里一个真实的人随口插一句；别说教、别总结大家聊了什么、"
          "不要点评「你们在聊这些啊」\n"
        + "- 不要 @ 任何人\n"
        + "- 可以配合 [图:关键词] 发一张表情包\n"
        + "- 默认直接说 1 句自然随口的话（就像真人突然插嘴）；只有确实要补刀或配图时才用 ||| 发第 2 条，切忌机械套路"
    )

    max_history = int(await database.get_setting("llm_max_history", "20"))
    history = await database.get_history(session_id, persona["id"], limit=max_history)

    model = persona.get("model", "") or None
    temperature = persona.get("temperature")

    async def _ask(extra: str = ""):
        try:
            return await llm.chat(
                system_prompt=persona["system_prompt"],
                history=history,
                user_message=context + extra,
                persona_name=persona["name"],
                model=model,
                temperature=temperature,
                persona=persona,
                is_group=True,
                user_id=last_uid,   # 旧版没传 → user_memory_block 直接返回空，角色不认识人
            )
        except Exception:
            return ""

    reply = llm.sanitize_reply(await _ask())
    if not reply:
        return

    # 与上一条主动发言完全相同就重试一次
    if mine and reply.strip() == mine[0].strip():
        r2 = llm.sanitize_reply(await _ask(
            "\n（注意：这句话你刚刚已经说过一遍了，必须换一句完全不同的、有新意的）"))
        if r2 and r2.strip() != mine[0].strip():
            reply = r2

    if cfg["dry_run"]:
        logger.info(f"[active-chat][观察模式] 群 {gid} 角色「{persona['name']}」本来会说"
                    f"（信号 {'/'.join(hits) or '无'}，概率 {p:.3f} 命中 {roll:.3f}，"
                    f"今日 {st['today']}/{cfg['cap']}）：{reply[:80]}")
        return

    try:
        bot = get_bot()
    except ValueError:
        return

    # 压段数：主动搭话一次刷 5 条比 @ 回复更打扰
    try:
        _cap = max(1, int(await database.get_setting("llm_max_segments", "3") or 3))
    except Exception:
        _cap = 3
    reply = llm.cap_segments(reply, _cap)

    parts = [x.strip() for x in reply.split("|||") if x.strip()] or [reply]
    sent_any = False
    for i, part in enumerate(parts):
        m = IMG_RE.match(part)
        try:
            if m:
                _kw = m.group(1).strip()
                _url, _how = llm.resolve_emoji_url(_kw)
                if not _url:
                    logger.warning(f"[active-chat] 表情包关键词解析失败，该段丢弃：{_kw!r}（{_how}）")
                elif not await llm.should_keep_emoji():
                    pass
                else:
                    await bot.send_group_msg(group_id=int(gid),
                                             message=Message(MessageSegment.image(_url)))
                    sent_any = True
                    if _how != "精确":
                        logger.info(f"[active-chat] 表情包「{_kw}」按「{_how}」解析成功")
            else:
                clean = IMG_RE.sub("", part).strip()
                if clean:
                    await bot.send_group_msg(group_id=int(gid), message=Message(clean))
                    sent_any = True
        except Exception as e:
            logger.warning(f"[active-chat] 发送失败 {gid}: {e}")
        if i < len(parts) - 1:
            _nxt = parts[i + 1]
            await asyncio.sleep(min(2.8, max(0.6, 0.35 + len(_nxt) * 0.055 + random.uniform(-0.15, 0.3))))

    # 只有真发出去了才写历史（旧版先写库再发送，失败会留一条没人看见的话）
    if not sent_any:
        return

    try:
        await database.add_message(session_id, "system", "", persona["id"], "user", MARK)
        await database.add_message(session_id, "system", "", persona["id"], "assistant", reply)
    except Exception:
        pass

    # 把自己这条也放进缓冲区：让「最后发言者」判定正确，也让下次判定知道自己刚说过
    buf = _msg_buffer.get(gid)
    if buf is not None:
        buf.append({"name": persona["name"], "uid": "self",
                    "text": reply, "at": datetime.now(), "bot": True})

    _stats_cache.pop(session_id, None)   # 让缓存立刻反映这次发言

    logger.info(f"[active-chat] 群 {gid} 角色「{persona['name']}」主动开口"
                f"（信号 {'/'.join(hits) or '无'}，概率 {p:.3f} 命中 {roll:.3f}，"
                f"今日 {st['today'] + 1}/{cfg['cap']}）：{reply[:60]}")


# ── 启动 ────────────────────────────────────────────────────

driver = get_driver()


@driver.on_startup
async def _start_loop():
    # 不再需要定时轮询：开口时机由消息到达驱动。这里只打一行自检日志，
    # 方便确认新版本已经生效。
    # 注意：这里是 loguru（nonebot.log），占位符是 {}，不是 stdlib 的 %s ——
    # 用 %s 的话参数不会被替换，日志里会原样打印出 %s（踩过）。
    try:
        cfg = await _get_cfg(force=True)
        if cfg["allow"] is not None:
            scope = f"白名单 {len(cfg['allow'])} 个群"
        elif cfg["deny"]:
            scope = f"黑名单，排除 {len(cfg['deny'])} 个群"
        else:
            scope = "全开"
        logger.info(
            f"[active-chat] v2 启动  作用域={scope}  "
            f"静默 {cfg['quiet_start']}-{cfg['quiet_end']}  基础概率 {cfg['chance']}  "
            f"每日上限 {cfg['cap']}  最短间隔 {cfg['min_gap'] // 60} 分钟  "
            f"排期 {cfg['delay_min']}~{cfg['delay_max']} 秒"
            + ("  【观察模式，不会真的发言】" if cfg["dry_run"] else ""))
    except Exception as e:
        logger.warning(f"[active-chat] 启动自检失败: {e}")
