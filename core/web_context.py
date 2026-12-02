# -*- coding: utf-8 -*-
"""通用联网：所有角色都能查实时信息。

════════ 需求（2026-11-02）════════
「所有角色都自动联网，不限话题」

════════ 设计 ════════
复用已有的 `core/websearch.py`（三引擎轮询 + 限流 + 熔断，实测 2-8 秒可用），
在上面加一层「什么时候该搜」的判断。

════════ 三个判定层 ════════
① **显式要求** —— 用户说「搜一下」「查查」「最新消息」→ 必搜
② **时间敏感词** —— 「今天」「现在」「最近」「新闻」「股价」→ 搜
③ **模型自主** —— 其他情况由模型判断（通过 prompt 提示它可以要求搜索）

════════ 成本控制 ════════
`websearch.py` 已经有两道保险：
  · 两次搜索强制间隔 8 秒
  · 连续 3 次失败熔断 600 秒
所以不用再加。

════════ 注入格式 ════════
搜到的结果以「[联网查到的信息]」块注入 prompt，
并明确标注「这是搜索摘要，可能不准确」——避免模型当成权威事实。
"""
from __future__ import annotations

import asyncio
import re

try:
    from nonebot.log import logger
except Exception:
    import logging
    logger = logging.getLogger("web_context")

# ══════════════════════════════════════════════════
# ① 触发词表
# ══════════════════════════════════════════════════
# 显式要求（命中即必搜）
_EXPLICIT = re.compile(
    r"(搜一下|搜搜|搜索一下|查一下|查查|帮我查|去搜|上网查|网上查|"
    r"网上搜|联网查|最新消息|最新情况|现在怎么样|实时)", re.I)

# 时间敏感（命中即搜，但排除明显的闲聊场景）
_TIME_SENSITIVE = re.compile(
    r"(今天|今日|昨天|昨日|刚才|刚刚|现在|目前|最近|这周|本周|近期|"
    r"新闻|头条|时事|热点|发生了|出了什么事|"
    r"天气|气温|下雨|台风|地震|"
    r"最新|新出|上线|发布|"
    # 经济金融（这些都需要实时数据）
    # 追问/求证类（用户常这样问新闻）
    r"知道吗|知道不|听说|真的假的|怎么回事|发生了什么|出什么事|"
    r"股价|股市|美股|A股|港股|汇率|油价|金价|比特币|"
    r"美联储|央行|降息|加息|通胀|CPI|GDP|关税|"
    r"比分|赛况|开奖|"
    # 科技/产品发布
    r"出了|发布了|上市了|新版|更新了)", re.I)

# 排除词：这些场景不需要联网（纯闲聊/角色互动）
_NO_SEARCH = re.compile(
    r"^(你好|嗨|在吗|晚安|早安|早安|抱抱|亲亲|喜欢你|想你|"
    r"哈哈|嘿嘿|嗯|哦|好|行|可以)", re.I)

# 最短触发长度（太短的消息不搜）
_MIN_LEN = 6

# 最长触发长度（太长的「消息」是拼好的 prompt，不是用户发言）
# 实测：主动聊天/灰眸会把整段构造好的 prompt 传进来，
# 里面含「下面是大家刚才说的话」「接住最新那条消息」，
# 命中 _TIME_SENSITIVE 的「刚才」「最新」→ 搜出「就在这个群里 和大家一起聊天」这种垃圾查询。
_MAX_LEN = 120

# prompt 模板特征：出现这些就不是用户在说话
_PROMPT_MARKERS = re.compile(
    r"(你就在这个群里|下面是大家|接住最新那条|不要重复上面|"
    r"你刚才在这个群里|按时间顺序|现在自然地接一句|"
    r"【叙事线】|【《日月全事》|以下是检索到的|请基于以上)", re.I)

# 政治/时事类额外加权（用户要求加点键政，这类话题更该联网）
_POLITICS = re.compile(
    r"(政治|政府|大选|选举|总统|议会|首相|外交|制裁|"
    r"战争|冲突|谈判|条约|峰会|G7|G20|联合国|北约|欧盟|"
    r"经济|通胀|关税|贸易战|政策|改革|体制)", re.I)


# ══════════════════════════════════════════════════
# ④ AI 自主判断：要不要联网
# ══════════════════════════════════════════════════
# 硬编码词表的两个问题（实测）：
#   · 太宽 —— 「原神是什么游戏」也触发搜索，百科摘要和游戏内设定打架，模型胡言乱语
#   · 太窄 —— 「黄仁勋出轨了你知道吗」不命中任何词，反而搜不到
# 「需不需要联网」是语义判断，交给小模型一次调用更准。

_JUDGE_SYSTEM = """你是一个检索决策器。判断用户这句话需不需要联网搜索，需要时给出精准的搜索词。

【需要联网】
1. 实时/近期信息：新闻、股价、天气、比分、票房、某人最近发生了什么
2. **新版本/新内容**：「7.2版本有什么新角色」「新活动什么时候开」——
   这类虽然和游戏有关，但本地资料库往往还没更新，需要联网
3. 具体事实但你可能不知道：陌生人物、小公司、突发事件、精确数字
4. 用户明确要求搜索、查证、「真的假的」

【不需要联网】
- 闲聊、打招呼、情绪、玩笑、表情
- 角色扮演、剧情互动
- **游戏内的既有设定**：角色背景、剧情走向、机制解释 —— 这些有本地资料库，联网反而会串味
- 常识（1+1、首都在哪、怎么写代码）
- 创作、翻译、观点表达

【搜索词怎么给】
这是重点。搜索词要像人用搜索引擎一样，不是删词。
- 保留能唯一定位的**核心名词**（人名、公司名、产品名、事件名）
- **去掉**：语气词、疑问词、指示代词（「那个」「这个」）、「怎么样」「了没」
- **补上**：必要的限定词，让结果更准（时间、领域、品类）
- 中文名和常见英文名都可以，哪个更容易搜到用哪个
- 2-4 个词最好，不要长句子

例子：
「黄仁勋最近怎么样」      → 「黄仁勋」
「英伟达那个新显卡发布了没」 → 「英伟达 新显卡 发布」
「原神7.2有什么新角色」     → 「原神 7.2 新角色」
「今天美股怎么样」         → 「美股 行情」
「马斯克把推特改名成什么了」  → 「推特 改名 X」
「那个叫DeepSeek的公司出什么事了」→「DeepSeek 最新动态」
「最近有什么AI新闻」       → 「AI 新闻」
「钟离的背景故事」         → （不搜，本地库有）

只输出 JSON：
{"search": true或false, "query": "搜索词", "why": "一句话理由"}"""


async def ai_should_search(text: str, model: str = "") -> tuple[bool, str, str]:
    """用轻量模型判断要不要联网。

    返回 (要不要搜, 搜索词, 理由)。
    任何环节失败都返回 (False, "", 原因) —— 宁可少搜，不可乱搜。
    """
    t = (text or "").strip()

    # ── 粗筛：明显不需要搜的直接跳过，省一次 LLM 调用 ──
    if len(t) < _MIN_LEN:
        return False, "", "太短"
    if len(t) > _MAX_LEN:
        return False, "", "太长（是拼好的prompt）"
    if _PROMPT_MARKERS.search(t):
        return False, "", "prompt模板"
    if _NO_SEARCH.match(t):
        return False, "", "闲聊开场"

    # 剥昵称前缀
    m = re.match(r"^[^\s:：]{1,24}\s*[:：]\s*", t)
    if m and len(t) - m.end() >= _MIN_LEN:
        t = t[m.end():].strip()

    # ── 显式要求：直接放行，不用问模型 ──
    if _EXPLICIT.search(t):
        return True, _extract_query(t), "用户明确要求搜索"

    # ── 其余交给模型判断 ──
    try:
        from core import database, llm
        mdl = model or (await database.get_setting("web_judge_model", "") or "").strip()
        if not mdl:
            mdl = (await database.get_setting("huimou_lite_model", "") or "").strip()

        data, _raw = await llm.chat_json(
            _JUDGE_SYSTEM, t,
            schema_hint='{"search": bool, "query": str, "why": str}',
            example='{"search": true, "query": "英伟达 股价", "why": "问实时股价"}',
            model=mdl, temperature=0.0, internal=True,
            persona_name="检索决策", user_name="用户",
        )
        if isinstance(data, dict):
            want = bool(data.get("search"))
            q = str(data.get("query") or "").strip()
            why = str(data.get("why") or "")[:60]
            if want and q:
                return True, q[:60], why
            return False, "", why or "模型判断不需要"
    except Exception as e:
        logger.debug("[web] AI 判断失败：%s", e)

    return False, "", "判断失败（保守不搜）"


def should_search(text: str) -> tuple[bool, str]:
    """判断这条消息要不要联网。

    返回 (是否搜, 搜索关键词)。
    """
    t = (text or "").strip()

    # 群聊里 handlers.py 会把消息拼成「昵称: 正文」送进来。
    # 不剥掉的话，昵称会被当成搜索词 —— 实测「Rotine: 黄仁勋最近怎么样」
    # 搜出了 routine 的词典释义，一条新闻都没有。
    m = re.match(r"^[^\s:：]{1,24}\s*[:：]\s*", t)
    if m and len(t) - m.end() >= _MIN_LEN:
        t = t[m.end():].strip()

    if len(t) < _MIN_LEN:
        return False, ""
    # 太长 → 是拼好的 prompt，不是用户发言
    if len(t) > _MAX_LEN:
        return False, ""
    # 含 prompt 模板特征 → 同理
    if _PROMPT_MARKERS.search(t):
        return False, ""
    if _NO_SEARCH.match(t):
        return False, ""

    # ① 显式要求 → 必搜
    if _EXPLICIT.search(t):
        return True, _extract_query(t)

    # ② 时间敏感 → 搜
    if _TIME_SENSITIVE.search(t):
        return True, _extract_query(t)

    # ③ 政治/时事 → 搜（用户要求加键政，这类话题需要事实支撑）
    if _POLITICS.search(t):
        return True, _extract_query(t)

    return False, ""


# 指令词（整词删除，不拆字）
_CMD_WORDS = (
    "帮我搜一下", "帮我查一下", "帮我搜索", "帮我查", "帮我搜",
    "搜索一下", "搜索", "搜一下", "搜搜", "搜", "查一下", "查查", "查",
    "上网查", "网上查", "联网查", "上网搜", "网上搜",
    "能不能", "可以", "告诉我", "说说", "请问", "你觉得", "你怎么看",
    "怎么样", "如何", "什么", "为什么", "是不是", "有没有",
    "知道吗", "知道不", "你知道", "听说过", "听说",
    "怎么回事", "发生了什么", "出什么事",
    "你", "我", "去", "一下",
    # 注意：不要删「最近」「现在」「目前」「今天」——
    # 它们是有效的时间限定，删掉会让搜索结果变泛。
    # 实测「黄仁勋最近发生了什么」删成「黄仁勋 发生」后质量明显下降。
)

# 语气词（只在句末/句首删，不动词内）
_TAIL_PARTICLES = re.compile(r"[啊呢吧呀哦嘛哈嗯了]+$")
_HEAD_PARTICLES = re.compile(r"^[啊呢吧呀哦嘛哈嗯]+")


def _extract_query(text: str) -> str:
    """从消息里抽搜索关键词。

    2026-11-02 重写：原来按**单字**删（「的」「是」「在」「有」），
    会把「现在」的「在」删掉变成「现」，把「什么大新闻」的「有」删掉。
    改成**整词**删除 + 只用句首句尾删语气词。
    """
    t = text or ""

    # 去掉 @ 提及
    t = re.sub(r"@\S+\s*", "", t)

    # 整词删除指令词（长词优先）
    for w in sorted(_CMD_WORDS, key=len, reverse=True):
        t = t.replace(w, " ")

    # 只删句首句尾的语气词
    t = _HEAD_PARTICLES.sub("", t.strip())
    t = _TAIL_PARTICLES.sub("", t.strip())

    # 压缩空白和标点
    t = re.sub(r"[，。？！,.?!、]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()

    # 删掉**孤立**的单字虚词（被空白分隔的单个汉字）
    # 不动词内的字：「美股」里的「股」不是孤立的，不会被删
    _VIRTUAL = set("有的了是在和与及或也都就还又很太更最不没别真假上下这那么些个")
    words = t.split(" ")
    words = [w for w in words if not (len(w) == 1 and w in _VIRTUAL)]
    t = " ".join(words).strip()

    # 太短或空 → 用原句（截断）
    if len(t) < 2:
        t = re.sub(r"@\S+\s*", "", text).strip()[:40]

    return t[:60]


# ══════════════════════════════════════════════════
# ② 搜索 + 格式化
# ══════════════════════════════════════════════════
async def fetch_context(text: str, limit: int = 4) -> str:
    """联网查这条消息相关的内容，返回格式化后的注入块。

    不需要搜 / 搜不到 → 返回空串。
    """
    # 先用规则粗筛，再让 AI 判断 —— 规则能挡掉大部分明显不该搜的，
    # 剩下模糊的交给模型。
    ok, query = should_search(text)
    if not ok:
        # 规则说不搜，但可能是「太窄漏掉」的情况（如时事但没命中词表），
        # 让 AI 复核一次。AI 也说不搜就真的不搜。
        ok, query, why = await ai_should_search(text)
        if not ok:
            logger.debug("[web] 跳过搜索（%s）：%s", why, (text or "")[:30])
            return ""
    else:
        # 规则说要搜，让 AI 确认并给出更精准的搜索词
        ok2, q2, why = await ai_should_search(text)
        if ok2 and q2:
            query = q2
        elif not ok2:
            logger.debug("[web] AI 否决规则搜索（%s）：%s", why, (text or "")[:30])
            return ""

    # ── 两路并行：搜索引擎（有时效性）+ 百度百科（结构化定义）──
    # 为什么两路：实测两者互补 ——
    #   百科擅长「这是什么」（人物/作品/概念，403 字结构化摘要）
    #   搜索擅长「最近怎么了」（新闻/股价/事件，有时效性）
    # 任一路失败不影响另一路。
    items: list[dict] = []
    baike_items: list[dict] = []

    async def _do_search():
        try:
            from core import websearch
            return await websearch.search(query, limit=limit)
        except Exception as e:
            logger.debug("[web] 搜索失败：{}", e)
            return []

    async def _do_baike():
        try:
            from core import baike
            return await asyncio.to_thread(baike.search, query, 1)
        except Exception as e:
            logger.debug("[web] 百科失败：{}", e)
            return []

    try:
        items, baike_items = await asyncio.gather(_do_search(), _do_baike())
    except Exception as e:
        logger.debug("[web] 并行检索异常：{}", e)

    if not items and not baike_items:
        return ""

    logger.warning("[web] 搜「{}」→ 搜索 {} 条 / 百科 {} 条",
                   query[:24], len(items), len(baike_items))

    # 百科在前：它是结构化定义，比搜索片段更适合做「事实底」
    block = ""
    if baike_items:
        try:
            from core import baike
            block += baike.format_block(baike_items, query)
        except Exception as e:
            logger.debug("[web] 百科格式化失败：{}", e)
    if items:
        block += format_block(items, query)
    return block


def format_block(items: list[dict], query: str = "") -> str:
    """把搜索结果格式化成注入块。"""
    if not items:
        return ""
    lines = [
        "",
        "",
        "[刚联网查到的信息]",
        "（关键词：%s）" % (query or ""),
        "（这是搜索结果的标题和摘要，**可能有错或过时**，"
        "只当参考；不确定时就说不知道，别硬编。）",
        "",
    ]
    for i, it in enumerate(items, 1):
        title = (it.get("title") or "").strip()
        snip = (it.get("snippet") or "").strip()
        if title:
            lines.append("%d. %s" % (i, title[:80]))
        if snip:
            lines.append("   %s" % snip[:220])
    lines.append("")
    return "\n".join(lines)


# ══════════════════════════════════════════════════
# ③ 统计（便于观察效果）
# ══════════════════════════════════════════════════
_stats = {"searched": 0, "hit": 0, "skip": 0}


def stats() -> dict:
    return dict(_stats)


def _bump(key: str):
    _stats[key] = _stats.get(key, 0) + 1
