# -*- coding: utf-8 -*-
"""Pollinations 生图模块 —— 免费、无需 key、二次元/写实双风格。

════════ 为什么用它（2026-10-30 实测）════════
· 原 NAI 公益站（novelai-ln.minijiu.cfd）已 403 失效
· 服务器无 GPU、内存仅 1GB 可用 → SD 本地部署不可行
· 只能访问部分外网：Pollinations 通，HuggingFace/Cloudflare/Civitai/Google 全超时
· Pollinations 实测 3/3 出图成功，6~8 秒/张

════════ 三个硬限制（用户已确认接受）════════
① 45 秒/张/IP 限流 → 内置全局队列，超出的排队
② 右下角水印固定，`nologo` 等参数无效（实测图片大小完全一致）
③ 只有 sana 一个模型

════════ 设计要点 ════════
· **全局串行队列**：所有请求排队，保证任意两次请求间隔 ≥ INTERVAL 秒
· **风格路由**：识别二次元/写实意图，自动追加对应质量后缀
· **智能重试**：402 限流时读响应里的 retry 秒数，等到期自动重试
· **幂等**：同提示词 + 同 seed 结果稳定，便于复现
"""
from __future__ import annotations

import asyncio
import logging
import random
import re
import time
import urllib.parse

import httpx

logger = logging.getLogger("pollinations_draw")

# ══════════════════════════════════════════════════
# 常量
# ══════════════════════════════════════════════════
BASE = "https://image.pollinations.ai/prompt"
# 免费额度：每 IP 每 45 秒 1 张。留 3 秒余量防边界抖动。
INTERVAL = 48.0
MODEL = "sana"

# ══════════════════════════════════════════════════
# 尺寸（实测 Pollinations 只支持有限的几档比例）
#   · 832x1216 → 635x928  比例 0.68（原默认，偏瘦长，用户反馈难看）
#   · 896x1152 → 677x870  比例 0.78（竖版，但仍偏窄）
#   · 1024x1024 → 768x768 比例 1.00（正方形，最通用）
#   · 1216x832 → 928x635  比例 1.46（横版）
#   · 1280x720 → 503 不支持
# ══════════════════════════════════════════════════
SQUARE = (1024, 1024)      # 默认：正方形
PORTRAIT = (896, 1152)     # 竖版人像
LANDSCAPE = (1216, 832)    # 横版风景

DEFAULT_WIDTH, DEFAULT_HEIGHT = SQUARE

# ══════════════════════════════════════════════════
# 风格路由
# ══════════════════════════════════════════════════
# 二次元信号词（明确要求二次元）
_ANIME_HINT = re.compile(
    r"(动漫|二次元|漫画|动画|番剧|赛璐璐|萌|萝莉|正太|娘化|插画|立绘|头像|"
    r"anime|manga|cel\s*shading|screencap|chibi|kawaii|illustration|"
    r"原神|崩铁|星穹铁道|绝区零|崩坏|米哈游|原画)")
# 写实信号词（明确要求写实）
_REAL_HINT = re.compile(
    r"(写实|真人|照片|摄影|实拍|真实感|电影感|胶片|风光|风景|街景|建筑|静物|"
    r"photo|photograph|realistic|photorealistic|raw\s*photo|"
    r"cinematic|film|dslr|85mm|50mm|bokeh|landscape|street|architecture)")
# 人像/角色类词（默认二次元 —— 用户主要需求）
_CHAR_HINT = re.compile(
    r"(少女|少年|女孩|男孩|女子|男子|人像|角色|主角|女仆|制服|和服|汉服|"
    r"银发|金发|黑发|白发|蓝发|红发|长发|短发|双马尾|"
    r"眼睛|瞳|girl|boy|woman|man|character)")


def _auto_style(text: str) -> str:
    """无明确风格词时的默认判定。

    规则：有人像/角色词 → anime（用户主要需求是二次元）；
         纯风景/静物 → realistic；
         都没有 → anime（保持二次元为主）。
    """
    if _CHAR_HINT.search(text or ""):
        return "anime"
    if _REAL_HINT.search(text or ""):
        return "realistic"
    return "anime"

# 质量后缀（跑在提示词末尾）
_ANIME_SUFFIX = (
    "anime style, 2d illustration, clean lineart, cel shading, "
    "vibrant colors, detailed eyes, masterpiece, best quality, highly detailed"
)
_REAL_SUFFIX = (
    "photorealistic, raw photo, natural lighting, detailed skin texture, "
    "sharp focus, film grain, 85mm lens, depth of field, high resolution"
)


def detect_style(text: str) -> str:
    """判断提示词风格：'anime' | 'realistic'。

    · 有明确二次元词 → anime
    · 有明确写实词   → realistic
    · 都没有 → 走 _auto_style（人像类默认 anime，纯风景默认 realistic）
    """
    t = (text or "").lower()
    a = len(_ANIME_HINT.findall(t))
    r = len(_REAL_HINT.findall(t))
    if a and not r:
        return "anime"
    if r and not a:
        return "realistic"
    if a and r:
        return "anime"          # 都命中时偏向二次元（用户主要需求）
    return _auto_style(t)


def build_prompt(text: str, style: str = "") -> str:
    """把用户描述包装成最终提示词。

    · 已是英文长提示词（模型生成的）→ 只在末尾补质量词
    · 中文短描述 → 原样保留（Pollinations 对中文支持一般，但通常能懂）
    """
    p = (text or "").strip().rstrip(",")
    if not p:
        p = "1girl, solo"
    st = style or detect_style(p)
    if st == "realistic":
        suffix = _REAL_SUFFIX
    else:
        suffix = _ANIME_SUFFIX      # 默认二次元（用户主要需求）

    low = p.lower()
    # 已经有质量词就不追加整套后缀（避免提示词膨胀）
    if "masterpiece" in low or "best quality" in low:
        return p
    # 逐项去重：后缀里的词若提示词已有，就不重复加
    parts = [x.strip() for x in suffix.split(",") if x.strip()]
    add = [x for x in parts if x.lower() not in low]
    if not add:
        return p
    return "%s, %s" % (p, ", ".join(add))


# ══════════════════════════════════════════════════
# 全局串行队列（保证任意两次请求间隔 ≥ INTERVAL）
# ══════════════════════════════════════════════════
_LOCK = asyncio.Lock()          # 串行化，防止并发打爆限流
_last_call = 0.0                # 上次请求的时间戳
_pending = 0                    # 排队人数（供提示用）


def queue_size() -> int:
    """当前排队人数（不含正在画的那张）。"""
    return max(0, _pending)


async def _throttle() -> float:
    """等到允许发请求的时刻。返回需要等待的秒数。"""
    global _last_call
    now = time.time()
    wait = INTERVAL - (now - _last_call)
    if wait > 0:
        await asyncio.sleep(wait)
        return wait
    return 0.0


# ══════════════════════════════════════════════════
# 生成
# ══════════════════════════════════════════════════
class DrawError(Exception):
    """生图失败。"""


async def generate(prompt: str, *, width: int = 0,
                   height: int = 0, seed: int = 0,
                   style: str = "", timeout: float = 150.0,
                   max_retry: int = 2) -> bytes:
    """生成一张图，返回 JPEG 字节。

    prompt: 可以是中文描述，也可以是英文长提示词
    seed:   0 = 随机
    style:  '' = 自动判断，'anime' / 'realistic' / 'auto'
    """
    global _last_call, _pending

    final = build_prompt(prompt, style)
    if not seed:
        seed = random.randint(1, 2**31 - 1)

    # 尺寸：显式传入优先，否则按内容自动选（避免默认瘦长）
    if width and height:
        w, h = int(width), int(height)
    else:
        w, h = pick_size(prompt)
    q = {
        "width": w,
        "height": h,
        "seed": int(seed),
        "nologo": "true",       # 实测无效，但留着（服务端可能以后修）
        "model": MODEL,
    }
    url = "%s/%s?%s" % (BASE, urllib.parse.quote(final), urllib.parse.urlencode(q))

    _pending += 1
    try:
        async with _LOCK:                    # 串行：一次只画一张
            _pending = max(0, _pending - 1)
            for attempt in range(max_retry + 1):
                waited = await _throttle()
                if waited > 1:
                    logger.info("[pollinations] 排队等待 %.0fs", waited)

                try:
                    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as cli:
                        r = await cli.get(url, headers={"User-Agent": "Mozilla/5.0"})
                    _last_call = time.time()

                    if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
                        logger.info("[pollinations] 出图 %d 字节（%dx%d，style=%s）",
                                    len(r.content), w, h,
                                    style or detect_style(prompt))
                        return r.content

                    # 402 = 限流，读 retry 秒数
                    if r.status_code == 402:
                        retry = 50.0
                        try:
                            import json as _json
                            err = _json.loads(r.text).get("error", {})
                            msg = str(err.get("message") or "")
                            m = re.search(r"Retry after (\d+)s", msg)
                            if m:
                                retry = float(m.group(1)) + 5
                        except Exception:
                            pass
                        logger.warning("[pollinations] 限流，等 %.0fs 后重试（第 %d 次）",
                                       retry, attempt + 1)
                        if attempt >= max_retry:
                            raise DrawError("生图请求太频繁，请稍后再试")
                        await asyncio.sleep(retry)
                        continue

                    # 其他错误
                    logger.warning("[pollinations] HTTP %d: %s",
                                   r.status_code, r.text[:160])
                    if attempt >= max_retry:
                        raise DrawError("生图服务返回 %d" % r.status_code)
                    await asyncio.sleep(8)

                except httpx.TimeoutException:
                    _last_call = time.time()
                    logger.warning("[pollinations] 超时（第 %d 次）", attempt + 1)
                    if attempt >= max_retry:
                        raise DrawError("生图超时，请重试")
                    await asyncio.sleep(5)
                except httpx.HTTPError as e:
                    _last_call = time.time()
                    logger.warning("[pollinations] 网络错误：%s", e)
                    if attempt >= max_retry:
                        raise DrawError("生图网络错误")

            raise DrawError("生图失败（重试已用尽）")
    finally:
        _pending = max(0, _pending - 1)


def available() -> bool:
    """模块是否可用（纯网络服务，恒为 True；保留接口一致性）。"""
    return True

# ══════════════════════════════════════════════════
# 尺寸自动选择
# ══════════════════════════════════════════════════
# 用户显式指定
_ASK_LANDSCAPE = re.compile(r"(横版|横向|宽幅|横幅|壁纸|landscape|wide)")
_ASK_PORTRAIT = re.compile(r"(竖版|竖向|竖幅|手机壁纸|portrait|tall)")

# 内容倾向：风景/场景 → 横版
_SCENE_HINT = re.compile(
    r"(风景|景色|场景|街景|城市|山|海|天|天空|云|森林|田野|房间|室内|"
    r"建筑|大楼|城堡|学校|教室|酒馆|街道|广场|全景|远景|"
    r"landscape|scenery|city|street|building|room|interior|panorama)")
# 人像倾向 → 竖版
_PERSON_HINT = re.compile(
    r"(少女|少年|女孩|男孩|女子|男子|人像|角色|立绘|半身|全身|特写|"
    r"正面|侧脸|站着|坐着|portrait|character|girl|boy|woman|man|solo)")


# 否定人像的短语（先剥掉，否则 "no humans" 会被误判成有人物）
_NEG_HUMAN = re.compile(
    r"(no\s+humans?|no\s+people|without\s+(?:human|people|person)|nobody|"
    r"无人|没有人|空无一人)")


def pick_size(text: str, has_person: bool = True) -> tuple:
    """按内容选尺寸。返回 (width, height)。

    优先级：
      1. 用户显式说「横版/竖版」
      2. 场景类词多 → 横版；人像类词多 → 竖版
      3. 都判断不出 → 正方形
    """
    t = _NEG_HUMAN.sub(" ", (text or "").lower())

    if _ASK_LANDSCAPE.search(t):
        return LANDSCAPE
    if _ASK_PORTRAIT.search(t):
        return PORTRAIT

    n_scene = len(_SCENE_HINT.findall(t))
    n_person = len(_PERSON_HINT.findall(t))

    # 纯场景（没有人物）→ 横版
    if n_scene > 0 and n_person == 0:
        return LANDSCAPE
    # 有人物 → 竖版（但用 0.78 的宽竖版，不再用 0.68 的瘦长版）
    if n_person > 0:
        return PORTRAIT
    # 都判断不出 → 正方形
    return SQUARE
