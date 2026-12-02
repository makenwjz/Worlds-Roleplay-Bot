"""群聊总结命令 — /总结 [时间范围]，以夏洛蒂（原神记者）风格输出新闻报道式总结。

用法：
/总结          → 最近 24 小时
/总结 一周     → 最近 7 天（最多）
/总结 3天 / 12h → 指定时间范围
"""

import re

from nonebot import logger, on_command
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageEvent, MessageSegment
from nonebot.params import CommandArg

from core import database, llm

sum_cmd = on_command("总结", priority=10, block=True)

MAX_HOURS = 168  # 最多一周


def _clean_summary(text: str) -> str:
    """清理总结文本：去掉表情包/图片指令、Markdown 加粗星号、开头动作描写等，确保是纯文字报道。"""
    # 去掉 [图:xxx] / [画:xxx] 指令（防发图）
    text = re.sub(r"\[(图|画)[:：].*?(\]|$)", "", text, flags=re.S)
    # 去掉 Markdown 图片 ![alt](url)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    # 去掉加粗/斜体星号
    text = text.replace("**", "").replace("*", "")
    # 去掉开头的括号动作描写，如 （清咳一声）（翻开笔记本） 等
    # ⚠️ 不能用 [^】)]* 配 re.S —— 会跨行吞掉整个标题和导语。
    # 实测：原正则把 1752 字的报道删到 690 字（-60%）。
    # 改成：只匹配行首、不跨行、限长 40 字的短括号块。
    text = re.sub(r"^[ \t]*[（(【［\[][^）)】］\]\n]{1,40}[）)】］\]][ \t]*\n?",
                  "", text)
    # 去掉行内的括号动作（保守：只去掉纯动作性括号，避免误删正文括号）
    text = re.sub(r"[（(](?:清咳|轻咳|微笑|点头|翻开|拿起|整理|扶了扶|咳|笑|拍桌|摊手|翻页|深吸|眯眼|挑眉|歪头)[^）)]*[）)]", "", text)
    # 整理多余空行
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _parse_hours(text: str) -> int:
    t = (text or "").strip().lower()
    if not t:
        return 24
    m = re.search(r"(\d+)\s*(小时|h)", t)
    if m:
        return min(int(m.group(1)), MAX_HOURS)
    m = re.search(r"(\d+)\s*(天|日|d)", t)
    if m:
        return min(int(m.group(1)) * 24, MAX_HOURS)
    if "周" in t or "星期" in t or "7" in t:
        return MAX_HOURS
    return 24


async def _summarize(group_id: str, hours: int) -> tuple[str, int]:
    """取群消息 → LLM 以夏洛蒂语气生成新闻式总结。返回 (总结, 消息数)。

    失败时返回 ("", 0) 表示 LLM 调用失败/被拒；(None, 0) 表示无消息。
    """
    msgs = await database.get_group_messages_since(group_id, hours=hours, limit=3000)
    if not msgs:
        return None, 0
    lines = []
    for m in msgs[-1500:]:
        name = (m.get("sender_name") or "未知").strip()
        content = (m.get("content") or "").strip()
        if content:
            lines.append(f"{name}: {content}")
    chat_text = "\n".join(lines)
    if len(chat_text) > 18000:
        chat_text = chat_text[-18000:]

    hours_label = f"{hours} 小时" if hours < 24 else (f"{hours // 24} 天" if hours % 24 == 0 else f"{hours} 小时")
    prompt = (
        f"你正在扮演夏洛蒂——原神枫丹「蒸汽鸟报社」的记者，一位元气满满、充满干劲的新闻工作者。\n"
        f"请以她的语气，把群「{group_id}」最近 {hours_label} 的聊天内容，写成一篇**新闻报道风格**的总结。\n\n"
        "写作要求：\n"
        "1. 【新闻格式】：醒目的标题 + 副标题（导语）+ 分小节正文，用 Markdown 排版（## 小标题、- 列表）\n"
        "2. 【夏洛蒂语气】：热情、俏皮、充满报道欲，善用「独家快讯」「本期头条」「现场直击」「重磅消息」「本报记者为您带来」等新闻用语，偶尔吐槽但保持专业\n"
        "3. 【内容详细】：尽量覆盖所有值得讨论的话题，每个话题写清来龙去脉、观点交锋、关键引用，不要只给一句话概括；有趣瞬间、活跃成员也要提到\n"
        "4. 【单条完整】：输出为**一整篇完整的报道**，不要拆分多条消息，不要使用 ||| 分隔\n"
        "5. 【不要动作描写】：不要写（清咳一声）（翻开笔记本）（微笑）等括号动作或星号动作，直接从报道标题开始\n"
        "6. 所有内容必须基于聊天记录真实内容，不要编造\n\n"
        f"【聊天记录】\n{chat_text}"
    )
    try:
        summary = await llm.chat(
            system_prompt="你是夏洛蒂，原神枫丹蒸汽鸟报社的记者，正在为一群人的聊天写新闻报道式总结。",
            history=[],
            user_message=prompt,
            inject_global_lore=False,
            apply_behavior=False,  # 总结为完整长文，不遵循分段聊天规则
            inject_obey=False,     # 不触发服从模式（聊天记录里可能含触发词）
        )
    except Exception as e:
        logger.warning(f"总结失败: {e}")
        return "", 0
    return (summary or "").strip(), len(msgs)



# ── 新闻报道 → HTML 卡片（渲染成 PNG 发送，失败自动退回纯文字） ──────
_NEWS_EYEBROW = "STEAMBIRD · 蒸汽鸟报社"
_NEWS_FOOT = "· 本报记者夏洛蒂 · 现场为您报道"
_MAX_CARD_LINES = 140


def _summary_to_lines(text: str) -> list:
    """把 Markdown 新闻报道转成卡片行：标题行转【】，列表转 · ，去掉星号。"""
    out = []
    for raw in (text or "").split("\n"):
        t = raw.strip()
        if not t:
            continue
        is_head = t.startswith("#")
        t = re.sub(r"^#{1,6}\s*", "", t)
        t = t.replace("**", "").replace("*", "").strip()
        if not t:
            continue
        if re.match(r"^[-•]\s+", t):
            out.append("· " + re.sub(r"^[-•]\s+", "", t))
            continue
        if is_head:
            out.append(f"【{t}】")
            continue
        out.append(t)
    if len(out) > _MAX_CARD_LINES:
        out = out[:_MAX_CARD_LINES] + ["——", "（报道过长，此处截断）"]
    return out


async def _summary_png(title: str, lines: list):
    """渲染新闻卡片为 PNG；任何失败都返回 None，由调用方退回纯文字。"""
    try:
        from core.htmlrender import render_card_png
    except Exception as e:
        logger.warning(f"总结配图不可用: {e}")
        return None
    try:
        return await render_card_png(title, lines, eyebrow=_NEWS_EYEBROW, foot=_NEWS_FOOT)
    except Exception as e:
        logger.warning(f"总结配图渲染失败: {e}")
        return None


@sum_cmd.handle()
async def _summary(event: MessageEvent, args: Message = CommandArg()):
    if not isinstance(event, GroupMessageEvent):
        await sum_cmd.finish("总结指令只能在群里使用~")

    gid = str(event.group_id)
    hours = _parse_hours(args.extract_plain_text())
    hours_label = f"{hours} 小时" if hours < 24 else (f"{hours // 24} 天" if hours % 24 == 0 else f"{hours} 小时")

    await sum_cmd.send("📰 记者夏洛蒂正在为您撰写报道，请稍候……")
    summary, count = await _summarize(gid, hours)
    if summary is None:
        await sum_cmd.finish(f"这个群最近 {hours_label} 还没有记录到消息呢~（消息从机器人上线后开始记录）")
    if not summary:
        await sum_cmd.finish("哎呀，这个新闻涉及到敏感内容，不能为你撰写报道了~")
    summary = _clean_summary(summary)
    title = f"群聊快讯 · {hours_label}"
    lines = [f"群 {gid} · 统计 {count} 条消息", "——"] + _summary_to_lines(summary)
    png = await _summary_png(title, lines)
    if png:
        await sum_cmd.finish(MessageSegment.image(png))
    else:
        await sum_cmd.finish(f"📰 群聊快讯（{hours_label} · {count} 条消息）\n\n{summary}")
