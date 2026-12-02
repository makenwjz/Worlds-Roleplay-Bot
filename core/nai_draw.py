"""NovelAI 生图模块 — 对接公益池（novelai-ln.minijiu.cfd），固定负面提示词 + 推荐参数。

请求格式参考「小酒生图站」前端（nai-diffusion-4-5-full 走 v4 分支）。
响应为 ZIP（内含 image_0.png 等），本模块解压返回图片字节。
"""
import asyncio
import io
import json
import logging
import random
import zipfile

import httpx

logger = logging.getLogger("nai_draw")

# 固定通用负面提示词（写全，覆盖多指/手部/肢体/画质等常见问题）
NEGATIVE_PROMPT = (
    "lowres, bad anatomy, bad hands, bad fingers, extra digits, extra fingers, "
    "missing fingers, fused fingers, malformed hands, mutated hands, deformed hands, "
    "extra arms, extra legs, missing arms, missing legs, extra limbs, deformed limbs, "
    "bad feet, extra toes, missing toes, mutated feet, deformed feet, "
    "bad proportions, bad perspective, wrong anatomy, poorly drawn hands, poorly drawn face, "
    "cross-eyed, skewed eyes, asymmetrical eyes, disfigured, mutation, mutilated, "
    "artistic error, film grain, scan artifacts, worst quality, bad quality, low quality, "
    "normal quality, jpeg artifacts, very displeasing, chromatic aberration, dithering, "
    "halftone, screentone, multiple views, logo, too many watermarks, negative space, "
    "blank page, text, watermark, signature, username, blurry, out of frame, cropped, "
    "duplicate, twins, more than one, duplicated fingers"
)

# 默认参数（池子建议）
DEFAULT_WIDTH = 832
DEFAULT_HEIGHT = 1216
DEFAULT_STEPS = 28
DEFAULT_SCALE = 5
DEFAULT_SAMPLER = "k_euler_ancestral"
DEFAULT_MODEL = "nai-diffusion-4-5-full"

# 生图配置（settings 可覆盖：nai_draw_base / nai_draw_key）
_OVERRIDE_BASE = None
_OVERRIDE_KEY = None


async def _cfg():
    from . import database  # 延迟导入避免循环
    base = _OVERRIDE_BASE or (await database.get_setting("nai_draw_base", "")).strip() or "https://novelai-ln.minijiu.cfd"
    key = _OVERRIDE_KEY or (await database.get_setting("nai_draw_key", "")).strip()
    return {"base": base, "key": key}


async def configure(base: str | None = None, key: str | None = None):
    global _OVERRIDE_BASE, _OVERRIDE_KEY
    if base:
        _OVERRIDE_BASE = base.rstrip("/")
    if key:
        _OVERRIDE_KEY = key


def build_request(prompt: str, negative_prompt: str = NEGATIVE_PROMPT, **overrides) -> dict:
    """按小酒生图站格式构造请求体（nai-diffusion-4-5-full → v4 分支）。"""
    width = overrides.get("width", DEFAULT_WIDTH)
    height = overrides.get("height", DEFAULT_HEIGHT)
    steps = overrides.get("steps", DEFAULT_STEPS)
    scale = overrides.get("scale", DEFAULT_SCALE)
    sampler = overrides.get("sampler", DEFAULT_SAMPLER)
    seed = overrides.get("seed", random.randint(1, 4294967294))
    n_samples = overrides.get("n_samples", 1)

    params = {
        "width": width,
        "height": height,
        "n_samples": n_samples,
        "steps": steps,
        "scale": scale,
        "sampler": sampler,
        "noise_schedule": "karras",
        "seed": seed,
        "negative_prompt": negative_prompt,
        "qualityToggle": False,
        "sm": False,
        "sm_dyn": False,
        "cfg_rescale": 0,
        # v4 分支（模型含 "4"）
        "v4_prompt": {
            "caption": {"base_caption": prompt, "char_captions": []},
            "use_coords": False,
            "use_order": True,
        },
        "v4_negative_prompt": {
            "caption": {"base_caption": negative_prompt, "char_captions": []},
            "legacy_uc": False,
        },
    }
    return {
        "input": prompt,
        "model": DEFAULT_MODEL,
        "action": "generate",
        "parameters": params,
    }


async def generate(prompt: str, **overrides) -> bytes:
    """生成图片，返回解压后的第一张 PNG 字节。失败抛异常。"""
    cfg = await _cfg()
    if not cfg["base"] or not cfg["key"]:
        raise RuntimeError("NAI 生图未配置 base/key")

    body = build_request(prompt, **overrides)

    async with httpx.AsyncClient(timeout=300) as client:
        resp = await client.post(
            f"{cfg['base']}/ai/generate-image",
            headers={
                "Authorization": f"Bearer {cfg['key']}",
                "Content-Type": "application/json",
            },
            json=body,
        )
        if resp.status_code != 200 and resp.status_code != 201:
            try:
                msg = resp.json().get("message", resp.text[:200])
            except Exception:
                msg = resp.text[:200]
            raise RuntimeError(f"NAI 生图失败 HTTP {resp.status_code}: {msg}")

        # 响应是 ZIP（含 image_0.png 等）
        try:
            zf = zipfile.ZipFile(io.BytesIO(resp.content))
            names = [n for n in zf.namelist() if n.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))]
            if not names:
                raise RuntimeError("NAI 响应中没有图片")
            return zf.read(names[0])
        except zipfile.BadZipFile:
            # 可能直接返回图片二进制
            if resp.content[:8] in (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff\xe0", b"\xff\xd8\xff\xe1"):
                return resp.content
            raise RuntimeError("NAI 响应不是图片/ZIP")
