"""franchise/distill.py — 人设蒸馏器。

把官方设定（基础信息 + 角色故事 + 语音台词）交给 LLM，
产出一张与现有库风格一致的角色卡 JSON：
  nickname / description / system_prompt / greeting /
  voice_fingerprint / lore_keywords / story_point / few_shot_quotes

LLM 配置复用机器人 settings 表（api_base / api_key / model），与在线行为一致。
"""
import asyncio
import json
import re

import httpx

from . import db

DISTILL_SYSTEM = (
    "你是一位顶尖的中文角色扮演人设制作师，专精于把官方游戏设定转成高质量的"
    "角色卡系统提示词。你只依据提供的官方数据创作，绝不编造官方数据之外的内容；"
    "不涉及角色扮演之外的任何话题；输出严格为 JSON。"
)

DISTILL_TEMPLATE = """根据下面的官方设定数据，为角色「{name}」制作一张完整角色卡，输出严格 JSON（不要代码块、不要多余文字）。

【官方基础信息】
称号：{title}
元素：{element}
所属/地区：{region}
官方简介：{fetter_detail}
配音：{cv}

【官方角色故事（权威，逐字）】
{story_text}

【官方语音台词（权威，逐字，这是角色说话风格的第一手资料）】
{quote_text}

请输出如下 JSON 字段：
1. "nickname"：角色的称号或常用别名
2. "description"：一句话简介（列表展示用，40 字内）
3. "system_prompt"：按现有库风格书写，使用以下小标题格式：
   [角色描述]（3~4 段：身份、外貌、性格、背景、人际关系，语言生动有细节，全部基于官方设定）
   [性格]（分号分隔的性格特质清单）
   [场景]（该角色出身的典型场景，一到两句）
   [创作者备注]（写：基于{source_display}官方设定，仅收录人设。）
   [对话示例]（4~6 组「用户: … / 角色: …」对话，必须从官方语音台词的语气和内容改编，充分体现角色说话方式，禁止括号动作描写）
4. "greeting"：一句符合角色性格的开场白（用角色第一人称口吻，50 字内）
5. "voice_fingerprint"：300 字以内的「说话风格指纹」——总结官方语音中的语气、口头禅、句式、常用语气词、说话长短，供运行时模仿
6. "lore_keywords"：该角色相关的触发关键词数组（角色名、称号、所属地、常用关联词等）
7. "story_point"：一句话概括角色当前剧情状态（基于官方角色故事）
8. "few_shot_quotes"：从官方语音中挑 6 条最能体现性格的台词，数组元素为 {{"title": "闲聊·弹琴", "text": "…"}}
"""

# 语音条目优先级：体现性格的条目优先入选提示词
_PREFERRED = ("初次见面", "闲聊", "关于", "下雨", "雷雨", "下雪", "阳光", "生日",
              "突破", "加入队伍", "好感", "元素战技", "元素爆发", "打开宝箱",
              "命之座", "想要了解", "烦闷", "感兴趣")


def _pick_quotes(quotes: dict, limit: int = 18) -> list:
    items = []
    for idx, q in quotes.items():
        if isinstance(q, dict) and q.get("text"):
            items.append({"title": q.get("title", ""), "text": q.get("text", ""), "idx": idx})
    preferred = []
    rest = []
    for it in items:
        if any(p in it["title"] for p in _PREFERRED):
            preferred.append(it)
        else:
            rest.append(it)
    chosen = preferred[:limit]
    if len(chosen) < limit:
        chosen += rest[: limit - len(chosen)]
    return chosen


def _pick_stories(story: dict, limit: int = 4) -> list:
    items = []
    for idx, s in story.items():
        if isinstance(s, dict) and s.get("text"):
            items.append({"title": s.get("title", f"故事{idx}"), "text": s.get("text", "")})
    return items[:limit]


async def distill_character(name: str, detail: dict, fetter: dict,
                            source_display: str = "原神") -> dict:
    """输入官方数据，返回蒸馏后的角色卡字段。
    若 LLM 内容过滤（content_filter / 拒绝回答），自动降级为"仅语音"精简提示重试。
    """
    fetter_info = detail.get("fetter", {})
    cv = fetter_info.get("cv", {}) or {}
    cv_line = " / ".join(f"{k}:{v}" for k, v in cv.items()) if cv else ""
    stories = _pick_stories(fetter.get("story", {}))
    quotes = _pick_quotes(fetter.get("quotes", {}))

    def build(stories_, quotes_):
        story_text = "\n\n".join(f"【{s['title']}】\n{s['text'][:800]}" for s in stories_)
        quote_text = "\n".join(f"[{q['title']}] {q['text']}" for q in quotes_)
        return DISTILL_TEMPLATE.format(
            name=name,
            source_display=source_display,
            title=fetter_info.get("title", ""),
            element=detail.get("element", ""),
            region=fetter_info.get("native", "") or detail.get("region", ""),
            fetter_detail=fetter_info.get("detail", ""),
            cv=cv_line,
            story_text=story_text,
            quote_text=quote_text,
        )

    prompt = build(stories, quotes)

    api_base = (db.get_setting("llm_api_base", "https://api.deepseek.com/v1")).rstrip("/")
    api_key = db.get_setting("llm_api_key", "")
    model = db.get_setting("llm_model", "deepseek-chat")

    url = f"{api_base}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    _REFUSAL = ("抱歉", "无法回答", "无法生成", "不能回答", "拒绝", "content_filter")

    async def _call(p: str) -> str:
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": DISTILL_SYSTEM},
                {"role": "user", "content": p},
            ],
            "temperature": 0.7,
            "response_format": {"type": "json_object"},
        }
        last_err = None
        for attempt in range(4):
            try:
                async with httpx.AsyncClient(timeout=120) as client:
                    resp = await client.post(url, json=payload, headers=headers)
                    resp.raise_for_status()
                    j = resp.json()
                content = j["choices"][0]["message"].get("content") or ""
                fr = j["choices"][0].get("finish_reason") or ""
                if fr == "content_filter" or any(r in content for r in _REFUSAL):
                    raise ValueError(f"内容过滤({fr})")
                return content
            except (httpx.HTTPStatusError, httpx.TransportError, ValueError, KeyError) as e:
                last_err = e
                if attempt < 3:
                    await asyncio.sleep(2 * (attempt + 1))
        raise RuntimeError(f"LLM 蒸馏多次重试仍失败: {last_err}") from last_err

    try:
        content = await _call(prompt)
    except RuntimeError:
        # 降级：去掉角色故事（战争/帝国类内容易触发过滤），仅用语音再试
        content = await _call(build([], quotes))

    # 容错解析：剥离代码块围栏后取第一个 JSON 对象
    content = content.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", content, re.S)
    if m:
        content = m.group(1)
    parsed = json.loads(content)

    # 全量语音台词存库（运行时少样本用），蒸馏结果里的 few_shot 只进提示词示例
    all_quotes = []
    for idx, q in fetter.get("quotes", {}).items():
        if isinstance(q, dict) and q.get("text"):
            all_quotes.append({"title": q.get("title", ""), "text": q.get("text", "")})
    parsed["voice_lines_all"] = all_quotes
    return parsed
