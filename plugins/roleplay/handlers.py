"""消息处理器 — 角色扮演指令与对话逻辑。"""

# 道歉词表：好感度为 0（角色拒绝说话）时，用户道歉可破冰，好感度恢复 5
_APOLOGY_WORDS = (
    "对不起", "抱歉", "不好意思", "对不住", "我的错", "我错了", "是我不好",
    "道歉", "我道歉", "致歉", "请原谅", "原谅我", "饶了我", "sorry", "sorry啦",
)

from nonebot import on_command, on_message

from nonebot.adapters.onebot.v11 import (

    Bot,

    MessageEvent,

    GroupMessageEvent,

    Message,

    MessageSegment,

)

from nonebot.rule import to_me

from nonebot.params import CommandArg

import asyncio

import time

from collections import defaultdict

import logging

import random

import re



from core import database, llm, vision, user_tracker, favorability
from nonebot import get_driver as _get_driver

@_get_driver().on_startup
async def _init_tracker_and_favor():
    try:
        await user_tracker.init_tracker_tables()
        await favorability.init_favorability_tables()
        asyncio.create_task(user_tracker.sync_group_directory(force=True))
    except Exception as _e:
        logger.warning(f"初始化多群追踪/好感表失败: {_e}")



logger = logging.getLogger("roleplay")

# ── 后台任务引用表 ──────────────────────────────────────────
# asyncio.create_task 的返回值若无人持有，事件循环只保存弱引用，
# 任务可能在完成前被 GC 回收而静默消失（Python 文档明确警告）。
# 统一走 _spawn()：加入集合持有强引用，完成后自动移除。
_bg_tasks: set = set()


def _spawn(coro):
    """创建后台任务并持有引用，防止被 GC 回收。"""
    t = asyncio.create_task(coro)
    _bg_tasks.add(t)
    t.add_done_callback(_bg_tasks.discard)
    return t






def _get_session_id(event: MessageEvent) -> str:

    """群聊按群隔离，私聊按人隔离。"""

    if isinstance(event, GroupMessageEvent):

        return f"group_{event.group_id}"

    return f"private_{event.user_id}"





def _get_sender_name(event: MessageEvent) -> str:

    sender = event.sender

    if isinstance(event, GroupMessageEvent):

        return sender.card or sender.nickname or str(event.user_id)

    return sender.nickname or str(event.user_id)





# ── /帮助 ─────────────────────────────────────────────────



help_cmd = on_command("帮助", aliases={"help", "角色帮助"}, priority=10, block=True)





@help_cmd.handle()

async def _help(event: MessageEvent):

    msg = (

        "【角色扮演机器人指令】\n"

        "━━━━━━━━━━━━━━\n"

        "/库列表 — 查看所有角色库\n"

        "/角色列表 — 查看所有可用角色（分页）\n"

        "/角色列表 <库名> — 查看指定库的角色（如 /角色列表 蒙德）\n"

        "/角色列表 <关键词> — 搜索角色（如 /角色列表 璃月）\n"

        "/切换 <角色名> — 切换到指定角色\n"

        "/人设 — 查看当前角色详情\n"

        "/重置 — 清空当前角色的对话记忆\n"

        "/分数 <昵称> — 查询评分；/分数 <昵称> <分数> — 设置评分（仅管理员）\n"

        "@机器人 + 消息 — 与当前角色对话\n"

        "━━━━━━━━━━━━━━\n"

        "私聊直接发消息即可对话，群聊需 @机器人。\n"



    )

    await help_cmd.finish(msg)





# ── /库列表 ────────────────────────────────────────────────



lib_cmd = on_command("库列表", aliases={"角色库", "卡库"}, priority=10, block=True)





@lib_cmd.handle()

async def _lib_list(event: MessageEvent):

    libraries = await database.list_libraries()

    if not libraries:

        await lib_cmd.finish("暂无角色库。")

    # ── 父子聚合显示 ────────────────────────────────────
    # 之前是平铺 41 个库，父子层级全丢：「原神」（3）和「原神·蒙德」（25）
    # 并列出现，用户看不懂关系，还会点到 0 角色的空库。
    tops = [l for l in libraries if not (l.get("parent") or "").strip()]
    subs_by_parent: dict = {}
    for l in libraries:
        par = (l.get("parent") or "").strip()
        if par:
            subs_by_parent.setdefault(par, []).append(l)

    # 排序：角色多的在前；0 角色的整组跳过
    def _agg(t):
        ch = subs_by_parent.get(t["name"], [])
        return (t.get("count") or 0) + sum(c.get("count") or 0 for c in ch), ch

    visible = []
    for t in tops:
        total, ch = _agg(t)
        if total <= 0:
            continue
        visible.append((t, total, sorted(ch, key=lambda x: -(x.get("count") or 0))))
    visible.sort(key=lambda x: -x[1])

    n_sub = sum(len(ch) for _t, _tot, ch in visible)
    n_all = sum(tot for _t, tot, _ch in visible)

    lines = [
        "【角色库】%d 个总库 / %d 个分库 / %d 个角色" % (len(visible), n_sub, n_all),
        "━━━━━━━━━━━━━━",
    ]
    for t, total, ch in visible:
        lines.append("📚 %s（%d）" % (t["name"], total))
        for c in ch:
            if (c.get("count") or 0) <= 0:
                continue
            # 子库名去掉父库前缀：「原神·蒙德」→「蒙德」
            short = c["name"]
            if short.startswith(t["name"] + "·"):
                short = short[len(t["name"]) + 1:]
            lines.append("   ├ %s %d" % (short, c.get("count") or 0))
    lines.append("━━━━━━━━━━━━━━")
    lines.append("用 /角色列表 <库名> 看具体角色，如：/角色列表 原神·蒙德")
    await lib_cmd.finish("\n".join(lines))





# ── /角色列表 ─────────────────────────────────────────────



list_cmd = on_command("角色列表", aliases={"角色", "列表"}, priority=10, block=True)





@list_cmd.handle()

async def _list(event: MessageEvent, args: Message = CommandArg()):

    keyword = args.extract_plain_text().strip()

    session_id = _get_session_id(event)

    current = await database.get_current_persona(session_id)

    current_id = current["id"] if current else None



    # 关键词精确匹配库名 → 列出该库全部角色

    if keyword and not keyword.isdigit():

        libraries = await database.list_libraries()

        lib_names = [lib["name"] for lib in libraries]

        if keyword in lib_names:

            # ── 父库要包含子库 ────────────────────────────
            # 之前 /角色列表 原神 只列父库自身的 3 个角色，
            # 而库列表显示「原神 124」—— 两处数字矛盾，用户以为原神只有 3 个。
            lib_parents = {lib["name"]: (lib.get("parent") or "").strip() for lib in libraries}
            member_libs = [keyword] + [n for n, par in lib_parents.items() if par == keyword]

            personas = []
            for lib_name in member_libs:
                for p in await database.list_personas(active_only=True, library=lib_name):
                    if p.get("_lib_name"):
                        personas.append(p)
                    else:
                        p2 = dict(p)
                        p2["_lib_name"] = lib_name
                        personas.append(p2)

            if not personas:

                await list_cmd.finish(f"库「{keyword}」中暂无可用角色。")

            n_sub = len(member_libs) - 1
            title = "【库: %s】共 %d 个角色" % (keyword, len(personas))
            if n_sub:
                title += "（含 %d 个子库）" % n_sub

            lines = [title, "━━━━━━━━━━━━━━"]

            for p in personas:

                mark = " ← 当前" if p["id"] == current_id else ""

                # 子库角色标注归属，方便用户知道该去哪个库看
                tag = ""
                if n_sub and p["_lib_name"] != keyword:
                    short = p["_lib_name"]
                    if short.startswith(keyword + "·"):
                        short = short[len(keyword) + 1:]
                    tag = "〔%s〕" % short

                lines.append(f"[{p['id']}] {p['name']}{tag}{mark}")

                if p.get("description"):

                    lines.append(f"    {p['description']}")

            lines.append("━━━━━━━━━━━━━━")

            lines.append("使用 /切换 <角色名> 切换角色")

            await list_cmd.finish("\n".join(lines))



    personas = await database.list_personas(active_only=True)

    if not personas:

        await list_cmd.finish("暂无可用角色，请联系管理员在后台添加。")



    # 搜索过滤（非数字关键词 = 搜索，数字 = 翻页）

    if keyword and not keyword.isdigit():

        filtered = []

        for p in personas:

            if (keyword.lower() in p["name"].lower()

                    or keyword.lower() in (p.get("nickname") or "").lower()

                    or keyword.lower() in (p.get("description") or "").lower()):

                filtered.append(p)

        if not filtered:

            await list_cmd.finish(f"未找到包含「{keyword}」的角色。")

        lines = [f"【搜索: {keyword}】共 {len(filtered)} 个", "━━━━━━━━━━━━━━"]

        for p in filtered:

            mark = " ← 当前" if p["id"] == current_id else ""

            lines.append(f"[{p['id']}] {p['name']}{mark}")

            if p.get("description"):

                lines.append(f"    {p['description']}")

        lines.append("━━━━━━━━━━━━━━")

        lines.append("使用 /切换 <角色名> 切换角色")

        await list_cmd.finish("\n".join(lines))



    # 翻页处理

    page = int(keyword) if keyword.isdigit() else 1

    per_page = 30

    total = len(personas)

    total_pages = (total + per_page - 1) // per_page

    page = max(1, min(page, total_pages))

    start = (page - 1) * per_page

    end = start + per_page



    lines = [f"【可用角色列表】共 {total} 个角色", "━━━━━━━━━━━━━━"]

    for p in personas[start:end]:

        mark = " ← 当前" if p["id"] == current_id else ""

        lib_tag = f" [{p.get('library')}]" if p.get("library") else ""

        lines.append(f"[{p['id']}] {p['name']}{lib_tag}{mark}")

    lines.append("━━━━━━━━━━━━━━")

    if total_pages > 1:

        nav = f"第 {page}/{total_pages} 页"

        if page < total_pages:

            nav += f" | /角色列表 {page+1} 看下一页"

        lines.append(nav)

    lines.append("用 /库列表 查看角色库；/角色列表 <库名> 按库查询")

    lines.append("用 /角色列表 <关键词> 搜索（如 /角色列表 璃月）")

    lines.append("用 /切换 <角色名> 切换角色")

    await list_cmd.finish("\n".join(lines))





# ── /切换 <角色名> ────────────────────────────────────────



switch_cmd = on_command("切换", aliases={"扮演", "切换角色"}, priority=10, block=True)





@switch_cmd.handle()

async def _switch(event: MessageEvent, args: Message = CommandArg()):

    name = args.extract_plain_text().strip()

    if not name:

        await switch_cmd.finish("请输入角色名，例如：/切换 猫娘")



    persona = await database.get_persona_by_name(name)

    if not persona:

        await switch_cmd.finish(f"未找到角色「{name}」，请使用 /角色列表 查看可用角色。")

    if not persona["is_active"]:

        await switch_cmd.finish(f"角色「{name}」当前未启用。")



    session_id = _get_session_id(event)

    await database.set_current_persona(session_id, persona["id"])

    # 切换角色时清空该会话的所有历史（含旧角色），防止人设污染

    await database.clear_history(session_id)



    greeting = persona.get("greeting", "").strip()

    if greeting:

        await switch_cmd.finish(greeting)

    else:

        await switch_cmd.finish(f"已切换为「{persona['name']}」，开始对话吧！")





# ── /人设 ─────────────────────────────────────────────────



info_cmd = on_command("人设", aliases={"当前角色", "角色信息"}, priority=10, block=True)





@info_cmd.handle()

async def _info(event: MessageEvent):

    session_id = _get_session_id(event)

    persona = await database.get_current_persona(session_id)

    if not persona:

        await info_cmd.finish("当前未选择角色，请使用 /切换 <角色名> 选择。")



    lines = [

        "【当前角色】",

        "━━━━━━━━━━━━━━",

        f"名称：{persona['name']}",

    ]

    if persona.get("nickname"):

        lines.append(f"昵称：{persona['nickname']}")

    if persona.get("description"):

        lines.append(f"简介：{persona['description']}")

    if persona.get("system_prompt"):

        prompt_preview = persona["system_prompt"][:100]

        if len(persona["system_prompt"]) > 100:

            prompt_preview += "…"

        lines.append(f"人设：{prompt_preview}")

    if persona.get("model"):

        lines.append(f"模型：{persona['model']}")

    lines.append(f"温度：{persona['temperature']}")

    await info_cmd.finish("\n".join(lines))





# ── /重置 ─────────────────────────────────────────────────



reset_cmd = on_command("重置", aliases={"清空", "重置对话"}, priority=10, block=True)





@reset_cmd.handle()

async def _reset(event: MessageEvent):

    session_id = _get_session_id(event)

    persona = await database.get_current_persona(session_id)

    if persona:

        await database.clear_history(session_id, persona["id"])

        await reset_cmd.finish(f"已清空与「{persona['name']}」的对话记忆。")

    else:

        await database.clear_history(session_id)

        await reset_cmd.finish("已清空所有对话记忆。")




# ── 评分系统（/分数）──────────────────────────────────────



score_cmd = on_command("分数", aliases={"评分", "打分"}, priority=10, block=True)



def _is_admin(event: MessageEvent) -> bool:

    """群聊：群主/群管理员有权限；私聊：视为管理员通道。"""

    if isinstance(event, GroupMessageEvent):

        return getattr(event.sender, "role", "") in ("owner", "admin")

    return True




def _looks_like_qq(s: str) -> bool:
    """参数是不是 QQ 号：纯数字且长度 5-12。"""
    return bool(s) and s.isdigit() and 5 <= len(s) <= 12


async def _resolve_target_uid(arg: str):
    """把目标参数解析成 (uid, 显示名, 错误提示)。

    优先按 QQ 号解析；不是数字才回退到昵称查找。
    昵称命中多个时不静默取第一个，而是列出候选并要求改用 QQ 号，
    避免管理员以为在给 A 打分、实际改的是 B。
    """
    arg = (arg or "").strip()
    if not arg:
        return None, "", "请提供 QQ 号或昵称。"
    if _looks_like_qq(arg):
        prof = await database.get_user_profile(arg)
        if prof and (prof.get("name") or "").strip():
            return arg, f"{prof['name']}（QQ {arg}）", None
        return arg, f"QQ {arg}", None
    profiles = await database.find_user_by_name(arg)
    if not profiles:
        return None, "", None
    if len(profiles) > 1:
        cand = "\n".join(
            f"· {p['name']}（QQ {p['user_id']}，发言 {p['msg_count']} 条）"
            for p in profiles[:8]
        )
        return None, "", (
            f"昵称「{arg}」匹配到 {len(profiles)} 个用户，无法确定是哪一个。\n"
            f"请改用 QQ 号指定：\n{cand}"
        )
    p = profiles[0]
    return p["user_id"], f"{p['name']}（QQ {p['user_id']}）", None


@score_cmd.handle()

async def _score(event: MessageEvent, args: Message = CommandArg()):

    text = args.extract_plain_text().strip()

    if not text:

        await score_cmd.finish(

            "用法：\n/分数 <QQ号或昵称> — 查询TA在当前角色的好感度\n/分数 <QQ号或昵称> <数值(0-100)> — 设置好感度（仅群主/管理员）\n（推荐直接用 QQ 号，昵称改了也能找到）"

        )

    session_id = _get_session_id(event)

    _cur = await database.get_current_persona(session_id)

    if not _cur:

        await score_cmd.finish("请先 /切换 选择角色，再查询好感度哦~")

    _pid = _cur["id"]

    parts = text.split()

    value = None

    name = text

    if len(parts) >= 2 and parts[-1].isdigit():

        value = max(0, min(100, int(parts[-1])))

        name = " ".join(parts[:-1])

    uid, _disp, _err = await _resolve_target_uid(name)

    if _err:

        await score_cmd.finish(_err)

    if not uid:

        await score_cmd.finish(f"没找到「{name}」……TA还没和角色说过话，无法评分。")

    name = _disp

    if value is None:
        card = await favorability.format_favor_card(_pid, _cur["name"], uid, name)
        await score_cmd.finish(card)

    if not _is_admin(event):
        await score_cmd.finish("权限不足：只有群主/管理员可以修改评分哦~")

    await favorability.admin_set_favorability(_pid, uid, value, reason="群内管理员评分设置")

    msg = f"已把「{name}」在「{_cur['name']}」心里的好感度设为 {value}/100"

    if value == 0:

        msg += "\n（角色将完全拒绝和TA说话）"

    elif value <= 20:

        msg += "\n（角色会明显冷落TA）"

    elif value >= 80:

        msg += "\n（角色会对TA很亲近）"

    await score_cmd.finish(msg)


achieve_cmd = on_command("成就", aliases={"成就列表"}, priority=10, block=True)


@achieve_cmd.handle()

async def _achievements(event: MessageEvent, args: Message = CommandArg()):

    # 用法：/成就 <昵称> —— 查看指定昵称用户的成就（可查自己或别人）
    text = args.extract_plain_text().strip()

    if not text:

        # 未带昵称：默认查自己（用当前用户的昵称）
        me = await database.get_user_profile(event.get_user_id())

        if not me or not (me.get("name") or "").strip():

            await achieve_cmd.finish("用法：/成就 <QQ号或昵称> — 查看该用户的成就\n（例如 /成就 123456789，推荐用 QQ 号）")

        target_name = me["name"]

    else:

        target_name = text

    # 按昵称找用户
    uid, _disp, _err = await _resolve_target_uid(target_name)

    if _err:

        await achieve_cmd.finish(_err)

    if not uid:

        await achieve_cmd.finish(f"没找到「{target_name}」……TA还没和角色说过话，TA还没和角色说过话。")

    target_name = _disp

    unlocked = await database.get_user_achievements(uid)

    if not unlocked:

        await achieve_cmd.finish(f"「{target_name}」还没有解锁任何成就，快去和角色聊天、投稿吧~")

    role_achs = [a for a in unlocked if a.get("category") == "role"]

    global_achs = [a for a in unlocked if a.get("category") == "global"]
    lines = [f"🏆 「{target_name}」的成就（共 {len(unlocked)} 个）"]
    if role_achs:

        # 按角色分组展示
        from collections import OrderedDict

        by_persona: dict = OrderedDict()

        for a in role_achs:

            by_persona.setdefault(a.get("persona_id"), []).append(a)

        lines.append("\n🎭 角色成就：")

        for pid, items in by_persona.items():

            p = await database.get_persona(pid) if pid else None

            pname = p["name"] if p else "未知角色"

            item_str = " ".join((a.get("icon", "🏆") + a["title"]) for a in items)

            lines.append(f"· {pname}：{item_str}")

    if global_achs:

        lines.append("\n🌟 全局成就：")

        lines.append(" ".join(f"{a.get('icon','🏆')}{a['title']}" for a in global_achs))

    await achieve_cmd.finish("\n".join(lines))


favor_cmd = on_command("好感", aliases={"好感度", "关系度"}, priority=10, block=True)


@favor_cmd.handle()

async def _favor(event: MessageEvent, args: Message = CommandArg()):

    text = args.extract_plain_text().strip()

    if not text:

        await favor_cmd.finish(
            "用法：\n/好感 <QQ号或昵称> — 查询TA在当前角色的好感度\n/好感 <QQ号或昵称> <数值(0-100)> — 设置好感度（仅群主/管理员）\n（推荐直接用 QQ 号，昵称改了也能找到）"
        )

    session_id = _get_session_id(event)

    _cur = await database.get_current_persona(session_id)

    if not _cur:

        await favor_cmd.finish("请先 /切换 选择角色，再查询好感度哦~")

    _pid = _cur["id"]

    parts = text.split()

    value = None

    name = text

    if len(parts) >= 2 and parts[-1].isdigit():

        value = max(0, min(100, int(parts[-1])))

        name = " ".join(parts[:-1])

    uid, _disp, _err = await _resolve_target_uid(name)

    if _err:

        await favor_cmd.finish(_err)

    if not uid:

        await favor_cmd.finish(f"没找到「{name}」……TA还没和角色说过话，无法调整好感度。")

    name = _disp

    if value is None:
        card = await favorability.format_favor_card(_pid, _cur["name"], uid, name)
        await favor_cmd.finish(card)

    # 设置：仅管理员
    if not _is_admin(event):
        await favor_cmd.finish("权限不足：只有群主/管理员可以修改好感度哦~")

    await favorability.admin_set_favorability(_pid, uid, value, reason="群内管理员指令设置")

    msg = f"已把「{name}」在「{_cur['name']}」心里的好感度设为 {value}/100"

    if value == 0:

        msg += "\n（角色将完全拒绝和TA说话）"

    elif value <= 20:

        msg += "\n（角色会明显冷落TA）"

    elif value >= 80:

        msg += "\n（角色会对TA很亲近）"

    await favor_cmd.finish(msg)





# ── 对话处理（@机器人 / 私聊）─────────────────────────────



# ── 同会话串行化 + 忙时自适应降段 ──────────────────────────
# 下面那个函数以前叫 _chat_locked，但**根本没有锁**（trpg.py 里有正经的 per-room 锁，
# 聊天这条路径漏了）。结果：三个人同时 @，三条回复并发跑完 LLM 再并发发送，
# 段与段互相穿插 —— 群里瞬间刷出十几条。这里补上真正的锁。
_chat_locks: dict = {}
_recent_replies: dict = {}


def _chat_lock(session_id: str):
    lk = _chat_locks.get(session_id)
    if lk is None:
        lk = asyncio.Lock()
        _chat_locks[session_id] = lk
    return lk


async def _segment_cap(session_id: str) -> int:
    """正常用 llm_max_segments；同一会话短时间已经回过好几次 → 降段数防刷屏。"""
    async def _num(key, default):
        try:
            return float(await database.get_setting(key, str(default)) or default)
        except Exception:
            return float(default)

    cap = max(1, int(await _num("llm_max_segments", 3)))
    win = await _num("llm_reply_busy_window_sec", 30)
    need = int(await _num("llm_reply_busy_count", 2))
    busy_cap = max(1, int(await _num("llm_max_segments_busy", 1)))

    now = time.monotonic()
    lst = [t for t in _recent_replies.get(session_id, []) if now - t < win]
    _recent_replies[session_id] = lst
    if len(lst) >= need:
        return min(cap, busy_cap)
    return cap


async def _send_emoji(sender, keyword: str) -> bool:
    """解析并发送一张表情包，返回是否真的发出去了。

    两种「没发出去」都要记日志：
      · 关键词解析不了（模型写错了）→ 以前是静默丢弃，整段消息凭空消失
      · 按 llm_emoji_keep_prob 主动跳过 → 压低「每条必配图」的机械感
    """
    url, how = llm.resolve_emoji_url(keyword)
    if not url:
        logger.warning(f"[emoji] 关键词解析失败，这一段已丢弃：{keyword!r}（{how}）")
        return False
    if not await llm.should_keep_emoji():
        return False
    try:
        await sender(MessageSegment.image(url))
        if how != "精确":
            logger.info(f"[emoji] 「{keyword}」按「{how}」解析成功")
        return True
    except Exception as e:
        logger.warning(f"表情包发送失败 {keyword}: {e}")
        return False


_LAST_REPLY_USER: dict[str, tuple[str, float]] = {}
_FOLLOWUP_STREAK: dict[str, int] = {}
_FOLLOWUP_CUE_RE = re.compile(
    r"(吗|呢|什么|啥|怎么|为啥|为什么|真的|假的|推荐|觉得|行吧|好吧|笑死|哈哈|确实|"
    r"那你|你呢|还有|哪|多少|不是|算了|可以|不行|没关系|谢谢|抱歉|对不起|晚安|早安|在干嘛|吃了没|[？?])"
)
_FOLLOWUP_SKIP_PREFIX = ("/", "画：", "画:", "精画：", "精画:", "参考画：", "参考画:",
                         "自由画：", "自由画:", "Anima画：", "Anima画:", "anima画：", "anima画:",
                         "改图：", "改图:", "修图：", "修图:", "重绘：", "重绘:", "二创：", "二创:",
                         "正向提示词：", "正向提示词:", "正面提示词：", "正面提示词:", "正向词：", "正向词:")


async def _should_handle_chat(event: MessageEvent) -> bool:
    """触发聊天：@机器人/私聊必然触发；群聊刚回复过某人 30 秒内，同一人自然追聊免 @ 也可接住。"""
    sid = _get_session_id(event)
    if event.is_tome() or not isinstance(event, GroupMessageEvent):
        _FOLLOWUP_STREAK[sid] = 0
        return True

    uid = str(event.user_id)
    prev = globals().get("_LAST_REPLY_USER", {}).get(sid)
    if not prev:
        return False
    prev_uid, prev_ts = prev
    now = time.monotonic()

    # 如果中间有其他群友插话，或者超过 30 秒，自然终止免 @ 粘性窗口
    if uid != prev_uid or (now - prev_ts) > 30.0:
        if uid != prev_uid:
            _LAST_REPLY_USER.pop(sid, None)
            _FOLLOWUP_STREAK[sid] = 0
        return False

    # 最多连续 2 轮免 @ 追聊，防止意外无限对聊
    if _FOLLOWUP_STREAK.get(sid, 0) >= 2:
        return False

    try:
        if (await database.get_setting("followup_chat_enabled", "true") or "true").lower() != "true":
            return False
    except Exception:
        pass

    # 若消息里 @ 了其他人、含卡片/视频/图片或链接/指令，绝不抢话
    for seg in event.message:
        if seg.type in ("at", "json", "xml", "video", "record", "forward"):
            return False
    txt = event.get_plaintext().strip()
    if not txt or len(txt) < 2 or len(txt) > 100:
        return False
    if txt.startswith(_FOLLOWUP_SKIP_PREFIX) or "http://" in txt or "https://" in txt:
        return False

    # 22 秒内短句追聊，或 30 秒内含明显追问/互动信号 → 自然接话
    if ((now - prev_ts) <= 22.0 and len(txt) <= 35) or _FOLLOWUP_CUE_RE.search(txt):
        _FOLLOWUP_STREAK[sid] = _FOLLOWUP_STREAK.get(sid, 0) + 1
        logger.info("[CHAT] 30s免@自然追聊命中 %s@%s (第%d轮): %s", uid, sid, _FOLLOWUP_STREAK[sid], txt[:35])
        return True
    return False


from nonebot.rule import Rule as _ChatRule
chat = on_message(rule=_ChatRule(_should_handle_chat), priority=99, block=True)








# ══════════════════════════════════════════════════
# 识图尺度标记（2026-11-01 新增）
# ══════════════════════════════════════════════════
def _scale_tag(descs) -> str:
    """根据识图描述判断尺度，返回历史里用的简短标记。

    历史只留「发过什么尺度的图」，不写具体描述 ——
    否则露骨描述进历史后，中转站每次都过滤，整个群永久失败。
    """
    if not descs:
        return "[发了图片]"
    try:
        from core import draw_censor
        worst = "safe"
        for d in descs:
            lvl, _ = draw_censor.classify("", original=d or "")
            if lvl == "nsfw":
                return "[发了图片（尺度较大）]"
            if lvl == "suggestive":
                worst = "suggestive"
        if worst == "suggestive":
            return "[发了图片（略带暗示）]"
        return "[发了图片]"
    except Exception:
        return "[发了图片]"


@chat.handle()

async def _chat(bot: Bot, event: MessageEvent):

    session_id = _get_session_id(event)

    # 真正串行化：同群同时被 @ 时，后一条要等前一条把消息发完
    async with _chat_lock(session_id):

        try:

            await _chat_locked(bot, event, session_id)

        finally:

            _recent_replies.setdefault(session_id, []).append(time.monotonic())


async def _chat_locked(bot: Bot, event: MessageEvent, session_id: str):

    text = event.get_plaintext().strip()



    # 提取消息中的图片 URL 与文件名（仅 @机器人 / 私聊消息才会走到这里）

    image_urls = []

    image_files = []

    voice_triggered = False  # 对方发了语音 → 回复时考虑用语音回

    for seg in event.message:

        if seg.type == "image":

            if seg.data.get("url"):

                image_urls.append(seg.data["url"])

            if seg.data.get("file"):

                image_files.append(seg.data["file"])

        elif seg.type == "record":

            voice_triggered = True



    # 检测引用消息（reply 段）：群里经常引用某条带图消息 @机器人，

    # 图片在被引用的消息里，需要拉取被引用消息提取图片

    reply_ids = [

        seg.data.get("id") or seg.data.get("qq")

        for seg in event.message

        if seg.type == "reply"

    ]

    reply_ids = [r for r in reply_ids if r]



    # NapCat 实时事件会剥离 reply 段，但 get_msg 拉取的消息里有。

    # 若事件消息里没有 reply 段，用 get_msg 拉取当前消息完整结构再找。

    if not reply_ids:

        try:

            cur_msg = await bot.get_msg(message_id=event.message_id)

            for seg in cur_msg.get("message", []):

                if seg.get("type") == "reply":

                    rid = (seg.get("data", {}) or {}).get("id") or (seg.get("data", {}) or {}).get("qq")

                    if rid:

                        reply_ids.append(rid)

        except Exception as e:

            logger.warning(f"拉取当前消息结构失败: {e}")



    if not text and not image_urls and not image_files and not reply_ids and not voice_triggered:

        return  # 忽略空消息（仅 @bot 无文字无图无引用）



    # 模拟人类思考时间，降低机器人行为特征

    await asyncio.sleep(random.uniform(1.0, 3.0))



    # 拉取被引用消息中的图片与文字

    quoted_texts = []

    if reply_ids:

        for rid in reply_ids:

            try:

                msg_data = await bot.get_msg(message_id=int(rid))

                logger.info(f"[引用] 消息 {rid} 结构: {str(msg_data)[:500]}")

                for seg in msg_data.get("message", []):

                    if seg.get("type") == "image":

                        seg_data = seg.get("data", {})

                        if seg_data.get("url"):

                            image_urls.append(seg_data["url"])

                        if seg_data.get("file"):

                            image_files.append(seg_data["file"])

                    elif seg.get("type") == "text":

                        t = (seg.get("data", {}) or {}).get("text", "").strip()

                        if t:

                            quoted_texts.append(t)

            except Exception as e:

                logger.warning(f"拉取被引用消息 {rid} 失败: {e}")



    session_id = _get_session_id(event)

    user_id = event.get_user_id()

    is_group = isinstance(event, GroupMessageEvent)

    # 好感度系统：0 分 = 角色完全拒绝与TA说话（按当前角色隔离，A 讨厌不影响 B）
    # 破冰机制：用户表示道歉时，该角色好感度从 0 恢复到 5，避免永远无法对话

    _cur_p = await database.get_current_persona(session_id)
    _pid = _cur_p["id"] if _cur_p else None

    if _pid:
        _pm = await database.get_persona_user_memory(_pid, user_id)
        if _pm and max(0, min(100, int(_pm.get("favorability") or 0))) == 0:
            _low = text.lower()
            if any(w in _low for w in _APOLOGY_WORDS):
                await database.set_persona_user_favorability(_pid, user_id, 5)
                logger.info(f"[好感] {user_id} 向 {_cur_p.get('name','?')} 道歉破冰，好感度 0 -> 5")
                # 恢复后继续走正常对话流程，让角色自然回应这次道歉
            else:
                await chat.finish("我不想和此人说话")

    # 群聊中带发送者昵称，让 LLM 区分不同说话者

    if is_group:

        sender_name = _get_sender_name(event)

        display_text = f"{sender_name}: {text}"

    else:

        sender_name = _get_sender_name(event)

        display_text = text

    # 存历史用的文本（识图描述不入库，只留尺度标记）
    # 2026-11-02 修：原来放在 if is_group 分支里，私聊走 else 时没赋值 → UnboundLocalError
    history_text = text or ""



    # 带上被引用消息的文字内容，让角色知道引用了什么

    if quoted_texts:

        quoted = " ".join(quoted_texts)

        display_text = f"{display_text}\n[引用消息：{quoted}]"



    if reply_ids or image_urls or image_files:

        logger.warning(

            f"[HANDLERS] text={text!r} "

            f"reply_ids={reply_ids} imgs={len(image_urls)} files={len(image_files)}"

        )

    # 识图：多模态模型先描述画面，描述以文本形式注入对话，再由主模型（deepseek）回复
    if image_urls or image_files:

        descs = []

        max_img = max(len(image_urls), len(image_files))

        for i in range(max_img):

            url = image_urls[i] if i < len(image_urls) else ""

            fname = image_files[i] if i < len(image_files) else ""

            desc = await vision.describe_image(url, file_name=fname)

            if desc:

                descs.append(desc)

        if descs:

            img_block = "[用户发来一张图片，你亲眼看到的画面：\n" + "\n".join(descs) + "]"

            display_text = f"{display_text}\n{img_block}" if display_text else img_block

            # 存历史的只留尺度标记，避免露骨描述进历史
            _tag = _scale_tag(descs)
            history_text = f"{history_text}\n{_tag}" if history_text else _tag
            logger.warning("[历史] 识图标记 %s（描述 %d 字不入库）", _tag, len(img_block))

        elif not text:

            await chat.finish("我暂时看不到这张图……（识别失败或内容被过滤）")








    # 获取当前角色

    persona = await database.get_current_persona(session_id)

    if not persona:

        active = await database.list_personas(active_only=True)

        if len(active) == 1:

            persona = active[0]

            await database.set_current_persona(session_id, persona["id"])

        elif not active:

            await chat.finish("暂无可用角色，请联系管理员在后台添加。")

        else:

            names = "、".join(p["name"] for p in active)

            await chat.finish(f"请先选择角色：/切换 <角色名>\n可用角色：{names}")



    # 加载历史对话

    max_history = int(await database.get_setting("llm_max_history", "20"))

    history = await database.get_history(session_id, persona["id"], limit=max_history)



    # 保存用户消息

    # 存历史用 history_text（不含识图详细描述），送 LLM 用 display_text
    await database.add_message(

        session_id, user_id, sender_name, persona["id"], "user", history_text

    )

    # 用户分析记忆：仅在配置的群里积累，达到阈值后台静默更新

    # 用户分析记忆：默认所有群都积累（可用 memory_analyze_blacklist 排除）
    # 原实现是白名单 analyze_groups，但那配置为空 → 记忆系统一直空转（一个月没更新）
    if is_group:
        try:
            from core import memory_state
            _do_mem = await memory_state.should_analyze_group(str(event.group_id))
        except Exception:
            _do_mem = False
        if _do_mem:
            await database.record_user_interaction(user_id, sender_name)
            # ── 双库记忆：填表 + 纪要（2026-10-30）──────────
            _spawn(
                _dual_memory_tick(str(event.group_id), user_id, sender_name,
                                  str(event.message_id or ""), str(event.time or ""))
            )
    else:
        # ── 私聊纪要（2026-11-02）：只生成纪要，不做填表 ──
        _spawn(_private_memory_tick(user_id, sender_name))
        _spawn(user_tracker.record_activity(user_id, "private", sender_name, history_text))



    # 调用 LLM

    try:

        model = persona.get("model", "") or None

        temperature = persona.get("temperature")

        reply = await llm.chat(

            system_prompt=persona["system_prompt"],

            history=history,

            user_message=display_text,

            persona_name=persona["name"],

            user_name=sender_name,

            model=model,

            temperature=temperature,

            session_id=session_id,

            is_group=is_group,

            world_setting=persona.get("world_setting", ""),

            user_id=user_id,

            persona=persona,

        )

    except Exception as e:

        # 真实错误只写日志，不暴露给用户（避免出戏）

        logger.error(f"LLM 调用失败 [{persona['name']}]: {e}")

        error_reply = (await database.get_setting("error_reply", "唔……我刚才走神了，没听清，你再说一遍？")).strip()

        error_reply = error_reply.replace("{{char}}", persona["name"]).replace("{{user}}", sender_name)

        await chat.finish(error_reply)



    # 后处理：清洗掉格式的回复

    logger.warning("[CHAT] LLM 返回: %d 字  is_group=%s  前50字=%r",
                   len(reply or ""), is_group, (reply or "")[:50])

    reply = llm.sanitize_reply(reply, is_group=is_group)

    logger.warning("[CHAT] sanitize 后: %d 字  %r",
                   len(reply or ""), (reply or "")[:80])



    # 防止与上一条自己的回复完全相同：重试一次，明确要求换一句

    prev_msgs = await database.get_history(session_id, persona["id"], limit=4)

    last_assistant = next(

        (m["content"] for m in reversed(prev_msgs) if m["role"] == "assistant"), ""

    )

    if reply and reply == last_assistant:

        try:

            retry = await llm.chat(

                system_prompt=persona["system_prompt"],

                history=history,

                user_message=display_text

                + "\n（注意：这句话你上次已经原样说过一遍了，这次必须换一句完全不同的、有新意的话）",

                persona_name=persona["name"],

                user_name=sender_name,

                model=model,

                temperature=temperature,

                is_group=is_group,

                world_setting=persona.get("world_setting", ""),

                user_id=user_id,

                persona=persona,

            )

        except Exception as e:

            logger.error(f"LLM 去重重试失败 [{persona['name']}]: {e}")

            retry = ""

        retry = llm.sanitize_reply(retry, is_group=is_group)

        if retry and retry != last_assistant:

            reply = retry



    # 归一化成「群里真正会看到的文本」再入库。
    # 这里原来存的是原始 reply（没压段、还带着 [画:xxx]），历史里就躺着模型自己
    # 没说过的话，模型下一轮参照它就会复述/重复。cap_segments 幂等，后面再跑一次没影响。
    _norm = re.sub(r"\[画[:：].*?(\]|$)", "", reply, flags=re.S).strip()
    _norm = llm.cap_segments(_norm, await _segment_cap(session_id))
    if _norm:
        reply = _norm

    # 保存清洗后的回复
    await database.add_message(
        session_id, user_id, sender_name, persona["id"], "assistant", reply
    )

    # 重做版好感度系统：每次互动即时更新（全群+私聊按 QQ 号贯通，按角色隔离）
    _spawn(
        favorability.on_interaction(
            persona["id"], persona["name"], user_id, sender_name,
            history_text, reply,
            group_id=(str(event.group_id) if is_group else "private"),
        )
    )







    # 清理角色卡输出的 [画:xxx] 动作/场景描写标记（内容可能含 |||，必须在分段前整块删除，
    # 否则残留的"画：..."会被原样发出或被 TTS 读出来）。[图:xxx] 是表情包指令，保留单独处理。
    reply = re.sub(r"\[画[:：].*?(\]|$)", "", reply, flags=re.S).strip()

    # 拆分为多条短消息逐条发送。
    # 先压段数：实测 99.5% 的回复超过 3 段，一次在群里刷 5 条消息，
    # 配合每段 1.5 秒间隔，一次回复要占 6 秒。群忙时进一步降到 1 段。
    _cap = await _segment_cap(session_id)
    reply = llm.cap_segments(reply, _cap)
    parts = [p.strip() for p in reply.split("|||") if p.strip()]
    if not parts:
        parts = [reply]

    # 语音优先：能发语音就用一条语音替代全部文字（不发原始文本）
    # ── 语音模块已于 2026-10-31 移除 ──
    # 原逻辑：判断要不要转语音 → 合成 → 发语音消息。
    # 移除原因：依赖的本地 TTS 服务（GPT-SoVITS 类）需要 8G 内存 + GPU，
    # 当前服务器（3G 内存/无 GPU）跑不了；Edge TTS 只有 8 个音色，
    # 无法做到「符合人设」。详见交付报告。
    voice_audio_url = None

    # 拟人化发送：按字数计算自然打字节奏 + 规范拼装 @ 避免 [空消息] + 连续同人对话偶发免 @
    at_sent = False
    _now_m = time.monotonic()
    _prev_u, _prev_ts = _LAST_REPLY_USER.get(session_id, ("", 0.0))
    _skip_at = is_group and (_prev_u == user_id) and (_now_m - _prev_ts < 45.0) and (random.random() < 0.6)
    _LAST_REPLY_USER[session_id] = (user_id, _now_m)

    for i, part in enumerate(parts):
        img_match = re.match(r"^\[图[:：]\s*(.+?)\s*\]$", part)
        if img_match:
            await _send_emoji(chat.send, img_match.group(1).strip())
        else:
            clean_part = re.sub(r"\[(图|画)[:：].*?(\]|$)", "", part, flags=re.S).strip()
            if clean_part:
                try:
                    if is_group and not at_sent and not _skip_at:
                        msg = Message([MessageSegment.at(int(user_id)), MessageSegment.text(" " + clean_part)])
                        await chat.send(msg)
                        at_sent = True
                    else:
                        await chat.send(clean_part)
                        at_sent = True
                except Exception as e:
                    logger.warning(f"消息发送失败: {e}")

        if i < len(parts) - 1:
            _nxt = parts[i + 1]
            _delay = min(3.0, max(0.55, 0.35 + len(_nxt) * 0.055 + random.uniform(-0.18, 0.35)))
            await asyncio.sleep(_delay)


    # 成就解锁：静默记录，不主动播报（只有 /成就 <昵称> 可查看）
    try:
        await _check_achievements_after_chat(user_id, persona)
    except Exception:
        pass

    await chat.finish()
# MARKER_TEST_888


async def _check_achievements_after_chat(user_id: str, persona: dict) -> None:
    """对话后检测成就（角色成就：好感度/里程碑；全局成就：对话数/夜猫子等），静默解锁。"""
    if not user_id or not persona:
        return
    pid = persona.get("id")

    # 角色成就：好感度 + 里程碑
    try:
        pm = await database.get_persona_user_memory(pid, user_id) or {}
        fb = max(0, min(100, int(pm.get("favorability") or 50)))
        mls = await database.get_persona_milestones(pid, user_id, limit=99)
        await database.check_role_achievements(user_id, pid, fb, len(mls))
    except Exception:
        pass

    # 全局成就：对话数 / 投稿 / 语音 / 是否凌晨
    try:
        from datetime import datetime as _dt
        hour = _dt.now().hour
        counts = {
            "dialogue": await database.get_user_dialogue_count(user_id),
            "submissions": await database.get_user_submission_count(user_id),
            "approved": await database.get_user_approved_count(user_id),
            "voice": await database.get_user_voice_count(user_id),
            "night": 1 if hour < 5 else 0,
        }
        await database.check_global_achievements(user_id, counts)
    except Exception:
        pass


def _spam_note(msgs: list) -> str:
    """刷分检测：大量重复或极短无营养消息 = 机械刷屏，不算认真相处。

    返回提示 LLM 的刷屏警告（正常则空串），让好感度不涨甚至小幅下降。
    """
    if not msgs:
        return ""
    try:
        from collections import Counter
        texts = [m.strip() for m in msgs if m.strip()]
        if not texts:
            return ""
        cnt = Counter(texts)
        dup_ratio = 1.0 - len(cnt) / len(texts)
        junk_ratio = sum(1 for t in texts if len(t) <= 3) / len(texts)
        if dup_ratio >= 0.4 or junk_ratio >= 0.5:
            return (
                f"（注意：TA最近 {len(texts)} 条消息里大量重复或极短无营养消息"
                f"（重复率 {dup_ratio:.0%}、极短率 {junk_ratio:.0%}），疑似机械刷屏——"
                f"这种不算认真相处，不要让好感度上升，甚至可以小幅下降 -5~-8）"
            )
    except Exception:
        pass
    return ""


async def _private_memory_tick(user_id: str, user_name: str) -> None:
    """私聊纪要：攒够消息就生成当天的，否则补昨天的。失败静默。

    2026-11-02 修：原逻辑只生成「昨天」的，导致
      · 昨天没聊 → 每次私聊都空跑一次
      · 今天聊了很多 → 永远不生成今天的（一进来就 return）
    """
    try:
        from core import private_mem, database as _db
        import datetime as _dt
        today = _dt.date.today().isoformat()
        yesterday = (_dt.date.today() - _dt.timedelta(days=1)).isoformat()

        latest = await private_mem.get_minutes(user_id)
        if latest and latest.get("minutes_date") == today:
            return                                  # 今天的已生成

        # 今天聊了多少条
        session_id = "private_" + user_id
        today_count = 0
        try:
            hist = await _db.get_history(session_id, 629, limit=50)
            today_count = sum(
                1 for h in hist
                if str(h.get("created_at") or "").startswith(today))
        except Exception:
            pass

        if today_count >= 8:
            # 今天聊够了 → 生成今天的
            result = await private_mem.make_private_minutes(
                user_id, user_name, date=today)
            if result:
                logger.warning("[priv-mem] {} 今日纪要：{}", user_id,
                               (result.get("title") or "")[:30])
        elif not (latest and latest.get("minutes_date") == yesterday):
            # 今天没聊够 → 补昨天的（如果昨天还没生成）
            result = await private_mem.make_private_minutes(
                user_id, user_name, date=yesterday)
            if result:
                logger.warning("[priv-mem] {} 昨日纪要：{}", user_id,
                               (result.get("title") or "")[:30])
    except Exception as e:
        logger.debug("[priv-mem] tick 失败: {}", e)


async def _dual_memory_tick(group_id: str, user_id: str, user_name: str,
                            msg_id: str = "", msg_time: str = "") -> None:
    """双库记忆的定时检查（每条群消息后触发，内部自行判断要不要真正跑）。

    ① **填表**：该用户在该群累积够 N 条新消息 → 刷新短期表单
    ② **纪要**：跨天首次活动 → 生成前一天的长期纪要
    ③ 顺带清理过期表单

    全部后台静默，失败不影响聊天。
    """
    try:
        from core import memory_dual, memory_gen, memory_state
    except Exception as e:
        logger.debug("[mem] 双库模块不可用：%s", e)
        return

    import datetime as _dt

    # ── ① 填表 ──────────────────────────────────
    try:
        if not await memory_state.should_analyze_group(group_id):
            return
        threshold = 8          # 累积 8 条新消息就刷新一次表单
        form = await memory_dual.get_form(group_id, user_id, allow_expired=True)
        last_id = int(form.get("last_msg_id") or 0) if form else 0

        new_msgs = await database.get_user_messages_since(user_id, last_id, limit=40)
        if len(new_msgs) >= threshold:
            texts = [m["content"] for m in new_msgs if (m.get("content") or "").strip()]
            upto = new_msgs[-1]["id"] if new_msgs else 0
            logger.info("[mem] %s@%s 累积 %d 条新消息，刷新表单",
                        user_name or user_id, group_id, len(texts))
            await memory_gen.refresh_form(group_id, user_id, user_name, texts, upto_id=upto)
    except Exception as e:
        logger.warning("[mem] 填表流程失败：%s", e)

    # ── ② 纪要（跨天检测）──────────────────────
    try:
        today = _dt.date.today().isoformat()
        latest = await memory_dual.get_minutes(group_id)
        if not (latest and latest.get("date") == today):
            forms = await memory_dual.list_group_forms(group_id, limit=1)
            if forms:
                logger.info("[mem] 群 %s 跨天未生成纪要，开始生成", group_id)
                await memory_gen.make_minutes(group_id)
    except Exception as e:
        logger.debug("[mem] 纪要流程失败：%s", e)

    # ── ③ 偶发清理过期表单 ──────────────────────
    try:
        if _dt.datetime.now().hour == 4 and _dt.datetime.now().minute < 5:
            await memory_dual.purge_expired()
    except Exception:
        pass


async def _maybe_analyze_user(user_id: str, session_id: str, persona_id: int, name: str, persona_name: str = "", force: bool = False) -> None:
    """每满 5 次互动，后台静默更新一次：
    1) 客观用户分析（analysis）
    2) 角色对TA的主观态度（attitude + 好感度）——好感度在旧值基础上惯性增减，越聊越分化。
    """
    try:
        p = await database.get_user_profile(user_id)
        if not p:
            return
        # ── 批量分析门槛（2026-10-30 改造）──────────────────
        # 旧逻辑：每 5 条分析一次，且每次都喂最近 40 条（重复内容反复分析）。
        # 新逻辑：累积 N 条**新消息**才分析一次，只喂上次之后的新内容。
        #   · N 由 memory_analyze_threshold 控制（默认 20）
        #   · 水位线记录「已分析到哪条」，避免重复
        #   · force=True 供离线重算，绕过所有门槛
        _mem_state = None
        _new_msgs_raw = []
        if not force:
            try:
                from core import memory_state as _ms
                _thr = await _ms.threshold()
                _min_int = await _ms.min_interval()
                _st = await _ms.get_state(user_id, persona_id)
                # 最小间隔保护：刚分析过就不重复（防抖）
                if _st.get("last_run") and _min_int > 0:
                    import datetime as _dt
                    try:
                        _last = _dt.datetime.strptime(_st["last_run"], "%Y-%m-%d %H:%M:%S")
                        _gap = (_dt.datetime.now() - _last).total_seconds()
                        if _gap < _min_int:
                            return
                    except Exception:
                        pass
                # 取水位线之后的新消息
                _new_msgs_raw = await database.get_user_messages_since(
                    user_id, _st.get("upto", 0), limit=await _ms.max_new_msgs())
                if len(_new_msgs_raw) < _thr:
                    logger.debug("[memory] %s 新消息 %d 条 < 阈值 %d，暂不分析",
                                 user_id, len(_new_msgs_raw), _thr)
                    return
                _mem_state = _st
                logger.info("[memory] %s 累积 %d 条新消息，开始分析（阈值 %d）",
                            user_id, len(_new_msgs_raw), _thr)
            except Exception as _e:
                logger.warning("[memory] 批量门槛判断失败，回退旧逻辑：%s", _e)
                if p["msg_count"] < 5 or p["msg_count"] % 5 != 0:
                    return
        else:
            _mem_state = None
        # 该角色对该用户的专属记忆（按 persona 隔离，防止人设相互污染）
        pm = await database.get_persona_user_memory(persona_id, user_id) or {}
        # 只取这个人自己说过的话。session_id 是群级的，群里其他几十号人的发言
        # 也在同一个 session 里，不过滤就会把别人的话算到TA头上（旧记忆串味的根因）。
        if _new_msgs_raw:
            # 增量模式：只喂水位线之后的新消息，避免重复分析同样内容
            user_msgs = [m["content"] for m in _new_msgs_raw if (m.get("content") or "").strip()]
            _upto_id = _new_msgs_raw[-1]["id"] if _new_msgs_raw else 0
            logger.info("[memory] 增量分析 %d 条新消息（id 到 %d）", len(user_msgs), _upto_id)
        else:
            # 兼容路径（force / 回退）：取最近 40 条
            history = await database.get_history(
                session_id, persona_id, limit=100, user_id=user_id
            )
            user_msgs = [
                m["content"]
                for m in history
                if m["role"] == "user" and not m["content"].startswith("[机器人")
            ][-40:]
            _upto_id = 0
        if not user_msgs:
            return
        spam_note = _spam_note(user_msgs)
        facts = await database.get_known_user_facts()
        fact_line = ""
        if user_id in facts:
            fname, ffact = facts[user_id]
            fact_line = f"\n你心底有一条关于TA的不可动摇的铁律：{ffact}。分析必须包含并忠于这条铁律。"
        old_fb = max(0, min(100, int(pm.get("favorability") or 50)))
        has_att = bool((pm.get("attitude") or "").strip())
        if not has_att and old_fb == 50:
            # 首次评估：直接给 0-100 首次好感（必须偏离中间值，但不轻易走极端）
            att_instr = (
                f"以角色身份给出你对「{name}」的首次好感度（0-100 的整数，50中立）。\n"
                f"  这是你对TA的第一印象，要有明确倾向，不要给 50；"
                f"除非有非常强烈的信号，第一印象通常不会极端（不要轻易给 85 以上或 15 以下）。\n"
                f"  心里话：第一人称，体现角色性格和真实感受。\n"
                f"  输出一行：好感度|心里话，例如 72|这人看着顺眼，可以多聊聊"
            )
            mode = "first"
        else:
            # 增量评估：在旧好感基础上给出变化量，让分数随互动累积分化
            att_instr = (
                f"以角色身份判断你对「{name}」的好感度变化。你之前的好感度是 {old_fb}/100。\n"
                f"  好感度是长期积累的信任，不会轻易大起大落：\n"
                f"  普通日常闲聊：变化很小（0 或 ±5）\n"
                f"  深入交流/关心你/帮了你：小幅上升（+5~+10）\n"
                f"  冒犯你/冷落你/说难听话/伤害感情：明显下降（-8~-15）\n"
                f"  分数越高越难继续上升，80 以上要特别真诚的付出才会动，不要轻易给高分\n"
                f"  心里话：第一人称，体现角色性格和当前真实感受。\n"
                f"  输出一行：变化量（-15~+15）|心里话，例如 +8|这人虽然嘴碎但这次帮了我大忙，好感升了"
            )
            mode = "delta"
        if mode == "first":
            _fb_key = "好感度"
            _fb_rule = (
                "填你对TA的第一印象分：0-100 的整数，50 表示中立。要有明确倾向，不要给 50；"
                "除非有非常强烈的信号，第一印象通常不会极端（不要轻易给 85 以上或 15 以下）。"
            )
        else:
            _fb_key = "好感变化"
            _fb_rule = (
                f"填你对TA好感度的变化量（相对之前的 {old_fb}/100）：\n"
                f"    普通日常闲聊：变化很小（0 或 ±5）\n"
                f"    深入交流/关心你/帮了你：小幅上升（+5~+10）\n"
                f"    冒犯你/冷落你/说难听话/伤害感情：明显下降（-8~-15）\n"
                f"    好感度是长期积累的信任，不会轻易大起大落；分数越高越难继续上升，"
                f"80 以上要特别真诚的付出才会动。"
            )
        # 示例里的判定值轮换：写死成某一个会让模型系统性地偏向那个值
        # （实测 6 组重算里 6/6 都判成 1，其中 4 组是从 0 翻过来的）。
        # 用 user_id 做稳定轮换 —— 同一个用户看到的示例始终一致，不会忽左忽右。
        _demo_verdict = "1" if (sum(ord(_c) for _c in str(user_id)) % 2) else "0"
        _fb_example = (
            '"好感度": 78'
            if mode == "first"
            else '"好感变化": 8'
        )
        prompt = (
            f"下面是用户「{name}」和角色「{persona_name}」最近互动的过程中说过的话摘录。\n"
            f"请以角色「{persona_name}」的视角回忆这个人。\n"
            f"{fact_line}\n"
            f"请输出一个 JSON 对象，字段如下：\n"
            f"· \"分析\"：3-5 句话客观总结你对这个人的了解——性格特点、说话习惯、兴趣爱好、在乎什么、"
            f"和角色相处的模式，并在最后用一句话给出攻受判定（0 还是 1）。"
            f"语气像熟悉TA的老朋友，不要写'根据分析''综上所述'。\n"
            f"· \"{_fb_key}\"：整数。{_fb_rule}\n"
            f"· \"心里话\"：第一人称，体现角色性格和当前真实感受，一句话。\n"
            f"· \"判定\"：只填一个字符：0 或 1，拿不准就填 ？。\n"
            f"  这是对「{name}」这个人本身的倾向判断，与TA面对的是谁无关——\n"
            f"  1 表示TA这个人偏主动、偏掌控、偏主导；0 表示偏被动、偏顺从、偏配合。\n"
            f"  不要因为你对TA有好感就把TA写成 1，也不要因为你强势就写成 0。只根据TA自己的言行风格判断。\n"
            f"· \"里程碑\"：最近这段互动里，你作为「{persona_name}」会长期记住的具体事情，一句话，"
            f"第一人称回忆式，要写得具体（时间、地点、发生了什么、你有什么感受），不要写成抽象评价。\n"
            f"  只要发生了下面任何一类，就必须写，不要写无——\n"
            f"  · 对方帮了你、照顾你、为你付出了什么\n"
            f"  · 你们之间有了约定、承诺、交换、共同的计划\n"
            f"  · 关系发生了明确变化（拉近、疏远、和解、误会、表露心意）\n"
            f"  · 对方说了让你记很久的话，或暴露了重要的自身信息（习惯、喜好、忌讳、经历）\n"
            f"  · 一起经历了有情绪的事：争执、尴尬、意外、感动、共同完成某件事\n"
            f"  只有在整段互动确实平淡到没有任何值得留存的瞬间时，才填「无」。\n"
            f"  例：\"上周他半夜陪我改稿，嘴上嫌烦还是留到最后\"。不要重复已经记过的事。\n"
            f"· \"长期记忆\"：数组，0-3 条。只写从这次摘录里能**确认**的、关于TA的稳定事实，\n"
            f"  每项形如 {{\"类别\": \"喜好|习惯|经历|关系|忌讳|其他\", \"内容\": \"一句话事实\"}}。\n"
            f"  宁少勿多，没有就给空数组 []。不要把这一轮的临时情绪当成长期事实，也不要写这次互动本身。\n"
            f"{spam_note}\n\n"
            + "\n".join(f"- {m[:200]}" for m in user_msgs)
        )
        # 记忆分析固定用低价模型（memory_analyze_model，默认 gemini-2.5-flash-lite）
        _mem_model = ""
        try:
            from core import memory_state as _ms2
            _mem_model = await _ms2.analyze_model()
        except Exception:
            pass
        data, raw = await llm.chat_json(
            model=_mem_model or None,
            system_prompt="你是一位擅长观察人类行为、又有鲜明个人喜好的朋友，正在回忆自己对某位熟人的了解。",
            user_message=prompt,
            schema_hint=(
                f'{{"分析": "字符串", "{_fb_key}": 整数, "心里话": "字符串", '
                f'"判定": "0 或 1 或 ？", "里程碑": "字符串", '
                f'"长期记忆": [{{"类别": "字符串", "内容": "字符串"}}]}}  —— '
                f'「判定」与「{_fb_key}」必须是字符串以外的裸值，"判定" 只允许 0 / 1 / ？；'
                f'「长期记忆」没有内容时必须是空数组 []。'
            ),
            example=(
                '{"分析": "这人家伙嘴硬心软，喜欢在深夜找人聊天，聊起游戏能说很久；'
                '和角色相处时嘴上不饶人，实际上会默默记住你提过的小事。他算是攻吧。", '
                + _fb_example
                + ', "心里话": "虽然说话欠揍，但每次都能接住我的梗，倒也不讨厌。", '
                '"判定": "' + _demo_verdict + '", '
                '"里程碑": "上周末他熬夜帮我把稿子赶完了，嘴上一直抱怨，最后还是留到了最后。", '
                '"长期记忆": [{"类别": "习惯", "内容": "习惯在深夜找人聊天，白天很少出现"}, '
                '{"类别": "喜好", "内容": "喜欢打游戏，聊起游戏能说很久"}]}'
                # 注意：这条提示必须放在 JSON 之外，混进对象里会破坏示例结构
                '\n（示例里的判定值只是格式示范，请按TA本人的言行独立判断 0 / 1 / ？）'
            ),
            persona_name=persona_name,
            internal=True,
            is_group=False,
            inject_global_lore=False,
            inject_obey=False,
            temperature=0.6,
        )
        if not data and not raw:
            return
        f_analysis = ""
        f_comment = ""
        f_milestone = ""
        f_verdict = ""
        f_num = None
        f_facts = []
        if isinstance(data, dict):
            def _pick(*keys):
                for k in keys:
                    v = data.get(k)
                    if isinstance(v, bool):
                        continue
                    if isinstance(v, (int, float)):
                        return str(v)
                    if isinstance(v, str) and v.strip():
                        return v.strip()
                return ""
            f_analysis = _pick("分析", "analysis")
            f_comment = _pick("心里话", "态度", "comment")
            f_milestone = _pick("里程碑", "milestone")
            f_verdict = _pick("判定", "verdict")
            _m = re.search(r"[+-]?\d{1,3}", _pick("好感变化", "变化量", "好感度", "delta"))
            f_num = int(_m.group(0)) if _m else None
            # 长期记忆：结构化沉淀，重复出现只累加 weight
            _lm = data.get("长期记忆") or data.get("facts") or []
            if isinstance(_lm, dict):
                _lm = [_lm]
            if isinstance(_lm, list):
                for _it in _lm:
                    if isinstance(_it, dict):
                        _c = str(_it.get("内容") or _it.get("fact") or "").strip()
                        _k = str(_it.get("类别") or _it.get("category") or "").strip()
                    elif isinstance(_it, str):
                        _c, _k = _it.strip(), ""
                    else:
                        continue
                    if len(_c) >= 2:
                        f_facts.append({"category": _k, "fact": _c})
        else:
            an = re.search(r"【分析】\s*(.*?)(?=【态度】|$)", raw, re.S)
            att = re.search(r"【态度】\s*([+-]?\d{1,3})\s*[|｜]\s*(.+?)(?=\n*\s*【|$)", raw, re.S)
            ms = re.search(r"【里程碑】\s*(.+)", raw, re.S)
            gs = re.search(r"【判定】[^01？?]{0,12}([01？?])", raw)
            if an and an.group(1).strip():
                f_analysis = an.group(1).strip()
            if att:
                try:
                    f_num = int(att.group(1))
                except (ValueError, TypeError):
                    f_num = None
                f_comment = att.group(2).strip()
            if ms:
                f_milestone = ms.group(1).strip()
            if gs:
                f_verdict = gs.group(1)
        # 完全没按格式输出：整段当分析存，至少不丢信息
        if not (f_analysis or f_comment or f_milestone):
            _t = (raw or "").strip()
            if _t and not _t.startswith("{") and not _t.startswith("["):
                f_analysis = _t
        if f_analysis:
            await database.update_persona_user_analysis(persona_id, user_id, f_analysis)
        if f_num is not None or f_comment:
            try:
                if f_num is None:
                    new_fb = old_fb
                elif mode == "first":
                    new_fb = max(0, min(100, f_num))
                else:
                    _n = f_num
                    # 上端收敛：分数越高正向增长越难（80+ 几乎爬不动，防刷满；扣分不受压）
                    if _n > 0 and old_fb >= 60:
                        _n = round(_n * max(0.1, (100 - old_fb) / 40))
                    new_fb = max(0, min(100, old_fb + _n))
            except (ValueError, TypeError):
                new_fb = old_fb
            await database.update_persona_user_attitude(persona_id, user_id, f_comment, new_fb)
        # 里程碑：值得记住的共同经历，存进角色专属记忆
        if f_milestone and f_milestone != "无":
            await database.add_persona_milestone(persona_id, user_id, f_milestone)
        # 攻受印象：结构化存下来，与散文分析分开，便于统计与注入
        if f_verdict in ("0", "1", "？", "?"):
            await database.set_persona_gong_shou(persona_id, user_id, f_verdict)
        # 语义记忆层：把这次确认下来的稳定事实沉淀下去（写入失败不影响其它记忆）
        if f_facts:
            try:
                await database.add_persona_user_facts(persona_id, user_id, f_facts)
            except Exception:
                pass

        # ── 更新水位线（增量分析的关键）──────────────
        # 分析成功后记录「已分析到第几条消息」，下次只喂之后的新消息。
        # 失败时不更新，下轮会重新分析这批内容（不会丢）。
        if _upto_id > 0:
            try:
                from core import memory_state as _ms3
                await _ms3.set_watermark(user_id, persona_id, _upto_id, ok=True)
                logger.info("[memory] 水位线更新 → %d（%s / persona %d）",
                            _upto_id, user_id, persona_id)
            except Exception as _e:
                logger.warning("[memory] 水位线更新失败：%s", _e)
    except Exception as _outer:
        logger.warning("[memory] 分析流程异常：%s", _outer)


# ── /追踪 <QQ号或昵称>（管理员查看某人多群活跃足迹与状态）────────
track_cmd = on_command("追踪", aliases={"查人", "多群追踪"}, priority=10, block=True)


@track_cmd.handle()
async def _handle_track(event: MessageEvent, args: Message = CommandArg()):
    if not _is_admin(event):
        await track_cmd.finish("权限不足：只有管理员可以使用多群追踪。")
    q = args.extract_plain_text().strip()
    if not q:
        await track_cmd.finish("用法：/追踪 <QQ号或昵称>")
    uid = q if q.isdigit() and len(q) >= 5 else ""
    if not uid:
        uid, _, err = await _resolve_target_uid(q)
        if err:
            await track_cmd.finish(err)
    if not uid:
        await track_cmd.finish(f"未找到用户「{q}」的记录。")
    rows = await user_tracker.get_user_presence(uid)
    if not rows:
        await track_cmd.finish(f"QQ {uid} 暂无多群活跃记录。")
    top_st = rows[0]["status"]
    total_msgs = sum(r["msg_count"] for r in rows)
    lines = [
        f"【多群人物追踪 · QQ {uid}】",
        f"当前状态：{top_st} | 活跃群数：{len(rows)} | 累计发言：{total_msgs}",
    ]
    for r in rows[:6]:
        lines.append(
            f"· {r['group_name'][:16]}（{r['nickname'][:12]}）| {r['status']} | {r['msg_count']}条 | {r['last_active_at'][5:16]}"
        )
        if r.get("last_msg"):
            lines.append(f"  最近：「{r['last_msg'][:45]}」")
    await track_cmd.finish("\n".join(lines))
