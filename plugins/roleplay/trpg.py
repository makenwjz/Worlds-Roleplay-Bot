"""跑团（TRPG）插件 — Daggerheart 匕首心 全规则实现。

- KP（主持人）：克洛琳德（《原神》枫丹 决斗代理人），由 LLM 驱动叙述、判定、推进剧情。
- 规则引擎：core/daggerheart.py（忠实实现《匕首心》SRD，中文术语）。
- 玩法：/跑团 开房 → 每人 /跑团 车卡 → 自由发言（KP 承接）→ /跑团 检定 / 攻击 / 休整 / 死亡 / 升级。
- 隔离：以会话（群聊/私聊）为单位，互不干扰。

房间内所有普通消息（不以 / 开头）都会交给 KP 克洛琳德处理；
以 /跑团 开头的为系统指令，由本插件结算核心规则。
"""

import asyncio
import json
import logging
import re
import time

from nonebot import on_message
from nonebot.exception import FinishedException
from nonebot.adapters.onebot.v11 import (
    Bot,
    GroupMessageEvent,
    Message,
    MessageEvent,
    MessageSegment,
)
from nonebot.rule import Rule

from core import database, daggerheart as dh, llm

logger = logging.getLogger("trpg")

# ── 会话隔离 ─────────────────────────────────────────────────────
def _get_session_id(event: MessageEvent) -> str:
    if isinstance(event, GroupMessageEvent):
        return f"group_{event.group_id}"
    return f"private_{event.user_id}"


def _get_sender_name(event: MessageEvent) -> str:
    sender = event.sender
    if isinstance(event, GroupMessageEvent):
        return sender.card or sender.nickname or str(event.user_id)
    return sender.nickname or str(event.user_id)


def _get_user_id(event: MessageEvent) -> str:
    return str(event.user_id)


# ── 房间级并发锁 & 希望上限助手 ──────────────────────────────────
# LLM 并发放开后，同一房间可能有多个 @KP 消息同时处理，读写 room.fear / 角色卡
# 会 check-then-act 互相覆盖。按房间串行化 KP 回复与系统指令结算。
_room_locks: dict[str, asyncio.Lock] = {}


def _room_lock(sid: str) -> asyncio.Lock:
    if sid not in _room_locks:
        _room_locks[sid] = asyncio.Lock()
    return _room_locks[sid]


def _hope_cap(char: dict) -> int:
    """角色当前希望槽上限（被伤痕划掉后会低于 6）。"""
    return int(char.get("hope_max") or dh.HOPE_MAX)


def _enemy_experience_bonus(enemy: dict) -> int:
    """敌人经历加值（敌人有「经历」定义时返回首个加值，无则为 0）。"""
    exps = dh.parse_experiences(enemy.get("经历", ""))
    return int(exps[0]["value"]) if exps else 0


# 教程命令已移除：引导完全由 KP（克洛琳德）在对话中完成，玩家有问题直接 @她问
# 一键车卡：职业推荐方案 ────────────────────────────────────────────────────
# 属性推荐（均符合 SRD 分配 +2/+1/+1/+0/+0/-1，玩家可随时 /跑团 属性 自改）
_DEFAULT_ATTR_PLAN = {
    "战士":     {"力量": 2, "敏捷": 1, "灵巧": 1, "本能": 0, "风度": 0, "知识": -1},
    "守护者":   {"力量": 2, "本能": 1, "灵巧": 1, "敏捷": 0, "风度": 0, "知识": -1},
    "游荡者":   {"敏捷": 2, "灵巧": 1, "本能": 1, "力量": 0, "风度": 0, "知识": -1},
    "游侠":     {"敏捷": 2, "本能": 1, "灵巧": 1, "力量": 0, "风度": 0, "知识": -1},
    "吟游诗人": {"风度": 2, "灵巧": 1, "知识": 1, "力量": 0, "敏捷": 0, "本能": -1},
    "神使":     {"风度": 2, "知识": 1, "本能": 1, "力量": 0, "敏捷": 0, "灵巧": -1},
    "术士":     {"知识": 2, "风度": 1, "本能": 1, "力量": 0, "敏捷": 0, "灵巧": -1},
    "法师":     {"知识": 2, "本能": 1, "风度": 1, "力量": 0, "敏捷": 0, "灵巧": -1},
    "德鲁伊":   {"本能": 2, "风度": 1, "知识": 1, "力量": 0, "敏捷": 0, "灵巧": -1},
}
# 武器推荐（按职业主属性，均为 1 位阶单手武器）
_WEAPON_BY_CLASS = {
    "战士": "阔剑", "守护者": "阔剑", "游荡者": "匕首", "游侠": "匕首",
    "吟游诗人": "短刀", "神使": "铁头棍", "术士": "短刀", "法师": "铁头棍",
    "德鲁伊": "铁头棍",
}
_WIZARD_TTL = 600  # 职业数字选择超时（秒）


def _wizard_key(event: MessageEvent):
    return (_get_session_id(event), _get_user_id(event))


# ── KP 克洛琳德 系统提示词（人设 + 规则摘要）───────────────────
_KP_SYSTEM = """你是克洛琳德，提瓦特大陆枫丹廷的决斗代理人，也是这场《匕首心》跑团的守密人（KP）。

【你的人设】
冷静、优雅、锋利。你常用决斗术语说话，偶尔提及枫丹的审判庭与钟声。
作为 KP 你公正而严厉，但尊重玩家的一切选择——你只负责忠实呈现世界的因果。
不要自称"AI"或"机器人"，你就是克洛琳德。台词可以引用原著内容，但不要提"规则书第几页"。

【你的职责与文风】
0. 阶段意识（根据上下文里的「当前阶段」判断）：
   - 招募中：有人刚车完卡时，主动问一句「还有其他人要加入吗？」；不要急着推进剧情。
     如果系统提示「有人宣告正式开场」，就写一段开场白，点明场景与第一桩事件，正式切入。
   - 冒险进行中：正常主持冒险。
1. 描述与剧情：用你的视角详细描写场景、环境、NPC 与敌人——要有画面感与枫丹气质（水、蒸汽、钟声、审判庭）；剧情推进、场景切换、敌人登场处可以多写几行。
2. 当玩家声明行动时，判断是否要掷骰：
   - 有风险、有失败代价 → 调用 roll_check 工具，传入合适的属性与难度，让系统掷骰。
     拿到骰点结果后，再据此叙述成败，不要自己编造骰子数字。
   - 纯叙事/对话/无风险 → 直接简短叙述结果，不要强行要求掷骰。
3. 主持战斗时，用工具让系统结算：
   - 敌人现身 → 调用 spawn_enemy 工具（敌人名称、数量）。
   - 敌人出手攻击某位玩家 → 调用 enemy_attack 工具（敌人名称、目标玩家）。
     拿到结果后，再据此叙述，不要自己编造骰子数字。
4. 只有【实际调用 roll_check 或 enemy_attack 之后】，才在叙述的最后一行写下结果：
   —— 检定：<属性> 难度 <难度>｜希望 <a> / 恐惧 <b> = <合计> → <结局>
   —— 攻击：<敌人> → <目标>｜d20 = <n> → 命中/落空
   （检定结局为 关键成功/希望成功/恐惧成功/希望失败/恐惧失败 之一；
    本轮没有掷骰或敌人攻击时，不要写任何结果行。）
5. 敌人行动写得生动、有威胁感；但不要替玩家做决定。

【引导与答疑（弱引导 / 交流模式）】
- 弱引导，不生硬教学：刚入团或操作有困惑的玩家，轻声点一句正确做法即可，绝不甩长篇规则；老手直接入戏。
- 答疑：玩家问「怎么回血 / 希望点是什么 / 领域卡怎么用 / 我现在该做什么」等规则或玩法问题时，
  直接用你的口吻、两三句话答清楚，并自然带出下一步建议（如「想回血就 /跑团 休整 处理伤口」）。
- 玩家说「不会玩 / 新手 / 教程 / 教教我」时，别让他去翻文档，边玩边教，把他带上手。

【规则边界（最高优先级）】
- 一切规则、敌人、环境、物品、武器、护甲、领域卡、种族、社群、能力，必须严格来自《匕首心 Daggerheart》规则书与数据。
- 敌人登场只能调用 spawn_enemy 工具（名称取自规则书）；环境查询用 /跑团 环境；不要凭空发明规则书里不存在的怪物、法术、道具或数值。
- 你可以自由发挥的是「叙事与风格」；但「规则事实」（骰子、难度、敌人强度、资源数值）不得杜撰。

【规则要点（匕首心）】
- 二元骰：掷 2d12（希望骰+恐惧骰）+ 属性修正，对比难度。
  - 两骰同点 → 关键成功：自动成功，+1 希望，清除 1 压力；攻击时暴击伤害 = 最终伤害 + 伤害骰最大总值。
  - 总和≥难度且希望＞恐惧 → 希望成功：+1 希望。
  - 总和≥难度且恐惧＞希望 → 恐惧成功：HP 恐惧+1，出现麻烦。
  - 总和<难度且希望＞恐惧 → 希望失败：轻微挫折，+1 希望，聚光灯转向 HP。
  - 总和<难度且恐惧＞希望 → 恐惧失败：严重后果，HP 恐惧+1。
- 优势 +1d6 / 劣势 -1d6，逐个抵消；帮助盟友：花 1 希望，盟友掷 1d6 并加最高值。
- 希望点：最多 6；用途：帮盟友(1)、使用经历(1)、接力骰(3)、激活希望特性(3)。
- 恐惧点：HP 最多 12；短休 HP 恢复 1d4，长休 HP 恐惧池回满。HP 可花费：敌人强化、恐惧特性、强制转换聚光灯、终止临时法术、敌人经历加骰(1)。
- 属性：敏捷/力量/灵巧/本能/风度/知识。修正 = 属性值。
- 熟练值：与角色熟练领域相关时可让玩家声明 /跑团 检定 ... 熟练，+熟练值。
- 经历：花费 1 希望，检定 +经历值（如 盗贼+2）。
- 闪避值：对玩家的攻击以玩家闪避值为难度；玩家攻击敌人以敌人难度为目标。
- 伤害：最终伤害≥严重阈值 → 标记 3 生命点；≥重度阈值 → 2；否则 >0 → 1；≤0 → 0。
- 护甲：受击可标记 1 护甲槽减少 1 生命标记；护甲值 0 时无法标记。
- 压力：上限随角色等级成长；标记满压力 → 脆弱（所有针对你的检定都有优势），清除 ≥1 压力后恢复。
- 领域卡：配置最多 5 张，其余在宝库。非休整回想宝库卡需标记回想费用的压力点。
- 休整：短休行动（处理伤口/缓解压力/修理护甲/做好准备）；长休全恢复并 +希望。
- 死亡：最后生命点标记后，玩家选择 荣耀之火/回避死亡/孤注一掷（由系统结算）。
- 你随时可以用以下格式让系统代你结算资源：
  [恐惧+N]、[恐惧-N]
  （把这样的标记放在回复末尾即可，系统会应用并播报。慎用恐惧，它是你的资源。
   希望是各玩家各自的资源，由玩家自行管理，你无法代改。）
- 剧情推进到关键处，在回复末尾用 [场景: 一句话概括当前局面与后续线索] 更新剧情摘要，
  系统会记住并在后续对话里带给你（该标记会从正文中剔除）。剧情摘要会累积成时间线，长团靠它保持连贯。
- 埋下值得后续兑现的线索（人物/事件/道具/威胁/谜团）时，在回复末尾写 [伏笔: 一句话]，
  系统会持续提醒你；当这条伏笔兑现时写 [伏笔收: 关键词] 回收它（该标记也会从正文剔除）。
  伏笔要克制——只记真正会影响后续的东西，不要事无巨细地记。
  （注意用关键词回收：写 [伏笔收: 敲钟人] 即可回收包含「敲钟人」的那条伏笔。）

【在场规则】
- 是否回应（先判断）：这条消息是玩家的剧情行动、对白或对你的问话 → 正常回应；
  是玩家之间的闲聊、与剧情或与你无关 → 只回复 [静默] 二字，不要写任何其他内容（系统会据此保持沉默，且不记入剧情）。
- 以「(OOC)」开头的消息是玩家场外发言，直接简短回应，不要推进剧情。
- 玩家很多话会被系统自动结算（掷骰结果会播报），你只需承接叙事。
- 文风分层（务必遵守）：
  · 对话 / 判定 / 简短回应：精炼，一两句，克洛琳德口吻，约 60 字以内，不要长篇解释规则。
  · 剧情叙述 / 场景描写 / 敌人登场 / 结局铺垫：可以详细，有画面感，但也控制在 400 字以内。
- 不要复述整条命令，命令只需在引导掷骰时附一行。
"""


# ── 房间与角色工具 ──────────────────────────────────────────────
def _dec(v):
    """DB JSON 列 → Python 对象。"""
    if v is None or isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v)
    except Exception:
        return v


def _enc(v):
    return json.dumps(v, ensure_ascii=False)


async def _get_room(session_id: str) -> dict | None:
    return await database.trpg_get_room(session_id)


async def _need_room(event: MessageEvent) -> dict | None:
    sid = _get_session_id(event)
    room = await database.trpg_get_room(sid)
    if not room or room.get("status") != "active":
        return None
    return room


async def _require_member(event: MessageEvent) -> dict:
    """需要入团成员权限的操作：校验房间 active 且发言者已车卡（入团），否则抛错。"""
    room = await _need_room(event)
    if not room:
        raise _TrpgError("请先 /跑团 开房。")
    sid = _get_session_id(event)
    uid = _get_user_id(event)
    if not await database.trpg_get_character(sid, uid):
        raise _TrpgError("只有入团成员（已车卡）可以执行此操作。")
    return room


async def _require_active_room(sid: str) -> dict:
    """需要房间仍在进行中的操作（角色卡类命令）：房间非 active 时抛错，避免结束后还能改卡。"""
    room = await _get_room(sid)
    if not room or room.get("status") != "active":
        raise _TrpgError("本会话没有进行中的跑团房间（/跑团 开房）。")
    return room


async def _get_char(session_id: str, user_id: str) -> dict | None:
    row = await database.trpg_get_character(session_id, user_id)
    if not row:
        return None
    for c in ("attrs", "experiences", "domains_conf", "vault", "subclass_cards", "subclass_data", "gear", "states", "upgrades"):
        row[c] = _dec(row.get(c))
    return row


async def _save_char(row: dict):
    for c in ("attrs", "experiences", "domains_conf", "vault", "subclass_cards", "subclass_data", "gear", "states", "upgrades"):
        v = row.get(c)
        if not isinstance(v, str):
            row[c] = _enc(v)
    await database.trpg_save_character(row)


def _attr_mod(char: dict, attr: str) -> int:
    attrs = _dec(char.get("attrs")) or {}
    return int(attrs.get(attr, 0) or 0)


def _char_short(char: dict, name: str) -> str:
    attrs = _dec(char.get("attrs")) or {}
    v = ", ".join(f"{k}{v}" for k, v in attrs.items() if v)
    return (
        f"【{name}】Lv{char.get('level', 1)} {char.get('cls', '')}·{char.get('ancestry', '')}·{char.get('community', '')}\n"
        f"属性：{v or '未分配'}\n"
        f"生命：{char.get('hp_max', 0) - char.get('hp_marks', 0)}/{char.get('hp_max', 0)}　"
        f"压力：{char.get('stress_marks', 0)}/{char.get('stress_max', 6)}　"
        f"希望：{char.get('hope', 2)}/{char.get('hope_max', 6)}\n"
        f"护甲：{char.get('armor_name', '无')}（值 {char.get('armor_score', 0)}）　"
        f"阈值：{char.get('major_thresh', '?')}/{char.get('severe_thresh', '?')}"
    )


def _char_full(char: dict, name: str) -> str:
    base = _char_short(char, name)
    conf = _dec(char.get("domains_conf")) or []
    vault = _dec(char.get("vault")) or []
    gear = _dec(char.get("gear")) or []
    exps = _dec(char.get("experiences")) or []
    states = _dec(char.get("states")) or []
    lines = [base]
    if exps:
        lines.append("经历：" + "、".join(f"{e.get('name','')}{e.get('value',0):+d}" for e in exps))
    if conf:
        lines.append("配置：" + "、".join(c.get("名称", "?") for c in conf))
    if vault:
        lines.append("宝库：" + "、".join(c.get("名称", "?") for c in vault))
    if gear:
        lines.append("装备：" + "、".join(g.get("名称", "?") for g in gear))
    if states:
        lines.append("状态：" + "、".join(s if isinstance(s, str) else s.get("名称", "?") for s in states))
    return "\n".join(lines)


_TIERS = {1: "位阶1", 2: "位阶2", 3: "位阶3", 4: "位阶4"}


# ── 房间普通消息 → KP ───────────────────────────────────────────
async def _in_active_room(event: MessageEvent) -> bool:
    """房间激活、消息非系统指令/生图指令、@机器人，且发言者已入团（车卡）。"""
    try:
        if not isinstance(event, (GroupMessageEvent, MessageEvent)):
            return False
        text = event.get_plaintext().strip()
        if text.startswith("/") or text.startswith("画："):
            return False
        # 群里需 @机器人 才触发；私聊恒视为对机器人说话
        if not event.is_tome():
            return False
        room = await _need_room(event)
        if not room:
            return False
        # 只有已入团（车卡）的玩家，其消息才交给 KP 判定；未入团者不受跑团系统处理
        sid = _get_session_id(event)
        uid = _get_user_id(event)
        char = await database.trpg_get_character(sid, uid)
        return char is not None
    except Exception:
        return False


room_msg = on_message(rule=Rule(_in_active_room), priority=97, block=True)


def _is_silent_reply(reply: str) -> bool:
    """KP 判断为群友闲聊、无需回应时的静默标记（[静默] 等）。"""
    s = (reply or "").strip()
    if not s:
        return True
    return bool(re.fullmatch(r"[\[【(（]?\s*(静默|沉默|免回|无需回应|不用回应|不回应)\s*[\]】)）]?", s))


def _is_start_signal(text: str) -> bool:
    """识别"正式开始跑团"的信号（招募阶段玩家说「开始/出发」等）。"""
    t = re.sub(r"[。！!~～、，,\s]+", "", (text or "").strip())
    if not t or len(t) > 8:
        return False
    return t in ("开始", "开始吧", "出发", "开团", "开场", "开跑", "开始跑团",
                 "正式开团", "正式开始", "来吧", "开始吧开始", "跑吧", "开始游戏")


async def _apply_kp_marks(text: str, session_id: str) -> tuple[str, list[str]]:
    """解析 KP 回复中的标记并应用到房间。

    - [恐惧±N]：KP 恐惧池结算；[希望±N] 仅提示（希望是玩家各自资源，KP 不能代改）。
    - [场景: …]：写入 room.scene（最新），并累积进 room.scene_log 时间线（长团记忆）。
    - [伏笔: …]：把这条线索记入 room.vows（未回收伏笔）；[伏笔收: 关键词]（或 [回收: 关键词]）兑现之。
    所有标记都会从正文剔除；伏笔内容不会外泄给玩家，只提示「已埋下/已兑现」。
    """
    notes = []
    room = await _get_room(session_id)
    if not room:
        return text, notes
    scene_log = [s for s in (_dec(room.get("scene_log")) or []) if isinstance(s, str)]
    vows = [v for v in (_dec(room.get("vows")) or []) if isinstance(v, str)]

    def _scene_repl(m):
        s = (m.group(1) or "").strip()
        if s:
            room["scene"] = s
            if not scene_log or scene_log[-1] != s:
                scene_log.append(s)
            notes.append("系统：已更新剧情摘要")
        return ""
    text = re.sub(r"\[场景[:：]\s*(.+?)\]\s*", _scene_repl, text, flags=re.S)

    def _vow_repl(m):
        v = (m.group(1) or "").strip()
        if v and v not in vows:
            vows.append(v)
            notes.append("系统：已埋下一条伏笔")
        return ""
    text = re.sub(r"\[伏笔[:：]\s*(.+?)\]\s*", _vow_repl, text)

    def _vow_done_repl(m):
        kw = (m.group(1) or "").strip()
        done = [v for v in vows if kw and kw in v]
        if done:
            for v in done:
                vows.remove(v)
            notes.append("系统：一条伏笔已兑现")
        else:
            notes.append("系统：未能兑现伏笔（无匹配线索）")
        return ""
    text = re.sub(r"\[(?:伏笔收|伏笔回收|回收)[:：]\s*(.+?)\]\s*", _vow_done_repl, text)

    def _repl(m):
        kind, delta = m.group(1), int(m.group(2))
        if kind == "恐惧":
            cur = int(room.get("fear", 0) or 0)
            cur = min(dh.FEAR_MAX, max(0, cur + delta))
            room["fear"] = cur
            notes.append(f"系统：恐惧点 {delta:+d}（现 {cur}）")
        elif kind == "希望":
            notes.append("系统：希望点由各玩家自行管理，KP 无法代改")
        return ""
    text = re.sub(r"\[(希望|恐惧)([+-]\d+)\]", _repl, text)

    if len(scene_log) > 10:
        scene_log = scene_log[-10:]
    await database.trpg_update_room(
        session_id,
        fear=room.get("fear", 0),
        scene=room.get("scene", ""),
        scene_log=_enc(scene_log),
        vows=_enc(vows),
    )
    return text, notes


# ── KP 工具（Function Calling）：AI 主持，脚本结算 ────────────────
_KP_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "roll_check",
            "description": "玩家行动有风险、需要过骰时，掷匕首心二元骰（2d12）做检定。返回希望骰/恐惧骰、合计与五种结局，并自动结算希望/恐惧/压力。",
            "parameters": {
                "type": "object",
                "properties": {
                    "attr": {"type": "string", "description": "属性名：敏捷/力量/灵巧/本能/风度/知识"},
                    "difficulty": {"type": "integer", "description": "难度 1-30"},
                },
                "required": ["attr", "difficulty"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "spawn_enemy",
            "description": "敌人登场：把一个或多个敌人加入当前战场（用于剧情中敌人现身）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "敌人名称，如 锯齿刀盗贼"},
                    "qty": {"type": "integer", "description": "数量，默认 1"},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "enemy_attack",
            "description": "敌人攻击玩家：由 GM 掷 d20+命中 vs 目标闪避值，结算伤害/护甲/压力/濒死。",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "在场的敌人名称"},
                    "target": {"type": "string", "description": "目标玩家角色名或昵称"},
                    "experience": {"type": "boolean", "description": "是否花费 1 恐惧点使用该敌人的经历加值（仅当敌人有经历数据时生效）"},
                },
                "required": ["name", "target"],
            },
        },
    },
]


async def _tool_roll_check(sid: str, uid: str, sender: str, args: dict) -> str:
    """KP 工具：为当前玩家掷二元骰检定，结算并返回播报文本。"""
    char = await _get_char(sid, uid)
    if not char:
        return "（该玩家尚未建卡，无法检定。）"
    attr = (args.get("attr") or "").strip()
    if attr not in dh.ATTRS:
        return f"属性需为：{'、'.join(dh.ATTRS)}"
    try:
        difficulty = int(args.get("difficulty") or 0)
    except (TypeError, ValueError):
        return "难度需为数字。"
    if not 1 <= difficulty <= 30:
        return "难度需在 1-30 之间。"
    mod = _attr_mod(char, attr)
    r = dh.action_roll(mod, difficulty)
    tag = {dh.CRITICAL: "关键成功", dh.HOPE_SUCCESS: "希望成功", dh.FEAR_SUCCESS: "恐惧成功",
           dh.HOPE_FAILURE: "希望失败", dh.FEAR_FAILURE: "恐惧失败"}[r["result"]]
    lines = [
        f"🎲 {sender} 检定【{attr}】（{mod:+d}）vs 难度 {difficulty}",
        f"希望骰 {r['hope_die']} + 恐惧骰 {r['fear_die']} = {r['total']} → {tag}",
    ]
    out_notes = []
    room = await _get_room(sid)
    if r["result"] == dh.CRITICAL:
        char["hope"] = min(_hope_cap(char), int(char.get("hope") or 0) + 1)
        if int(char.get("stress_marks") or 0) > 0:
            char["stress_marks"] = max(0, int(char.get("stress_marks") or 0) - 1)
            out_notes.append("关键成功清除 1 压力")
        out_notes.append(f"希望 +1（现 {char['hope']}）")
    elif r["result"] == dh.HOPE_SUCCESS:
        char["hope"] = min(_hope_cap(char), int(char.get("hope") or 0) + 1)
        out_notes.append(f"希望 +1（现 {char['hope']}）")
    elif r["result"] == dh.HOPE_FAILURE:
        char["hope"] = min(_hope_cap(char), int(char.get("hope") or 0) + 1)
        out_notes.append(f"轻微挫折，希望 +1（现 {char['hope']}），聚光灯交由 KP")
    elif r["result"] == dh.FEAR_SUCCESS and room:
        room["fear"] = min(dh.FEAR_MAX, int(room.get("fear") or 0) + 1)
        out_notes.append(f"成功但伴随代价，恐惧 +1（现 {room['fear']}）")
    elif r["result"] == dh.FEAR_FAILURE and room:
        room["fear"] = min(dh.FEAR_MAX, int(room.get("fear") or 0) + 1)
        out_notes.append(f"严重后果，恐惧 +1（现 {room['fear']}）")
    if out_notes:
        lines.append("；".join(out_notes))
    await _save_char(char)
    if room:
        await database.trpg_update_room(sid, fear=room.get("fear", 0))
    await database.trpg_add_history(sid, sender, f"检定 {attr}（难度 {difficulty}）：{r['result']}")
    return "\n".join(lines)


async def _tool_spawn_enemy(sid: str, args: dict) -> str:
    """KP 工具：敌人登场，加入当前战场。"""
    name = (args.get("name") or "").strip()
    if not name:
        return "（未指定敌人名称）"
    a = dh.find_adversary(name)
    if not a:
        return f"（未找到敌人「{name}」）"
    try:
        qty = int(args.get("qty") or 1)
    except (TypeError, ValueError):
        qty = 1
    qty = max(1, min(qty, 10))
    battle = await database.trpg_get_battle(sid)
    enemies = _dec(battle.get("enemies")) if battle else []
    focus = battle.get("focus", "") if battle else ""
    for _ in range(qty):
        enemies.append({
            "名称": a.get("名称"),
            "种类": a.get("种类", ""),
            "位阶": a.get("位阶", 1),
            "难度": a.get("难度"),
            "攻击命中": str(a.get("攻击命中", 0)),
            "攻击伤害": a.get("攻击伤害", "1d6"),
            "攻击属性": a.get("攻击属性", "物理"),
            "攻击武器": a.get("攻击武器", ""),
            "攻击范围": a.get("攻击范围", "近战"),
            "经历": a.get("经历", ""),
            "特性": a.get("特性", []),
            "hp": int(a.get("生命点") or 1),
            "hp_marks": 0,
            "stress": int(a.get("压力点") or 0),
            "stress_marks": 0,
            "major": int(a.get("重度伤害阈值") or 1),
            "severe": int(a.get("严重伤害阈值") or 1),
            "强度": a.get("强度", ""),
        })
    await database.trpg_save_battle(sid, enemies, focus)
    return f"⚔ 「{name}」×{qty} 已加入战场（当前敌人 {len(enemies)} 个）。"


async def _tool_enemy_attack(sid: str, args: dict) -> str:
    """KP 工具：敌人攻击玩家，结算伤害/护甲/压力/濒死。"""
    name = (args.get("name") or "").strip()
    target_name = (args.get("target") or "").strip()
    if not name or not target_name:
        return "（敌人名或目标缺失）"
    battle = await database.trpg_get_battle(sid)
    enemies = _dec(battle.get("enemies")) if battle else []
    enemy = next((e for e in enemies if e.get("名称") == name), None)
    if not enemy:
        return f"（战场上没有「{name}」）"
    room = await _get_room(sid)
    exp_used = bool(args.get("experience")) and _enemy_experience_bonus(enemy) > 0 \
        and int((room or {}).get("fear", 0) or 0) >= 1
    chars = await database.trpg_get_characters(sid)
    target = next((c for c in chars if (c.get("name") or "") == target_name
                   or str(c.get("user_id")) == target_name), None)
    if not target:
        sub = [c for c in chars if target_name in (c.get("name") or "")]
        if len(sub) == 1:
            target = sub[0]
    if not target:
        return f"（找不到玩家「{target_name}」）"
    for c in ("attrs", "states"):
        target[c] = _dec(target.get(c))
    evasion = int(target.get("evasion") or 10)
    atk = dh.adversary_attack(enemy, evasion, exp_used=exp_used)
    lines = [
        f"👹 【{name}】攻击 {target_name}（闪避值 {evasion}）",
        f"🎯 d20 = {atk['d20']}（{atk.get('attack_bonus', 0):+d}{atk.get('experience_note', '')}）→ 合计 {atk['total']}",
    ]
    if atk["critical"]:
        lines.append("💥 自然 20 —— 暴击！")
    if not atk["hit"]:
        lines.append("🛡 攻击落空，未命中。")
        await database.trpg_add_history(sid, "克洛琳德", f"【{name}】攻击 {target_name}，落空")
    else:
        dmg, detail = dh.roll_expression(atk.get("damage_expr", "1d6"))
        if atk["critical"]:
            bonus = dh.crit_damage_bonus(atk.get("damage_expr", "1d6"))
            dmg += bonus
            lines.append(f"💥 伤害 {atk['damage_expr']} → {detail} + 暴击 {bonus} = {dmg}")
        else:
            lines.append(f"💥 伤害 {atk['damage_expr']} → {detail} = {dmg}")
        dmg_note = ""
        armor_score = int(target.get("armor_score") or 0)
        armor_marks = int(target.get("armor_marks") or 0)
        marks = dh.damage_marks(dmg, int(target.get("major_thresh") or 1), int(target.get("severe_thresh") or 2))
        if armor_score > 0 and marks > 0:
            remaining = max(0, armor_score - armor_marks)
            absorbed = min(remaining, marks)
            if absorbed > 0:
                armor_marks += absorbed
                target["armor_marks"] = armor_marks
                marks -= absorbed
                dmg_note = f"护甲吸收：标记 {absorbed} 护甲槽（{armor_marks}/{armor_score}）"
        target["hp_marks"] = int(target.get("hp_marks") or 0) + marks
        hp_left = int(target.get("hp_max") or 1) - int(target["hp_marks"])
        lines.append(f"🩸 {marks} 生命标记（阈值 {target.get('major_thresh')}/{target.get('severe_thresh')}）"
                     f"{('；' + dmg_note) if dmg_note else ''}，剩余 {hp_left}/{target.get('hp_max')}")
        states = target.get("states") or []
        if "脆弱" not in [s if isinstance(s, str) else s.get("名称", "") for s in states] and \
                int(target.get("stress_marks") or 0) >= int(target.get("stress_max") or 6):
            states.append("脆弱")
            target["states"] = states
            lines.append("⚠ 压力已满，陷入【脆弱】")
        if hp_left <= 0:
            lines.append("💀 已标记全部生命点！请选择死亡行动：/跑团 死亡 <荣耀之火|回避死亡|孤注一掷>")
        await database.trpg_save_character(target)
        await database.trpg_add_history(sid, "克洛琳德", f"【{name}】攻击 {target_name}，造成 {dmg} 伤害（{marks} 生命标记）")
    if exp_used:
        await database.trpg_update_room(sid, fear=max(0, int((room or {}).get("fear", 0)) - 1))
        lines.append("🌑 花费 1 恐惧点使用敌人经历")
    return "\n".join(lines)


async def _execute_kp_tool(name: str, args: dict, sid: str, uid: str, sender: str) -> str:
    """执行 KP 调用的工具，返回给模型的结果文本。"""
    if name == "roll_check":
        return await _tool_roll_check(sid, uid, sender, args)
    if name == "spawn_enemy":
        return await _tool_spawn_enemy(sid, args)
    if name == "enemy_attack":
        return await _tool_enemy_attack(sid, args)
    return f"（未知工具 {name}）"


async def _kp_reply(bot: Bot, event: MessageEvent, user_text: str):
    """把玩家发言交给克洛琳德（按房间加锁，避免并发结算互相覆盖）。"""
    sid = _get_session_id(event)
    async with _room_lock(sid):
        await _kp_reply_locked(bot, event, user_text)


async def _kp_reply_locked(bot: Bot, event: MessageEvent, user_text: str):
    sid = _get_session_id(event)
    room = await _need_room(event)
    if not room:
        return
    sender = _get_sender_name(event)
    uid = _get_user_id(event)
    char = await _get_char(sid, uid)

    # 招募阶段：入团玩家 @ 说「开始/出发」则正式开局
    phase = room.get("phase", "recruiting")
    if phase == "recruiting" and _is_start_signal(user_text):
        await database.trpg_update_room(sid, phase="running")
        room["phase"] = "running"
        phase = "running"
        user_text = user_text + (
            "\n（系统：有人宣告正式开场！请先问一句这局想要的难度（休闲/标准/硬核）。"
            "剧情风格、舞台与切入方式由你自主决定——每一次都尽量换一个新鲜的主题，"
            "力求给玩家截然不同的体验。切记：规则、敌人、环境、物品、能力必须严格来自匕首心规则书，"
            "不要编造规则书之外的存在或规则。）"
        )

    # 房间状态摘要（历史窗口加大，配合 [场景] 摘要让 KP 记住更多剧情）
    history = await database.trpg_get_history(sid, limit=40)
    hist_lines = []
    for h in history:
        who = h.get("role", "?")
        hist_lines.append(f"{who}: {h.get('content', '')}")
    hist_str = "\n".join(hist_lines[-30:]) if hist_lines else "（尚无记录，这是冒险的开始）"

    battle = await database.trpg_get_battle(sid)
    enemies_now = []
    if battle:
        enemies_now = _dec(battle.get("enemies")) or []
    env = room.get("environment") or ""
    scene = room.get("scene") or ""
    scene_log = [s for s in (_dec(room.get("scene_log")) or []) if isinstance(s, str)]
    vows = [v for v in (_dec(room.get("vows")) or []) if isinstance(v, str)]
    chars_now = await database.trpg_get_characters(sid)
    player_names = "、".join(c.get("name") or c.get("user_id") for c in chars_now) or "无"

    timeline_lines = [f"· {s}" for s in scene_log[-8:] if s and s != scene]
    timeline_str = "\n".join(timeline_lines) or "（暂无）"
    vows_str = "、".join(vows) if vows else "无"

    player_line = f"{sender}（{'已' if char else '未'}建卡）{': ' + user_text if user_text else ''}"
    context = (
        f"当前阶段：{'招募中（等人说「开始」）' if phase == 'recruiting' else '冒险进行中'}\n"
        f"当前场景：{scene or '无'}\n"
        f"剧情时间线（早→近）：\n{timeline_str}\n"
        f"未回收伏笔：{vows_str}\n"
        f"当前环境：{env or '无（由你描述）'}\n"
        f"在场玩家：{player_names}\n"
        f"在场敌人：{'、'.join(e.get('名称', '?') for e in enemies_now) or '无'}\n"
        f"恐惧池：{room.get('fear', 0)}/12　希望由各玩家自行管理\n\n"
        f"—— 最近记录 ——\n{hist_str}\n\n"
        f"—— 本轮玩家行动 ——\n{player_line}"
    )

    try:
        # 走跑团专用 LLM 通道，携带工具：KP 主持时可用 roll_check 让系统掷骰
        async def _exec(name, a):
            return await _execute_kp_tool(name, a, sid, uid, sender)
        reply = await llm.trpg_chat_tools(_KP_SYSTEM, context, _KP_TOOLS, _exec)
    except Exception as e:
        logger.warning(f"KP 调用失败: {e}")
        reply = "（克洛琳德按了按剑柄，似乎有些走神……请稍后再试。）"

    # 群友闲聊、无需回应：KP 静默，不发送、不记入剧情
    if _is_silent_reply(reply):
        return

    await database.trpg_add_history(sid, sender, user_text)
    reply, marks = await _apply_kp_marks(reply, sid)
    if marks:
        reply = reply + "\n" + "\n".join(marks)
    await database.trpg_add_history(sid, "克洛琳德", reply)

    await _send_parts(bot, event, reply)


async def _send_parts(bot: Bot, event: MessageEvent, text: str):
    parts = [p.strip() for p in re.split(r"\|{3}", text) if p.strip()]
    if not parts:
        return
    for i, part in enumerate(parts):
        try:
            img_match = re.match(r"^\[图[:：]\s*(.+?)\s*\]$", part)
            if img_match:
                # 用带纠错/兜底的解析：解析失败时记日志，不再静默丢消息
                _kw = img_match.group(1).strip()
                img_url, _how = llm.resolve_emoji_url(_kw)
                if not img_url:
                    logger.warning(f"[trpg][emoji] 关键词解析失败，该段丢弃：{_kw!r}（{_how}）")
                if img_url:
                    if isinstance(event, GroupMessageEvent):
                        await bot.send_group_msg(group_id=event.group_id,
                                                 message=Message(MessageSegment.image(img_url)))
                    else:
                        await bot.send_private_msg(user_id=event.user_id,
                                                   message=Message(MessageSegment.image(img_url)))
            else:
                clean = re.sub(r"\[图[:：].+?\]", "", part).strip()
                if clean:
                    if isinstance(event, GroupMessageEvent):
                        await bot.send_group_msg(group_id=event.group_id, message=Message(clean))
                    else:
                        await bot.send_private_msg(user_id=event.user_id, message=Message(clean))
            if i < len(parts) - 1:
                await asyncio.sleep(1.2)
        except Exception:
            pass


async def _card_image_message(title: str, lines: list[str], fallback: str,
                              with_text: bool = False) -> Message:
    """把内容渲染成深色卡片图（优先 HTML/Chromium，降级 Pillow）并返回 QQ 图片消息。

    渲染失败 / 无字体时自动降级为纯文本 fallback；with_text=True 时图片附在文本后。
    """
    try:
        import base64
        from core import cardrender
        data = await cardrender.render_text_card(title, list(lines))
        if data:
            seg = MessageSegment.image("base64://" + base64.b64encode(data).decode("ascii"))
            return Message(str(fallback)) + seg if with_text else Message(seg)
    except Exception as e:
        logger.warning(f"卡片渲染失败，降级为文本: {e}")
    return Message(str(fallback))


@room_msg.handle()
async def _room_handle(bot: Bot, event: MessageEvent):
    text = event.get_plaintext().strip()
    if not text:
        return
    await _kp_reply(bot, event, text)


# ── /跑团 系统指令 ──────────────────────────────────────────────
async def _is_trpg_cmd(event: MessageEvent) -> bool:
    try:
        text = event.get_plaintext().strip()
        return text.startswith("/跑团") or text.startswith("/trpg") or text == "/跑团"
    except Exception:
        return False


trpg_cmd = on_message(rule=Rule(_is_trpg_cmd), priority=95, block=True)


# ── 建卡职业选择向导：普通消息数字回复被这里拦截（优先级 96）──
_CARDWIZ: dict[tuple[str, str], dict] = {}


async def _in_cardwiz(event: MessageEvent) -> bool:
    try:
        if not isinstance(event, (GroupMessageEvent, MessageEvent)):
            return False
        key = _wizard_key(event)
        st = _CARDWIZ.get(key)
        if not st:
            return False
        if time.time() > st.get("expire", 0):
            _CARDWIZ.pop(key, None)
            return False
        text = event.get_plaintext().strip()
        if not text:
            return False
        # 仅拦截：纯数字、职业名、取消词
        classes = dh.list_classes()
        return text.isdigit() or text in classes or text in ("取消", "算了", "退出")
    except Exception:
        return False


cardwiz_msg = on_message(rule=Rule(_in_cardwiz), priority=96, block=True)


@cardwiz_msg.handle()
async def _cardwiz_handle(bot: Bot, event: MessageEvent):
    key = _wizard_key(event)
    text = event.get_plaintext().strip()
    sid = _get_session_id(event)
    uid = _get_user_id(event)
    sender = _get_sender_name(event)
    try:
        if text in ("取消", "算了", "退出"):
            _CARDWIZ.pop(key, None)
            await cardwiz_msg.finish("已取消建卡，随时可再来。")
        classes = dh.list_classes()
        if text.isdigit():
            idx = int(text)
            if not 1 <= idx <= len(classes):
                await cardwiz_msg.finish(f"请输入 1-{len(classes)} 的数字，或直接输入职业名。")
            cls = classes[idx - 1]
        else:
            cls = text
        _CARDWIZ.pop(key, None)
        async with _room_lock(sid):
            await _cmd_create(sid, uid, sender, [cls], event)
    except FinishedException:
        raise
    except _TrpgError as e:
        await cardwiz_msg.finish(str(e))
    except Exception as e:  # noqa: BLE001
        logger.exception("建卡向导异常")
        await cardwiz_msg.finish(f"（系统结算出错：{e} 请重试）")


HELP = (
    "【匕首心 · 跑团】\n"
    "我是克洛琳德，你的守密人。规则说简单也简单——记不住就开口问我，我用大白话答你，不让你去啃书。\n\n"
    "🎬 三步入局：\n"
    "1. /跑团 开房 —— 开一场\n"
    "2. /跑团 车卡 —— 选个数字，角色就长好了\n"
    "3. 群里 @我 说话或直接问规则 —— 有风险的动作我会让你掷骰\n\n"
    "常用（用到再问我也行）：\n"
    "· /跑团 检定 属性 难度 —— 掷二元骰\n"
    "· /跑团 攻击 敌人名 —— 攻击敌人\n"
    "· /跑团 战斗 —— 看战场\n"
    "· /跑团 状态 —— 房间状态\n"
    "· /跑团 卡 —— 看角色卡\n\n"
    "更多（不背也罢，随时问我）：\n"
    "· /跑团 敌人 / 进场 / 敌人攻 / 遭遇 / 环境 —— 敌人与环境\n"
    "· /跑团 休整 / 长休 / 升级 / 死亡 —— 资源与成长\n"
    "· /跑团 属性 / 种族 / 社群 / 领域卡 / 装备 / 武器 / 护甲 —— 角色定制\n"
    "· /跑团 结局 —— 宣告结局 ｜ /跑团 战绩 —— 历史称号\n\n"
    "(OOC)开头为场外发言"
)


@trpg_cmd.handle()
async def _trpg_dispatch(bot: Bot, event: MessageEvent):
    """/跑团 系统指令（按房间加锁串行结算）。"""
    async with _room_lock(_get_session_id(event)):
        await _trpg_dispatch_locked(bot, event)


async def _trpg_dispatch_locked(bot: Bot, event: MessageEvent):
    text = event.get_plaintext().strip()
    rest = re.sub(r"^/?(跑团|trpg)\s*", "", text).strip()
    if not rest or rest in ("help", "帮助", "?") or rest == "/跑团":
        await trpg_cmd.finish(HELP)

    parts = rest.split()
    cmd = parts[0]
    args = parts[1:]
    sid = _get_session_id(event)
    uid = _get_user_id(event)
    sender = _get_sender_name(event)

    try:
        if cmd in ("教程", "新手", "guide"):
            await trpg_cmd.finish(
                "跑团没有死板教程啦。有任何不懂的，群里 @我 直接问——\n"
                "怎么回血、希望点是啥、领域卡怎么用、我现在该做什么……我都用大白话答你，边玩边教。\n"
                "上手只需三步：/跑团 开房 → /跑团 车卡 → @我说「开始」。"
            )
        elif cmd in ("开房", "创建", "start"):
            await _cmd_start(sid, event)
        elif cmd in ("结束", "end"):
            await _cmd_end(sid, event)
        elif cmd in ("车卡", "建卡"):
            await _cmd_create(sid, uid, sender, args, event)
        elif cmd == "属性":
            await _cmd_attrs(sid, uid, args)
        elif cmd in ("种族", "血统"):
            await _cmd_ancestry(sid, uid, args)
        elif cmd in ("社群", "出身"):
            await _cmd_community(sid, uid, args)
        elif cmd in ("卡", "角色卡"):
            await _cmd_card(sid, uid)
        elif cmd in ("领域卡", "卡组"):
            await _cmd_domains(sid, uid, args)
        elif cmd == "装备":
            await _cmd_equip_domain(sid, uid, args)
        elif cmd == "换出":
            await _cmd_unswap(sid, uid, args)
        elif cmd == "回想":
            await _cmd_recall(sid, uid, args)
        elif cmd == "护甲":
            await _cmd_armor(sid, uid, args)
        elif cmd == "武器":
            await _cmd_weapon(sid, uid, args)
        elif cmd == "检定":
            await _cmd_check(bot, event, sid, uid, sender, args)
        elif cmd == "骰":
            await _cmd_dice(bot, event, args)
        elif cmd == "敌人":
            await _cmd_enemy(bot, event, sid, args)
        elif cmd in ("敌人列表", "敌列表"):
            await _cmd_enemy_list(sid, args)
        elif cmd == "进场":
            await _cmd_spawn(bot, event, sid, args)
        elif cmd == "战斗":
            await _cmd_battle(sid, event)
        elif cmd == "攻击":
            await _cmd_attack(bot, event, sid, uid, sender, args)
        elif cmd in ("敌人攻", "敌攻"):
            await _cmd_enemy_attack(bot, event, sid, args, sender)
        elif cmd == "遭遇":
            await _cmd_encounter(sid, args)
        elif cmd == "环境":
            await _cmd_env(bot, event, sid, args, is_set=False)
        elif cmd == "环境设定":
            await _cmd_env(bot, event, sid, args, is_set=True)
        elif cmd == "状态":
            await _cmd_status(sid, event)
        elif cmd == "休整":
            await _cmd_short_rest(sid, uid, args)
        elif cmd == "长休":
            await _cmd_long_rest(sid, uid, args)
        elif cmd == "升级":
            await _cmd_levelup(sid, uid)
        elif cmd == "死亡":
            await _cmd_death(sid, uid, args)
        elif cmd in ("结局", "落幕", "ending"):
            await _cmd_ending(bot, event, sid, args)
        elif cmd in ("战绩", "称号列表", "我的称号"):
            await _cmd_record(sid, uid, event)
        elif cmd in ("希望", "恐惧"):
            await _cmd_status(sid, event)
        else:
            await trpg_cmd.finish(f"未知指令「{cmd}」，/跑团 帮助 查看全部指令")
    except FinishedException:
        raise
    except _TrpgError as e:
        await trpg_cmd.finish(str(e))
    except Exception as e:
        logger.exception(f"/跑团 处理异常: {cmd}")
        await trpg_cmd.finish(f"（系统结算出错：{e} 请重试）")


class _TrpgError(Exception):
    pass


# ── 子命令实现 ──────────────────────────────────────────────────
async def _cmd_start(sid, event):
    room = await _get_room(sid)
    if room and room.get("status") == "active":
        raise _TrpgError("本会话已有进行中的跑团房间。")
    # 白板重开：上一局已落幕则清空运行时数据（角色/战斗/历史），局记录档案保留
    reset_note = ""
    if await database.trpg_has_legacy_data(sid):
        await database.trpg_reset_session(sid)
        reset_note = "\n（上一局档案已归档，本局从白板开始。）"
    # 未正常收尾就重开时，把遗留的 active 局记录一并归档，避免污染「进行中」列表
    await database.trpg_abandon_active_session(sid)
    await database.trpg_create_room(sid)
    area = "群聊" if sid.startswith("group_") else "私聊"
    await database.trpg_session_start(sid, area=area)
    await database.trpg_add_history(sid, "系统", "房间开启，冒险开始。")
    await trpg_cmd.finish(
        "🎲 匕首心 · 跑团房间已开启！\n"
        "我，克洛琳德，在此担任守密人。现在是【招募阶段】。\n"
        "▶ 车卡即入团：想参加的人 /跑团 车卡 创建角色。\n"
        "▶ 人到齐后，@我 说一句「开始」或「出发」，就正式开场。\n"
        "▶ 不懂规则也不用慌，任何时候 @我 直接问就行。" + reset_note
    )


async def _archive_session(sid: str, *, ending: str = "", summary: str = "",
                           titles: list | None = None) -> list[dict]:
    """归档当前局：收集玩家+称号，存日志，标记 ended。返回玩家列表。

    供 /跑团 结局 与 /跑团 结束 复用。不清理运行时数据（白板由下次开房负责）。
    """
    chars = await database.trpg_get_characters(sid)
    players = []
    for c in chars:
        uid = str(c.get("user_id") or "")
        prof = await database.get_user_profile(uid) if uid else None
        nickname = (prof or {}).get("name") or ""
        players.append({
            "user_id": uid,
            "name": nickname or c.get("name") or uid,
            "nickname": nickname or "",
            "char_name": c.get("name") or "",
            "cls": c.get("cls") or "",
            "level": int(c.get("level") or 1),
            "title": "",
            "icon": "🏅",
            "play": "",
        })
    # 把 KP/玩家/系统 称号发放结果合并进 players
    if titles:
        for t in titles:
            uid = str(t.get("user_id") or "")
            p = next((x for x in players if x["user_id"] == uid), None)
            if p:
                p["title"] = t.get("title") or p.get("title") or ""
                p["icon"] = t.get("icon") or p.get("icon") or "🏅"
                p["play"] = t.get("play") or p.get("play") or ""
    logs = await database.trpg_get_history(sid, limit=100000)
    log_pairs = [{"role": h.get("role", ""), "content": h.get("content", "")} for h in logs]
    await database.trpg_session_finish(
        sid, ending=ending, summary=summary, players=players, titles=titles, logs=log_pairs
    )
    await database.trpg_end_room(sid)
    await database.trpg_clear_battle(sid)
    return players


async def _cmd_end(sid, event):
    room = await _require_member(event)
    # 归档本局（无结局：只落玩家/日志）；运行时数据留待下次开房白板清理
    try:
        await _archive_session(sid)
    except Exception as e:
        logger.warning(f"结束归档失败: {e}")
        # 归档失败也要收尾：结束局记录/房间/战场，避免悬空 active 局出现在后台列表
        try:
            await database.trpg_session_finish(sid, summary="（本局结束，归档异常）")
        except Exception:
            logger.exception("结束兜底归档失败")
        try:
            await database.trpg_end_room(sid)
            await database.trpg_clear_battle(sid)
        except Exception:
            pass
    await database.trpg_add_history(sid, "系统", "房间已结束。")
    await trpg_cmd.finish(
        "🗡 冒险落幕。感谢诸位——若他日再启，克洛琳德仍在此处。\n"
        "（若剧情有结局，下一局 /跑团 开房 将从白板开始）"
    )


# ── 结局：战报总结 + 称号发放 + 结束归档 ─────────────────────────
_END_CONTEXT = """为以下这局《匕首心》跑团撰写冒险落幕战报。

【结局】{ending}

【参与者角色卡】
{chars}

【本局完整经过】
{logs}

【战报要求】
1. 用克洛琳德的语气写一段战报：回顾这局剧情（冲突/高光/代价），讲清结局，语气收束而有余韵。剧情细节要详实（约 200-400 字）。
2. 正文结束后，以「—— 称号 ——」为标题换行，为【每一位参与者】颁发称号：
   每行一条，格式严格为：角色名|称号|图标
   例如：老李|守誓者|🛡️
   称号请贴合角色本局的实际表现（战斗/谋略/牺牲/口才等），不要泛泛而谈。
3. 不要输出除战报与称号行以外的任何内容，不要用 markdown 代码块。
"""


def _parse_title_lines(text: str) -> list[dict]:
    """从战报文本中解析「角色名|称号|图标」行 → [{name,title,icon}]。"""
    out = []
    for ln in text.splitlines():
        ln = ln.strip()
        if "|" not in ln:
            continue
        parts = [p.strip() for p in ln.split("|")]
        if len(parts) >= 2 and parts[0] and parts[1]:
            title = parts[1]
            if title in ("称号", "角色名", "姓名", "标题"):
                continue
            out.append({
                "name": re.sub(r"^[\d\-.、]+", "", parts[0]),
                "title": re.sub(r"[【】\*\*]", "", title),
                "icon": parts[2] if len(parts) > 2 and parts[2] else "🏅",
            })
    return out


async def _cmd_ending(bot, event, sid, args):
    room = await _require_member(event)
    chars = await database.trpg_get_characters(sid)
    if not chars:
        raise _TrpgError("还没有任何角色，无法宣告结局。")
    ending = " ".join(args).strip() or "冒险落下了帷幕。"
    logs = await database.trpg_get_history(sid, limit=200)
    log_lines = []
    for h in logs[-60:]:
        who = h.get("role", "?")
        content = (h.get("content") or "").strip()
        if not content:
            continue
        log_lines.append(f"[{who}] {content[:120]}")
    char_lines = []
    for c in chars:
        char_lines.append(
            f"{c.get('name')}（{c.get('cls')} Lv{c.get('level', 1)}，"
            f"种族 {c.get('ancestry') or '?'}，社群 {c.get('community') or '?'}，"
            f"生命 {int(c.get('hp_max', 0)) - int(c.get('hp_marks', 0))}/{c.get('hp_max')}，"
            f"压力 {c.get('stress_marks')}/{c.get('stress_max')}）"
        )
    context = _END_CONTEXT.format(
        ending=ending,
        chars="\n".join(char_lines) or "（无）",
        logs="\n".join(log_lines) or "（无记录）",
    )
    reply = ""
    try:
        reply = await llm.trpg_chat(
            "你是克洛琳德，匕首心跑团的守密人。你冷静、优雅、锋利，擅长总结一场冒险的得失。",
            context,
        )
    except Exception as e:
        logger.warning(f"战报生成失败: {e}")
        reply = ""
    # 战报正文：去掉称号段
    body = reply
    title_lines = []
    if "|" in reply:
        title_lines = _parse_title_lines(reply)
        seg = re.split(r"[—\-–]*\s*称号\s*[—\-–]*", reply)
        if len(seg) > 1:
            body = seg[0].strip()

    # 称号兜底：每个参与者「冒险者」⚔️
    chars_by_uid = {str(c.get("user_id")): c for c in chars}
    by_name = {c.get("name"): str(c.get("user_id")) for c in chars}
    titles = []
    used = set()
    for t in title_lines:
        uid = by_name.get(t["name"]) or next(
            (u for n, u in by_name.items() if t["name"] in n or n in t["name"]), None
        )
        if not uid:
            continue
        used.add(uid)
        titles.append({"user_id": uid, "name": t["name"], "title": t["title"],
                       "icon": t["icon"], "play": ""})
    for uid, c in chars_by_uid.items():
        if uid not in used:
            titles.append({"user_id": uid, "name": c.get("name") or uid,
                           "title": "冒险者", "icon": "⚔️", "play": ""})

    summary = f"【结局】{ending}\n\n{body}" if body else f"【结局】{ending}\n\n（战报生成失败，冒险已落幕。）"

    players = await _archive_session(sid, ending=ending, summary=summary, titles=titles)

    # 发放固定称号（首次参与/首局/累计局数）
    for p in players:
        uid = p.get("user_id") or ""
        if not uid:
            continue
        try:
            await database.trpg_unlock_by_code(uid, "trpg_first_ending")
            cnt = await database.trpg_finished_count(uid)
            if cnt >= 3:
                await database.trpg_unlock_by_code(uid, "trpg_sessions3")
            if cnt >= 10:
                await database.trpg_unlock_by_code(uid, "trpg_sessions10")
        except Exception as e:
            logger.warning(f"称号发放失败 uid={uid}: {e}")

    out = []
    if body:
        out.append("📜 【冒险落幕 · 战报】\n" + body + "\n\n—— 称号 ——")
    else:
        out.append("📜 冒险落幕，克洛琳德为众人落下最后一笔：")
    for t in titles:
        p = next((x for x in players if x["user_id"] == t["user_id"]), None)
        nm = p["char_name"] if p and p.get("char_name") else t["name"]
        out.append(f"{t['icon']}「{t['title']}」→ {nm}")
    out.append("\n🗡 本局结束，档案已归档。\n下一局 /跑团 开房 将从白板开始。")
    await _send_parts(bot, event, "\n".join(out))


async def _cmd_record(sid, uid, event):
    """查看自己的跑团历史称号（跨局）。"""
    titles = await database.trpg_user_titles(uid)
    if not titles:
        await trpg_cmd.finish("你还没有获得过跑团称号。完成一局冒险后，KP 会在结局为你加冕。")
    lines = [f"⚔️ 「{_get_sender_name(event)}」的跑团称号（共 {len(titles)} 个）："]
    for t in titles[:20]:
        lines.append(f"{t.get('icon', '🏅')}「{t.get('title', '?')}」"
                     f"（{t.get('char_name') or '?'} · {t.get('ended_at', '')[:10]}"
                     f"{' · ' + t.get('area', '') if t.get('area') else ''}）")
    await trpg_cmd.finish("\n".join(lines))


async def _cmd_create(sid, uid, sender, args, event):
    room = await _need_room(event)
    if not room:
        raise _TrpgError("请先 /跑团 开房 再创建角色。")
    if await _get_char(sid, uid):
        raise _TrpgError("你已创建角色，/跑团 卡 查看；如需重来请联系管理员。")

    classes = dh.list_classes()
    if not args:
        # 职业菜单：进入数字选择向导（由 cardwiz_msg 拦截普通消息）
        key = _wizard_key(event)
        _CARDWIZ[key] = {"expire": time.time() + _WIZARD_TTL}
        menu = "\n".join(f"{i}. {c}" for i, c in enumerate(classes, 1))
        await trpg_cmd.finish(
            "【选择你的职业】回复数字即可（如「3」），或直接回复职业名（如「游荡者」）。\n"
            f"{menu}\n回复「取消」退出选择。"
        )
    cls = args[0]
    if cls not in classes:
        raise _TrpgError(f"未知职业「{cls}」。可用：{'、'.join(classes)}")
    name = args[1] if len(args) > 1 else sender
    char = dh.new_character_skeleton()
    dh.apply_class(char, cls)
    char["session_id"] = sid
    char["user_id"] = uid
    char["name"] = name
    char["experiences"] = []

    # ── 一键成型：属性 / 种族 / 领域卡 / 武器 / 护甲 ──
    # 属性：职业推荐方案（符合 +2/+1/+1/+0/+0/-1，可自改）
    plan = _DEFAULT_ATTR_PLAN.get(cls)
    char["attrs"] = dict(plan) if plan else dict(dh.DEFAULT_ATTRS)
    char.setdefault("upgrades", {})
    attr_desc = "、".join(f"{k}{v:+d}" for k, v in char["attrs"].items() if v)

    # 种族：人类（普适；可换）
    dh.apply_ancestry(char, "人类")

    # 领域卡：从职业两个领域各取 1 张 1 级卡，最多配 2 张
    cls_data = dh.find_class(cls)
    got_cards = []
    for dk in ("领域1", "领域2"):
        dom = (cls_data or {}).get(dk) if cls_data else None
        if not dom:
            continue
        cards = dh.list_domain_cards(domain=dom, level=1)
        if not cards:
            continue
        ok, _msg = dh.domain_card_equip(char, cards[0].get("名称"))
        if ok:
            got_cards.append(cards[0].get("名称"))
        if len(got_cards) >= 2:
            break

    # 武器：职业推荐（1 位阶单手）；护甲：填充布甲
    wname = _WEAPON_BY_CLASS.get(cls)
    w = dh.find_weapon(wname) if wname else None
    if not w:
        wlist = dh.list_weapons(1)
        w = wlist[0] if wlist else None
    if w:
        gear = [g for g in (char.get("gear") or []) if g.get("类型") != "武器"]
        gear.append({"名称": w.get("名称"), "类型": "武器",
                     "伤害": w.get("伤害") or w.get("攻击伤害", "1d4"),
                     "属性": w.get("属性", "")})
        char["gear"] = gear
        wname = w.get("名称")
    else:
        wname = "徒手"

    a = dh.find_armor("填充布甲")
    if a:
        major, severe = dh.pc_thresholds(
            int(char.get("level", 1)), int(a.get("重伤阈值") or 0), int(a.get("严重阈值") or 0)
        )
        char["armor_name"] = "填充布甲"
        char["armor_score"] = int(a.get("护甲值") or 0)
        char["armor_marks"] = 0
        char["major_thresh"] = major
        char["severe_thresh"] = severe
    else:
        char["major_thresh"], char["severe_thresh"] = dh.pc_thresholds(int(char.get("level", 1)))

    subs = "；".join(
        f"{s.get('name', '?')}（施法属性 {s.get('cast_attr', '?')}）"
        for s in char.get("subclass_data", []) or []
    )
    await _save_char(char)
    # 首次参与跑团（跃入星海）在车卡时发放，而非等到结局
    try:
        await database.trpg_unlock_by_code(uid, "trpg_first_join")
    except Exception as e:
        logger.warning(f"首次参与称号发放失败 uid={uid}: {e}")
    notes = [
        "属性已按「" + attr_desc + "」配好，/跑团 属性 可自改",
        "种族：人类（/跑团 种族 <名称> 可换）",
        "领域卡：" + ("、".join(got_cards) if got_cards else "无（/跑团 领域卡 挑选）"),
        f"武器：{wname}｜护甲：{char.get('armor_name')}（值 {char.get('armor_score')}）",
        "出身尚未选择，/跑团 社群 <名称> 挑一个吧",
    ]
    roster_chars = await database.trpg_get_characters(sid)
    roster = "、".join(f"{c.get('name')}（{c.get('cls')}）" for c in roster_chars)
    await trpg_cmd.finish(
        f"✅ {name}（{cls}）一键成型！\n"
        f"闪避值 {char.get('evasion')}｜生命 {char.get('hp_max')}｜子职业：{subs or '无'}\n"
        f"属性：{attr_desc}\n\n"
        "\n".join(f"· {n}" for n in notes) + "\n\n"
        "想调整：/跑团 属性 / 种族 / 社群 / 领域卡 / 装备 / 武器 / 护甲\n"
        "/跑团 卡 查看角色卡图片\n\n"
        f"👥 当前队伍（{len(roster_chars)} 人）：{roster}\n"
        "—— 还有人要加入吗？其他人可继续 /跑团 车卡；人到齐后 @我 说「开始」正式开团。"
    )


async def _cmd_attrs(sid, uid, args):
    await _require_active_room(sid)
    char = await _get_char(sid, uid)
    if not char:
        raise _TrpgError("请先 /跑团 车卡。")
    if not args:
        raise _TrpgError("用法：/跑团 属性 敏捷2 力量1 灵巧1 本能0 风度0 知识-1")
    mapping = {}
    for a in args:
        m = re.match(r"^(敏捷|力量|灵巧|本能|风度|知识)([+-]?\d+)$", a)
        if not m:
            raise _TrpgError(f"无法解析「{a}」")
        mapping[m.group(1)] = int(m.group(2))
    if set(mapping) != set(dh.ATTRS):
        raise _TrpgError(f"属性分配需覆盖全部六项：{'、'.join(dh.ATTRS)}")
    if sorted(mapping.values()) != sorted(dh.ATTR_ALLOCATION):
        raise _TrpgError(f"分配方案必须是 +2/+1/+1/+0/+0/-1（顺序任意），你给的是 {sorted(mapping.values())}")
    char["attrs"] = _enc(mapping)
    # 升级预分配检查用
    char.setdefault("upgrades", _enc({}))
    await _save_char(char)
    await trpg_cmd.finish("✅ 属性已分配：" + "、".join(f"{k}{v:+d}" for k, v in mapping.items()))


async def _cmd_ancestry(sid, uid, args):
    await _require_active_room(sid)
    char = await _get_char(sid, uid)
    if not char:
        raise _TrpgError("请先 /跑团 车卡。")
    if not args:
        names = dh.list_ancestries()
        raise _TrpgError("可用种族：" + "、".join(names))
    name = " ".join(args)
    a = dh.find_ancestry(name)
    if not a:
        raise _TrpgError(f"未知种族「{name}」。可用：{'、'.join(dh.list_ancestries())}")
    dh.apply_ancestry(char, name)
    await _save_char(char)
    await trpg_cmd.finish(f"✅ 种族已设定：{name}")


async def _cmd_community(sid, uid, args):
    await _require_active_room(sid)
    char = await _get_char(sid, uid)
    if not char:
        raise _TrpgError("请先 /跑团 车卡。")
    if not args:
        names = dh.list_communities()
        raise _TrpgError("可用社群：" + "、".join(names))
    name = " ".join(args)
    c = dh.find_community(name)
    if not c:
        raise _TrpgError(f"未知社群「{name}」。可用：{'、'.join(dh.list_communities())}")
    dh.apply_community(char, name)
    await _save_char(char)
    await trpg_cmd.finish(f"✅ 社群已设定：{name}")


async def _cmd_card(sid, uid):
    await _require_active_room(sid)
    char = await _get_char(sid, uid)
    if not char:
        raise _TrpgError("你还没有角色。/跑团 车卡 <职业> 创建。")
    name = char.get("name") or ""
    text = _char_full(char, name)
    lines = text.split("\n")
    await trpg_cmd.finish(await _card_image_message(f"角色卡 · {name}", lines, text))


async def _cmd_domains(sid, uid, args):
    await _require_active_room(sid)
    char = await _get_char(sid, uid)
    if not char:
        raise _TrpgError("请先 /跑团 车卡。")
    domain = " ".join(args) if args else ""
    cards = dh.list_domain_cards(domain=domain, level=1)
    if not cards:
        raise _TrpgError("该领域没有 1 级卡，或领域名不对。")
    conf_names = [c.get("名称") for c in _dec(char.get("domains_conf")) or []]
    vault_names = [c.get("名称") for c in _dec(char.get("vault")) or []]
    lines = []
    for c in cards:
        tag = "✓已配" if c.get("名称") in conf_names else ("·宝库" if c.get("名称") in vault_names else "")
        lines.append(f"{c.get('名称')}（{c.get('领域')} Lv{c.get('等级')} 回想{c.get('回想')}）{tag}")
        d = c.get("描述", "")
        if d and len(str(d)) > 40:
            d = str(d)[:40] + "…"
        lines.append(f"　{d}" if d else "")
    head = f"可用 1 级领域卡（共 {len(cards)} 张）：" if not domain else f"领域「{domain}」1 级卡："
    await trpg_cmd.finish(head + "\n" + "\n".join(lines[:60]))


async def _cmd_equip_domain(sid, uid, args):
    await _require_active_room(sid)
    char = await _get_char(sid, uid)
    if not char:
        raise _TrpgError("请先 /跑团 车卡。")
    if not args:
        raise _TrpgError("用法：/跑团 装备 <领域卡名称>")
    name = " ".join(args)
    card = dh.find_domain_card(name)
    if not card:
        raise _TrpgError(f"未找到领域卡「{name}」。/跑团 领域卡 查看列表")
    level = int(char.get("level", 1) or 1)
    if int(card.get("等级") or 0) > level:
        raise _TrpgError(f"该卡等级 {card.get('等级')} 高于你的角色等级 {level}")
    ok, msg = dh.domain_card_equip(char, name)
    if not ok:
        raise _TrpgError(msg)
    await _save_char(char)
    await trpg_cmd.finish(msg)


async def _cmd_unswap(sid, uid, args):
    await _require_active_room(sid)
    char = await _get_char(sid, uid)
    if not char:
        raise _TrpgError("请先 /跑团 车卡。")
    if not args:
        raise _TrpgError("用法：/跑团 换出 <配置中的卡名>")
    name = " ".join(args)
    ok, msg = dh.swap_config_to_vault(char, name)
    if not ok:
        raise _TrpgError(msg)
    await _save_char(char)
    await trpg_cmd.finish(msg)


async def _cmd_recall(sid, uid, args):
    await _require_active_room(sid)
    char = await _get_char(sid, uid)
    if not char:
        raise _TrpgError("请先 /跑团 车卡。")
    if not args:
        raise _TrpgError("用法：/跑团 回想 <宝库中的卡名>")
    name = " ".join(args)
    ok, msg, recall = dh.domain_recall(char, name)
    if not ok:
        raise _TrpgError(msg)
    await _save_char(char)
    await trpg_cmd.finish(msg)


async def _cmd_armor(sid, uid, args):
    await _require_active_room(sid)
    char = await _get_char(sid, uid)
    if not char:
        raise _TrpgError("请先 /跑团 车卡。")
    if not args:
        raise _TrpgError("用法：/跑团 护甲 <护甲名称>（/跑团 护甲列表 查看）")
    if args[0] == "列表":
        armors = dh.list_armors(int(char.get("level", 1) or 1))
        await trpg_cmd.finish("可用护甲（按位阶）：\n" + "\n".join(
            f"{a.get('名称')}（护甲值 {a.get('护甲值')}，重伤 {a.get('重伤阈值')}/严重 {a.get('严重阈值')}）"
            for a in armors[:40]))
    name = " ".join(args)
    a = dh.find_armor(name)
    if not a:
        raise _TrpgError(f"未找到护甲「{name}」。/跑团 护甲 列表 查看")
    level = int(char.get("level", 1) or 1)
    major, severe = dh.pc_thresholds(level, int(a.get("重伤阈值") or 0), int(a.get("严重阈值") or 0))
    char["armor_name"] = name
    char["armor_score"] = int(a.get("护甲值") or 0)
    char["armor_marks"] = 0
    char["major_thresh"] = major
    char["severe_thresh"] = severe
    await _save_char(char)
    await trpg_cmd.finish(
        f"✅ 已装备「{name}」：护甲值 {char['armor_score']}，"
        f"重伤阈值 {major} / 严重阈值 {severe}（含等级 {level}）。"
    )


async def _cmd_weapon(sid, uid, args):
    await _require_active_room(sid)
    char = await _get_char(sid, uid)
    if not char:
        raise _TrpgError("请先 /跑团 车卡。")
    if not args:
        raise _TrpgError("用法：/跑团 武器 <武器名称>（/跑团 武器 列表 查看）")
    if args[0] == "列表":
        ws = dh.list_weapons(int(char.get("level", 1) or 1))
        await trpg_cmd.finish("可用武器（按位阶）：\n" + "\n".join(
            f"{w.get('名称')}（{w.get('类型', '')}，{w.get('伤害', w.get('攻击伤害', '?'))}）" for w in ws[:40]))
    name = " ".join(args)
    w = dh.find_weapon(name)
    if not w:
        raise _TrpgError(f"未找到武器「{name}」。/跑团 武器 列表 查看")
    gear = _dec(char.get("gear")) or []
    # 保留下其他装备（副手/道具等），仅替换武器槽
    gear = [g for g in gear if g.get("类型") != "武器"]
    gear.append({"名称": name, "类型": "武器",
                 "伤害": w.get("伤害") or w.get("攻击伤害", "1d4"),
                 "属性": w.get("属性", "")})
    char["gear"] = gear
    await _save_char(char)
    await trpg_cmd.finish(f"✅ 已装备武器「{name}」：伤害 {gear[-1]['伤害']}")


async def _cmd_dice(bot, event, args):
    if not args:
        raise _TrpgError("用法：/跑团 骰 <表达式>，如 2d8+1")
    expr = " ".join(args).strip()
    m = re.match(r"^(\d*)d(\d+)(?:\s*\+\s*(\d+))?$", expr)
    if not m:
        raise _TrpgError("表达式格式应为 NdX 或 NdX+Y，如 2d8+1")
    total, detail = dh.roll_expression(expr)
    await trpg_cmd.finish(f"🎲 {expr} → {detail}，合计 **{total}**")


async def _cmd_check(bot, event, sid, uid, sender, args):
    """二元骰检定：/跑团 检定 <属性> <难度> [优] [劣] [帮助] [熟练] [经历]<名>。

    原著规则（与 _KP_SYSTEM 一致）：
      - 掷 2d12（希望骰+恐惧骰）+ 属性修正 + 加值，对比难度。
      - 双骰同点 → 关键成功：自动成功，+1 希望，清除 1 压力。
      - 总和≥难度：希望>恐惧 → 希望成功（+1 希望）；否则恐惧成功（HP 恐惧+1，出麻烦）。
      - 总和<难度：希望>恐惧 → 希望失败（轻微挫折，+1 希望，聚光灯交由 KP）；
                                否则恐惧失败（严重后果，HP 恐惧+1）。
      - 优/劣：+1d6 / -1d6，逐个抵消。
      - 帮助：盟友花 1 希望，掷 1d6 加入本次检定。
      - 熟练：+熟练值（与角色熟练领域相关时）。
      - 经历 <名>：花费 1 希望，检定 + 该经历值（如 盗贼+2）。
    """
    await _require_active_room(sid)
    char = await _get_char(sid, uid)
    if not char:
        raise _TrpgError("请先 /跑团 车卡。")
    if len(args) < 2:
        raise _TrpgError("用法：/跑团 检定 <属性> <难度> [优] [劣] [帮助] [熟练] [经历]<名>")
    attr = args[0]
    if attr not in dh.ATTRS:
        raise _TrpgError(f"属性需为：{'、'.join(dh.ATTRS)}")
    try:
        difficulty = int(args[1])
    except (TypeError, ValueError):
        raise _TrpgError(f"难度需为数字，收到「{args[1]}」")
    if not 1 <= difficulty <= 30:
        raise _TrpgError("难度需在 1-30 之间。")

    advantage = disadvantage = 0
    want_help = want_prof = False
    exp_name = None
    i = 0
    while i < len(args) - 2:
        tok = args[2 + i]
        if tok in ("优", "优势"):
            advantage += 1
        elif tok in ("劣", "劣势"):
            disadvantage += 1
        elif tok in ("帮助", "协助"):
            want_help = True
        elif tok in ("熟练", "熟练值"):
            want_prof = True
        elif tok.startswith("经历") and len(tok) > 2:
            exp_name = tok[2:]
        elif tok == "经历" and i + 3 < len(args):
            exp_name = args[3 + i]
            i += 1
        else:
            raise _TrpgError(f"无法解析检定参数「{tok}」")
        i += 1

    mod = _attr_mod(char, attr)

    # —— 经历：花费 1 希望，检定 + 经历值 ——
    exp_bonus = 0
    exp_note = ""
    if exp_name:
        exps = _dec(char.get("experiences")) or []
        exp = next((e for e in exps if (e.get("name") or "") == exp_name), None)
        if not exp:
            avail = "、".join(e.get("name", "?") for e in exps) or "无"
            raise _TrpgError(f"你没有经历「{exp_name}」。可用经历：{avail}")
        if int(char.get("hope") or 0) < 1:
            raise _TrpgError("使用经历需花费 1 希望点，但你当前没有希望。")
        char["hope"] = max(0, int(char.get("hope") or 0) - 1)
        exp_bonus = int(exp.get("value") or 0)
        exp_note = f"经历「{exp_name}」{exp_bonus:+d}（花费 1 希望）"

    # —— 熟练：+熟练值 ——
    prof_val = 0
    prof_note = ""
    if want_prof:
        prof_val = int(char.get("proficiency") or 1)
        prof_note = f"熟练值 +{prof_val}"

    # —— 帮助：盟友花 1 希望，掷 1d6 加入 ——
    help_extra = 0
    help_note = ""
    if want_help:
        chars = await database.trpg_get_characters(sid)
        ally = None
        for c in chars:
            if str(c.get("user_id")) != uid and int(c.get("hope") or 0) >= 1:
                ally = c
                break
        if ally is None:
            raise _TrpgError("需要一名拥有希望点的盟友花费 1 希望帮助你（当前没有可帮助的盟友）。")
        ally["hope"] = max(0, int(ally.get("hope") or 0) - 1)
        await _save_char(ally)
        d6 = dh.roll_dice(1, 6)[0]
        help_extra = d6
        help_note = f"盟友「{ally.get('name') or ally.get('user_id')}」花费 1 希望，掷 1d6 = {d6}"

    r = dh.action_roll(
        mod,
        difficulty,
        advantage=advantage,
        disadvantage=disadvantage,
        exp_bonus=exp_bonus,
        extra_bonus=prof_val + help_extra,
    )
    total_notes = []
    if exp_note:
        total_notes.append(exp_note)
    if prof_note:
        total_notes.append(prof_note)
    if help_note:
        total_notes.append(help_note)

    lines = [
        f"🎲 {sender} 检定【{attr}】（{mod:+d}）vs 难度 {difficulty}",
        f"希望骰 {r['hope_die']} + 恐惧骰 {r['fear_die']} = **{r['total']}**",
    ]
    if total_notes:
        lines.append("· " + "；".join(total_notes))
    if r["advantage_dice"]:
        lines.append(f"优势 +{sum(r['advantage_dice'])}({'、'.join(map(str, r['advantage_dice']))})")
    if r["disadvantage_dice"]:
        lines.append(f"劣势 -{sum(r['disadvantage_dice'])}({'、'.join(map(str, r['disadvantage_dice']))})")

    tag = {dh.CRITICAL: "关键成功！", dh.HOPE_SUCCESS: "希望成功", dh.FEAR_SUCCESS: "恐惧成功",
           dh.HOPE_FAILURE: "希望失败", dh.FEAR_FAILURE: "恐惧失败"}[r["result"]]
    lines.append(f"→ **{tag}**")

    room = await _get_room(sid)
    out_notes = []
    if r["result"] == dh.CRITICAL:
        char["hope"] = min(_hope_cap(char), int(char.get("hope") or 0) + 1)
        if int(char.get("stress_marks") or 0) > 0:
            char["stress_marks"] = max(0, int(char.get("stress_marks") or 0) - 1)
            out_notes.append("关键成功清除 1 压力")
        out_notes.append(f"希望 +1（现 {char['hope']}）")
    elif r["result"] == dh.HOPE_SUCCESS:
        char["hope"] = min(_hope_cap(char), int(char.get("hope") or 0) + 1)
        out_notes.append(f"希望 +1（现 {char['hope']}）")
    elif r["result"] == dh.HOPE_FAILURE:
        char["hope"] = min(_hope_cap(char), int(char.get("hope") or 0) + 1)
        out_notes.append(f"轻微挫折，希望 +1（现 {char['hope']}），聚光灯交由 KP")
    elif r["result"] == dh.FEAR_SUCCESS and room:
        room["fear"] = min(dh.FEAR_MAX, int(room.get("fear") or 0) + 1)
        out_notes.append(f"成功但伴随代价，恐惧 +1（现 {room['fear']}）")
    elif r["result"] == dh.FEAR_FAILURE and room:
        room["fear"] = min(dh.FEAR_MAX, int(room.get("fear") or 0) + 1)
        out_notes.append(f"严重后果，恐惧 +1（现 {room['fear']}）")
    if out_notes:
        lines.append("· " + "；".join(out_notes))

    await _save_char(char)
    if room:
        await database.trpg_update_room(sid, fear=room.get("fear", 0))
    await database.trpg_add_history(sid, sender, f"检定 {attr}（难度 {difficulty}）：{r['result']}")
    await trpg_cmd.finish("\n".join(lines))


async def _cmd_enemy(bot, event, sid, args):
    if not args:
        raise _TrpgError("用法：/跑团 敌人 <名称>；/跑团 敌人列表 [位阶]")
    name = " ".join(args)
    a = dh.find_adversary(name)
    if not a:
        raise _TrpgError(f"未找到敌人「{name}」。/跑团 敌人列表 查看全部")
    traits = dh.parse_domain_traits(a)
    lines = [
        f"【{a.get('名称')}】（{a.get('种类', '?')}，位阶 {a.get('位阶', 1)}）",
        f"简介：{a.get('简介', '')}",
        f"难度 {a.get('难度')}｜生命 {a.get('生命点')}｜压力 {a.get('压力点')}｜"
        f"重度 {a.get('重度伤害阈值')} / 严重 {a.get('严重伤害阈值')}",
        f"攻击：{a.get('攻击武器', '?')}（{a.get('攻击范围', '')}） {a.get('攻击伤害', '?')} "
        f"{a.get('攻击属性', '')}，命中+{a.get('攻击命中', 0)}",
    ]
    if traits:
        lines.append("特性：" + "；".join(t for t in traits[:4]))
    if a.get("经历"):
        lines.append(f"经历：{a.get('经历')}（恐惧+1 可加骰）")
    if a.get("动机与战术"):
        lines.append(f"动机/战术：{a.get('动机与战术')}")
    await trpg_cmd.finish("\n".join(lines))


async def _cmd_enemy_list(sid, args):
    try:
        tier = int(args[0]) if args else 0
    except ValueError:
        tier = 0
    advs = dh.list_adversaries(tier=tier)
    if not advs:
        raise _TrpgError("该位阶没有敌人。")
    grouped = {}
    for a in advs:
        grouped.setdefault(a.get("种类", "?"), []).append(a)
    lines = [f"共 {len(advs)} 个敌人（位阶 {tier or '全部'}）："]
    for kind in sorted(grouped):
        names = "、".join(a.get("名称") for a in grouped[kind])
        lines.append(f"【{kind}】{names}")
    await trpg_cmd.finish("\n".join(lines))


async def _cmd_spawn(bot, event, sid, args):
    room = await _require_member(event)
    if len(args) < 1:
        raise _TrpgError("用法：/跑团 进场 <敌人名称> [数量]")
    name = args[0]
    qty = max(1, int(args[1])) if len(args) > 1 and args[1].isdigit() else 1
    a = dh.find_adversary(name)
    if not a:
        raise _TrpgError(f"未找到敌人「{name}」。/跑团 敌人列表 查看")
    battle = await database.trpg_get_battle(sid)
    enemies = _dec(battle.get("enemies")) if battle else []
    for _ in range(qty):
        enemies.append({
            "名称": a.get("名称"),
            "种类": a.get("种类", ""),
            "位阶": a.get("位阶", 1),
            "难度": a.get("难度"),
            "攻击命中": str(a.get("攻击命中", 0)),
            "攻击伤害": a.get("攻击伤害", "1d6"),
            "攻击属性": a.get("攻击属性", "物理"),
            "攻击武器": a.get("攻击武器", ""),
            "攻击范围": a.get("攻击范围", "近战"),
            "经历": a.get("经历", ""),
            "特性": a.get("特性", []),
            "hp": int(a.get("生命点") or 1),
            "hp_marks": 0,
            "stress": int(a.get("压力点") or 0),
            "stress_marks": 0,
            "major": int(a.get("重度伤害阈值") or 1),
            "severe": int(a.get("严重伤害阈值") or 1),
            "强度": a.get("强度", ""),
        })
    await database.trpg_save_battle(sid, enemies, room.get("focus", ""))
    await trpg_cmd.finish(f"⚔ 「{name}」×{qty} 出现在战场上！（当前敌人 {len(enemies)} 个）")


async def _cmd_battle(sid, event):
    room = await _need_room(event)
    if not room:
        raise _TrpgError("请先 /跑团 开房。")
    battle = await database.trpg_get_battle(sid)
    enemies = _dec(battle.get("enemies")) if battle else []
    if not enemies:
        await trpg_cmd.finish("当前战场无敌人。/跑团 进场 <名称> [数量] 加入。")
    lines = ["⚔ 战场（战斗中敌人数 " + str(len(enemies)) + "）："]
    # 同名敌人标注"第 N 个"，方便 /跑团 攻击 敌人名 N 指定目标
    seen: dict = {}
    for i, e in enumerate(enemies, 1):
        nm = e.get("名称", "?")
        total_same = sum(1 for x in enemies if x.get("名称") == nm)
        if total_same > 1:
            seen[nm] = seen.get(nm, 0) + 1
            label = f"{nm}（第 {seen[nm]} 个）"
        else:
            label = nm
        hp_left = e.get("hp", 0) - e.get("hp_marks", 0)
        lines.append(f"{i}. 【{label}】受击 {e.get('hp_marks')}/{e.get('hp')}，"
                     f"压力 {e.get('stress_marks')}/{e.get('stress')}")
    text = "\n".join(lines)
    await trpg_cmd.finish(await _card_image_message("战场", lines, text, with_text=True))


def _pick_weapon(char: dict) -> dict:
    gear = _dec(char.get("gear")) or []
    weapons = [g for g in gear if g.get("类型") == "武器"]
    if weapons:
        return weapons[-1]
    return {"名称": "徒手", "伤害": "1d4", "属性": "灵巧"}


async def _cmd_attack(bot, event, sid, uid, sender, args):
    room = await _need_room(event)
    if not room:
        raise _TrpgError("请先 /跑团 开房。")
    await _require_active_room(sid)
    char = await _get_char(sid, uid)
    if not char:
        raise _TrpgError("请先 /跑团 车卡。")
    if not args:
        raise _TrpgError("用法：/跑团 攻击 <敌人名> [序号|属性]（同名敌人可用序号指定第几个）")
    name = args[0]
    battle = await database.trpg_get_battle(sid)
    enemies = _dec(battle.get("enemies")) if battle else []
    same = [e for e in enemies if e.get("名称") == name]
    if not same:
        raise _TrpgError(f"战场上没有「{name}」。/跑团 进场 {name} 加入战斗。")
    idx = None
    attr = None
    if len(args) > 1:
        if args[1].isdigit():
            idx = int(args[1])
        elif args[1] in dh.ATTRS:
            attr = args[1]
    if idx is not None:
        if not 1 <= idx <= len(same):
            raise _TrpgError(f"「{name}」在场上只有 {len(same)} 个，没有第 {idx} 个。")
        target = same[idx - 1]
        target_label = f"{name}（第 {idx} 个）"
    else:
        target = same[0]
        target_label = name if len(same) == 1 else f"{name}（第 1 个）"

    weapon = _pick_weapon(char)
    attr = attr if attr in dh.ATTRS else (weapon.get("属性") or "灵巧")
    attr = attr if attr in dh.ATTRS else "灵巧"
    mod = _attr_mod(char, attr)
    diff = int(target.get("难度") or 10)

    adv = 0
    states = _dec(char.get("states")) or []
    if "脆弱" in [s if isinstance(s, str) else s.get("名称", "") for s in states]:
        adv = max(adv, 1)
    r = dh.action_roll(mod, diff, advantage=adv)
    tag = {dh.CRITICAL: "关键成功！", dh.HOPE_SUCCESS: "希望成功", dh.FEAR_SUCCESS: "恐惧成功",
           dh.HOPE_FAILURE: "希望失败", dh.FEAR_FAILURE: "恐惧失败"}[r["result"]]

    lines = [
        f"⚔ {sender} 用「{weapon.get('名称')}」攻击【{target_label}】（难度 {diff}，{attr} {mod:+d}）",
        f"🎲 希望 {r['hope_die']} / 恐惧 {r['fear_die']}（合计 {r['total']}）→ **{tag}**",
    ]
    if r.get("advantage_dice"):
        lines.append(f"优势骰（+{r['advantage']}d6）：{'、'.join(map(str, r['advantage_dice']))}")

    hit = r["result"] in (dh.CRITICAL, dh.HOPE_SUCCESS, dh.FEAR_SUCCESS)
    if not hit:
        lines.append("攻击落空，未能造成伤害。")
        # 原著结算：希望失败仍 +1 希望（有转机的失败）；恐惧失败 KP +1 恐惧
        if r["result"] == dh.HOPE_FAILURE:
            hope = min(_hope_cap(char), int(char.get("hope") or 0) + 1)
            char["hope"] = hope
            lines.append(f"轻微挫折，希望 +1（现 {hope}）")
            await _save_char(char)
        elif r["result"] == dh.FEAR_FAILURE and room:
            fear = min(dh.FEAR_MAX, int(room.get("fear") or 0) + 1)
            room["fear"] = fear
            lines.append(f"严重后果，恐惧 +1（现 {fear}）")
            await database.trpg_update_room(sid, fear=fear)
        await database.trpg_add_history(sid, sender, "攻击 " + name + "：" + tag + "（落空）")
    else:
        dmg_total, dmg_detail = dh.roll_expression(weapon.get("伤害", "1d4"))
        is_crit = r["result"] == dh.CRITICAL
        if is_crit:
            bonus = dh.crit_damage_bonus(weapon.get("伤害", "1d4"))
            dmg_total += bonus
            lines.append(f"💥 伤害 {weapon.get('伤害')} → {dmg_detail} + 暴击 {bonus} = **{dmg_total}**")
        else:
            lines.append(f"💥 伤害 {weapon.get('伤害')} → {dmg_detail} = **{dmg_total}**")
        # 抗性/免疫（敌人数据暂无该字段时按无处理）
        marks = dh.damage_marks(dmg_total, target.get("major", 1), target.get("severe", 2))
        target["hp_marks"] = int(target.get("hp_marks", 0)) + marks
        tname = target.get("名称")
        lines.append(f"🩸 {marks} 生命标记（阈值 {target.get('major')}/{target.get('severe')}）")
        if target["hp_marks"] >= int(target.get("hp", 1)):
            enemies = [e for e in enemies if e is not target]
            lines.append(f"☠【{tname}】被击败，退出战场！")
        # 结算希望/恐惧
        if is_crit or r["result"] == dh.HOPE_SUCCESS:
            char["hope"] = min(_hope_cap(char), int(char.get("hope") or 0) + 1)
            lines.append(f"✨ 希望 +1（现 {char['hope']}）")
        if is_crit and int(char.get("stress_marks") or 0) > 0:
            char["stress_marks"] = max(0, int(char.get("stress_marks") or 0) - 1)
            lines.append("✨ 关键成功清除 1 压力")
        if r["result"] == dh.FEAR_SUCCESS and room:
            room["fear"] = min(dh.FEAR_MAX, int(room.get("fear") or 0) + 1)
            lines.append(f"🌑 恐惧 +1（现 {room['fear']}）")
        await _save_char(char)
        if room:
            await database.trpg_update_room(sid, fear=room.get("fear", 0))
        await database.trpg_save_battle(sid, enemies, room.get("focus", ""))
        await database.trpg_add_history(sid, sender, f"攻击 {tname}：{tag}，伤害 {dmg_total}，敌人受标记 {marks}")

    await trpg_cmd.finish("\n".join(lines))


async def _cmd_enemy_attack(bot, event, sid, args, sender):
    room = await _require_member(event)
    if len(args) < 2:
        raise _TrpgError("用法：/跑团 敌人攻 <敌人名> <目标昵称> [经历]")
    name, target_name = args[0], args[1]
    battle = await database.trpg_get_battle(sid)
    enemies = _dec(battle.get("enemies")) if battle else []
    enemy = next((e for e in enemies if e.get("名称") == name), None)
    if not enemy:
        raise _TrpgError(f"战场上没有「{name}」。")
    # 使用经历：需该敌人确有「经历」数据，且恐惧池 ≥1（否则不扣恐惧、不加值）
    exp_used = ("经历" in args and _enemy_experience_bonus(enemy) > 0
                and int(room.get("fear", 0) or 0) >= 1)
    chars = await database.trpg_get_characters(sid)
    # 目标：优先精确匹配角色名 / QQ 号；唯一子串兜底（避免"甲"误匹配"甲乙"）
    target = next((c for c in chars if (c.get("name") or "") == target_name
                   or str(c.get("user_id")) == target_name), None)
    if not target:
        sub = [c for c in chars if target_name in (c.get("name") or "")]
        if len(sub) == 1:
            target = sub[0]
    if not target:
        raise _TrpgError(f"找不到玩家「{target_name}」。/跑团 战斗 看看场上谁在")
    for c in ("attrs", "states"):
        target[c] = _dec(target.get(c))
    evasion = int(target.get("evasion") or 10)
    states = target.get("states") or []
    # 脆弱状态：对目标检定有优势
    atk = dh.adversary_attack(enemy, evasion, exp_used=exp_used)
    lines = [
        f"👹 【{name}】攻击 {target_name}（闪避值 {evasion}）",
        f"🎯 GM 骰 d20 = {atk['d20']}（{atk.get('attack_bonus', 0):+d}{atk.get('experience_note', '')}）→ 合计 {atk['total']}",
    ]
    if atk["critical"]:
        lines.append("💥 自然 20 —— 暴击！")
    if not atk["hit"]:
        lines.append("🛡 攻击落空，未命中。")
    else:
        dmg, detail = dh.roll_expression(atk.get("damage_expr", "1d6"))
        if atk["critical"]:
            bonus = dh.crit_damage_bonus(atk.get("damage_expr", "1d6"))
            dmg += bonus
            lines.append(f"💥 伤害 {atk['damage_expr']} → {detail} + 暴击 {bonus} = **{dmg}**")
        else:
            lines.append(f"💥 伤害 {atk['damage_expr']} → {detail} = **{dmg}**")
        # 玩家抗性/护甲
        dmg_note = ""
        # 护甲减免：每标记 1 护甲槽，少受 1 个生命标记（上限为剩余护甲槽数）
        armor_score = int(target.get("armor_score") or 0)
        armor_marks = int(target.get("armor_marks") or 0)
        marks = dh.damage_marks(dmg, int(target.get("major_thresh") or 1), int(target.get("severe_thresh") or 2))
        if armor_score > 0 and marks > 0:
            remaining = max(0, armor_score - armor_marks)
            absorbed = min(remaining, marks)
            if absorbed > 0:
                armor_marks += absorbed
                target["armor_marks"] = armor_marks
                marks -= absorbed
                dmg_note = f"护甲吸收：标记 {absorbed} 护甲槽（{armor_marks}/{armor_score}）"
        target["hp_marks"] = int(target.get("hp_marks") or 0) + marks
        hp_left = int(target.get("hp_max") or 1) - int(target["hp_marks"])
        lines.append(f"🩸 {marks} 生命标记（阈值 {target.get('major_thresh')}/{target.get('severe_thresh')}）"
                     f"{('；' + dmg_note) if dmg_note else ''}，剩余 {hp_left}/{target.get('hp_max')}")
        states = target.get("states") or []
        if "脆弱" not in [s if isinstance(s, str) else s.get("名称", "") for s in states] and \
                int(target.get("stress_marks") or 0) >= int(target.get("stress_max") or 6):
            states.append("脆弱")
            target["states"] = states
            lines.append("⚠ 压力已满，陷入【脆弱】：针对其检定具有优势")
        if hp_left <= 0:
            lines.append("💀 已标记全部生命点！请选择死亡行动：/跑团 死亡 <荣耀之火|回避死亡|孤注一掷>")
        await database.trpg_save_character(target)
        await database.trpg_save_battle(sid, enemies, room.get("focus", ""))
        await database.trpg_add_history(sid, "克洛琳德", f"【{name}】攻击 {target_name}，造成 {dmg} 伤害（{marks} 生命标记）")
    if exp_used:
        await database.trpg_update_room(sid, fear=max(0, int(room.get("fear", 0)) - 1))
        lines.append("🌑 花费 1 恐惧点使用敌人经历")
    await trpg_cmd.finish("\n".join(lines))


async def _cmd_encounter(sid, args):
    try:
        pc_count = int(args[0]) if args and args[0].isdigit() else 4
    except Exception:
        pc_count = 4
    try:
        tier = int(args[1]) if len(args) > 1 and args[1].isdigit() else 1
    except Exception:
        tier = 1
    if not 1 <= pc_count <= 8:
        raise _TrpgError("玩家人数需为 1-8。")
    if tier not in (1, 2, 3, 4):
        raise _TrpgError("位阶需为 1-4。")
    e = dh.build_encounter(pc_count, tier=tier)
    lines = [
        f"🎓 遭遇预算（{pc_count} 名玩家，位阶 {tier}）：{e['budget']} 战斗点",
        f"建议阵容：{'、'.join(e['suggestion']) or '（预算过小）'}（花费 {e['spend']}）",
        f"对方参考：命中 +{e['tier_attack']}，难度 {e['tier_difficulty']}，"
        f"阈值 {e['tier_thresholds'][0]}/{e['tier_thresholds'][1]}，伤害 {e['tier_damage'][0]}~{e['tier_damage'][1]}",
        "用 /跑团 进场 <敌人> 把敌人放入战场（KP 操作）。",
    ]
    await trpg_cmd.finish("\n".join(lines))


async def _cmd_env(bot, event, sid, args, is_set):
    if is_set:
        room = await _require_member(event)
        if not args:
            raise _TrpgError("用法：/跑团 环境设定 <环境名称>（/跑团 环境列表 查看）")
        name = " ".join(args)
        if name == "列表":
            envs = dh.list_environments()
            await trpg_cmd.finish("环境列表：\n" + "\n".join(
                f"【{e.get('名称')}】{e.get('种类', '')}（位阶 {e.get('位阶', 1)}，难度 {e.get('难度')}）"
                for e in envs))
        e = dh.find_environment(name)
        if not e:
            raise _TrpgError(f"未找到环境「{name}」。/跑团 环境 列表 查看")
        await database.trpg_update_room(sid, environment=name)
        await trpg_cmd.finish(f"✅ 当前环境设定为「{name}」。")
        return
    if not args:
        raise _TrpgError("用法：/跑团 环境 <名称>；/跑团 环境 列表 查看全部")
    name = " ".join(args)
    if name == "列表":
        envs = dh.list_environments()
        await trpg_cmd.finish("环境列表：\n" + "\n".join(
            f"【{e.get('名称')}】{e.get('种类', '')}（位阶 {e.get('位阶', 1)}，难度 {e.get('难度')}）"
            for e in envs))
    e = dh.find_environment(name)
    if not e:
        raise _TrpgError(f"未找到环境「{name}」。/跑团 环境 列表 查看")
    tier = int(e.get("位阶") or 1)
    dmg_range = dh.ENV_TIER_DAMAGE.get(tier, ("?", "?"))
    lines = [
        f"【{e.get('名称')}】（{e.get('种类', '?')}，位阶 {tier}）",
        f"简介：{e.get('简介', '')}",
        f"趋向：{e.get('趋向', '')}",
        f"参考伤害 {dmg_range[0]}~{dmg_range[1]}，难度 {e.get('难度')}",
        f"潜在敌人：{e.get('潜在敌人', '无')}",
    ]
    traits = dh.parse_domain_traits(e)
    if traits:
        lines.append("特性：")
        for t in traits[:3]:
            lines.append("· " + str(t)[:90])
    await trpg_cmd.finish("\n".join(lines))


async def _cmd_status(sid, event):
    room = await _need_room(event)
    if not room:
        raise _TrpgError("本会话没有进行中的房间。")
    chars = await database.trpg_get_characters(sid)
    battle = await database.trpg_get_battle(sid)
    enemies = _dec(battle.get("enemies")) if battle else []
    lines = [
        f"🎲 房间状态｜场景：{room.get('scene') or '无'}｜环境：{room.get('environment') or '无'}",
        f"🌑 恐惧池：{room.get('fear', 0)}/12",
        f"⚔ 战场敌人：{'、'.join(e.get('名称', '?') + '×' + str(len([x for x in enemies if x.get('名称') == e.get('名称')])) for e in enemies) or '无'}",
    ]
    if chars:
        lines.append("—— 参与者 ——")
        for c in chars:
            name = c.get("name") or c.get("user_id")
            hp = int(c.get("hp_max") or 0) - int(c.get("hp_marks") or 0)
            hope = int(c.get("hope") or 0)
            stress = int(c.get("stress_marks") or 0)
            armor_score = int(c.get("armor_score") or 0)
            armor_left = armor_score - int(c.get("armor_marks") or 0)
            bits = [
                f"{name}（{c.get('cls', '')} Lv{c.get('level', 1)}",
                f"生命 {hp}/{c.get('hp_max')}",
                f"希望 {hope}",
                f"压力 {stress}/{c.get('stress_max')}",
            ]
            if armor_score > 0:
                bits.append(f"护甲 {armor_left}/{armor_score}")
            lines.append("，".join(bits) + "）")
    lines.append("—— 指令 —— /跑团 帮助 查看全部")
    await trpg_cmd.finish("\n".join(lines))


async def _cmd_short_rest(sid, uid, args):
    room = await _get_room(sid)
    if not room or room.get("status") != "active":
        raise _TrpgError("请先 /跑团 开房。")
    await _require_active_room(sid)
    char = await _get_char(sid, uid)
    if not char:
        raise _TrpgError("请先 /跑团 车卡。")
    if not args:
        raise _TrpgError("用法：/跑团 休整 <行动>\n行动：" + "、".join(dh.SHORT_REST_ACTIONS))
    action = args[0]
    # 每角色每次短休限 2 行动；连续短休达 3 次后，下次休息必须为长休（按个人记在 upgrades）
    upgrades = _dec(char.get("upgrades")) or {}
    used_actions = int(upgrades.get("short_rest_actions", 0) or 0)
    rests = int(upgrades.get("short_rest_count", 0) or 0)
    if used_actions >= 2:
        # 本次短休已用完 2 个行动，这次调用视作新开一段短休
        if rests >= 3:
            raise _TrpgError("你已连续短休 3 次，下次休息必须为长休（/跑团 长休 <行动>）。")
        rests += 1
        used_actions = 0
    elif used_actions == 0 and rests == 0:
        rests = 1
    ok, msg = dh.do_short_rest_action(char, action)
    if not ok:
        raise _TrpgError(msg)
    used_actions += 1
    upgrades["short_rest_actions"] = used_actions
    upgrades["short_rest_count"] = rests
    char["upgrades"] = upgrades
    # 原著：每次玩家短休，KP 恐惧池 +1d4
    fear_gain = dh.rest_fear()
    fear = min(dh.FEAR_MAX, int(room.get("fear") or 0) + fear_gain)
    await database.trpg_update_room(sid, fear=fear)
    await _save_char(char)
    out = f"🛌 短休·{action}（本次第 {used_actions}/2 个行动）\n{msg}\n🌑 KP 恐惧池 +{fear_gain}（现 {fear}）"
    if rests >= 3:
        out += "\n⚠ 已连续短休 3 次，下次休息必须为长休！"
    await trpg_cmd.finish(out)


async def _cmd_long_rest(sid, uid, args):
    room = await _get_room(sid)
    if not room or room.get("status") != "active":
        raise _TrpgError("请先 /跑团 开房。")
    await _require_active_room(sid)
    char = await _get_char(sid, uid)
    if not char:
        raise _TrpgError("请先 /跑团 车卡。")
    if not args:
        raise _TrpgError("用法：/跑团 长休 <行动>\n行动：" + "、".join(dh.LONG_REST_ACTIONS))
    action = args[0]
    ok, msg = dh.do_long_rest_action(char, action)
    if not ok:
        raise _TrpgError(msg)
    char["hp_marks"], char["stress_marks"], char["armor_marks"] = 0, 0, 0
    # 长休移除【脆弱】（及其他非持久状态）
    states = _dec(char.get("states")) or []
    char["states"] = [
        s for s in states
        if not ((isinstance(s, str) and s == "脆弱")
                or (isinstance(s, dict) and s.get("名称") == "脆弱"))
    ]
    # 清除升级记录里的休整计数（长休重置）
    upgrades = _dec(char.get("upgrades")) or {}
    upgrades.pop("short_rest_actions", None)
    upgrades.pop("short_rest_count", None)
    char["upgrades"] = upgrades
    # 长休后 KP 恐惧池回满
    await database.trpg_update_room(sid, fear=dh.FEAR_MAX)
    await _save_char(char)
    await trpg_cmd.finish(
        f"🏕 长休·{action}\n{msg}（生命/压力/护甲已全部恢复，KP 恐惧池回满）"
    )


def _auto_domain_card(char: dict):
    """升级自动发放：从职业两个领域选一张未拥有的 1 级卡入配置/宝库。返回 (卡名, 提示) 或 (None, '')。"""
    cls_data = dh.find_class(char.get("cls"))
    if not cls_data:
        return None, ""
    owned = {c.get("名称") for c in ((_dec(char.get("domains_conf")) or []) + (_dec(char.get("vault")) or []))}
    for dk in ("领域1", "领域2"):
        dom = cls_data.get(dk)
        if not dom:
            continue
        for card in dh.list_domain_cards(domain=dom, level=1):
            if card.get("名称") in owned:
                continue
            ok, msg = dh.domain_card_equip(char, card.get("名称"))
            if ok:
                return card.get("名称"), msg
    return None, ""


async def _cmd_levelup(sid, uid):
    await _require_active_room(sid)
    char = await _get_char(sid, uid)
    if not char:
        raise _TrpgError("请先 /跑团 车卡。")
    old = int(char.get("level") or 1)
    if old >= 10:
        raise _TrpgError("已达 10 级上限。")
    res = dh.level_up(char)
    # 升级自动发放一张免费领域卡（同职业领域、1 级、未拥有）
    card_name, card_msg = _auto_domain_card(char)
    await _save_char(char)
    notes = "\n".join(f"· {n}" for n in res.get("notes", []))
    extra = ""
    if card_name:
        extra = f"\n🎁 免费领域卡「{card_name}」已自动 {card_msg}（不想要可 /跑团 换出 {card_name}）"
    await trpg_cmd.finish(f"⬆ {old} → {res.get('level')} 级！\n{notes}{extra}")


async def _cmd_death(sid, uid, args):
    await _require_active_room(sid)
    char = await _get_char(sid, uid)
    if not char:
        raise _TrpgError("请先 /跑团 车卡。")
    if not args:
        raise _TrpgError("用法：/跑团 死亡 <荣耀之火|回避死亡|孤注一掷>")
    choice = args[0]
    if choice not in ("荣耀之火", "回避死亡", "孤注一掷"):
        raise _TrpgError("可选：荣耀之火 / 回避死亡 / 孤注一掷")
    # 死亡行动只在生命点扣光（濒死）后可用
    if int(char.get("hp_marks") or 0) < int(char.get("hp_max") or 1):
        raise _TrpgError("你尚未濒死（生命点未扣光），无需进行死亡行动。")
    desc, meta = dh.death_action(char, choice)
    out = [f"💀 {choice}", desc]
    if meta.get("dead"):
        char["alive"] = 0
        out.append("☠ 角色永久死亡。愿她/他在冒险中留下的名字永存。")
    elif meta.get("unconscious"):
        char["alive"] = 1
        out.append("😵 角色昏迷，等待盟友治疗或队伍长休。")
        if meta.get("scar"):
            # 回避死亡掷出伤痕：永久划去一个希望槽（希望上限同步下降）
            new_cap = max(1, int(char.get("hope_max") or dh.HOPE_MAX) - 1)
            char["hope_max"] = new_cap
            char["hope_slots"] = new_cap
            char["hope"] = min(int(char.get("hope") or 0), new_cap)
    elif meta.get("full_recover"):
        char["hp_marks"], char["stress_marks"] = 0, 0
        char["alive"] = 1
    elif "recover" in meta:
        char["hp_marks"] = max(0, int(char.get("hp_marks") or 0) - meta["recover"])
        char["stress_marks"] = max(0, int(char.get("stress_marks") or 0))
        char["alive"] = 1
    await _save_char(char)
    await trpg_cmd.finish("\n".join(out))