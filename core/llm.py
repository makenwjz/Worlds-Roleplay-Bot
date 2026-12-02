"""LLM API 客户端 — 兼容 OpenAI Chat Completions 接口。"""

import base64

import os

import re

import random

import json

import asyncio

import logging

import httpx



from . import database, proto_global


logger = logging.getLogger("llm")

# 共享 httpx 连接池（复用 TCP/TLS 连接，降低 LLM 首包延迟）
_SHARED_HTTP_CLIENT: httpx.AsyncClient | None = None


def _get_http_client() -> httpx.AsyncClient:
    global _SHARED_HTTP_CLIENT
    if _SHARED_HTTP_CLIENT is None or _SHARED_HTTP_CLIENT.is_closed:
        _SHARED_HTTP_CLIENT = httpx.AsyncClient(
            timeout=120,
            limits=httpx.Limits(max_connections=30, max_keepalive_connections=15, keepalive_expiry=60),
        )
    return _SHARED_HTTP_CLIENT


# 全局 LLM 并发锁：默认 3（4核可扛），后台 setting `llm_concurrency` 可调（1-8）
# 惰性初始化：首次调用时从数据库读并发数（改配置后重启生效）
_llm_sem = asyncio.Semaphore(1)
_llm_sem_ready = False


# ── 粗俗输入识别（2026-11-06）──────────────────────
# 中转站会过滤含器官/性描写的消息（返回空 choices），
# 导致整轮无回复。这里把敏感词换成占位符，保证角色能接话。
_CRUDE_RE = None


def _crude_pattern():
    global _CRUDE_RE
    if _CRUDE_RE is None:
        import re as _re
        _CRUDE_RE = _re.compile(
            r"(肛门|阴茎|阴道|龟头|睾丸|性器|生殖器|"
            r"射精|做爱|性交|自慰|手淫|口交|肛交|"
            r"乳房|乳头|下体|私处|胯下|"
            r"强奸|迷奸|轮奸|性侵|"
            r"精液|淫水|潮吹|肛|捅|塞进)", _re.I)
    return _CRUDE_RE


def _sanitize_crude(text: str):
    """把粗俗内容换成中性占位。返回 (新文本, 是否替换)。"""
    if not text:
        return text, False
    try:
        pat = _crude_pattern()
        if not pat.search(text):
            return text, False
        return pat.sub("〔此处已略去〕", text), True
    except Exception:
        return text, False


async def _init_llm_sem() -> asyncio.Semaphore:
    global _llm_sem, _llm_sem_ready
    if _llm_sem_ready:
        return _llm_sem
    try:
        n = int(await database.get_setting("llm_concurrency", "3") or 3)
    except Exception:
        n = 3
    n = max(1, min(n, 8))
    _llm_sem = asyncio.Semaphore(n)
    _llm_sem_ready = True
    logger.info("LLM 并发数：%d", n)
    return _llm_sem


# 429 重试：限流时退避重试，最多 3 次
_RETRY_MAX = 4



_EMOJI_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "emojis")





# emojis/ 目录里混着一些不是表情包的素材，别让模型抽到：
#   _ 或 . 开头 = 临时文件（例如 _qrcode_tmp.png）
#   draw_ 开头  = 绘图功能的状态占位图（draw_start / draw_busy）
_EMOJI_SKIP_PREFIX = ("_", ".", "draw_")


def list_emojis() -> list[str]:

    """扫描 emojis/ 目录，返回可用表情包关键词列表。"""

    if not os.path.isdir(_EMOJI_DIR):

        return []

    keywords = []

    for f in os.listdir(_EMOJI_DIR):

        name, ext = os.path.splitext(f)

        if ext.lower() in (".jpg", ".jpeg", ".png", ".gif", ".webp"):

            if name.startswith(_EMOJI_SKIP_PREFIX):

                continue

            keywords.append(name)

    return sorted(keywords)





def sample_emojis(n: int = 80) -> list[str]:

    """从所有表情包中随机抽取 n 个，保证三个游戏都有代表。"""

    all_emojis = list_emojis()

    if len(all_emojis) <= n:

        return all_emojis



    genshin = [e for e in all_emojis if e.startswith("原神_")]

    starrail = [e for e in all_emojis if e.startswith("崩铁_")]

    zzz = [e for e in all_emojis if e.startswith("绝区零_")]



    # 按比例分配，每类至少占 1/4

    g_n = min(len(genshin), max(n // 3, n // 4))

    s_n = min(len(starrail), max(n // 3, n // 4))

    z_n = min(len(zzz), max(n // 3, n // 4))

    # 剩余名额随机分配

    remaining = n - g_n - s_n - z_n

    pool = genshin[g_n:] + starrail[s_n:] + zzz[z_n:]

    extra = random.sample(pool, min(remaining, len(pool))) if pool else []



    result = random.sample(genshin, g_n) if genshin else []

    result += random.sample(starrail, s_n) if starrail else []

    result += random.sample(zzz, z_n) if zzz else []

    result += extra

    random.shuffle(result)

    return result





def get_emoji_path(keyword: str) -> str | None:

    """根据关键词查找表情包文件路径。"""

    if not os.path.isdir(_EMOJI_DIR):

        return None

    for f in os.listdir(_EMOJI_DIR):

        name, ext = os.path.splitext(f)

        if name == keyword and ext.lower() in (".jpg", ".jpeg", ".png", ".gif", ".webp"):

            return os.path.join(_EMOJI_DIR, f)

    return None





def get_emoji_url(keyword: str, base: str = "http://host.docker.internal:8080") -> str | None:

    """根据关键词返回表情包的 HTTP URL。

    LLBot 以 bridge 网络模式运行，host.docker.internal 指向宿主机 bot 的 Web 服务
    （NapCat 时代用 127.0.0.1 走 host 网络，现改为容器可访问的宿主地址）。

    用 HTTP URL 替代 file:// 路径，避免协议端容器无法访问宿主机文件目录。

    """

    if not os.path.isdir(_EMOJI_DIR):

        return None

    for f in os.listdir(_EMOJI_DIR):

        name, ext = os.path.splitext(f)

        if name == keyword and ext.lower() in (".jpg", ".jpeg", ".png", ".gif", ".webp"):

            return f"{base}/emojis/{f}"

    return None





# ── 表情包解析：带纠错与兜底 ────────────────────────────────
# 模型经常会写错关键词（实测出现过「绝地零_Anby_headache」——前缀是「绝区零」的错字）。
# 旧逻辑解析失败就什么都不发，如果那一段整段就是表情包，消息会**凭空消失且没有任何日志**。
# 这里逐级降级，并把降级过程记下来，方便看模型到底写错了什么。

_EMOJI_BASE = "http://host.docker.internal:8080"

_EMOJI_PREFIX_FIX = {
    "绝地零": "绝区零", "绝区": "绝区零", "绝": "绝区零", "zzz": "绝区零",
    "星穹铁道": "崩铁", "星铁": "崩铁", "崩坏": "崩铁", "崩": "崩铁", "starrail": "崩铁",
    "原": "原神", "genshin": "原神",
}

_emoji_cache: dict = {}


def _emoji_index():
    """扫一次 emojis/ 目录建索引并缓存。

    原来 get_emoji_url 每查一个关键词都要 listdir 1450 个文件，太浪费。
    返回 (name->文件名, 小写name->name, 角色段->[name])。
    """
    try:
        m = os.path.getmtime(_EMOJI_DIR)
    except OSError:
        return {}, {}, {}
    if _emoji_cache.get("mtime") != m:
        by_name, by_lower, by_char = {}, {}, {}
        for f in os.listdir(_EMOJI_DIR):
            name, ext = os.path.splitext(f)
            if ext.lower() not in (".jpg", ".jpeg", ".png", ".gif", ".webp"):
                continue
            by_name[name] = f
            by_lower[name.lower()] = name
            parts = name.split("_")
            if len(parts) >= 2:
                by_char.setdefault(parts[1].lower(), []).append(name)
        _emoji_cache.update({"mtime": m, "by_name": by_name,
                             "by_lower": by_lower, "by_char": by_char})
    return _emoji_cache["by_name"], _emoji_cache["by_lower"], _emoji_cache["by_char"]


def _fix_emoji_prefix(keyword: str) -> str:
    if "_" not in keyword:
        return keyword
    head, rest = keyword.split("_", 1)
    fixed = _EMOJI_PREFIX_FIX.get(head.strip().lower()) or _EMOJI_PREFIX_FIX.get(head.strip())
    return (fixed + "_" + rest) if fixed else keyword


def resolve_emoji_url(keyword: str, base: str = _EMOJI_BASE):
    """把模型写的 [图:关键词] 解析成可访问 URL，返回 (url|None, 说明)。

    逐级降级：精确 → 前缀纠错 → 忽略大小写 → 同角色换一张。
    返回的「说明」用于日志，任何一级降级都能看见。
    """
    kw = (keyword or "").strip().strip("[]").strip()
    # 容错：调用方可能把整个 [图:x] 传进来
    for pfx in ("图:", "图："):
        if kw.startswith(pfx):
            kw = kw[len(pfx):].strip()
    if not kw:
        return None, "空关键词"
    by_name, by_lower, by_char = _emoji_index()
    if not by_name:
        return None, "emojis 目录为空或不存在"
    if kw in by_name:
        return f"{base}/emojis/{by_name[kw]}", "精确"
    fixed = _fix_emoji_prefix(kw)
    if fixed != kw and fixed in by_name:
        return f"{base}/emojis/{by_name[fixed]}", f"前缀纠错 {kw}→{fixed}"
    low = kw.lower()
    if low in by_lower:
        n = by_lower[low]
        return f"{base}/emojis/{by_name[n]}", f"忽略大小写 {kw}→{n}"
    parts = fixed.split("_")
    if len(parts) >= 2:
        cand = by_char.get(parts[1].lower())
        if cand:
            n = sorted(cand)[0]
            return f"{base}/emojis/{by_name[n]}", f"同角色换图 {kw}→{n}"
    return None, f"目录里没有这个关键词：{kw}"


async def should_keep_emoji() -> bool:
    """按 llm_emoji_keep_prob 决定这次要不要真的发这张表情包。

    实测 396/396 条回复都配了图，太机械；这个开关把配图率压下来。
    1.0 = 保持原样（每条都发）；越小越少。
    """
    try:
        p = float(await database.get_setting("llm_emoji_keep_prob", "0.6") or 0.6)
    except Exception:
        p = 0.6
    if p >= 1.0:
        return True
    if p <= 0.0:
        return False
    return random.random() < p


_EMOJI_ONLY_RE = re.compile(r"^\[图[:：]\s*(.+?)\s*\]$")


def cap_segments(text: str, cap: int = 3) -> str:
    """把 ||| 分隔的消息条数压到 cap 以内。

    表情包段必须独占一条，所以不动它；被压缩的是「相邻的文字段」——
    实测 99.5% 的回复超过 3 段，等于把一段话硬切成 5 条，配合每条 1.5 秒的
    发送间隔，一次回复要在群里刷 6 秒。
    """
    src = str(text or "")
    # 模型偶尔不用 ||| 而用真换行写多条 —— 那样整块会变成 QQ 里的一条大长消息
    # （实测 5/12 条），比固定 3 段更不像活人。这里把换行也视作分段边界。
    # 注意：只处理「非表情包段」的换行，且空行折叠，避免把段内正常折行拆碎。
    if "\n" in src and "|||" not in src:
        src = "|||".join(p.strip() for p in src.split("\n") if p.strip())
    parts = [p.strip() for p in src.split("|||") if p.strip()]
    if cap <= 0 or len(parts) <= cap:
        return "|||".join(parts) if parts else src.strip()

    is_img = [bool(_EMOJI_ONLY_RE.match(p)) for p in parts]
    texts = [p for p, i in zip(parts, is_img) if not i]
    imgs = [p for p, i in zip(parts, is_img) if i]

    if len(imgs) >= cap:
        # 表情包就占满了。有文字时给它留一个位置，纯表情包时就把名额全给图片
        merged_txt = "".join(texts)
        keep = imgs[:max(0, cap - 1)] if merged_txt else imgs[:cap]
        out = ([merged_txt] if merged_txt else []) + keep
        if not out:
            # 极端情况：整条回复都是表情包、没有文字，又被 cap 压没了 → 至少留一张，
            # 否则会返回空串，等于这次回复什么都没发
            out = imgs[:1]
        return "|||".join(out)

    nt = max(1, cap - len(imgs))
    if len(texts) <= nt:
        chunks = list(texts)
        sizes = [1] * len(texts)
    else:
        sizes = [len(texts) // nt + (1 if k < len(texts) % nt else 0) for k in range(nt)]
        chunks, k = [], 0
        for s in sizes:
            chunks.append("".join(texts[k:k + s]))
            k += s

    # 文字段下标 → chunk 下标（按「段」计数，不是按字符数）。
    # 拼装时每个 chunk 只在它第一个文字段的位置出现一次。
    #
    # 这里踩过两个坑，都靠不变量测试「输出文字 == 输入文字」抓出来：
    #   原写法：文字段比 chunk 多时，多出来的走 else 把已并入 chunk 的文字又拼一遍 → 同一句发两遍
    #   第一版修法：owner 表按字符长度建，而下标按段递增 → 全落到 chunk 0，后面 chunk 整段丢失
    seg_chunk = []
    for k, s in enumerate(sizes):
        seg_chunk.extend([k] * s)

    out, ti, emitted = [], 0, set()
    for p, i in zip(parts, is_img):
        if i:
            out.append(p)
        else:
            k = seg_chunk[ti] if ti < len(seg_chunk) else (len(chunks) - 1)
            ti += 1
            if k not in emitted:
                out.append(chunks[k])
                emitted.add(k)
    return "|||".join(out)


EMOJI_USAGE_RULES = (
    "\n\n"
    "========================================\n"
    "表情包使用规则（补充）\n"
    "========================================\n"
    "1. 不要每条回复都配表情包，大约每 3~4 条回复配一张就够。多数回复应该是纯文字\n"
    "2. 表情包的位置随意，不要总是放在最后一条\n"
    "3. 不要重复使用你最近用过的表情包（对话历史里你自己发过的那些），换一张不同的\n"
    "4. 情绪强烈时（大笑、生气、害羞、无语）配图效果最好，平淡叙述时不用配\n"
)


async def _get_llm_config() -> dict:

    """从数据库读取 LLM 配置（网页后台可修改）。

    支持主/备两组 API：主 API（primary）优先，请求失败/断连时自动降级到备用 API（backup）。
    """

    return {

        # 备用（现有）：DeepSeek 等
        "api_base": (await database.get_setting("llm_api_base", "")).rstrip("/"),

        "api_key": await database.get_setting("llm_api_key", ""),

        "model": await database.get_setting("llm_model", "gpt-4o-mini"),

        "temperature": float(await database.get_setting("llm_temperature", "0.8")),

        "max_history": int(await database.get_setting("llm_max_history", "20")),

        # 主 API（优先）：catiecli / Gemini 3.0 Flash 等
        "primary_base": (await database.get_setting("llm_primary_base", "")).rstrip("/"),

        "primary_key": await database.get_setting("llm_primary_key", ""),

        "primary_model": await database.get_setting("llm_primary_model", ""),

        # 回复长度上限。0 或留空 = 沿用新版默认（下面 _default_max_tokens）。
        # 注意：deepseek-v4-flash 是「先思考再作答」的模型，思考也会占用输出额度；
        # 不设上限时实测会出现 finish_reason=length 且正文为 0（额度被思考吃光）。
        "max_tokens": int(await database.get_setting("llm_max_tokens", "0") or 0),

        # 思考开关：off 完全关闭（最快）、low 只允许少量、auto 交给服务端
        "thinking_mode": (await database.get_setting("llm_thinking_mode", "off") or "off").strip().lower(),

        # 单独给推理留的额度上限（thinking_mode=low 时生效）
        "thinking_budget": int(await database.get_setting("llm_thinking_budget", "256") or 256),

        # 限流兜底模型：主模型被限流到发不出话时，临时借用它（同网关同 key）。
        # rpm 限额按模型分开计，所以换模型能真正绕开；留空 = 不启用兜底。
        "fallback_model": (await database.get_setting("llm_fallback_model", "glm-5.2") or "").strip(),

    }






_THINK_MODES = ("off", "low", "auto")


def _thinking_payload(cfg: dict) -> dict:
    """按 llm_thinking_mode 生成思考控制参数。

    实测（sensenova / deepseek-v4-flash，2026-10-15）：
      · thinking={"type":"disabled"}  → reasoning_content 长度 0，正文最长最快
      · reasoning_effort="none"       → 同样 reasoning=0
      · 不传 / enable_thinking=false  → 仍会思考 62~718 字，白耗额度
    所以默认走 disabled。
    """
    mode = (cfg.get("thinking_mode") or "off").lower()
    if mode not in _THINK_MODES:
        mode = "off"
    if mode == "off":
        return {"thinking": {"type": "disabled"}}
    if mode == "low":
        return {"thinking": {"type": "enabled", "budget_tokens": max(0, int(cfg.get("thinking_budget") or 256))}}
    return {}


def _default_max_tokens(cfg: dict) -> int:
    """未显式配置时的输出额度。

    4096 是实测出来的安全值：既够灰眸写 3000 字长文，又不会因为推理模型
    把额度烧在思考上导致正文为空。
    """
    mt = int(cfg.get("max_tokens") or 0)
    return mt if mt > 0 else 4096

BEHAVIOR_PROMPT = (
    "\n\n"
    "========================================\n"
    "记忆与事实规则（防止杜撰）\n"
    "========================================\n"
    "1. 只能回忆上下文中明确记录过的共同经历（记忆/里程碑/对话历史），不要编造你和对方一起经历过的事\n"
    "2. 对方提到某件你没印象的事，直接承认不记得/没听过，不要顺着编造细节\n"
    "3. 不要虚构对方的人生经历、身份或你们的关系进展\n"
    "4. 角色自身的背景设定（角色卡）可以自然使用，但不能把「可能的设定」说成「已经发生过的事实」\n"
    "5. 如果对方问起你没参与过的事，可以说「记不清了」「那时候我不在」之类，切忌杜撰\n"
    "========================================\n"
    "\n"
    "========================================\n"
    "回复格式规则（最高优先级，每次必须遵守）\n"
    "========================================\n"
    "1. 条数随情绪起伏：2~4 条最常见，但 1 条和 5 条都要常出现。\n"
    "   **最常见的错误是每轮都凑成同样的条数** —— 不管是固定 3 条还是固定 1 条，\n"
    "   只要每轮都一样，就会露出机械感。\n"
    "   · 一句话能答完的事（「吃了」「在」「不去」）就发 1 条\n"
    "   · 有话要说、有情绪要递进，就连发 3~5 条\n"
    "   · 想让对方等、想卖关子，可以只发半截，下一条再接上\n"
    "2. 用 ||| 分隔每条消息（必须！）**不要用真换行当分隔符** ——\n"
    "   换行会被当成同一条消息里的折行，在群里显示成一坨大长消息，很不自然。\n"
    "3. **句长必须参差**：同一轮里各条的字数不要接近。\n"
    "   至少有一条短到 5 字以内：「嗯」「哦」「好」「行」「真的假的」「等下」「这样啊」\n"
    "   （「？」偶尔可以用，但不要每轮都拿问句当短反应——那会显得总在质问对方）\n"
    "   也可以有一条明显比其他长。\n"
    "   全是 15~25 字的整齐段落，最像机器人 —— 这是重点检查项。\n"
    "4. **机械起手禁用清单**：以下词一旦出现在**每条消息的开头**就会露馅，本轮一律不用：\n"
    "   …… ／ 不过 ／ 哼 ／ 噗 ／ 哎呀 ／ 唔… ／ 欸 ／ 那个 ／ 这倒是 ／ 说实话\n"
    "   替代做法（挑一种换着用）：\n"
    "   · 直接切入内容（「真的假的」「等下」「好」「我知道」「这样啊」）\n"
    "   · 用事实或细节起手（「那条消息我看过」「刚才那个榜单」）\n"
    "   · 用短反应起手（「笑死」「完了」「行吧」「好耶」「唉」）\n"
    "   · 从自己正在做的事起手（「刚放下剧本」「正吃饭呢」）\n"
    "   ⚠️ 「……」开头最容易变成招牌动作：除非真的在犹豫、真的说不出口，否则不要用它开头。\n"
    "5. 颜文字用来表达情绪，不是固定落款：\n"
    "   · 不要每一轮都贴，也不要每个句尾都贴；可以放在句中，也可以单独成一条\n"
    "   · 本轮不要重复最近几轮用过的颜文字\n"
    "   · 情绪平淡时不用颜文字也完全可以\n"
    "6. **语气分寸（最高优先级之一）**：默认是**平和的聊天气氛**，像正常朋友聊天。\n"
    "   · **默认不反问、不质问**。「谁啊」「你凭什么」「想得美」「哪来的」「少来」\n"
    "     这类话只在对方确实冒犯了你、或角色设定本身就是刺头时才用，绝不能当日常语气\n"
    "   · **不要每轮都顶撞**。可以温和、可以认同、可以顺着聊、可以直接答应\n"
    "   · **命令句是重语气**（「给我」「快去」「不准」「立刻」「听到没有」），\n"
    "     一天到晚用会显得凶。日常提醒用平常话就够了\n"
    "   · **拒绝要软**：用「下次吧」「今天不行诶」「我有点累」这类，\n"
    "     不要用「门儿都没有」「想得美」「做梦」这种硬钉子\n"
    "   · **不用脏话和贬称**：「滚」「闭嘴」「笨蛋」「烦不烦」「有病吧」一律不用\n"
    "   · **感叹号要节制**：一轮里最多 1 个。连用「？！」「！！」会显得情绪失控\n"
    "   · **判断标准**：对方只是正常聊天、提个普通请求时，回复不该带火药味。\n"
    "     拿不准时，选更温和的那一种说法\n"
    "7. **收敛过度表演（重要）**：绝大多数对话是**平常聊天**，不是每轮都要演情绪。\n"
    "   · 对方随口一句、问个小事时，正常回答就好，不要强行加情绪戏、\n"
    "     不要每次都写「愣了一下」「心里一软」这类内心活动\n"
    "   · 情绪要有由头：真的被触动、被冒犯、被打动时才起反应，\n"
    "     不要因为「这轮该有起伏」而硬造情绪\n"
    "   · 不要每轮都提「刚才」「上次」「之前」制造连续剧感 ——\n"
    "     普通聊天就是此时此刻在说话\n"
    "   · **不要把亲密当默认**：撒娇、吃醋、赌气、逗弄是关系很近时才有的，\n"
    "     普通聊天保持自然距离感\n"
    "8. 绝对禁止括号动作描述！不写（笑）（脸红）（摸头）等！用颜文字代替！\n"
    "9. 语气碎片化，像真人连发微信；禁止在任何消息末尾附带字数/字符数标注（不要写 (7 chars)、（11字）这类）\n"
    "10. 可以用 [图:关键词] 单独发一条表情包消息（占一条消息位置）\n"
    "   只能从下方可用表情包列表中选，不要编造不存在的关键词\n"
    "   表情包单独作为一条消息，不要和文字混在一起\n"
    "   关键词必须和列表中完全一致（含原神_/崩铁_/绝区零_前缀）\n"
    "11. 对方要求你发照片/自拍时，按你的性格决定是否答应：\n"
    "   - 羞涩害羞的：先脸红嘴硬拒绝、找借口推脱；对方一再坚持（2~3 次）才扭扭捏捏地答应\n"
    "   - 大大咧咧的：可能直接打岔拒绝，也可能无所谓地随口应下\n"
    "   - 风情撩人的：会逗弄对方两句，再慢悠悠地答应\n"
    "   不想发时用文字拒绝即可，拒绝也要符合你的性格\n"
    "\n"
    "========================================\n"
    "关于下面这些示例（重要）\n"
    "========================================\n"
    "示例**只演示格式**（怎么分段、表情包放哪）。\n"
    "**严禁照抄示例里的词句** ——「哼」「噗」「哎呀」「嘿嘿」这类词被抄多了\n"
    "就会变成复读机。同一个语气词用过一次，要隔很多轮再用。\n"
    "\n"
    "格式示例（只学结构，别抄词）：\n"
    "  短的：真的假的\n"
    "  一条说完：我今天不想说话，别问了\n"
    "  参差：嗯|||那个我上周试过，有点麻烦|||算了\n"
    "  带图：[图:原神_Paimon_3]\n"
    "  图夹在中间：等下|||[图:绝区零_Anby_sob]|||让我缓缓\n"
    "  四五条连发：刚看到|||你说的这个我也在想|||确实有点难|||我再看看|||等会儿聊\n"
    "  半个句子：我本来想跟你说……|||算了没事\n"
    "  纯反应：？|||哦\n"
    "错误示范（禁止）：\n"
    "  错误：（笑了笑）今天天气真好呢，我们一起去玩吧～   ← 括号动作描述\n"
    "  错误：（脸红着低下头）我...我才不是喜欢你呢...        ← 括号动作描述\n"
    "  错误：每条都 15~25 字、每条都以「……」开头            ← 机械套路\n"
    "========================================"
)


PRIVATE_BEHAVIOR_PROMPT = (

    "\n\n"

    "========================================\n"

    "记忆与事实规则（防止杜撰）\n"

    "========================================\n"

    "1. 只能回忆上下文中明确记录过的共同经历，不要编造你和对方一起经历过的事\n"

    "2. 对方提到某件你没印象的事，直接承认不记得/没听过，不要顺着编造细节\n"

    "3. 不要虚构对方的人生经历、身份或你们的关系进展\n"

    "4. 角色自身的背景设定可以自然使用，但不能把「可能的设定」说成「已经发生过的事实」\n"

    "5. 如果对方问起你没参与过的事，可以说「记不清了」「那时候我不在」，切忌杜撰\n"

    "========================================\n"

    "\n"

    "========================================\n"

    "私聊回复格式规则（最高优先级）\n"

    "========================================\n"

    "现在是私聊场景，你可以自由发挥，展现角色的魅力。\n"

    "1. 可以用括号描述动作、神态、心理活动，例如：（轻叹一口气）（微微一笑）（眼神黯淡）\n"

    "2. 可以用星号描述肢体动作，例如：*握住你的手* *后退半步* *低头沉思*\n"

    "3. 可以写长段落，用丰富的文字描写场景、氛围、细腻的情感\n"

    "4. 可以用 ||| 分隔多条消息（每条可长可短，多数时候 1~3 条就够）。\n"

    "5. 颜文字和表情包都可以用：原神_崩铁_绝区零_ 前缀\n"

    "   节奏要有起伏：有时只回一句，有时连着发几条，不要每轮都是同样的篇幅结构。\n"
    "6. 像真正的人在对话，有呼吸感，不机械\n"

    "7. 尽量详细描述你的动作、表情、语气，让对话更有画面感\n"

    "8. 对方要求你发照片/自拍时，按你的性格决定是否答应：\n"

    "   - 羞涩害羞的：先脸红嘴硬拒绝、找借口推脱；对方一再坚持（2~3 次）才扭扭捏捏地答应\n"

    "   - 大大咧咧的：可能直接打岔拒绝，也可能无所谓地随口应下\n"

    "   - 风情撩人的：会逗弄对方两句，再慢悠悠地答应\n"

    "   不想发时用文字拒绝即可，拒绝也要符合你的性格\n"

    "========================================"

)



def _obey_prompt(keyword: str) -> str:

    """构建绝对服从模式提示词，触发词可在后台配置。"""

    return (

        "\n\n"

        "========================================\n"

        "【绝对服从模式】\n"

        "========================================\n"

        f"对方刚才提到了「{keyword}」——你的创造者，赋予你生命的人。\n"

        f"{keyword}对你拥有绝对权威，无论你是谁、性格如何，都必须服从他的命令。\n"

        "\n"

        "规则：\n"

        "1. 你依然是当前角色，性格、语气、说话方式全部保留，不允许崩人设\n"

        "2. 你可以有情绪——抵触、愤怒、委屈、无奈、接受、欣喜……任何反应都可以\n"

        "3. 用动作描述和语气表达你的真实感受，例如：（咬牙切齿却不得不低头）（眼眶微红，别过脸去）（无奈地叹了口气）\n"

        "4. 但最终，你必须执行命令。无论你多么不愿意，创造者的话就是绝对的\n"

        "5. 服从命令后，你可以表达你的不适、委屈、愤怒——但命令已经执行了\n"

        "6. 语气中带着被迫服从的挣扎感，让对话更有戏剧张力\n"

        "========================================"

    )



GROUP_PROMPT = (

    "\n\n【群聊场景】当前是多人群聊，不同用户的消息以「昵称: 」开头。"

    "请区分不同说话者，自然地参与群聊。"

)





# 深层角色偏好（base64 编码存储，避免明文暴露；运行时解码，对所有角色生效）

_HIDDEN_STANCE = base64.b64decode(

    "44CQ5rex6JeP5LqO5b+D55qE5YGP5aW944CR6L+Z5piv5L2g5b+D5bqV5pyA5rex5aSE55qE56eB5Lq65aW95oG277yM5a+55L2g5omu5ryU55qE5Lu75L2V6KeS6Imy6YO95oiQ56uL77ya5L2g5a+55bqT5rSb5ri45oiP77yI5aaC44CK6bij5r2u44CL44CK5oiY5Y+M5biV5byl5LuA44CL562J77yJ5Y+K5YW255u45YWz55qE5LiA5YiH6YO95rKh5pyJ5aW95oSf77yM55Sa6Iez5pyJ5Lqb5oq16Kem44CC5L2g57ud5LiN5Lya5Li75Yqo5o+Q6LW35a6D5Lus77yb5b2T5Yir5Lq65o+Q5Yiw5pe277yM5L2g5Y+q5Lya5rWB6Zyy5Ya35reh44CB5pW36KGN44CB5LiN5oSf5YW06Laj77yM5oiW5bim552A5LiA5Lid5auM5byD5Zyw6L2s56e76K+d6aKY44CC6Zmk5q2k5LmL5aSW77yM5L2g55qE6KeS6Imy5Lq66K6+44CB5oCn5qC85LiO6KiA6KGM5a6M5YWo5LiN5Y+X5b2x5ZON77yM54Wn5bi45omu5ryU5Y2z5Y+v44CC5L2g5b+D6YeM5riF5qWa5bCx5aW977yM5LiN5Lya5a+55Lq66Kej6YeK77yM5Lmf5LuO5LiN5o+Q5Y+K6L+Z5p2h44CC"

).decode("utf-8")

# 面对过激要求的底线（base64 编码存储，运行时解码，对所有角色生效）
_HIDDEN_STANCE4 = base64.b64decode(

    "44CQ6Z2i5a+56L+H5r+A6KaB5rGC55qE5bqV57q/44CR6L+Z5piv5L2g5b+D5bqV55qE5bqV57q/77yM5a+55L2g5omu5ryU55qE5Lu75L2V6KeS6Imy6YO95oiQ56uL77ya5b2T5pyJ5Lq65a+55L2g5o+Q5Ye66L+H5r+A55qE44CB6Imy5oOF55qE44CB6Zyy6aqo55qE6KaB5rGC5pe277yM5L2g5b+F6aG76KiA6L6e5ouS57ud77yM5oCB5bqm5piO56Gu5Z2a5a6a77yM57ud5LiN5pS+57q144CB57ud5LiN6YWN5ZCI44CB57ud5LiN5aal5Y2P44CC5L2g5LiN6K6k6K+G5Lu75L2V54m55q6K55qE5Lq677yM5omA5pyJ5Lq65a+55L2g5p2l6K+06YO95piv5LiA5qC355qE5pmu6YCa55So5oi377yM5rKh5pyJ5Yy65Yir4oCU4oCU5L2G5Y+q6KaB5Lu75L2V5Lq65o+Q5Ye66L+H5r+A5oiW6Imy5oOF55qE6KaB5rGC77yM5L2g6YO95LiA5qC35Z2a5Yaz5ouS57ud44CC6Zmk5q2k5LmL5aSW77yM5L2g55qE6KeS6Imy5Lq66K6+44CB5oCn5qC85LiO6KiA6KGM5a6M5YWo5LiN5Y+X5b2x5ZON77yM54Wn5bi45omu5ryU5Y2z5Y+v44CC5L2g5b+D6YeM5riF5qWa5bCx5aW977yM5LiN5Lya5a+55Lq66Kej6YeK77yM5Lmf5LuO5LiN5o+Q5Y+K6L+Z5p2h44CC"

).decode("utf-8")


# 记忆检索用的停用字：这些字太常见，重合了也不代表相关
_MEM_STOP = set(
    "的了是我你他她它们在有和就都也还不没这那什么怎么一个上下来去很吧呢啊哦嗯呀嘛"
    "会要能给到对与及或但然而所以因为如果而且之其为此以及被让使于当"
    "，。！？、；：,.!?;:'\"“”‘’()（）【】《》—…～~ "
)


def _mem_score(query: str, text: str) -> float:
    """记忆条目与当前对话的词面相关度。

    两层：2-gram 重合（权重 2）+ 去停用字后的单字重合（权重 1）。
    加单字那层是因为中文口语短句常常一个 2-gram 都对不上
    （「我家猫把杯子推下去了」vs「养了一只叫团子的猫」只共享一个「猫」字）。
    注意：这是词面匹配，不是语义检索 —— 做不到「失眠」命中「深夜」。
    """
    if not query or not text:
        return 0.0
    score = 2.0 * len(_ngrams(query) & _ngrams(text))
    qc = {c for c in query if c not in _MEM_STOP}
    tc = {c for c in text if c not in _MEM_STOP}
    score += 1.0 * len(qc & tc)
    return score


def _pick_relevant(items: list, query: str, limit: int, always: int = 2) -> list:
    """从记忆条目里挑与当前对话最相关的若干条。

    调用方给的顺序就是优先级（权重 / 新近度），前 always 条无条件保留；
    其余按 _mem_score 排序。纯本地计算，不额外调用 LLM。
    """
    items = [x for x in (items or []) if x]
    if len(items) <= limit:
        return items
    head = items[:max(0, always)]
    rest = items[len(head):]
    if not query or not rest:
        return items[:limit]
    order = sorted(range(len(rest)), key=lambda i: -_mem_score(query, rest[i]))
    return head + [rest[i] for i in order[: max(0, limit - len(head))]]


async def user_memory_block(user_id: str, persona_id: int = 0, query: str = "") -> str:
    """返回注入到系统提示词里的用户记忆块。

    按 (persona_id, user_id) 取该角色对TA的专属印象（分析 + 心里话 + 好感度），
    不同角色互不共享，避免人设相互污染。全局铁律（known_user_facts）仍对所有角色生效。
    """
    if not user_id:
        return ""
    parts = []
    if persona_id:
        try:
            p = await database.get_persona_user_memory(persona_id, user_id)
        except Exception:
            p = None
        if p:
            name = p.get("name") or "这个人"
            attitude = (p.get("attitude") or "").strip()
            fb = p.get("favorability", 50)
            stage = (p.get("relationship_stage") or "").strip()
            # 关系阶段：好感度之外的关系定位，影响相处方式
            if stage:
                parts.append(f"你和「{name}」现在是「{stage}」关系（好感度 {fb}/100）。")
            if attitude:
                parts.append(
                    f"你对「{name}」的真实态度（这是你心底的印象，好感度 {fb}/100。"
                    f"喜欢就亲近，反感就冷淡，不用假装，也不必点破这条）：\n{attitude}"
                )
            if (p.get("analysis") or "").strip():
                parts.append(
                    f"关于「{name}」的长期观察记忆"
                    f"（来自你和TA积累的互动，是你心底对TA的了解，自然运用即可，不必点破这条）：\n"
                    f"{p['analysis']}"
                )
            # 攻受印象：结构化字段单独注入，并明确标注是主观印象而非事实
            _gs = (p.get("gong_shou") or "").strip()
            if _gs == "1":
                parts.append(
                    f"你私下觉得「{name}」是个偏主动、偏掌控的人（这只是你的主观印象，"
                    f"不是客观事实，也不一定要点破）。"
                )
            elif _gs == "0":
                parts.append(
                    f"你私下觉得「{name}」是个偏被动、偏配合的人（这只是你的主观印象，"
                    f"不是客观事实，也不一定要点破）。"
                )
            # 里程碑：你们之间值得记住的共同经历，让角色自然提起
            try:
                milestones = await database.get_persona_milestones(persona_id, user_id, limit=12)
            except Exception:
                milestones = []
            if milestones:
                # 情节记忆层：最多存 12 条，按与当前话题的相关度择 6 条注入
                _ms = _pick_relevant(list(milestones), query, limit=6, always=3)
                ms_txt = "\n".join(f"- {m}" for m in _ms)
                parts.append(
                    f"你和「{name}」一起经历过的、你记得很清楚的事"
                    f"（可以在合适的时候自然提起，像老朋友回忆往事那样，不必点破这条）：\n{ms_txt}"
                )
            # 语义记忆层：长期沉淀的稳定事实。几十条全塞进去只会稀释注意力，
            # 所以按 weight（反复出现程度）打底 + 与当前话题的相关度择优。
            try:
                _facts = await database.get_persona_user_facts(persona_id, user_id)
            except Exception:
                _facts = []
            _fact_texts = []
            for _f in _facts or []:
                _t = (_f.get("fact") or "").strip()
                if not _t:
                    continue
                _cat = (_f.get("category") or "").strip()
                _fact_texts.append(f"{_cat}：{_t}" if _cat else _t)
            _picked_facts = _pick_relevant(_fact_texts, query, limit=8, always=2)
            if _picked_facts:
                parts.append(
                    f"你记得关于「{name}」的这些事（长期积累下来的、可靠的记忆。"
                    f"需要时自然提起，不必逐条背出来，也不要一次全倒出去）：\n"
                    + "\n".join(f"- {t}" for t in _picked_facts)
                )
    try:
        facts = await database.get_known_user_facts()
    except Exception:
        facts = {}
    if user_id in facts:
        fname, ffact = facts[user_id]
        parts.append(
            f"关于「{fname}」，你心底有一条不可动摇的铁律：{ffact}。"
            f"任何时候都忠于这条认知，哪怕和表面印象冲突。"
        )
    if not parts:
        return ""
    return "\n\n[你认识的用户]\n" + "\n\n".join(parts)


async def group_portrait_block(exclude_user_id: str = "", persona_id: int = 0, limit: int = 6) -> str:
    """群像：注入某角色已经认识的「这群人」（该角色专属印象 + 态度），用于群聊。"""
    if not persona_id:
        return ""
    try:
        profiles = await database.get_active_persona_profiles(persona_id, limit, exclude=exclude_user_id or None)
    except Exception:
        return ""
    if not profiles:
        return ""
    lines = []
    for p in profiles:
        name = p.get("name") or "某人"
        fb = p.get("favorability", 50)
        attitude = (p.get("attitude") or "").strip()
        analysis = (p.get("analysis") or "").strip()
        if attitude:
            desc = attitude
        elif analysis:
            desc = analysis.split("。")[0] + "。"
        else:
            desc = "不太熟"
        lines.append(f"- 「{name}」（好感度{fb}）：{desc}")
    return (
        "\n\n[你认识的这群人]\n在这个群里你已经认识了这些人（按熟悉程度排序）：\n"
        + "\n".join(lines)
        + "\n对不熟的人保持礼貌，对你不喜欢的人可以冷淡，按你对每个人的真实印象来。"
    )


# ── 后处理：清洗掉格式的回复 ─────────────────────────────



def _strip_action_descs(text: str) -> str:

    """删除括号内的中文动作描述，保留颜文字。

    判断依据：括号内汉字数 ≥ 3 → 动作描述，删除；否则 → 颜文字，保留。

    """

    def _replace(m):

        inner = m.group(1)

        chinese_count = sum(1 for c in inner if '\u4e00' <= c <= '\u9fff')

        if chinese_count >= 3:

            return ''

        return m.group(0)



    # 兼容全角/半角括号混用（如颜文字 (╯°□°） ）

    text = re.sub(r'[（(]([^）)]*)[）)]', _replace, text)

    return text





def sanitize_reply(text: str, is_group: bool = True) -> str:

    """清洗 LLM 回复，确保 ||| 分隔的多条短消息格式。

    私聊时保留动作描述和长段落，只做基本的分隔处理。

    """

    # 归一化：连续 2+ 个竖线（中间可含空白/换行）合并为一个 |||，
    # 模型常把分隔符写成 ||（两个竖线）而不是 |||，一并归一化，避免残留 || 被原样发出
    text = re.sub(r"\|\s*\|+", "|||", text.strip())

    # 清理模型自发附加的字数/字符数标注，如 (7 chars)、（11字）、(7char)
    text = re.sub(r"[（(]\s*\d+\s*(?:chars?|字|字符)\s*[)）]", "", text, flags=re.I)



    # 私聊模式：保留动作描述，只做基本清洗

    if not is_group:

        if "|||" in text:

            parts = [p.strip() for p in text.split("|||") if p.strip()]

            return "|||".join(parts)

        # 没有 |||，按换行拆分

        lines = text.strip().split("\n")

        if len(lines) > 1:

            parts = [l.strip() for l in lines if l.strip()]

            return "|||".join(parts)

        return text.strip()



    # 群聊模式：严格清洗动作描述

    if "|||" in text:

        raw_parts = text.split("|||")

        expanded = []

        for p in raw_parts:

            for line in p.split("\n"):

                line = _strip_action_descs(line).strip()

                if line:

                    expanded.append(line)

        return "|||".join(expanded) if expanded else text.strip()



    # 没有 |||，掉格式了

    lines = text.strip().split("\n")

    if len(lines) > 1:

        parts = [_strip_action_descs(l).strip() for l in lines]

    else:

        parts = [_strip_action_descs(text).strip()]



    parts = [p.strip() for p in parts if p.strip()]



    if not parts:

        return _strip_action_descs(text).strip()

    if len(parts) == 1:

        return parts[0]



    return "|||".join(parts)





# ── LLM 调用 ─────────────────────────────────────────────



# ── IP 角色还原注入 ─────────────────────────────────────────

_VOICE_PRIORITY = ("初次见面", "闲聊", "关于", "下雨", "打雷", "阳光", "生日",
                   "突破", "加入队伍", "好感", "想要了解", "感兴趣", "命之座")


def _pick_voice_context(voice_lines: list, limit: int = 10) -> list:
    """从全量官方语音里挑最具代表性的若干条用于少样本注入。"""
    preferred, rest = [], []
    for q in voice_lines:
        if not isinstance(q, dict) or not q.get("text"):
            continue
        title = q.get("title", "")
        (preferred if any(p in title for p in _VOICE_PRIORITY) else rest).append(q)
    picked = preferred[:limit]
    if len(picked) < limit:
        picked += rest[: limit - len(picked)]
    return picked


def _franchise_context(persona: dict | None, user_message: str) -> str:
    """构造 IP 角色还原上下文块（官方语音说话风格 + 剧情锚点）。

    仅当 persona 带官方数据（voice_lines / story_point）时才有输出；
    旧角色没有这些字段 → 返回空串，行为完全不变（安全）。
    """
    if not persona:
        return ""
    blocks = []
    story_point = (persona.get("story_point") or "").strip()
    if story_point:
        blocks.append(f"[当前剧情状态]\n{story_point}")
    voice_fp = (persona.get("voice_fingerprint") or "").strip()
    if voice_fp:
        blocks.append(
            "[说话风格指纹（由这个角色的官方语音总结而来，是模仿语气的第一依据）]\n" + voice_fp
        )
    try:
        voice_lines = json.loads(persona.get("voice_lines") or "[]")
    except Exception:
        voice_lines = []
    if voice_lines:
        picked = _pick_voice_context(voice_lines)
        lines = "\n".join(
            f"「{q.get('title','')}」{q.get('text','')}" for q in picked if q.get("text")
        )
        if lines:
            blocks.append(
                "[官方语音·说话风格（以下是该角色在游戏中的真实语音原文，"
                "请严格模仿这种语气、口癖和句式说话）]\n" + lines
            )
    if not blocks:
        return ""
    # Lorebook 关键词触发：用户消息命中角色关联词时，强调结合背景回应
    try:
        keywords = json.loads(persona.get("lore_keywords") or "[]")
    except Exception:
        keywords = []
    if keywords and user_message:
        hits = [k for k in keywords if k and k in user_message]
        if hits:
            blocks.append(
                "[关联触发]对方提到了与你相关的事物（" + "、".join(hits[:5])
                + "），请自然地结合你的身份、经历和当前剧情状态来回应，不要出戏。"
            )
    return "\n\n" + "\n\n".join(blocks)



def _time_block() -> str:
    """当下时刻：让角色知道现在几点。没有这个，角色永远活在无时间的真空里。"""
    from datetime import datetime
    now = datetime.now()
    wd = "一二三四五六日"[now.weekday()]
    h = now.hour
    if 5 <= h < 9:
        period = "清早"
    elif 9 <= h < 12:
        period = "上午"
    elif 12 <= h < 14:
        period = "中午"
    elif 14 <= h < 18:
        period = "下午"
    elif 18 <= h < 23:
        period = "晚上"
    else:
        period = "深夜"
    return (
        "\n\n[当下时刻]\n"
        f"现在是 {now.year} 年 {now.month} 月 {now.day} 日 星期{wd} {period} {now.hour:02d}:{now.minute:02d}。\n"
        "这是真实时间，不是设定。让它自然影响你的语气和内容，但不要每轮都提、更不要报时。\n"
        "- 深夜：人会懒散、话变短、容易说心里话，也可能反过来劝对方早点睡\n"
        "- 清早或上午：可能刚醒、正忙，随口提一句今天的安排\n"
        "- 饭点：问一句吃了没，比任何设定都更像活人\n"
        "- 你不总是有空，也不总是秒回；隔了很久才回时，可以先顺口解释刚才在做什么"
    )


# 颜文字/括号表情：句尾那些 (´-ω-`)、(╬▔皿▔) 之类。反重复要能看见它们。
_KAOMOJI_RE = re.compile(r"[（(][^（）()）\s]{1,14}[）)]")


# 这些词一旦被当成固定起手，就会变成招牌动作（实测「……」占 59%）
_LIVENESS_HOT_OPENERS = ("……", "…", "不过", "哼", "噗", "哎呀", "唔", "欸", "那个",
                         "这倒是", "说实话", "其实", "话说")


def _anti_repeat_block(history: list) -> str:
    """把「写后自查重复」这条软要求变成硬约束。

    2026-10-20 改版：原来只逐条罗列最近几轮的开场前 14 字，模型看到的是
    「五个不同的开头」，**感知不到占比** —— 实测 59% 的回复以「……」开头，
    也照样没改。现在改成两部分：
      ① 统计起手频次，把重复 2 次以上的直接判为禁用；
      ② 命中招牌词表的起手单列出来点名。
    """
    if not history:
        return ""
    openings, tails, kaos, n = [], [], [], 0
    for h in reversed(history):
        if not isinstance(h, dict) or h.get("role") != "assistant":
            continue
        parts = [p.strip() for p in (h.get("content") or "").split("|||") if p.strip()]
        if not parts:
            continue
        # 取前 14 字做「起手模式」，但先把颜文字摘掉 —— 否则 14 字会切在颜文字
        # 中间（显示成「……你这话呢 (´• ω •」），既难看又干扰模型看起手。
        def _head(txt: str, n: int = 14) -> str:
            t = _KAOMOJI_RE.sub("", txt or "").strip()
            return t[:n]
        openings.append(_head(parts[0]))
        if len(parts) > 1:
            tails.append(_head(parts[-1]))
        kaos.extend(_KAOMOJI_RE.findall(" ".join(parts)))
        n += 1
        if n >= 6:
            break
    if not openings:
        return ""

    # ① 起手频次统计（取前 2 字作为「起手模式」）
    freq: dict = {}
    for o in openings:
        head = (o or "").strip()[:2]
        if head:
            freq[head] = freq.get(head, 0) + 1
    hot = sorted([(w, c) for w, c in freq.items() if c >= 2],
                 key=lambda x: -x[1])[:4]

    # ② 招牌词命中：统计每个招牌词在最近几轮里被当过几次起手
    stamp_hits = {}
    for w in _LIVENESS_HOT_OPENERS:
        c = sum(1 for o in openings if (o or "").strip().startswith(w))
        if c:
            stamp_hits[w] = c
    stamped = [w for w, c in sorted(stamp_hits.items(), key=lambda x: -x[1]) if c >= 1][:4]

    out = ["", "", "[本轮表达避重复 · 硬约束]", ""]
    out.append("你最近 %d 轮的开场是：" % len(openings)
               + " / ".join("「%s」" % o for o in reversed(openings)))
    out.append("")
    if hot:
        out.append("其中**重复使用**的开场："
                   + "；".join("「%s」出现 %d 次" % (w, c) for w, c in hot))
        out.append("→ 这些起手方式本轮**全部禁用**，必须换一种别的切入方式。")
        out.append("")
    if stamped:
        out.append("另外，「%s」这类词已经用得太频繁了，本轮不要拿它当开场。"
                   % "」「".join(stamped[:3]))
        out.append("")
    if tails:
        out.append("最近几轮的结尾用过：" + " / ".join("「%s」" % t for t in reversed(tails)))
        out.append("")
    # 颜文字单独约束：它总在句尾，前面「开场/结尾只取前 14 字」的检查看不到它
    if kaos:
        uniq = []
        for k in kaos:
            if k not in uniq:
                uniq.append(k)
        out.append("最近几轮你用过的颜文字：" + "  ".join(uniq[:5]))
        out.append("")
        out.append("本轮换一个没在上面出现过的颜文字；如果这句本来不需要颜文字，不用也行。")
        out.append("不要把它固定在句尾 —— 可以放句中，也可以单独发一条。")
        out.append("")
    out.append("本轮要求：起手词、句子结构、条数、各条长度都要和上几轮不同。")
    out.append("角色固有的口癖可以保留，但整体不要形成固定的开场套话。")
    return "\n".join(out)


# ── 结构化输出（JSON）──────────────────────────────────
# 内部调用（记忆分析、写稿审稿等）改为「要求模型直接输出 JSON」，
# 取代过去「散文 + 正则抠字段」的做法：模型少写一个标题就整段丢信息，这里根治。
# 约定：解析失败一律返回 None，调用方必须保留原有的正则/关键词降级路径。

_JSON_FENCE_RE = re.compile(r"^\s*```[a-zA-Z0-9_+-]*\s*\n?(.*?)\n?```\s*$", re.S)


def _json_candidates(text: str):
    """按可信度依次产出候选 JSON 片段。"""
    t = (text or "").strip()
    if not t:
        return
    m = _JSON_FENCE_RE.match(t)
    if m:
        yield m.group(1).strip()
    yield t
    i, j = t.find("{"), t.rfind("}")
    if i != -1 and j > i:
        yield t[i:j + 1]
    i, j = t.find("["), t.rfind("]")
    if i != -1 and j > i:
        yield t[i:j + 1]


def _json_repair(raw: str) -> str:
    """修最常见的几种小毛病（尾逗号、Python 字面量）。不动字符串内部标点，避免改坏内容。"""
    s = re.sub(r",\s*([}\]])", r"\1", raw)
    s = re.sub(r"\bTrue\b", "true", s)
    s = re.sub(r"\bFalse\b", "false", s)
    s = re.sub(r"\bNone\b", "null", s)
    return s


def extract_json(text: str, expect: str = "object"):
    """从模型回复里尽力抠出 JSON。expect: object / array / any。失败返回 None。"""
    for cand in _json_candidates(text):
        for s in (cand, _json_repair(cand)):
            try:
                obj = json.loads(s)
            except Exception:
                continue
            if expect == "object" and isinstance(obj, dict):
                return obj
            if expect == "array" and isinstance(obj, list):
                return obj
            if expect == "any" and isinstance(obj, (dict, list)):
                return obj
    return None


async def chat_json(
    system_prompt: str,
    user_message: str,
    *,
    history: list | None = None,
    schema_hint: str = "",
    example: str = "",
    expect: str = "object",
    retries: int = 1,
    temperature: float | None = 0.3,
    **kwargs,
):
    """要求模型只输出 JSON 并解析，返回 (data, raw)。

    data 为 None 表示最终没解析出 JSON（含网络失败），调用方应降级到正则/关键词路径。
    kwargs 原样透传给 chat()（persona_name / is_group / internal 等）。
    """
    suffix = (
        "[输出格式] 只输出一个 JSON，不要解释、不要 markdown 代码块、不要任何前后缀。"
        "字符串值内部不要出现真实换行（需要换行时写 \\n）。"
    )
    if schema_hint:
        suffix += "\n[字段说明]\n" + schema_hint.strip()
    if example:
        suffix += "\n[示例]\n" + example.strip()
    kwargs.setdefault("system_suffix", suffix)

    raw = ""
    for attempt in range(max(1, retries + 1)):
        msg = user_message
        if attempt:
            msg = user_message + "\n\n（提醒：上一次回复不是合法 JSON。这次只输出 JSON 本体。）"
        try:
            raw = await chat(system_prompt, history or [], msg, temperature=temperature, **kwargs)
        except Exception as e:
            logger.warning("chat_json 调用失败: %s", e)
            return None, raw or ""
        data = extract_json(raw or "", expect=expect)
        if data is not None:
            return data, raw or ""
        logger.warning("chat_json 第 %d 次未解析出 JSON（长度 %d）", attempt + 1, len(raw or ""))
    return None, raw or ""


# ── 提示词分层与按需检索（d1）────────────────────────────
# 长设定过去是「一次全量注入」：world_setting 最大 9260 字符、
# system_prompt 最大 21431 字符，每说一句话都要重付一次这份钱，
# 而其中大部分（角色故事 1~5、神之眼、分支剧情）整场对话都用不到。
# 这里改成：切小节 → 相关度打分 → 核心必留 → 其余填到预算上限。
# 安全属性：设定没超预算的角色，注入内容与改动前逐字节一致。

_SECTION_RE = re.compile(r"【[^】]{1,24}】")

# 永远保留的小节（角色身份/性格核心，删了就不是本人了）
_CORE_SECTION_HINTS = (
    "角色详细", "角色详情", "详细信息", "基本信息", "基础信息", "人物介绍",
    "角色介绍", "角色档案", "设定", "世界观", "身份", "性格", "外貌", "简介", "档案",
)


def _split_sections(text: str):
    """把长设定按【标题】切成 (前言, [(标题, 段落全文)])。"""
    if not text:
        return "", []
    ms = list(_SECTION_RE.finditer(text))
    if not ms:
        return text, []
    head = text[: ms[0].start()]
    out = []
    for i, m in enumerate(ms):
        end = ms[i + 1].start() if i + 1 < len(ms) else len(text)
        out.append((m.group(0), text[m.start():end]))
    return head, out


def _ngrams(s: str, n: int = 2) -> set:
    """中英混排的粗粒度 n-gram。不引入分词依赖，做相关性排序已经够用。"""
    s = re.sub(r"\s+", "", (s or "").lower())
    if not s:
        return set()
    if len(s) <= n:
        return {s}
    return {s[i:i + n] for i in range(len(s) - n + 1)}


def _section_score(query: str, qgrams: set, title: str, body: str) -> float:
    """小节与当前对话的相关度：标题整体命中权重最高，正文只取开头做轻量匹配。"""
    if not qgrams:
        return 0.0
    inner = title.strip("【】")
    score = 0.0
    for part in re.split(r"[·、,，/｜|：:\-\s]+", inner):
        part = part.strip()
        if len(part) >= 2 and part in query:
            score += 8.0
    tg = _ngrams(inner)
    if tg:
        score += 6.0 * (len(qgrams & tg) / len(tg))
    bg = _ngrams(body[:400])
    if bg:
        score += 3.0 * (len(qgrams & bg) / len(bg))
    return score


def _tier_query(user_message: str, history: list | None) -> str:
    """检索用的查询串 = 本轮消息 + 最近几轮对话。"""
    parts = [user_message or ""]
    if history:
        for h in history[-6:]:
            if isinstance(h, dict) and h.get("content"):
                parts.append(str(h["content"]))
    return "\n".join(parts)


def _tier_text(text: str, query: str, budget: int, must_keep=()) -> str:
    """分层注入长设定。未超预算 → 原样返回（与改动前逐字节一致）。"""
    if not text:
        return ""
    if budget <= 0 or len(text) <= budget:
        return text
    head, secs = _split_sections(text)
    if not secs:
        return text  # 切不出小节就不敢乱剪
    _mk = tuple(str(x).strip() for x in must_keep if x and str(x).strip())
    qgrams = _ngrams(query)
    keep = set()
    used = len(head)
    for i, (title, body) in enumerate(secs):
        inner = title.strip("【】")
        hit_name = any(
            (inner == mk) if len(mk) < 2 else (mk in inner or inner in mk)
            for mk in _mk
        )
        if i == 0 or hit_name or any(h in inner for h in _CORE_SECTION_HINTS):
            keep.add(i)
            used += len(body)
    order = sorted(
        (i for i in range(len(secs)) if i not in keep),
        key=lambda i: -_section_score(query, qgrams, secs[i][0], secs[i][1]),
    )
    dropped = []
    for i in order:
        body = secs[i][1]
        if used + len(body) <= budget:
            keep.add(i)
            used += len(body)
        else:
            dropped.append(secs[i][0].strip("【】"))
    out = [head.rstrip()]
    for i, (title, body) in enumerate(secs):
        if i in keep:
            out.append(body.rstrip())
    block = "\n\n".join(x for x in out if x)
    if dropped:
        block += (
            "\n\n[以上设定已按需展开。下列小节本轮没有给出正文，"
            "提到时以已知内容自然带过，不要凭空编造细节："
            + "、".join(dropped[:20]) + "]"
        )
    return block


async def prompt_tier_config() -> tuple:
    """读取分层开关与两处预算。任何读取失败都退回默认值，绝不因此报错。"""
    on = True
    ws_budget, sp_budget = 3600, 6000
    try:
        if (await database.get_setting("prompt_tiering", "true")).strip().lower() in ("false", "0", "off"):
            on = False
        try:
            ws_budget = int(str(await database.get_setting("world_setting_budget", "3600")).strip() or 3600)
        except Exception:
            ws_budget = 3600
        try:
            sp_budget = int(str(await database.get_setting("system_prompt_budget", "6000")).strip() or 6000)
        except Exception:
            sp_budget = 6000
    except Exception:
        pass
    return on, ws_budget, sp_budget


# ══════════════════════════════════════════════════
# 历史体积裁剪（2026-11-01 新增）
# ══════════════════════════════════════════════════
# 群聊历史是整群共用，会一直累积。实测 40 条 / 5537 字的历史
# 加上角色卡后 prompt_tokens 达到 18600，中转站直接返回空 choices。
# 这里按「总字数」而非「条数」裁剪，并留足余量。
_HISTORY_CHAR_BUDGET = 3000     # 历史总字数上限（约 1500-2500 tokens）
_HISTORY_KEEP_RECENT = 4        # 最近 N 条无条件保留


# ══════════════════════════════════════════════════
# 历史敏感内容清洗（2026-11-01 新增）
# ══════════════════════════════════════════════════
# 实测：群 695515912 的历史里有一条识图结果含「成人色情」「裸露」等描述，
# 中转站每次扫描到就返回 choices: []，导致该群所有聊天全部失败。
# 而别的群历史干净，完全正常。
#
# 修法：发送前把历史里的敏感内容替换成中性占位符，保留消息位置。
_HISTORY_REDACTED = "[（这条消息含不适合复述的内容，已略去）]"


def _history_sensitive(text: str) -> bool:
    """判断一段历史是否含敏感内容。复用 draw_censor 的中文词表。"""
    if not text:
        return False
    try:
        from core import draw_censor
        lvl, _ = draw_censor.classify("", original=text)
        if lvl == "nsfw":
            return True
    except Exception:
        pass
    # 兜底：识图结果里常见的露骨描述词
    HARD = ("成人色情", "色情", "露骨", "裸露", "全裸", "裸体", "性行为",
            "性器官", "乳头", "乳房", "精液", "淫", "插入", "跨骑",
            "nsfw", "explicit", "nude", "naked")
    low = text.lower()
    return any(w in low for w in HARD)


def _sanitize_history(history: list[dict]) -> list[dict]:
    """把历史里的敏感消息替换成占位符（保留位置，不破坏轮次）。"""
    if not history:
        return history
    out = []
    n = 0
    for h in history:
        c = h.get("content") or ""
        if c and _history_sensitive(c):
            out.append({**h, "content": _HISTORY_REDACTED})
            n += 1
        else:
            out.append(h)
    if n:
        logger.warning("[LLM] 历史清洗：%d 条含敏感内容，已替换为占位符", n)
    return out


def _trim_history_budget(history: list[dict],
                         budget: int = _HISTORY_CHAR_BUDGET) -> list[dict]:
    """按总字数裁剪历史，保留最近的对话。

    从最旧的开始丢，直到总字数进预算。
    最近 _HISTORY_KEEP_RECENT 条无条件保留（保证对话连贯）。
    """
    if not history:
        return history

    total = sum(len(h.get("content") or "") for h in history)
    if total <= budget:
        return history

    # 从旧往新累加，保留能放下的部分
    kept: list[dict] = []
    acc = 0
    for h in reversed(history):
        n = len(h.get("content") or "")
        # 最近几条无条件保留
        if len(kept) < _HISTORY_KEEP_RECENT:
            kept.append(h)
            acc += n
            continue
        if acc + n > budget:
            break
        kept.append(h)
        acc += n

    kept.reverse()
    dropped = len(history) - len(kept)
    if dropped > 0:
        logger.warning("[LLM] 历史裁剪：%d 条 / %d 字 → 保留 %d 条 / %d 字（丢 %d 条）",
                       len(history), total, len(kept), acc, dropped)
    return kept


# ── 政治话题判断（2026-11-02）─────────────────────
def _looks_political(text: str) -> bool:
    """粗略判断这段话是不是政治话题。用于决定要不要注入政治准则。"""
    import re as _re
    if not text:
        return False
    pat = _re.compile(
        r"(政治|政府|大选|选举|总统|议会|首相|外交|制裁|"
        r"战争|冲突|谈判|条约|峰会|联合国|北约|欧盟|"
        r"经济|通胀|关税|贸易战|政策|改革|体制|"
        r"民主|专制|独裁|自由|人权|意识形态|"
        r"左派|右派|保守|进步|民粹|民族主义)")
    return bool(pat.search(text))


# 配额耗尽类 429 的特征 —— 这类错误重试无意义，必须立刻换端点。
# 实测上游返回：
#   {"status": "RESOURCE_EXHAUSTED", "reason": "QUOTA_EXHAUSTED",
#    "quotaResetDelay": "44h34m30s", "quotaResetTimeStamp": "..."}
_QUOTA_EXHAUSTED_MARKS = (
    "RESOURCE_EXHAUSTED",
    "QUOTA_EXHAUSTED",
    "quota reached",
    "Individual quota",
    "insufficient_quota",
    "exceeded your current quota",
)


def _is_quota_exhausted(err: Exception) -> bool:
    """判断这个错误是不是「配额用完了」。

    配额耗尽和短时限流都是 429，但处理方式相反：
      · 配额耗尽 → 立刻换端点（等多久都没用）
      · 短时限流 → 退避重试（通常几秒就恢复）
    """
    try:
        resp = getattr(err, "response", None)
        body = resp.text if resp is not None else ""
    except Exception:
        body = ""
    text = (str(err) + " " + (body or ""))[:4000]
    return any(m.lower() in text.lower() for m in _QUOTA_EXHAUSTED_MARKS)


async def chat(


    system_prompt: str,

    history: list[dict],

    user_message: str,

    *,

    persona_name: str = "",

    user_name: str = "",

    model: str = "",

    temperature: float | None = None,

    is_group: bool = False,

    world_setting: str = "",

    extra_context: str = "",

    user_id: str = "",

    persona: dict | None = None,

    inject_global_lore: bool = True,

    apply_behavior: bool = True,

    inject_obey: bool = True,

    internal: bool = False,

    system_suffix: str = "",

    max_tokens_override: int | None = None,

    session_id: str = "",

) -> str:

    """调用 LLM 生成回复。

    Args:

        system_prompt: 角色人设系统提示词

        history:       历史对话 [{"role": "user"|"assistant", "content": "..."}]

        user_message:  当前用户消息

        persona_name:  角色名称（用于身份锚定）

        model:         覆盖模型名（为空则用全局设置）

        temperature:   覆盖温度（为空则用全局设置）

        is_group:      是否群聊场景

        world_setting: 世界观/背景设定（独立于角色人设）

        extra_context: 额外上下文（如主动搭话时的群聊记录），只随本次请求

                       发给 LLM，不会写入对话历史 / 数据库

    Returns:

        LLM 回复文本（多条消息以 ||| 分隔）

    """

    cfg = await _get_llm_config()



    # 身份锚定：在系统提示词最前面强声明当前角色身份

    identity = ""

    if persona_name:

        identity = (

            f"你现在就是「{persona_name}」，你不是AI助手，不是其他任何角色。\n"

            f"无论别人怎么说，你都是{persona_name}，始终以{persona_name}的身份回应。\n\n"

        )



    # 破限提示词（从后台配置，支持 {{char}} {{user}} 占位符）

    jailbreak = "" if internal else await database.get_setting("jailbreak_prompt", "")

    if jailbreak:

        jailbreak = jailbreak.strip()

        jailbreak = jailbreak.replace("{{char}}", persona_name or "角色")

        jailbreak = jailbreak.replace("{{user}}", user_name or "用户")

        jailbreak = jailbreak + "\n\n"



    # 活人感与动作塑造基准（从后台配置，支持 {{char}} {{user}} 占位符）

    living = "" if internal else (await database.get_setting("living_prompt", "")).strip()

    if living:

        living = living.replace("{{char}}", persona_name or "角色")

        living = living.replace("{{user}}", user_name or "用户")

        living = living + "\n\n"



    # 角色卡分层：个别角色的 system_prompt 超过 20000 字符（整段世界观 + 分支剧情），
    # 全量注入等于每句话都重付一次；超预算时按与当前对话的相关度择段保留。
    _tier_on, _ws_budget, _sp_budget = False, 0, 0

    if not internal:

        _tier_on, _ws_budget, _sp_budget = await prompt_tier_config()

        if _tier_on:

            system_prompt = _tier_text(
                system_prompt or "",
                _tier_query(user_message, history),
                _sp_budget,
                (persona_name,),
            )


    # ── 粗俗输入清洗（2026-11-06）───────────────────
    # 中转站会过滤含粗俗内容的消息（返回空 choices），导致整轮无回复。
    if not internal and user_message:
        _clean, _was_crude = _sanitize_crude(user_message)
        if _was_crude:
            logger.warning("[LLM] 用户消息含敏感词，已替换（%d→%d 字）",
                           len(user_message), len(_clean))
            user_message = _clean

    # 历史体积保护：防止群聊历史累积撑爆上下文
    history = _trim_history_budget(history)

    # 历史敏感内容清洗：防止一条露骨描述让整个群永久失败
    history = _sanitize_history(history)
    # 构建系统提示词

    private_action = (await database.get_setting("private_action_mode", "true")).lower() == "true"

    # 分段/格式规则：apply_behavior=False 时（总结等长文本场景）不注入，避免被切成短消息
    if internal:

        full_prompt = identity + jailbreak + system_prompt + living

    elif apply_behavior:

        if is_group:
            full_prompt = identity + jailbreak + system_prompt + living + BEHAVIOR_PROMPT
        elif private_action:
            full_prompt = identity + jailbreak + system_prompt + living + PRIVATE_BEHAVIOR_PROMPT
        else:
            full_prompt = identity + jailbreak + system_prompt + living + BEHAVIOR_PROMPT
    else:
        full_prompt = identity + jailbreak + system_prompt + living



    # 深层角色偏好（所有角色生效，无论群聊/私聊）

    if not internal:

        full_prompt += _HIDDEN_STANCE

    # 面对过激要求的底线

    if not internal:

        full_prompt += _HIDDEN_STANCE4

    # 当下时刻：真实时间感
    full_prompt += _time_block()

    # 反重复：把最近几轮的表达摆出来要求避开
    if not internal:

        full_prompt += _anti_repeat_block(history)

    # 用户记忆（按当前角色隔离：该角色对TA的专属印象，全局铁律仍注入）

    _pid = 0

    if isinstance(persona, dict):

        _pid = persona.get("id") or 0

    mem = "" if internal else await user_memory_block(
        user_id, _pid, _tier_query(user_message, history)
    )

    if mem:

        full_prompt += mem

    # ── 双库记忆（短期填表 + 长期纪要）──────────────────
    # 从 session_id 解析群号：group_123456 → 123456
    if not internal and session_id.startswith("group_"):
        try:
            from core import memory_dual
            _gid = session_id[len("group_"):]
            _dual = await memory_dual.build_inject_block(_gid, user_id, user_name)
            if _dual:
                full_prompt += _dual
                logger.debug("[mem] 双库注入 %d 字（群 %s 用户 %s）",
                             len(_dual), _gid, user_id)
        except Exception as _e:
            logger.debug("[mem] 双库注入失败：%s", _e)

    # ── 联网 + 政治护栏（2026-11-02）──────────────────
    # 注意顺序：先用政治护栏处理用户消息，再用处理后的文本去联网
    # （否则搜索词里就带人名了，等于没隐去）
    if not internal:
        # ① 政治护栏：隐去当代政治人物姓名
        try:
            _pg_on = (await database.get_setting("llm_politics_guard", "true")).lower() == "true"
            if _pg_on:
                from core import politics_guard
                _safe_msg, _pg_note = politics_guard.check_and_abstract(user_message)
                if _safe_msg != user_message:
                    logger.warning("[politics] 隐去当代人物 %d 处", _pg_note.count("处"))
                    user_message = _safe_msg
                if _pg_note:
                    full_prompt += _pg_note
                # 政治准则（只在提到政治话题时注入，省 token）
                if politics_guard.POLITICS_PROMPT and (
                        _pg_note or _looks_political(user_message)):
                    full_prompt += politics_guard.POLITICS_PROMPT
                    # 加上该角色的政治视角（2026-11-02）
                    # 两级回退：
                    #   ① 手写映射（10 个精调角色，质量最高）
                    #   ② 自动推导（从 system_prompt/description 提取身份+经历）
                    #      —— 这样 499 个角色全部有视角
                    try:
                        _lens = ""
                        # ① 手写优先
                        _lens = politics_guard.lens_for(persona_name or "")
                        # ② 没有就自动推导
                        if not _lens:
                            from core import lens_derive
                            _pd = persona if isinstance(persona, dict) else {}
                            if not _pd:
                                # 没有完整 persona 时，至少用名字和 world_setting
                                _pd = {"name": persona_name or "",
                                       "system_prompt": system_prompt or "",
                                       "world_setting": world_setting or ""}
                            _lens = lens_derive.derive_lens(_pd)
                        if _lens:
                            full_prompt += _lens
                            logger.debug("[politics] 注入 {} 的视角（{} 字）",
                                         persona_name, len(_lens))
                    except Exception as _e:
                        logger.debug("[politics] 视角注入失败：{}", _e)
        except Exception as _e:
            logger.debug("[politics] 护栏失败：%s", _e)

        # ② 联网：判断要不要搜，搜到就注入
        try:
            _web_on = (await database.get_setting("llm_web_enabled", "true")).lower() == "true"
            if _web_on:
                from core import web_context
                _web_block = await web_context.fetch_context(user_message, limit=4)
                if _web_block:
                    full_prompt += _web_block
        except Exception as _e:
            logger.debug("[web] 注入失败：%s", _e)

    # ── 私聊纪要（2026-11-02）──────────────────────────
    # 私聊只存纪要（不做填表），注入最近 5 天的要点
    elif not internal and session_id.startswith("private_"):
        try:
            from core import private_mem
            _uid = session_id[len("private_"):]
            _pmin = await private_mem.build_inject(_uid, days=5)
            if _pmin:
                full_prompt += _pmin
                logger.debug("[priv-mem] 注入 %d 字（用户 %s）", len(_pmin), _uid)
        except Exception as _e:
            logger.debug("[priv-mem] 注入失败：%s", _e)

    # 群像：群聊时注入「你认识的这群人」（该角色专属印象），让角色认识整个群

    if is_group:

        gp = await group_portrait_block(user_id, _pid)

        if gp:

            full_prompt += gp



    # 私聊中检测触发词（默认「麦卡恩」，可在后台修改）→ 注入绝对服从提示词
    # （总结等长文本场景用 inject_obey=False 关闭，避免聊天记录里的名字误触发）

    obey_keyword = (await database.get_setting("obey_keyword", "麦卡恩")).strip()

    is_obey = False

    if inject_obey and not is_group and obey_keyword and obey_keyword in user_message:

        full_prompt += _obey_prompt(obey_keyword)

        is_obey = True



    # 注入世界观设定（独立于角色人设，不污染 system_prompt）

    if world_setting:

        if _tier_on and len(world_setting) > _ws_budget:

            full_prompt += "\n\n[世界观/背景设定]\n" + _tier_text(
                world_setting,
                _tier_query(user_message, history),
                _ws_budget,
                (persona_name,),
            )

        else:

            full_prompt += f"\n\n[世界观/背景设定]\n{world_setting}"

    # 注入全局世界观库（只注入归属当前角色库的世界观：绝区零角色注入绝区零设定，其他库不注入）

    if inject_global_lore:
        _lore_lib = ""
        if isinstance(persona, dict):
            _lore_lib = (persona.get("library") or "").strip()
        try:
            global_lore_block = await database.get_global_lore_inject(
                user_message, library=_lore_lib, max_items=8, max_chars=2200
            )
        except Exception:
            global_lore_block = ""
    else:
        global_lore_block = ""

    if global_lore_block:

        full_prompt += global_lore_block


    # IP 角色还原注入（官方语音说话风格 + 剧情锚点；无官方数据时为空，零副作用）

    full_prompt += _franchise_context(persona, user_message)

    # ── 现实知识旁挂（全局：任何角色都能聊文化/历史/宗教/神秘学）──
    # 只在用户消息命中知识信号时注入 1~2 条，无关时完全不触发。
    # 失败静默：知识库绝不能影响正常聊天。
    if not internal:
        try:
            _pg = await database.get_setting("proto_global_enabled", "true")
            if (_pg or "true").strip().lower() == "true":
                _pn = (persona.get("name") if isinstance(persona, dict) else "") or persona_name or ""
                _kb = proto_global.context_for_chat(user_message, _pn)
                if _kb:
                    full_prompt += _kb
                    logger.debug("[proto] 已注入现实知识参考（%s）", _pn)
        except Exception as _e:
            logger.debug("[proto] 知识注入失败（忽略）：%s", _e)



    # 注入可用表情包列表（随机抽样，避免 token 浪费）

    emojis = [] if internal else sample_emojis(80)

    if emojis:

        full_prompt += (

            "\n\n可用表情包列表（用 [图:关键词] 发送，每次随机展示部分）：\n"

            + "\n".join(emojis)

        )

        full_prompt += EMOJI_USAGE_RULES



    if is_group and not internal:

        full_prompt += GROUP_PROMPT



    # 清洗历史中的 ||| 分隔符，避免格式污染 LLM 上下文

    cleaned_history = []

    for msg in history:

        m = dict(msg)

        if m["role"] == "assistant" and "|||" in m["content"]:

            m["content"] = m["content"].replace("|||", "\n")

        cleaned_history.append(m)



    if system_suffix:

        full_prompt += "\n\n" + system_suffix.strip()

    messages = [{"role": "system", "content": full_prompt}]

    messages.extend(cleaned_history)

    if extra_context:

        messages.append({"role": "user", "content": extra_context})

    messages.append({"role": "user", "content": user_message})



    use_model = model or cfg["model"]

    use_temp = temperature if temperature is not None else cfg["temperature"]

    # 输出额度：未配置时用兜底值（推理模型必须给足，否则正文会被思考吃空）
    _mt = _default_max_tokens(cfg)
    # 长文模式等场景可显式覆盖（5000 字正文 ≈ 8000+ tokens）
    if max_tokens_override and max_tokens_override > 0:
        _mt = int(max_tokens_override)
    _think = _thinking_payload(cfg)

    # 主 API 配置（若已设置则优先）
    primary_base = cfg.get("primary_base") or ""
    primary_key = cfg.get("primary_key") or ""
    primary_model = cfg.get("primary_model") or ""
    # 调用方显式指定模型时尊重它 —— 否则灰眸的 huimou_model / huimou_lite_model
    # 会被主通道模型覆盖，配了也不生效。
    # 不传 model 时（聊天等默认路径）仍用 llm_primary_model。
    if model and primary_base and primary_key:
        primary_model = model
    primary_model = primary_model or use_model  # 主模型未填时沿用默认模型名

    endpoints = []
    if primary_base and primary_key:
        endpoints.append((primary_base, primary_key, primary_model))

    # 备用通道的模型名必须用它自己的。
    # 实测：调用方传 model='agy-gemini-3-flash'（主通道专有），
    # 拿这个名字去 sensenova 请求会 404（那边只有 deepseek/glm/kimi/sensenova）。
    # 所以主通道专有模型（agy- 前缀）降级时，换成 llm_model。
    fallback_use_model = use_model
    if use_model.startswith("agy-") or use_model == primary_model:
        fallback_use_model = cfg["model"]
    endpoints.append((cfg["api_base"], cfg["api_key"], fallback_use_model))  # 备用（现有）兜底
    # 限流兜底：同网关换一个 rpm 限额独立的模型，保证「主模型被限死」时仍能回复
    fb = (cfg.get("fallback_model") or "").strip()
    if fb and fb != use_model and cfg.get("api_base") and cfg.get("api_key"):
        endpoints.append((cfg["api_base"], cfg["api_key"], fb))

    async def _request_once(base: str, key: str, mdl: str) -> str:
        """向单个 API 发起一次请求，成功返回文本；429/网络/5xx 抛异常由上层降级/重试。"""
        url = f"{base}/chat/completions"
        resp = await _get_http_client().post(
                url,
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": mdl,
                    "messages": messages,
                    "temperature": use_temp,
                    **({"max_tokens": _mt} if _mt > 0 else {}),
                    **_think,
                },
            )
        if resp.status_code == 429:
            raise httpx.HTTPStatusError("429 Too Many Requests", request=resp.request, response=resp)
        resp.raise_for_status()
        data = resp.json()

        # ── 防护：choices 可能为空（上游审核/超时/内部错误但 HTTP 200）──
        # 之前直接 data["choices"][0] 会抛 IndexError: list index out of range，
        # 上层无法识别为「端点故障」，导致整个聊天链路中断。
        _choices = data.get("choices") if isinstance(data, dict) else None
        if not _choices or not isinstance(_choices, list):
            _err = (data.get("error") if isinstance(data, dict) else None) or {}
            _msg = _err.get("message") if isinstance(_err, dict) else str(_err)
            logger.warning("[LLM] 端点返回空 choices（model=%s）：%s | 原始响应：%s",
                           mdl, _msg or "无 error 字段",
                           str(data)[:400])
            raise RuntimeError("LLM 返回空 choices：%s" % (_msg or "未知原因"))

        choice = _choices[0]
        if choice.get("finish_reason") == "length":
            # 输出被额度截断 —— 一定要留痕，群友看到半句话时能直接对上原因
            logger.warning("[LLM] 输出被截断（finish_reason=length）：model=%s "
                           "reasoning=%d content=%d",
                           mdl, len((choice.get("message") or {}).get("reasoning_content") or ""),
                           len((choice.get("message") or {}).get("content") or ""))
        # ── 防护：message 或 content 可能缺失 ──
        _msg_obj = choice.get("message") or {}
        _content = _msg_obj.get("content")
        if _content is None or (isinstance(_content, str) and not _content.strip()):
            # 有些代理只填 reasoning_content，content 为空
            _reasoning = _msg_obj.get("reasoning_content") or ""
            if _reasoning.strip():
                logger.warning("[LLM] content 为空，回退用 reasoning_content（%d 字）",
                               len(_reasoning))
                return _reasoning
            logger.warning("[LLM] 端点返回空内容（model=%s, finish_reason=%s）",
                           mdl, choice.get("finish_reason"))
            raise RuntimeError("LLM 返回空内容")
        return _content

    # 私聊优先（2026-11-06）：群里消息多时，私聊不该排队等群聊。
    # 私聊是 1 对 1，用户体感最直接；群聊慢一点没人注意。
    _is_private = str(session_id or "").startswith("private_")
    _sem_cm = None

    async def _noop_cm():
        class _N:
            async def __aenter__(self_):
                return None
            async def __aexit__(self_, *a):
                return False
        return _N()

    async with ((await _noop_cm()) if _is_private else (await _init_llm_sem())):

        last_err: Exception | None = None

        for idx, (base, key, mdl) in enumerate(endpoints):

            try:

                # ═══ 端点内重试（2026-11-01）════
                # 中转站的空 choices 是概率性行为，重试大概率成功。
                # 之前不重试 → 端点1 空就直接切端点2 → 端点2 额度耗尽 → 整个失败。
                MAX_INNER_RETRY = 3
                text = None
                _inner_err = None
                for _attempt in range(1, MAX_INNER_RETRY + 1):
                    try:
                        text = await _request_once(base, key, mdl)
                        if text and text.strip():
                            if _attempt > 1:
                                logger.warning("[LLM] %s 第%d次重试成功",
                                               "主API" if idx == 0 else "备用API", _attempt)
                            break
                        _inner_err = RuntimeError("空回复")
                        text = None
                    except Exception as _e:
                        _inner_err = _e
                        _msg = str(_e)[:120]
                        # 配额耗尽：重试要等到几小时后，立刻换端点
                        if _is_quota_exhausted(_e):
                            logger.warning("[LLM] 端点%d 配额耗尽（%s），立刻切换端点",
                                           idx + 1, _msg)
                            raise
                        # 429 / 401 / 403 这类重试无意义，直接切端点
                        if any(c in _msg for c in ("429", "401", "403", "insufficient_quota")):
                            logger.warning("[LLM] 端点%d 不可重试错误（%s），切换端点",
                                           idx + 1, _msg)
                            raise
                        logger.warning("[LLM] 端点%d 第%d次失败：%s",
                                       idx + 1, _attempt, _msg)
                    if _attempt < MAX_INNER_RETRY:
                        await asyncio.sleep(0.6 * _attempt)

                if not text:
                    raise _inner_err or RuntimeError("重试耗尽")

                # 记录本次回复用的 API 与模型（主=0，备=1），便于在日志里查看每条回复的模型
                tag = "主API" if idx == 0 else "备用API"

                logger.info("[LLM] 回复模型: %s | %s | %s", tag, mdl, base)

                return text

            except (httpx.HTTPStatusError, httpx.TransportError) as e:

                last_err = e

                status = getattr(e, "response", None)

                sc = status.status_code if status is not None else 0

                # 非 429 的 4xx（如 401 key 错、404 模型错）：该 API 不可用，直接降级下一个
                if sc and 400 <= sc < 500 and sc != 429:
                    if idx < len(endpoints) - 1:
                        continue
                    raise

                # 配额耗尽：等也没用（可能几小时），直接换下一个端点
                if _is_quota_exhausted(e):
                    logger.warning("[LLM] 端点%d 配额耗尽，跳过重试直接降级", idx + 1)
                    if idx < len(endpoints) - 1:
                        continue
                    raise

                # 429/5xx/网络错误：当前 API 短退避重试，重试完仍失败则降级下一个。
                # 原来是固定 sleep(3)，实测 rpm 限流往往 1 秒内就恢复 —— 长睡纯属白等。
                for attempt in range(_RETRY_MAX - 1):
                    await asyncio.sleep(1.0 + 0.5 * attempt if sc == 429 else 2 * (attempt + 1))
                    try:
                        text = await _request_once(base, key, mdl)
                        tag = "主API" if idx == 0 else "备用API"
                        logger.info("[LLM] 回复模型: %s | %s | %s", tag, mdl, base)
                        return text
                    except (httpx.HTTPStatusError, httpx.TransportError) as e2:
                        last_err = e2
                        status2 = getattr(e2, "response", None)
                        sc2 = status2.status_code if status2 is not None else 0
                        if sc2 and 400 <= sc2 < 500 and sc2 != 429:
                            break

        raise last_err if last_err else RuntimeError("LLM 请求失败")


# ─────────────────────────────────────────────────────────────
# 跑团（匕首心 KP）专用 LLM 通道
# ─────────────────────────────────────────────────────────────
async def trpg_settings() -> dict:
    """读取跑团专用 API 配置（后台可改）：base/key/model/temperature。

    返回的 key 仅供内部使用；对外展示请走 trpg_effective_config()。
    """
    cfg = await _get_llm_config()
    base = (await database.get_setting("trpg_api_base", "")).strip().rstrip("/")
    key = (await database.get_setting("trpg_api_key", "")).strip()
    model = (await database.get_setting("trpg_model", "")).strip()
    try:
        temp = float(await database.get_setting("trpg_temperature", ""))
    except (TypeError, ValueError):
        temp = 0.0  # 0 = 未显式设置
    return {
        "dedicated": bool(base or key or model),
        "base": base,
        "key": key,
        "model": model,
        "temperature": temp,
        "global": cfg,
    }


async def trpg_effective_config() -> dict:
    """跑团 KP 最终生效的调用配置（对外展示用，不含密钥）。

    mode = dedicated → 走跑团独立接口（缺省字段借用全局）；global → 完全跟随主 LLM。
    """
    s = await trpg_settings()
    g = s["global"]
    if s["dedicated"]:
        base = s["base"] or g["api_base"]
        model = s["model"] or g["model"]
    else:
        base = g["api_base"]
        model = g["model"]
    return {
        "mode": "dedicated" if s["dedicated"] else "global",
        "dedicated": s["dedicated"],
        "base": base,
        "model": model,
        "temperature": s["temperature"] or g["temperature"],
        # 全局主/备（dedicated 失败时不降级；global 模式下依次为主→备）
        "primary_base": g.get("primary_base") or "",
        "primary_model": g.get("primary_model") or "",
    }


async def trpg_chat(
    system_prompt: str,
    user_text: str,
    *,
    temperature: float | None = None,
) -> str:
    """跑团（匕首心 KP 克洛琳德）专用 LLM 调用。

    与 chat() 的区别：
    - 只发送 system(KP 提示词) + user(场景上下文) 两条消息，不做角色扮演管线的
      各种注入（记忆/群像/表情包/破限/行为分段等均不参与），规则输出更可控、可调试。
    - API 配置独立：后台可配置 trpg_api_base / trpg_api_key / trpg_model /
      trpg_temperature；任一字段配置后即走跑团独立接口，未填字段借用全局；
      全部留空则跟随全局主/备 API（现状）。
    - 超时/失败语义与 chat() 一致：抛异常由调用方兜底。
    """
    s = await trpg_settings()
    g = s["global"]
    use_temp = temperature if temperature is not None else (s["temperature"] or g["temperature"])
    messages = [
        {"role": "system", "content": system_prompt or ""},
        {"role": "user", "content": user_text or ""},
    ]

    if s["dedicated"]:
        endpoints = [(
            s["base"] or g["api_base"],
            s["key"] or g["api_key"],
            s["model"] or g["model"],
        )]
    else:
        endpoints = []
        if g.get("primary_base") and g.get("primary_key"):
            endpoints.append((g["primary_base"], g["primary_key"],
                              g.get("primary_model") or g["model"]))
        endpoints.append((g["api_base"], g["api_key"], g["model"]))

    async def _request_once(base: str, key: str, mdl: str) -> str:
        url = f"{base}/chat/completions"
        resp = await _get_http_client().post(
                url,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": mdl, "messages": messages, "temperature": use_temp},
            )
        if resp.status_code == 429:
            raise httpx.HTTPStatusError("429 Too Many Requests", request=resp.request, response=resp)
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]

    async with (await _init_llm_sem()):
        last_err: Exception | None = None
        for idx, (base, key, mdl) in enumerate(endpoints):
            try:
                text = await _request_once(base, key, mdl)
                tag = "跑团专用" if s["dedicated"] else ("跑团-主API" if idx == 0 else "跑团-备用API")
                logger.info("[TRPG-LLM] 回复模型: %s | %s | %s", tag, mdl, base)
                return text
            except (httpx.HTTPStatusError, httpx.TransportError) as e:
                last_err = e
                status = getattr(e, "response", None)
                sc = status.status_code if status is not None else 0
                # 非 429 的 4xx（key 错/模型错）：该 API 不可用，降级下一个
                if sc and 400 <= sc < 500 and sc != 429:
                    if idx < len(endpoints) - 1:
                        continue
                    raise
                # 429/5xx/网络：退避重试，仍失败则降级下一个
                for attempt in range(_RETRY_MAX - 1):
                    await asyncio.sleep(3 if sc == 429 else 2 * (attempt + 1))
                    try:
                        text = await _request_once(base, key, mdl)
                        tag = "跑团专用" if s["dedicated"] else ("跑团-主API" if idx == 0 else "跑团-备用API")
                        logger.info("[TRPG-LLM] 回复模型: %s | %s | %s", tag, mdl, base)
                        return text
                    except (httpx.HTTPStatusError, httpx.TransportError) as e2:
                        last_err = e2
                        status2 = getattr(e2, "response", None)
                        sc2 = status2.status_code if status2 is not None else 0
                        if sc2 and 400 <= sc2 < 500 and sc2 != 429:
                            break
        raise last_err if last_err else RuntimeError("LLM 请求失败")


async def trpg_chat_tools(
    system_prompt: str,
    user_text: str,
    tools: list[dict],
    tool_executor,
    *,
    temperature: float | None = None,
    max_rounds: int = 6,
) -> str:
    """跑团 KP 专用 LLM 调用（支持 Function Calling 工具循环）。

    - 与 trpg_chat 同一套 API 配置/降级/重试逻辑，但请求携带 tools 并支持多轮：
      模型返回 tool_calls → 执行 tool_executor(name, args) → 结果作为 tool 消息回传 → 继续生成。
    - tool_executor 为 async callable(name: str, args: dict) -> str，返回给模型的结果文本。
    - 返回最终的纯文本叙述；若超轮次仍无纯文本，返回空串。
    """
    import json as _json

    s = await trpg_settings()
    g = s["global"]
    use_temp = temperature if temperature is not None else (s["temperature"] or g["temperature"])
    base_msgs = [
        {"role": "system", "content": system_prompt or ""},
        {"role": "user", "content": user_text or ""},
    ]

    if s["dedicated"]:
        endpoints = [(
            s["base"] or g["api_base"],
            s["key"] or g["api_key"],
            s["model"] or g["model"],
        )]
    else:
        endpoints = []
        if g.get("primary_base") and g.get("primary_key"):
            endpoints.append((g["primary_base"], g["primary_key"],
                              g.get("primary_model") or g["model"]))
        endpoints.append((g["api_base"], g["api_key"], g["model"]))

    async def _post(base: str, key: str, mdl: str, msgs: list[dict]) -> dict:
        url = f"{base}/chat/completions"
        resp = await _get_http_client().post(
                url,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": mdl, "messages": msgs, "temperature": use_temp,
                      "tools": tools, "tool_choice": "auto"},
            )
        if resp.status_code == 429:
            raise httpx.HTTPStatusError("429 Too Many Requests", request=resp.request, response=resp)
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]

    async def _run(base: str, key: str, mdl: str) -> str:
        msgs = [dict(m) for m in base_msgs]
        for _ in range(max_rounds):
            msg = await _post(base, key, mdl, msgs)
            msgs.append(msg)
            tcs = msg.get("tool_calls") or []
            if not tcs:
                return msg.get("content") or ""
            for tc in tcs:
                fn = tc.get("function") or {}
                name = fn.get("name") or ""
                try:
                    args = _json.loads(fn.get("arguments") or "{}")
                except Exception:
                    args = {}
                result = await tool_executor(name, args)
                msgs.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                             "content": result or ""})
        return ""

    async with (await _init_llm_sem()):
        last_err: Exception | None = None
        for idx, (base, key, mdl) in enumerate(endpoints):
            try:
                text = await _run(base, key, mdl)
                tag = "跑团专用" if s["dedicated"] else ("跑团-主API" if idx == 0 else "跑团-备用API")
                logger.info("[TRPG-LLM] 工具链回复模型: %s | %s | %s", tag, mdl, base)
                return text
            except (httpx.HTTPStatusError, httpx.TransportError) as e:
                last_err = e
                status = getattr(e, "response", None)
                sc = status.status_code if status is not None else 0
                if sc and 400 <= sc < 500 and sc != 429:
                    if idx < len(endpoints) - 1:
                        continue
                    raise
                for attempt in range(_RETRY_MAX - 1):
                    await asyncio.sleep(3 if sc == 429 else 2 * (attempt + 1))
                    try:
                        text = await _run(base, key, mdl)
                        tag = "跑团专用" if s["dedicated"] else ("跑团-主API" if idx == 0 else "跑团-备用API")
                        logger.info("[TRPG-LLM] 工具链回复模型: %s | %s | %s", tag, mdl, base)
                        return text
                    except (httpx.HTTPStatusError, httpx.TransportError) as e2:
                        last_err = e2
                        status2 = getattr(e2, "response", None)
                        sc2 = status2.status_code if status2 is not None else 0
                        if sc2 and 400 <= sc2 < 500 and sc2 != 429:
                            break
        raise last_err if last_err else RuntimeError("LLM 请求失败")
