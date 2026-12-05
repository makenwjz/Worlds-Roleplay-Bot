# -*- coding: utf-8 -*-
"""Latent.moe NovelAI 生图模块 —— 动漫风格，支持正负提示词。

════════ 实测（2026-10-30）════════
· 端点：POST https://latent.moe/api/novelai/ai/generate-image
· 鉴权：Authorization: Bearer lat_sk_xxx
· 返回：application/x-zip-compressed，内含 image_0.png
· 后端实际是 ComfyUI 工作流（Anima-2.9B-int8-turbo 模型）
· 实测出图：
    - 1024x1024  → 1024x1024  10.1s
    - 1216x832   → 1536x920   14.6s（服务端会放大）
    - 832x1216   → 920x1536   13.5s
· 支持 negative_prompt（这点比 Pollinations 强很多）
· **没有 45 秒限流**，连续出图没问题

════════ 相比 Pollinations 的优势 ════════
| 项 | Pollinations | Latent |
|---|---|---|
| 画质 | 一般（sana） | NovelAI 动漫风，明显更好 |
| 负向提示词 | ❌ 不支持 | ✅ 支持 |
| 限流 | 45 秒/张 | 无（实测连发 3 张都成功） |
| 尺寸 | 被缩到 768 | 1024~1536 |
| 单图耗时 | 6-8s | 10-15s |

用户已确认：不限制成人向内容，所以负面词里不加 nsfw/nude 这类屏蔽。
"""
from __future__ import annotations

import asyncio
import io
import logging
import random
import zipfile

import httpx

logger = logging.getLogger("latent_draw")

# ══════════════════════════════════════════════════
# 配置
# ══════════════════════════════════════════════════
BASE = "https://latent.moe/api/novelai"
DEFAULT_TOKEN = "lat_sk_OXIkpjHicvPirtl8CALnPvPUo6bu20p9WQiGfOGuFus"
# 2026-11-06：按 latent.moe 源站实际数据改
# 源站 873 个作品统计：avg steps=11, avg CFG=1.0
# 5 个作品里 4 个用这个模型
DEFAULT_MODEL = "Anima-2.9B-int8-turbo-merged"

# ══════════════════════════════════════════════════
# 模型档案（2026-11-06 双模型切换）
# ══════════════════════════════════════════════════
# Anima  — 源站 873 作品 avg steps=11 / avg CFG=1.0
#          画质极好，但内容倾向露骨，sfw 几乎失效
# 旧模型 — 听话（安全词有效），但 CFG 5.0 会过曝发硬
#
# 按内容分级自动切换：露骨用 Anima，正常用旧模型
# 2026-12-05 实测拆包 PNG ComfyUI 元数据确认：
# latent.moe 后端无论传什么 model/steps/cfg，均统一运行：
#   UNet=Anima-2.9B-int8-turbo-merged + CLIP=miaomiaoHarem_anima8Step10_txt + VAE=qwen_image_vae
#   KSampler 锁死 steps=8, cfg=1.0, sampler=euler, scheduler=sgm_uniform
# 因此不再伪装 NAI 4.5（避免塞入 location / 0.8::artist:: 等毒化 Anima 的语法）。
_MODEL_PROFILES = {
    "nsfw": {
        "model": "Anima-2.9B-int8-turbo-merged",
        "steps": 10, "scale": 1.0, "sampler": "euler",
    },
    "suggestive": {
        "model": "Anima-2.9B-int8-turbo-merged",
        "steps": 10, "scale": 1.0, "sampler": "euler",
    },
    "safe": {
        "model": "Anima-2.9B-int8-turbo-merged",
        "steps": 10, "scale": 1.0, "sampler": "euler",
    },
}

_DEFAULT_PROFILE = "safe"


def profile_for(level: str) -> dict:
    """按内容分级取模型参数 + 该模型的官方质量词/负向词。

    2026-11-07：加了 quality / undesired 两个字段（按柏宝绘官方预设）。
    """
    key = (level or "").strip().lower()
    prof = dict(_MODEL_PROFILES.get(key) or _MODEL_PROFILES[_DEFAULT_PROFILE])
    _m = prof.get("model", "")
    prof["quality"] = quality_for_model(_m)
    prof["undesired"] = undesired_for_model(_m)
    return prof


# ══════════════════════════════════════════════════
# 尺寸：服务端只支持这 3 档，其他请求会被强制归一
#   请求 832x1216 / 864x1152 / 896x1152 / 960x1280 → 全部变成 920x1536 (0.60)
#   请求 928x1152 / 1024x1280                      → 全部变成 1024x1024 (1.00)
#   请求 1216x832                                  → 变成 1536x920 (1.67)
# 竖条 0.60 太窄（用户明确不喜欢），所以竖版也走正方形。
# ══════════════════════════════════════════════════
SQUARE = (1024, 1024)       # → 1024x1024  比例 1.00
PORTRAIT = (1024, 1024)     # → 1024x1024  方形（竖条 0.60 太窄，不采用）
LANDSCAPE = (1216, 832)     # → 1536x920   比例 1.67

DEFAULT_WIDTH, DEFAULT_HEIGHT = SQUARE

# ══════════════════════════════════════════════════
# 质量词（NovelAI 系的标准增强词）
# ══════════════════════════════════════════════════
# 2026-11-06：按源站 tag 频次重排（数字是 873 个作品里的出现次数）
QUALITY_POS = (
    "masterpiece, best quality, very aesthetic, absurdres, "
    "highres, amazing quality, ultra detailed, "
    "no text, cinematic lighting, depth of field"
)
# 固定负向提示词（用户 2026-10-30 指定，全站统一）
# 注意：含 realistic / 3d → 只出二次元；含 simple background → 强制有背景
# 2026-11-07：负向词大幅扩充（用户要求「写全点，但不要 nsfw」）
# 不含任何 nsfw 相关排除词，成人向内容也能正常生成。
QUALITY_NEG = (
    # ── 质量 ──
    "worst quality, low quality, normal quality, "
    "score_1, score_2, score_3, lowres, "
    "jpeg artifacts, blurry, pixelated, "
    # ── 解剖 ──
    "bad anatomy, bad proportions, deformed, disfigured, "
    "mutated, malformed limbs, extra limbs, missing limbs, "
    "extra arms, extra legs, fused limbs, "
    "long neck, bad neck, twisted torso, "
    # ── 手部（AI 最容易翻车）──
    "bad hands, extra fingers, fewer fingers, missing fingers, "
    "fused fingers, mutated hands, malformed hands, "
    "6 fingers, 6 toes, extra toes, "
    # ── 面部 ──
    "bad face, bad eyes, bad pupils, bad iris, "
    "cross-eyed, asymmetrical eyes, "
    "distorted mouth, bad teeth, "
    # ── 画风污染 ──
    "3d, realistic, photorealistic, "
    "sketch, monochrome, greyscale, "
    # ── 构图 ──
    "cropped, out of frame, cut off, "
    "simple background, blank background, "
    "backlighting, overexposed, underexposed, "
    # ── 文字水印 ──
    "watermark, signature, username, text, "
    "logo, patreon logo, artist name, "
    # ── 其他 ──
    "ai-generated, ai-generated artifacts, "
    "duplicate, clone, multiple views, "
    "border, frame"
)

# ══════════════════════════════════════════════════
# 官方质量词 / 负向词（2026-11-07 按模型切换）
# ══════════════════════════════════════════════════
# 数据来源：baibai-git/ST-BaiBai-Image  src/backends/nai.ts
#   QUALITY_TAGS / DEFAULT_UNDESIRED_CONTENT
#
# 为什么按模型分：
#   · NAI 4.5 换了质量词体系 —— 不用 best quality/absurdres，改用 location
#   · 各模型官方负向词长度差 2 倍以上（206~506 字）
#   · 我们原来 858 字通用负向词，是 4.5 官方（238 字）的 3.6 倍，过度约束
# ── 手部/解剖补充词（2026-11-07 加）──────────────────
# 官方 4.5 简短版负向词里没有这些，但实测「手指细节都没了」。
# 参考柏宝绘自己给 nai-diffusion-5-full 的 506 字版本 —— 它是含这些的。
_HAND_ANATOMY_FIX = (
    "bad anatomy, bad hands, bad fingers, malformed hands, mutated hands, "
    "extra fingers, missing fingers, fused fingers, extra digits, "
    "fewer digits, 6 fingers, extra hands, "
    "bad proportions, bad feet, extra limbs, missing limbs, "
    # 2026-11-07 加：防止手被画成机械/铠甲/爪
    # 实测 detailed hands 会触发这个，必须负向压制
    "mechanical hands, armored hands, claw hands, robot hands, "
    "gauntlet, metal hands, clawed fingers"
)

# ── 细节增强词（2026-11-07 加）──────────────────────
# 官方 4.5 质量词只有 4 个（location, very aesthetic, masterpiece, no text），
# 不含任何细节增强。实测画面因此变平、细节丢失。
_DETAIL_BOOST = (
    "highly detailed, ultra detailed, intricate details, "
    "detailed face, detailed eyes, sharp focus, highres"
)

QUALITY_TAGS_BY_MODEL = {
    "nai-diffusion-5-full": "very aesthetic, masterpiece, no text",
    "nai-diffusion-5-curated": "very aesthetic, masterpiece, no text",
    "nai-diffusion-4-5-full": "location, very aesthetic, masterpiece, no text",
    "nai-diffusion-4-5-curated":
        "location, masterpiece, no text, -0.8::feet::, rating:general",
    "nai-diffusion-4-full": "no text, best quality, very aesthetic, absurdres",
    "nai-diffusion-4-curated-preview":
        "rating:general, best quality, very aesthetic, absurdres",
    "nai-diffusion-3": "best quality, amazing quality, very aesthetic, absurdres",
}

DEFAULT_UNDESIRED_BY_MODEL = {
    "nai-diffusion-5-full": (
        "lowres, artistic error, film grain, scan artifacts, worst quality, "
        "bad quality, jpeg artifacts, very displeasing, chromatic aberration, "
        "dithering, halftone, screentone, multiple views, logo, "
        "too many watermarks, negative space, blank page, text, watermark, "
        "signature, username, artist name, bad anatomy, bad hands, bad feet, "
        "extra digits, fewer digits, extra fingers, fused fingers, "
        "extra limbs, missing limbs, long neck, blurry, poorly drawn, "
        "unfinished, plastic skin, waxy skin, oversaturated, washed out"
    ),
    "nai-diffusion-5-curated": (
        "lowres, artistic error, film grain, scan artifacts, worst quality, "
        "bad quality, jpeg artifacts, very displeasing, chromatic aberration, "
        "dithering, halftone, screentone, multiple views, logo, "
        "too many watermarks, negative space, blank page"
    ),
    "nai-diffusion-4-5-full": (
        "lowres, artistic error, film grain, scan artifacts, worst quality, "
        "bad quality, jpeg artifacts, very displeasing, chromatic aberration, "
        "dithering, halftone, screentone, multiple views, logo, "
        "too many watermarks, negative space, blank page"
    ),
    "nai-diffusion-4-5-curated": (
        "blurry, lowres, upscaled, artistic error, film grain, scan artifacts, "
        "worst quality, bad quality, jpeg artifacts, very displeasing, "
        "chromatic aberration, halftone, multiple views, logo, "
        "too many watermarks, negative space, blank page"
    ),
    "nai-diffusion-4-full": (
        "blurry, lowres, error, film grain, scan artifacts, worst quality, "
        "bad quality, jpeg artifacts, very displeasing, chromatic aberration, "
        "multiple views, logo, too many watermarks, white blank page, "
        "blank page"
    ),
    "nai-diffusion-4-curated-preview": (
        "blurry, lowres, error, film grain, scan artifacts, worst quality, "
        "bad quality, jpeg artifacts, very displeasing, chromatic aberration, "
        "logo, dated, signature, multiple views, gigantic breasts, "
        "white blank page, blank page"
    ),
    "nai-diffusion-3": (
        "lowres, {bad}, error, fewer, extra, missing, worst quality, "
        "jpeg artifacts, bad quality, watermark, unfinished, displeasing, "
        "chromatic aberration, signature, extra digits, artistic error, "
        "username, scan, [abstract]"
    ),
}

# Anima 不是 NAI 官方模型，两个插件都没覆盖。
# 用 4.5-full 的官方值最接近（同为动漫向），后续可实测调整。
_ANIMA_QUALITY = "masterpiece, best quality, very aesthetic, absurdres"
_ANIMA_UNDESIRED = (
    "worst quality, low quality, lowres, blurry, bad anatomy, bad hands, "
    "extra fingers, missing fingers, watermark, signature, text, logo"
)


def _ensure_quality_tags(pos: str, model: str) -> str:
    """按模型把官方质量词加到正向提示词最前面（2026-11-07）。

    去重规则：如果 pos 里已有该模型的任一质量词，就不重复加。
    """
    q = quality_for_model(model).strip()
    if not q:
        return pos
    low = (pos or "").lower()
    # 检查核心质量词是否已存在（任一命中就认为已加过）
    CORE = ("masterpiece", "best quality", "very aesthetic", "absurdres")
    if any(c in low for c in CORE):
        return pos
    return (q + ", " + pos).strip(", ") if pos else q


def quality_for_model(model: str) -> str:
    """取该模型的质量词 = 官方值 + 细节增强（2026-11-07）。

    为什么加 _DETAIL_BOOST：
      官方 4.5 质量词只有 4 个词，不含细节增强，
      实测画质变平、细节丢失。补上 highly detailed 等 7 个词。
    """
    m = (model or "").strip()
    base = QUALITY_TAGS_BY_MODEL.get(m)
    if not base:
        if "anima" in m.lower():
            return _ANIMA_QUALITY
        base = QUALITY_TAGS_BY_MODEL["nai-diffusion-4-5-full"]
    return base + ", " + _DETAIL_BOOST


def undesired_for_model(model: str) -> str:
    """取该模型的负向词 = 官方值 + 手部/解剖补充（2026-11-07）。

    为什么要加 _HAND_ANATOMY_FIX：
      官方 4.5 简短版没有手部/解剖词，实测「手指细节都没了」。
      柏宝绘给 NAI5 的 506 字版本是含这些的，说明这些词确实需要。
    """
    m = (model or "").strip()
    base = DEFAULT_UNDESIRED_BY_MODEL.get(m)
    if not base:
        if "anima" in m.lower():
            base = _ANIMA_UNDESIRED
        else:
            base = DEFAULT_UNDESIRED_BY_MODEL["nai-diffusion-4-5-full"]
    # 避免重复（5-full 的完整版已含这些词）
    if "bad anatomy" in base.lower():
        return base
    return base + ", " + _HAND_ANATOMY_FIX

# 运行时覆盖（settings 可改）
_OVERRIDE_TOKEN = None
_OVERRIDE_BASE = None


async def _cfg() -> dict:
    """读配置。settings 优先，其次默认值。"""
    from . import database
    base = _OVERRIDE_BASE or (await database.get_setting("latent_draw_base", "")).strip() or BASE
    token = _OVERRIDE_TOKEN or (await database.get_setting("latent_draw_key", "")).strip() or DEFAULT_TOKEN
    model = (await database.get_setting("latent_draw_model", "")).strip() or DEFAULT_MODEL
    return {"base": base.rstrip("/"), "token": token, "model": model}


def configure(base: str | None = None, token: str | None = None) -> None:
    global _OVERRIDE_BASE, _OVERRIDE_TOKEN
    if base:
        _OVERRIDE_BASE = base.rstrip("/")
    if token:
        _OVERRIDE_TOKEN = token


# ══════════════════════════════════════════════════
# 尺寸选择
# ══════════════════════════════════════════════════
import re

_ASK_LANDSCAPE = re.compile(r"(横版|横向|宽幅|横幅|壁纸|landscape|wide)")
_ASK_PORTRAIT = re.compile(r"(竖版|竖向|竖幅|portrait|tall)")
_SCENE_HINT = re.compile(
    r"(风景|景色|场景|街景|城市|山|海|天空|云|森林|田野|房间|室内|"
    r"建筑|大楼|城堡|学校|教室|酒馆|街道|广场|全景|远景|"
    r"landscape|scenery|city|street|building|room|interior|panorama)")
_PERSON_HINT = re.compile(
    r"(少女|少年|女孩|男孩|女子|男子|人像|角色|立绘|半身|全身|特写|"
    r"肖像|正面|侧脸|站着|坐着|portrait|character|girl|boy|woman|man|solo|1girl|1boy)")
_NEG_HUMAN = re.compile(
    r"(no\s+humans?|no\s+people|without\s+(?:human|people|person)|nobody|无人|没有人|空无一人)")


def pick_size(text: str) -> tuple:
    """按内容选尺寸。优先用户显式指定，其次按内容判断。"""
    t = _NEG_HUMAN.sub(" ", (text or "").lower())
    if _ASK_LANDSCAPE.search(t):
        return LANDSCAPE
    if _ASK_PORTRAIT.search(t):
        return PORTRAIT
    n_scene = len(_SCENE_HINT.findall(t))
    n_person = len(_PERSON_HINT.findall(t))
    if n_scene > 0 and n_person == 0:
        return LANDSCAPE
    if n_person > 0:
        return PORTRAIT
    return SQUARE


# ══════════════════════════════════════════════════
# 生成
# ══════════════════════════════════════════════════
class DrawError(Exception):
    """生图失败。"""


async def generate(positive: str, negative: str = "",
                   *, width: int = 0, height: int = 0,
                   seed: int = 0, steps: int = 0, scale: float = 0.0,
                   sampler: str = "",
                   level: str = "",
                   timeout: float = 180.0, max_retry: int = 2) -> bytes:
    """生成一张图，返回 PNG 字节。

    positive: 正向提示词
    negative: 负向提示词（空则用内置质量负面词）
    width/height: 0 = 自动按内容选
    seed: 0 = 随机
    """
    # ═══ 按分级选模型和参数（2026-11-06 双模型）═══
    prof = profile_for(level)
    _model = prof["model"]
    if not steps:
        steps = prof["steps"]
    if not scale:
        scale = prof["scale"]
    if not sampler:
        sampler = prof["sampler"]

    cfg = await _cfg()
    if not cfg["token"]:
        raise DrawError("未配置 latent_draw_key")

    pos = (positive or "").strip()
    if not pos:
        raise DrawError("提示词为空")

    neg = (negative or "").strip()
    if not neg:
        # 2026-11-07：用该模型的官方负向词，不再用通用 858 字版本
        neg = prof.get("undesired") or QUALITY_NEG

    if width and height:
        w, h = int(width), int(height)
    else:
        w, h = pick_size(pos)

    if not seed:
        seed = random.randint(1, 2**31 - 1)

    # Anima/ComfyUI 原生支持 (@artist:0.8) 与 (tag:1.2)，仅过滤 NAI 双冒号残留
    pos = re.sub(r"([0-9.]+)::([^:]+)::", r"(\2:\1)", pos)
    # 按模型追加官方质量词（2026-11-07）
    pos = _ensure_quality_tags(pos, _model)

    payload = {
        "input": pos,
        "model": _model,          # 按分级选模型
        "action": "generate",
        "parameters": {
            "width": w,
            "height": h,
            "scale": float(scale),
            "sampler": str(sampler),
            "steps": int(steps),
            "n_samples": 1,
            "seed": int(seed),
            "ucPreset": 0,
            "qualityToggle": False,
            "negative_prompt": neg,
        },
    }

    url = cfg["base"] + "/ai/generate-image"
    headers = {
        "Authorization": "Bearer " + cfg["token"],
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36",
    }

    last_err = ""
    for attempt in range(max_retry + 1):
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as cli:
                r = await cli.post(url, json=payload, headers=headers)

            if r.status_code == 200:
                ct = r.headers.get("content-type", "")
                data = r.content
                # 正常返回 ZIP
                if "zip" in ct or data[:2] == b"PK":
                    png = _unzip_png(data)
                    if png:
                        logger.info("[latent] 出图 %d 字节（%dx%d, seed=%d, level=%s, model=%s）",
                                    len(png), w, h, seed,
                                    level or "(none)", _model)
                        return png
                    last_err = "ZIP 里没有图片"
                elif "image" in ct:
                    logger.info("[latent] 出图 %d 字节（%dx%d）", len(data), w, h)
                    return data
                else:
                    last_err = "未知响应类型 %s" % ct
            elif r.status_code == 401:
                raise DrawError("API Key 无效或已过期")
            elif r.status_code == 429:
                wait = 30
                logger.warning("[latent] 限流，等 %ds", wait)
                if attempt >= max_retry:
                    raise DrawError("请求过于频繁，请稍后再试")
                await asyncio.sleep(wait)
                continue
            else:
                last_err = "HTTP %d: %s" % (r.status_code, r.text[:150])
                logger.warning("[latent] %s", last_err)
                if attempt >= max_retry:
                    raise DrawError("生图服务返回 %d" % r.status_code)
                await asyncio.sleep(5)
                continue

        except httpx.TimeoutException:
            last_err = "超时"
            logger.warning("[latent] 超时（第 %d 次）", attempt + 1)
            if attempt >= max_retry:
                raise DrawError("生图超时，请重试")
            await asyncio.sleep(5)
        except httpx.HTTPError as e:
            last_err = str(e)[:100]
            logger.warning("[latent] 网络错误：%s", e)
            if attempt >= max_retry:
                raise DrawError("生图网络错误")

    raise DrawError("生图失败：%s" % last_err)


def _unzip_png(data: bytes) -> bytes | None:
    """从 ZIP 里取出第一张图片。"""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for n in z.namelist():
                if n.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                    return z.read(n)
    except Exception as e:
        logger.warning("[latent] 解压失败：%s", e)
    return None


def available() -> bool:
    return True
