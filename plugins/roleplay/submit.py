"""角色投稿系统 v3 — 对话式写稿模式。

用法：
  任意群 @机器人 /投稿       → 进入写稿模式，机器人辅助你逐步完善角色卡
  写稿模式下 @机器人 <内容>   → 机器人帮你完善稿件（不触发角色扮演）
  @机器人 /完成              → 稿件提交至审核群，退出写稿模式

互不干扰：写稿模式按用户区分；其他用户 @机器人 仍是正常角色扮演。
审核群内：
  /查看 <编号> 查看完整稿件；/通过 <编号> 入库；/拒绝 <编号>；/稿件 列表
"""

import json
import re

from nonebot import on_command, on_message
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, MessageEvent, Message
from nonebot.params import CommandArg
from nonebot.rule import Rule, to_me

from core import database, llm

# ── 指令 ──────────────────────────────────────────────
submit_cmd = on_command("投稿", priority=10, block=True)
complete_cmd = on_command("完成", aliases={"交稿"}, priority=10, block=True)
submit_final_cmd = on_command("上交", aliases={"提交", "确认投稿"}, priority=10, block=True)
exit_cmd = on_command("退出投稿", aliases={"取消投稿", "放弃投稿"}, priority=10, block=True)
view_cmd = on_command("查看", priority=10, block=True)
approve_cmd = on_command("通过", aliases={"审核通过", "同意"}, priority=10, block=True)
reject_cmd = on_command("拒绝", aliases={"驳回"}, priority=10, block=True)
list_cmd = on_command("稿件", aliases={"投稿列表", "待审"}, priority=10, block=True)

# ── 写稿模式状态（按用户隔离，内存态）─────────────────
# user_id -> {"content": 当前稿件, "msgs": [对话历史]}
_drafts: dict[str, dict] = {}


def _in_draft(event: MessageEvent) -> bool:
    """规则：仅当发消息者在写稿模式时才命中本拦截器（非写稿用户放行给角色扮演）。"""
    try:
        return event.get_user_id() in _drafts
    except Exception:
        return False


# 写稿模式拦截器：priority 98 先于角色扮演(99)执行；但规则只在写稿用户时命中，
# 非写稿用户不会进入本 matcher，消息自然落到 priority 99 的正常角色扮演
draft_chat = on_message(rule=to_me() & Rule(_in_draft), priority=98, block=True)

_WRITE_GUIDE = (
    "🌸 已进入投稿模式！\n"
    "审稿人·八重神子已就位——\n"
    "「呵呵，有新的故事想讲给我听？鸣神大社的审稿人可是很挑剔的哦。」\n"
    "直接 @机器人 描述你想创建的角色，我会帮你把设定完善成完整的人设卡。\n"
    "可以多次补充修改，最后 @机器人 /完成 提交审核。\n"
    "（投稿模式下只与本宫司交互，别人 @机器人 仍是正常角色扮演，互不影响）"
)


def _msg_text(event: MessageEvent) -> str:
    return event.get_plaintext().strip()


def _is_audit_group(event: GroupMessageEvent, audit_gid: str) -> bool:
    return bool(audit_gid) and str(event.group_id) == str(audit_gid)


def _card_to_text(v) -> str:
    """角色卡字段可能是字符串，也可能被模型拆成嵌套对象；统一成可读文本。"""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, dict):
        parts = []
        for k, val in v.items():
            if isinstance(val, (dict, list)):
                val = json.dumps(val, ensure_ascii=False)
            parts.append(f"【{k}】\n{str(val).strip()}")
        return "\n".join(parts)
    if isinstance(v, list):
        return "\n".join(_card_to_text(x) for x in v)
    return ""


_TAIL_FIELDS = {"人设", "经历", "台词"}


def _render_standard_card(d: dict) -> str:
    """把结构化字段渲染成对外统一的标准模板文本（/上交 依赖这个格式取角色名）。"""
    out = []
    for k in ("名称", "昵称", "简介", "人设", "经历", "台词"):
        v = d.get(k)
        if v is None:
            continue
        if k == "台词" and isinstance(v, list):
            lines = []
            for it in v:
                if isinstance(it, dict):
                    u = str(it.get("用户") or it.get("user") or "").strip()
                    c = str(it.get("角色") or it.get("char") or "").strip()
                    if u or c:
                        lines.append(f"用户：{u}\n角色：{c}")
                elif isinstance(it, str) and it.strip():
                    lines.append(it.strip())
            text = "\n".join(lines)
        else:
            text = _card_to_text(v)
        text = text.strip()
        if not text:
            continue
        if k in _TAIL_FIELDS:
            out.append(f"【{k}】\n{text}")
        else:
            out.append(f"【{k}】{text}")
    return "\n".join(out)


async def _assist_draft(user_text: str, draft: dict) -> tuple[str, str]:
    """八重神子（审稿人）辅助写稿：返回 (点评, 更新后的角色卡)。"""
    current = draft.get("content", "")
    prompt = (
        "你是八重神子，鸣神大社的宫司，一只优雅狡黠的狐狸。现在兼任「角色投稿」的审稿人，"
        "正在帮投稿人完善角色卡。\n"
        "请结合「当前稿件」和「用户新描述」，给出新的完整角色卡。\n"
        "要求：经历必须要有，用户没提供时基于已有设定合理补充（不编造与用户冲突的内容）；"
        "保留用户已确认的所有设定；内容充实有代入感。\n"
        "「角色卡」里请按【基本信息】【性格特点】【背景故事/经历】【人际关系】【台词语气】分节写清楚。\n"
        "「点评」用八重神子的语气，2-3 句，带她的揶揄与优雅，像在品鉴一件作品。\n\n"
        f"【当前稿件】\n{current or '（空）'}\n\n"
        f"【用户新描述】\n{user_text}"
    )
    data, raw = await llm.chat_json(
        system_prompt="你正在扮演八重神子（原神）作为角色投稿的审稿人，帮投稿人把角色卡写完整。",
        user_message=prompt,
        schema_hint='{"点评": "字符串", "角色卡": "字符串（分节的角色卡全文）"}',
        example=(
            '{"点评": "哦？构思倒是有趣，只是这角色目前还不太会说话呢。", '
            '"角色卡": "【基本信息】\\n姓名：夜见霜\\n【性格特点】\\n外表冷淡…\\n'
            '【背景故事/经历】\\n幼年随猎人长大…\\n【人际关系】\\n…\\n【台词语气】\\n…"}'
        ),
        internal=True,
        inject_global_lore=False,  # 写稿不注入绝区零世界观
        inject_obey=False,
        temperature=0.8,
    )
    if isinstance(data, dict):
        comment = str(data.get("点评") or data.get("comment") or "").strip()
        card = _card_to_text(data.get("角色卡") or data.get("card") or "")
        if card:
            return comment, card
    # 降级：老的【点评】【角色卡】散文格式
    if raw and len(raw.strip()) > 50:
        m = re.search(r"【点评】\s*([\s\S]*?)【角色卡】", raw)
        comment = m.group(1).strip() if m else ""
        m2 = re.search(r"【角色卡】\s*([\s\S]+)$", raw)
        card = m2.group(1).strip() if m2 else raw.strip()
        return comment, card
    # LLM 失败：至少把新描述追加进稿件
    if current:
        return "（审稿人暂时走神了，先按你说的记下）", current + "\n" + user_text
    return "（审稿人暂时走神了，先按你说的记下）", user_text


# ── 进入写稿模式 ──────────────────────────────────────
@submit_cmd.handle()
async def _start_draft(event: MessageEvent):
    uid = event.get_user_id()
    _drafts[uid] = {"content": "", "msgs": []}
    await submit_cmd.finish(_WRITE_GUIDE)


# ── 写稿模式消息处理（拦截器）─────────────────────────
@draft_chat.handle()
async def _draft_msg(bot: Bot, event: MessageEvent):
    uid = event.get_user_id()
    if uid not in _drafts:
        return  # 非写稿用户：放行给角色扮演（priority 99）
    text = _msg_text(event)
    if not text:
        await draft_chat.finish("写稿模式中：请 @机器人 描述角色设定，或 @机器人 /完成 提交稿件。")
    draft = _drafts[uid]
    comment, new_content = await _assist_draft(text, draft)
    draft["content"] = new_content
    draft.pop("pending_card", None)  # 稿子改了，之前的标准模板作废
    draft["msgs"].append({"role": "user", "content": text})
    draft["msgs"].append({"role": "assistant", "content": new_content})
    # 截断历史避免无限增长
    if len(draft["msgs"]) > 20:
        draft["msgs"] = draft["msgs"][-20:]
    reply = f"「{comment}」\n\n📜 稿件已更新：\n━━━━━━━━━━━━\n{new_content}\n━━━━━━━━━━━━\n继续 @机器人 补充设定，或 @机器人 /完成 提交审核。"
    if len(reply) > 1800:
        reply = f"「{comment}」\n\n📜 稿件已更新（内容较长已记录），继续 @机器人 补充设定，或 @机器人 /完成 提交审核。"
    await draft_chat.finish(reply)


# ── 上交稿件（正式投稿）─────────────────────────────
@submit_final_cmd.handle()
async def _submit_final(bot: Bot, event: MessageEvent):
    uid = event.get_user_id()
    if uid not in _drafts:
        await submit_final_cmd.finish("你还没有在投稿模式中。@机器人 /投稿 开始，/完成 整理模板后 /上交 提交。")

    draft = _drafts.pop(uid)
    # 优先用 /完成 整理后的标准模板；没有则用当前稿件
    content = draft.get("pending_card") or draft.get("content", "").strip()
    if len(content) < 30:
        _drafts[uid] = draft
        await submit_final_cmd.finish("稿件内容太少了，再 @机器人 补充一些设定，然后 /完成 整理模板。")

    # 提取角色名
    m = re.search(r"【(?:名称|角色名)】\s*([^\n（(]+)", content)
    name = m.group(1).strip() if m else ""
    if not name:
        m = re.search(r"姓名[：:]\s*([^\n（(]+)", content)
        name = m.group(1).strip() if m else ""
    if not name:
        name = "投稿角色"

    gid = str(event.group_id) if isinstance(event, GroupMessageEvent) else "私聊"
    gname = ""
    if isinstance(event, GroupMessageEvent):
        try:
            info = await bot.get_group_info(group_id=int(event.group_id))
            gname = info.get("group_name", "")
        except Exception:
            gname = ""
    submitter = event.sender.card or event.sender.nickname or "未知"

    sid = await database.add_submission(
        event.get_user_id(), submitter, gid, gname, name, content,
    )
    no = f"SUB-{sid}"

    audit_gid = (await database.get_setting("submit_audit_group", "")).strip()
    if audit_gid:
        block = (
            f"📮 有人投稿了\n"
            f"投稿编号：{no}\n"
            f"角色名：{name}\n"
            f"投稿人：{submitter}\n"
            f"投稿群：{gid}" + (f"（{gname}）" if gname else "") + "\n"
            f"━━━━━━━━━━━━\n"
            f"回复 /查看 {no} 查看完整稿件；\n"
            f"通过请回复 /通过 {no}；拒绝请回复 /拒绝 {no}"
        )
        try:
            await bot.send_group_msg(group_id=int(audit_gid), message=block)
        except Exception:
            pass

    await submit_final_cmd.finish(
        "「呵呵，故事写得不错。本宫司已经把它送去审核了。」\n\n"
        "您的稿件已送至审核，请耐心等待~"
    )


# ── 退出投稿：删除当前稿件，不送审核 ──────────────────
@exit_cmd.handle()
async def _exit_draft(event: MessageEvent):
    uid = event.get_user_id()
    if uid not in _drafts:
        await exit_cmd.finish("你当前不在投稿模式中，无需退出。@机器人 /投稿 开始投稿。")
    _drafts.pop(uid, None)
    await exit_cmd.finish("已退出投稿，稿件已删除，未送入审核。欢迎下次再来~")


# ── 完成写稿：整理标准模板并询问 ──────────────────────
@complete_cmd.handle()
async def _complete(event: MessageEvent):
    uid = event.get_user_id()
    if uid not in _drafts:
        await complete_cmd.finish("你还没有开始投稿。@机器人 /投稿 进入写稿模式。")

    draft = _drafts[uid]
    content = draft.get("content", "").strip()
    if len(content) < 30:
        await complete_cmd.finish("稿件内容太少了，再 @机器人 补充一些设定吧（角色名/性格/经历至少要有一点）。")

    # 整理成标准模板（LLM 整理失败则直接用当前稿件）
    card = await _format_standard_card(content)
    draft["pending_card"] = card
    draft["content"] = content  # 保留原始稿件，上交用整理后的标准卡

    await complete_cmd.finish(
        "📋 已为你整理成标准投稿模板：\n"
        "━━━━━━━━━━━━\n"
        f"{card}\n"
        "━━━━━━━━━━━━\n"
        "创作人，你觉得可以吗？\n"
        "可以的话 @机器人 /上交 正式投稿；\n"
        "想再修改就继续 @机器人 补充设定。"
    )


async def _format_standard_card(content: str) -> str:
    """把稿件整理成标准投稿模板（固定结构）。LLM/解析失败则原样返回。"""
    prompt = (
        "你是八重神子，角色投稿的审稿人。请把下面的角色稿件整理成一份标准投稿模板，"
        "保持结构统一、内容完整，不要删减用户已有的设定。\n"
        "字段要求：\n"
        "· 名称：角色名\n"
        "· 昵称：常用称呼（无则填空字符串）\n"
        "· 简介：一句话介绍\n"
        "· 人设：性格、外貌、身份等详细设定\n"
        "· 经历：背景故事 / 成长经历（必须要有，不能为空）\n"
        "· 台词：示例对话数组，至少 2 组\n\n"
        f"稿件内容：\n{content}"
    )
    data, raw = await llm.chat_json(
        system_prompt="你正在扮演八重神子（原神）作为角色投稿的审稿人，负责把稿件整理成标准投稿模板。",
        user_message=prompt,
        schema_hint=(
            '{"名称": "字符串", "昵称": "字符串", "简介": "字符串", "人设": "字符串",'
            ' "经历": "字符串", "台词": [{"用户": "字符串", "角色": "字符串"}]}'
        ),
        example=(
            '{"名称": "夜见霜", "昵称": "霜霜", "简介": "来自雪国的独行猎手。",'
            ' "人设": "外表冷淡，实则在意同伴…", "经历": "幼年随猎人长大…",'
            ' "台词": [{"用户": "今天去哪？", "角色": "北边的林子。跟紧我。"},'
            ' {"用户": "你不冷吗？", "角色": "…习惯了。"}]}'
        ),
        internal=True,
        inject_global_lore=False,  # 整理模板不注入绝区零世界观
        inject_obey=False,
        temperature=0.3,
    )
    if isinstance(data, dict):
        card = _render_standard_card(data)
        if len(card.strip()) > 30:
            return card
    # 降级：模型直接吐模板文本的老路径（吐的是 JSON 残片就丢弃）
    if raw and len(raw.strip()) > 50 and not raw.strip().startswith(("{", "[")):
        return raw.strip()
    return content


# ── 审核群指令 ────────────────────────────────────────
@view_cmd.handle()
async def _view(event: MessageEvent, args: Message = CommandArg()):
    audit_gid = (await database.get_setting("submit_audit_group", "")).strip()
    if not isinstance(event, GroupMessageEvent) or not _is_audit_group(event, audit_gid):
        await view_cmd.finish("查看指令只能在审核群内使用。")
    no = args.extract_plain_text().strip()
    if not no:
        await view_cmd.finish("用法：/查看 <稿件编号>，例如 /查看 SUB-12")
    sub = await database.get_submission_by_no(no)
    if not sub:
        await view_cmd.finish(f"找不到稿件 {no}。")
    st = {"pending": "待审核", "approved": "✅已通过", "rejected": "❌已拒绝"}.get(sub["status"], sub["status"])
    await view_cmd.finish(
        f"📄 稿件 {no}｜{sub['name']}\n"
        f"状态：{st}\n"
        f"投稿人：{sub['submitter_name']}｜投稿群：{sub['group_id']}\n"
        f"━━━━━━━━━━━━\n"
        f"{sub['content']}"
    )


@approve_cmd.handle()
async def _approve(event: MessageEvent, args: Message = CommandArg()):
    audit_gid = (await database.get_setting("submit_audit_group", "")).strip()
    if not isinstance(event, GroupMessageEvent) or not _is_audit_group(event, audit_gid):
        await approve_cmd.finish("审核指令只能在审核群内使用。")
    no = args.extract_plain_text().strip()
    if not no:
        await approve_cmd.finish("用法：/通过 <稿件编号>，例如 /通过 SUB-12")
    sub = await database.get_submission_by_no(no)
    if not sub:
        await approve_cmd.finish(f"找不到稿件 {no}。")
    if sub["status"] != "pending":
        await approve_cmd.finish(f"稿件 {no} 已处理过（{sub['status']}）。")

    # 从稿件内容组装角色卡
    content = sub["content"]
    name = sub["name"] or "投稿角色"
    sp = content if content.startswith("[") else f"[角色描述]\n{content}"
    persona = await database.create_persona({
        "name": name,
        "nickname": name,
        "description": name,
        "system_prompt": sp,
        "library": "未分类",
        "is_active": 1,
    })
    await database.approve_submission(sub["id"], persona["id"])
    await approve_cmd.finish(
        f"✅ 稿件 {no} 已通过！\n角色「{persona['name']}」已入库（ID {persona['id']}），"
        f"现在可以在任意群用 /切换 {persona['name']} 扮演了。"
    )


@reject_cmd.handle()
async def _reject(event: MessageEvent, args: Message = CommandArg()):
    audit_gid = (await database.get_setting("submit_audit_group", "")).strip()
    if not isinstance(event, GroupMessageEvent) or not _is_audit_group(event, audit_gid):
        await reject_cmd.finish("审核指令只能在审核群内使用。")
    no = args.extract_plain_text().strip()
    if not no:
        await reject_cmd.finish("用法：/拒绝 <稿件编号>，例如 /拒绝 SUB-12")
    sub = await database.get_submission_by_no(no)
    if not sub:
        await reject_cmd.finish(f"找不到稿件 {no}。")
    if sub["status"] != "pending":
        await reject_cmd.finish(f"稿件 {no} 已处理过（{sub['status']}）。")
    await database.reject_submission(sub["id"])
    await reject_cmd.finish(f"❌ 稿件 {no}（角色「{sub['name']}」）已拒绝。")


@list_cmd.handle()
async def _list(event: MessageEvent):
    audit_gid = (await database.get_setting("submit_audit_group", "")).strip()
    if isinstance(event, GroupMessageEvent) and _is_audit_group(event, audit_gid):
        pending = await database.list_submissions("pending", limit=20)
        if not pending:
            await list_cmd.finish("当前没有待审核的投稿。")
        lines = ["📋 待审核稿件："]
        for s in pending:
            lines.append(f"SUB-{s['id']}｜{s['name']}｜投稿:{s['submitter_name']}｜{s['created_at']}")
        await list_cmd.finish("\n".join(lines))
    else:
        mine = await database.list_submissions(limit=10)
        mine = [s for s in mine if s["submitter_id"] == event.get_user_id()]
        if not mine:
            await list_cmd.finish("你还没有投稿过。@机器人 /投稿 开始写稿。")
        lines = ["📮 我的投稿："]
        for s in mine:
            st = {"pending": "待审核", "approved": "✅已通过", "rejected": "❌已拒绝"}.get(s["status"], s["status"])
            lines.append(f"SUB-{s['id']}｜{s['name']}｜{st}")
        await list_cmd.finish("\n".join(lines))
