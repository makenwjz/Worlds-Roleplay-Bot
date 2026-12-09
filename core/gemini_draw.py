# -*- coding: utf-8 -*-
"""Gemini 3.1 Flash Image 生图引擎 —— 支持官方立绘参考图直出，角色还原度极高。

接口：复用现有 gcli 凭证（llm_api_base + llm_api_key），走 Gemini 原生
`POST {base}/v1beta/models/{model}:generateContent`（OpenAI 兼容接口会返回空内容）。

核心优势：
  1. 原生理解复杂中文画面描述、多人互动、构图光影，无需翻译成易丢信息的英文 tag；
  2. 原生支持输入 1~2 张角色官方立绘作为参考图（inlineData），哪怕是刚发布的新角色
     （休琪 / 挽昼 / 席德 / 佩洛伊斯等），也能高保真还原发色、挑染、瞳孔、发饰与穿搭；
  3. 遇到审核拒出或空响应时抛出 GeminiRefusedError，调用方可自动无缝降级到 Anima 2.9B。
"""
from __future__ import annotations

import base64
import logging
import re
import httpx

logger = logging.getLogger("gemini_draw")

DEFAULT_MODEL = "agy-gemini-3.1-flash-image"

_ASK_LANDSCAPE = re.compile(r"(横版|横向|宽幅|横幅|壁纸|全景|远景|landscape|wide)", re.I)
_ASK_PORTRAIT = re.compile(r"(竖版|竖向|竖幅|全身|立绘|半身|海报|portrait|tall)", re.I)
_ASK_SQUARE = re.compile(r"(正方形|方形|头像|1:1|square)", re.I)
_OUTFIT_CHANGE = re.compile(
    r"(泳装|比基尼|死库水|睡衣|浴袍|和服|浴衣|校服|水手服|jk|女仆|旗袍|礼服|"
    r"婚纱|西装|便服|常服|运动服|冬装|大衣|毛衣|风衣|围裙|换装|穿着|穿一套|"
    r"bikini|swimsuit|kimono|maid|dress|uniform|casual)", re.I
)
_STYLE_HINT = re.compile(r"(水彩|厚涂|油画|赛璐璐|写实|素描|像素|复古|胶片|国风|水墨|Q版|粘土)", re.I)


class GeminiDrawError(Exception):
    """Gemini 生图调用失败。"""


class GeminiRefusedError(GeminiDrawError):
    """Gemini 审核拦截或未返回图片，可自动降级到无审查引擎。"""


def pick_aspect_ratio(desc: str, has_chars: bool = False) -> str:
    t = (desc or "").strip()
    if _ASK_LANDSCAPE.search(t):
        return "16:9"
    if _ASK_SQUARE.search(t):
        return "1:1"
    if _ASK_PORTRAIT.search(t):
        return "3:4"
    # 单人/双人角色插画默认 3:4 竖图，比 1:1 更适合展现人物与服饰比例
    return "3:4" if has_chars else "1:1"


def build_prompt(user_desc: str, chars: list[dict], ref_names: list[str]) -> str:
    """构造面向 Gemini 3.1 Flash Image 的高还原绘画指令。"""
    lines = []
    if ref_names:
        ref_desc = "、".join(f"图{i+1}是「{nm}」" for i, nm in enumerate(ref_names))
        lines.append(f"【角色参考图说明】已附上官方角色参考图：{ref_desc}。")
        if _OUTFIT_CHANGE.search(user_desc or ""):
            lines.append(
                "请严格保持参考图中角色的脸型、发色、挑染/渐变、发型、瞳色/瞳孔花纹与标志性头饰/兽耳/尾巴特征；"
                "服装按下方画面要求进行换装，不要生搬参考图原服装。"
            )
        else:
            lines.append(
                "请严格忠实还原参考图中角色的发色、挑染/渐变、发型、瞳色/瞳孔细节、面部气质、"
                "标志性发饰/配饰以及官方服装款式与配色，不要随意改动角色设定或增减人物。"
            )

    # 补充未附参考图但查到了文字外貌的角色约束
    for ch in (chars or []):
        nm = ch.get("name") or ""
        if nm in ref_names:
            continue
        bits = []
        if ch.get("work_cn"):
            bits.append(f"出自《{ch['work_cn']}》")
        if ch.get("gender") == "female":
            bits.append("女性")
        elif ch.get("gender") == "male":
            bits.append("男性")
        if ch.get("traits"):
            bits.append(f"外貌特征：{ch['traits'][:220]}")
        elif ch.get("booru_tags"):
            bits.append(f"视觉标签：{', '.join(ch['booru_tags'][:10])}")
        if bits:
            lines.append(f"【角色设定补充】「{nm}」：{'，'.join(bits)}。")

    lines.append(f"【画面内容】{user_desc.strip()}")

    style_line = (
        "【画质与构图要求】高质量日系二次元动漫插画，线条精致、色彩通透、光影层次自然，"
        "人物比例与手指结构准确自然，构图完整不裁头，画面干净无任何文字、对话气泡、签名或水印。"
    )
    if _STYLE_HINT.search(user_desc or ""):
        style_line = (
            "【画质与构图要求】严格遵循用户指定的画面风格，细节精致、光影层次自然，"
            "人物比例与手指结构准确自然，构图完整不裁头，画面干净无任何文字、签名或水印。"
        )
    lines.append(style_line)
    return "\n".join(lines)


async def _cfg() -> tuple[str, str, str]:
    from . import database
    base = (await database.get_setting("gemini_draw_base", "") or "").strip()
    if not base:
        base = (await database.get_setting("llm_api_base", "") or "").strip()
    key = (await database.get_setting("gemini_draw_key", "") or "").strip()
    if not key:
        key = (await database.get_setting("llm_api_key", "") or "").strip()
    model = (await database.get_setting("gemini_draw_model", "") or "").strip() or DEFAULT_MODEL
    return base.rstrip("/"), key, model


async def generate(
    user_desc: str,
    *,
    chars: list[dict] | None = None,
    ref_images: list[tuple[str, bytes, str]] | None = None,
    aspect_ratio: str = "",
    timeout: float = 90.0,
) -> tuple[bytes, str]:
    """生成图片，返回 (image_bytes, actual_prompt_text)。

    ref_images: [(char_name, img_bytes, mime_type), ...] 最多 2 张官方参考图。
    """
    base, key, model = await _cfg()
    if not base or not key:
        raise GeminiDrawError("未配置 Gemini API 端点或密钥")

    refs = (ref_images or [])[:2]
    ref_names = [r[0] for r in refs]
    prompt_text = build_prompt(user_desc, chars or [], ref_names)
    ar = aspect_ratio or pick_aspect_ratio(user_desc, has_chars=bool(chars or refs))

    parts: list[dict] = []
    for _, img_bytes, mime in refs:
        parts.append({
            "inlineData": {
                "mimeType": mime or "image/jpeg",
                "data": base64.b64encode(img_bytes).decode("ascii"),
            }
        })
    parts.append({"text": prompt_text})

    url = f"{base}/v1beta/models/{model}:generateContent"
    headers = {
        "Authorization": f"Bearer {key}",
        "x-goog-api-key": key,
        "Content-Type": "application/json",
    }
    body = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "responseModalities": ["TEXT", "IMAGE"],
            "imageConfig": {"aspectRatio": ar},
        },
    }

    last_err = ""
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(timeout=timeout) as cli:
                r = await cli.post(url, headers=headers, json=body)
            if r.status_code == 400 and attempt == 0 and "imageConfig" in body["generationConfig"]:
                # 部分中转可能不认 imageConfig，去掉后立即重试一次
                body["generationConfig"].pop("imageConfig", None)
                continue
            if r.status_code != 200:
                last_err = f"HTTP {r.status_code}: {r.text[:160]}"
                if r.status_code in (400, 403):
                    raise GeminiRefusedError(last_err)
                continue

            data = r.json()
            cands = data.get("candidates") or []
            if not cands:
                fb = str(data.get("promptFeedback") or "")[:120]
                raise GeminiRefusedError(f"无候选返回（可能触发安全拦截）{fb}")

            cand = cands[0]
            finish = str(cand.get("finishReason") or "")
            resp_parts = ((cand.get("content") or {}).get("parts") or [])
            text_notes = []
            for p in resp_parts:
                if "inlineData" in p and (p["inlineData"] or {}).get("data"):
                    raw = base64.b64decode(p["inlineData"]["data"])
                    if len(raw) >= 5000:
                        logger.info(
                            "[gemini_draw] 出图成功 %d KB (model=%s, refs=%d, ar=%s)",
                            len(raw) // 1024, model, len(refs), ar,
                        )
                        return raw, prompt_text
                elif p.get("text") and not p.get("thought"):
                    text_notes.append(str(p["text"]).strip()[:120])

            # 未产出图片 → 视为拒出，交由上层降级 Anima
            note = " ".join(text_notes)[:120]
            raise GeminiRefusedError(f"未返回图片 (finish={finish}) {note}".strip())

        except GeminiRefusedError:
            raise
        except Exception as e:
            last_err = f"{type(e).__name__}: {str(e)[:120]}"
            logger.warning("[gemini_draw] 第%d次请求异常：%s", attempt + 1, last_err)

    raise GeminiDrawError(last_err or "Gemini 出图失败")


async def edit_image(
    user_desc: str,
    source_images: list[tuple[bytes, str]],
    *,
    chars: list[dict] | None = None,
    ref_images: list[tuple[str, bytes, str]] | None = None,
    aspect_ratio: str = "",
    timeout: float = 95.0,
) -> tuple[bytes, str]:
    """图生图 / 改图 / 二创：基于用户提供的原图（可选叠加角色官方立绘）按要求生成新图。"""
    base, key, model = await _cfg()
    if not base or not key:
        raise GeminiDrawError("未配置 Gemini API 端点或密钥")
    if not source_images:
        raise GeminiDrawError("未提供原图")

    src = source_images[:2]
    refs = (ref_images or [])[:1]
    parts: list[dict] = []
    for img_b, mime in src:
        parts.append({"inlineData": {"mimeType": mime or "image/jpeg", "data": base64.b64encode(img_b).decode("ascii")}})
    for _, img_b, mime in refs:
        parts.append({"inlineData": {"mimeType": mime or "image/jpeg", "data": base64.b64encode(img_b).decode("ascii")}})

    prompt_lines = [
        f"【原图说明】前 {len(src)} 张图是用户提供的待修改/二创原图。",
    ]
    if refs:
        prompt_lines.append(f"【角色参考图】第 {len(src)+1} 张图是「{refs[0][0]}」的官方角色参考图，如要求替换或还原该角色，请严格保留其发色、发型、瞳色与标志特征。")
    prompt_lines.append(f"【修改/二创要求】{user_desc.strip()}")
    prompt_lines.append(
        "【执行原则】在忠实保留原图主体结构、构图或人物神态的前提下，精准落实用户的修改/重绘/换装/换画风要求；"
        "画面清晰精致、解剖自然、无多余文字或水印。"
    )
    prompt_text = "\n".join(prompt_lines)
    parts.append({"text": prompt_text})

    url = f"{base}/v1beta/models/{model}:generateContent"
    headers = {
        "Authorization": f"Bearer {key}",
        "x-goog-api-key": key,
        "Content-Type": "application/json",
    }
    gen_cfg: dict = {"responseModalities": ["TEXT", "IMAGE"]}
    if aspect_ratio:
        gen_cfg["imageConfig"] = {"aspectRatio": aspect_ratio}
    body = {"contents": [{"role": "user", "parts": parts}], "generationConfig": gen_cfg}

    last_err = ""
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(timeout=timeout) as cli:
                r = await cli.post(url, headers=headers, json=body)
            if r.status_code == 400 and attempt == 0 and "imageConfig" in body["generationConfig"]:
                body["generationConfig"].pop("imageConfig", None)
                continue
            if r.status_code != 200:
                last_err = f"HTTP {r.status_code}: {r.text[:160]}"
                if r.status_code in (400, 403):
                    raise GeminiRefusedError(last_err)
                continue
            data = r.json()
            cands = data.get("candidates") or []
            if not cands:
                raise GeminiRefusedError("无候选返回（可能触发安全拦截）")
            resp_parts = ((cands[0].get("content") or {}).get("parts") or [])
            for p in resp_parts:
                if "inlineData" in p and (p["inlineData"] or {}).get("data"):
                    raw = base64.b64decode(p["inlineData"]["data"])
                    if len(raw) >= 5000:
                        logger.info("[gemini_draw] 改图成功 %d KB (model=%s, src=%d, refs=%d)",
                                    len(raw) // 1024, model, len(src), len(refs))
                        return raw, prompt_text
            raise GeminiRefusedError("模型未返回修改后的图片")
        except GeminiRefusedError:
            raise
        except Exception as e:
            last_err = f"{type(e).__name__}: {str(e)[:120]}"
            logger.warning("[gemini_draw] 改图第%d次异常：%s", attempt + 1, last_err)
    raise GeminiDrawError(last_err or "改图失败")
