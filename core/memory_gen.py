# -*- coding: utf-8 -*-
"""双库记忆的生成逻辑 —— 填表 + 纪要。

════════ 两个流程 ════════
① **填表**（refresh_form）
   触发：某人在某群累积 N 条新消息
   输入：旧表单（如果有）+ 新消息
   输出：更新后的表单字段（结构化 JSON）

② **纪要**（make_minutes）
   触发：当天结束 / 次日首次活动
   输入：当天该群的所有短期表单 + 消息统计
   输出：一条叙事纪要

════════ 用低价模型 ════════
沿用 memory_analyze_model（默认 agy-gemini-2.5-flash-lite）。
"""
from __future__ import annotations

import logging
import time

import aiosqlite

from . import memory_dual as MD

logger = logging.getLogger("memory_gen")


# ══════════════════════════════════════════════════
# 填表提示词
# ══════════════════════════════════════════════════
FORM_PROMPT = """你在维护一份「短期人物档案」。根据这个人最近在群里说的话，更新档案字段。

## 输出格式（严格 JSON，不要解释）
{{
  "nickname": "TA 的习惯称呼/自称，没有则空字符串",
  "recent_topics": "TA 最近在聊什么（1-2 句话，具体事件或话题）",
  "mood": "TA 最近的情绪状态（几个词，如 疲惫/兴奋/平静）",
  "recent_events": "TA 近期发生的事（工作/生活/健康等，具体一些）",
  "preferences": "TA 流露的喜好、习惯或雷点",
  "notes": "其他值得记住的要点，没有则空字符串"
}}

## 要求
1. 每个字段控制在 **50 字以内**，简洁具体，不要空泛
2. 只写**从消息里能推断出的**内容，不要编造
3. 如果某个字段信息不足，留空字符串，**不要瞎猜**
4. 如果给了旧档案，**合并更新**：保留仍然有效的，替换过时的

## 旧档案（可能为空）
{old_form}

## 这个人最近说的话（{msg_count} 条）
{messages}"""


async def refresh_form(group_id: str, user_id: str, user_name: str,
                       messages: list[str], upto_id: int = 0) -> dict | None:
    """刷新某人的短期表单。返回更新后的字段 dict（失败返回 None）。"""
    if not messages:
        return None

    from . import llm, memory_state

    old = await MD.get_form(group_id, user_id, allow_expired=True)
    if old:
        old_lines = []
        for k in MD.FORM_FIELDS:
            v = (old.get(k) or "").strip()
            if v:
                old_lines.append("%s：%s" % (MD.FIELD_CN[k], v))
        old_txt = "\n".join(old_lines) if old_lines else "（无）"
        base_count = old.get("msg_count") or 0
    else:
        old_txt = "（无）"
        base_count = 0

    msg_txt = "\n".join("- " + m[:120] for m in messages[-40:])
    prompt = FORM_PROMPT.format(
        old_form=old_txt, msg_count=len(messages), messages=msg_txt)

    model = ""
    try:
        model = await memory_state.analyze_model()
    except Exception:
        pass

    try:
        data, raw = await llm.chat_json(
            model=model or None,
            system_prompt="你是人物档案管理员，只输出 JSON。",
            user_message=prompt,
            temperature=0.3,
            retries=1,
            inject_global_lore=False,
            internal=True,
        )
    except Exception as e:
        logger.warning("[mem] 填表失败：%s", e)
        return None

    if not data:
        logger.warning("[mem] 填表返回无法解析")
        return None

    fields = {}
    for k in MD.FORM_FIELDS:
        fields[k] = str(data.get(k) or "").strip()
    if not any(fields.values()):
        logger.warning("[mem] 填表结果全空，跳过")
        return None

    await MD.upsert_form(
        group_id, user_id, user_name, fields,
        msg_count=base_count + len(messages),
        last_msg_id=upto_id)
    logger.info("[mem] 表单已更新 %s@%s：话题=%s 情绪=%s",
                user_name or user_id, group_id,
                fields.get("recent_topics", "")[:30], fields.get("mood", "")[:20])
    return fields


# ══════════════════════════════════════════════════
# 纪要提示词
# ══════════════════════════════════════════════════
MINUTES_PROMPT = """你在写一份「群聊纪要」。根据当天群成员的状态和话题，写一份简洁的纪要。

## 输出格式（严格 JSON）
{{
  "title": "一句话概括这天群里的主题（20 字以内）",
  "participants": "当天活跃成员，逗号分隔",
  "content": "纪要正文，200-400 字。写清楚：这天主要聊了什么、谁提到了什么事、气氛如何、有没有值得记下的结论或约定"
}}

## 要求
1. 用**纪要的口吻**：客观陈述，不煽情，不评价
2. 具体：写清楚是谁、聊了什么、结论是什么
3. 不要编造没发生的事
4. 如果当天内容很零碎没有主题，title 写「日常闲聊」，content 简要概括即可

## 日期
{date}

## 当天群成员的短期档案
{forms}

## 当天消息量
{msg_count} 条消息，{user_count} 个活跃成员"""


async def make_minutes(group_id: str, date: str = "", upto_msg_count: int = 0) -> dict | None:
    """生成某天的群纪要。date 为空取今天。"""
    from . import llm, memory_state

    date = date or time.strftime("%Y-%m-%d")

    # 取当天所有表单
    forms = await MD.list_group_forms(group_id, limit=30)
    if not forms:
        logger.info("[mem] %s 无表单，跳过纪要生成", group_id)
        return None

    lines = []
    for f in forms:
        nm = f.get("user_name") or "某人"
        parts = []
        if (f.get("nickname") or "").strip():
            parts.append("称呼" + f["nickname"])
        if (f.get("recent_topics") or "").strip():
            parts.append("聊到：" + f["recent_topics"])
        if (f.get("mood") or "").strip():
            parts.append("情绪：" + f["mood"])
        lines.append("- %s：%s" % (nm, "｜".join(parts) if parts else "（无详情）"))
    forms_txt = "\n".join(lines)

    model = ""
    try:
        model = await memory_state.analyze_model()
    except Exception:
        pass

    prompt = MINUTES_PROMPT.format(
        date=date, forms=forms_txt,
        msg_count=upto_msg_count or "若干", user_count=len(forms))

    try:
        data, raw = await llm.chat_json(
            model=model or None,
            system_prompt="你是会议纪要撰写者，只输出 JSON。",
            user_message=prompt,
            temperature=0.3,
            retries=1,
            inject_global_lore=False,
            internal=True,
        )
    except Exception as e:
        logger.warning("[mem] 生成纪要失败：%s", e)
        return None

    if not data or not (data.get("content") or "").strip():
        logger.warning("[mem] 纪要内容为空")
        return None

    title = str(data.get("title") or "").strip()[:120]
    content = str(data.get("content") or "").strip()
    participants = str(data.get("participants") or "").strip()[:300]

    await MD.upsert_minutes(group_id, date, title, content, participants,
                            msg_count=upto_msg_count)
    logger.info("[mem] 纪要已生成 %s@%s：%s", date, group_id, title[:40])
    return {"date": date, "title": title, "content": content,
            "participants": participants}
