# -*- coding: utf-8 -*-
"""生图插件 —— 两种模式。

════════ 模式 1：AI 分析后生图 ════════
    @机器人 画：<中文描述>
        ↓ LLM 拆解需求（场景/人物/服饰/光线/构图）
        ↓ LLM 生成正向 + 负向提示词
        ↓ 出图
        ↓ **打包 ZIP 发出**（图片 + prompt.txt）

════════ 模式 2：直接用现成提示词 ════════
    @机器人 正向提示词：<英文提示词>
        ↓ **不走 AI**，直接拿去出图
        ↓ 打包 ZIP 发出（图片 + prompt.txt）

════════ ZIP 内容 ════════
    image.png     生成的图片（原图，不压缩）
    prompt.txt    实际使用的正向提示词 + 负向提示词 + 元信息

════════ 为什么发 ZIP ════════
用户要求「发出的是压缩包，里面是图和一个 txt 文本，
txt 文本的内容为 ai 分析写出的正向提示词」—— 便于复用提示词、留档、二次创作。

════════ 发送方式 ════════
NoneBot 的 OneBot V11 adapter 没有 file 段类型，
所以用 bot.call_api("upload_group_file", ...) 走 NapCat 的文件上传接口。
文件通过 host.docker.internal:8080/draw_out/ 暴露给容器拉取。
"""

import asyncio
import io
import logging
import os
import time
import zipfile
from datetime import date

from nonebot import on_message
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, MessageEvent, MessageSegment
from nonebot.rule import Rule, to_me

from core import latent_draw, gemini_draw, pollinations_draw, prompt_gen, char_lookup, database, draw_censor

logger = logging.getLogger("draw")

# gif 通过 HTTP 静态 URL 发送（协议端容器从 host.docker.internal 拉取）
_GIF_BASE = "http://host.docker.internal:8080/draw_gif"

# 打包文件的下发目录（容器通过这个 URL 拉取）
# 路径：plugins/roleplay/draw.py → 上溯三层才是项目根
_OUT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "data", "draw_out")
_PUBLIC_BASE = "http://host.docker.internal:8080/draw_out"


def _gif_url(n: int) -> str:
    return f"{_GIF_BASE}/{n}.gif"


# ── 生图限制 ──────────────────────────────────────
# 每日上限从后台设置 draw_daily_limit 读取（默认 50），不再写死
_DAILY_LIMIT_DEFAULT = 50
_MAX_QUEUE = 2
_daily_key = ""
_daily_count = 0
_queue_count = 0
_queue_lock = asyncio.Lock()


async def _daily_limit() -> int:
    """每日生图上限（从后台设置 draw_daily_limit 读，默认 50）。"""
    try:
        v = await database.get_setting("draw_daily_limit", str(_DAILY_LIMIT_DEFAULT))
        n = int(str(v).strip() or _DAILY_LIMIT_DEFAULT)
        return max(1, min(1000, n))
    except Exception:
        return _DAILY_LIMIT_DEFAULT


async def _check_limits() -> str | None:
    """返回 "4"=超每日上限 / "5"=队列满 / None=通过。"""
    global _daily_key, _daily_count, _queue_count
    limit = await _daily_limit()
    async with _queue_lock:
        today = date.today().isoformat()
        if _daily_key != today:
            _daily_key = today
            _daily_count = 0
        if _daily_count >= limit:
            logger.info("[draw] 今日已达上限 %d/%d", _daily_count, limit)
            return "4"
        if _queue_count >= _MAX_QUEUE:
            return "5"
        _daily_count += 1
        _queue_count += 1
        return None


async def _release_queue():
    global _queue_count
    async with _queue_lock:
        _queue_count = max(0, _queue_count - 1)


# ── 打包 ──────────────────────────────────────────
def _build_zip(img_bytes: bytes, positive: str, negative: str,
               meta: dict | None = None) -> bytes:
    """把图片和提示词文本打进一个 ZIP。"""
    meta = meta or {}
    lines = [
        "═" * 56,
        "  正向提示词（Positive Prompt）",
        "═" * 56,
        positive or "(空)",
        "",
        "═" * 56,
        "  负向提示词（Negative Prompt）",
        "═" * 56,
        negative or "(空)",
        "",
        "═" * 56,
        "  生成信息",
        "═" * 56,
    ]
    for k, v in meta.items():
        if v not in (None, ""):
            lines.append("%s: %s" % (k, v))
    lines.append("")
    lines.append("─" * 56)
    lines.append("提示：可直接复制正向提示词复用，或用「正向提示词：」命令重绘")
    txt = "\n".join(lines).encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        # 图片扩展名按魔数判断
        ext = ".png" if img_bytes[:8] == b"\x89PNG\r\n\x1a\n" else ".jpg"
        z.writestr("image" + ext, img_bytes)
        z.writestr("prompt.txt", txt)
    return buf.getvalue()


def _save_out(zip_bytes: bytes) -> tuple[str, str]:
    """把 ZIP 存到下发目录，返回 (绝对路径, 文件名)。"""
    try:
        os.makedirs(_OUT_DIR, exist_ok=True)
        name = "draw_%s_%d.zip" % (time.strftime("%Y%m%d_%H%M%S"), int(time.time() * 1000) % 1000)
        path = os.path.join(_OUT_DIR, name)
        with open(path, "wb") as f:
            f.write(zip_bytes)
        # 顺手清理超过 1 小时的旧文件
        try:
            cutoff = time.time() - 3600
            for fn in os.listdir(_OUT_DIR):
                fp = os.path.join(_OUT_DIR, fn)
                if os.path.isfile(fp) and os.path.getmtime(fp) < cutoff:
                    os.remove(fp)
        except Exception:
            pass
        return path, name
    except Exception as e:
        logger.warning("[draw] 保存 ZIP 失败：%s", e)
        return "", ""


async def _upload_once(bot: Bot, event: MessageEvent, file: str, name: str) -> None:
    """调一次 NapCat 的上传接口。失败抛异常。"""
    if isinstance(event, GroupMessageEvent):
        await bot.call_api("upload_group_file", group_id=event.group_id,
                           file=file, name=name)
    else:
        await bot.call_api("upload_private_file", user_id=event.user_id,
                           file=file, name=name)


async def _send_zip(bot: Bot, event: MessageEvent, zip_bytes: bytes,
                    filename: str = "") -> bool:
    """发送 ZIP 文件。

    ════ 顺序（2026-10-30 优化）════
    ① **先用 HTTP URL** —— 容器只挂了 3 个 volume，看不到宿主机
       /opt/qq-roleplay-bot，传本地路径必然 ENOENT。
    ② 再用本地路径 —— 万一以后改成 bind mount 也兼容。
    """
    path, name = _save_out(zip_bytes)
    if not path:
        return False
    display = filename or name

    # ① URL 方式（当前部署下唯一可行的）
    url = "%s/%s" % (_PUBLIC_BASE, name)
    try:
        await _upload_once(bot, event, url, display)
        logger.info("[draw] ZIP 已上传（URL）：%s（%d 字节）", display, len(zip_bytes))
        return True
    except Exception as e:
        logger.debug("[draw] URL 上传失败（%s），尝试本地路径", e)

    # ② 本地路径（容器能访问宿主机文件时才行）
    try:
        await _upload_once(bot, event, path, display)
        logger.info("[draw] ZIP 已上传（本地路径）：%s（%d 字节）", display, len(zip_bytes))
        return True
    except Exception as e:
        logger.warning("[draw] ZIP 上传失败（URL + 本地路径都不行）：%s", e)
        return False


# ══════════════════════════════════════════════════
# 图站（NSFW 图片的独立访问入口，2026-11-01 新增）
# ══════════════════════════════════════════════════
_SITE_DIR = "/opt/qq-roleplay-bot/data/nsfw_site/images"
_SITE_META = "/opt/qq-roleplay-bot/data/nsfw_site/meta.jsonl"
_SITE_PUBLIC = "http://62.234.114.96:8899"


async def _publish_to_image_site(img_bytes: bytes, positive: str, negative: str,
                                 original: str, level: str, meta: dict) -> str:
    """把图片存到图站，返回可直接访问的完整 URL。失败返回空串。"""
    try:
        os.makedirs(_SITE_DIR, exist_ok=True)
        ts = time.time()
        # 文件名带随机串，防枚举
        import secrets as _secrets
        rnd = _secrets.token_hex(6)
        ext = ".png" if img_bytes[:8] == b"\x89PNG\r\n\x1a\n" else ".jpg"
        fn = "nsfw_%s_%s%s" % (time.strftime("%Y%m%d_%H%M%S"), rnd, ext)
        path = os.path.join(_SITE_DIR, fn)

        with open(path, "wb") as f:
            f.write(img_bytes)

        # 写元数据（图站读这个显示提示词）
        import json as _json
        rec = {
            "file": fn,
            "ts": ts,
            "prompt": positive,
            "negative": negative,
            "original": original,
            "level": level,
            "size": len(img_bytes),
            "meta": meta,
        }
        with open(_SITE_META, "a", encoding="utf-8") as f:
            f.write(_json.dumps(rec, ensure_ascii=False) + "\n")

        from urllib.parse import quote as _quote
        url = "%s/v/%s" % (_SITE_PUBLIC, _quote(fn))
        logger.warning("[draw] 图站已发布：%s（%d 字节）", url, len(img_bytes))
        return url
    except Exception as e:
        logger.warning("[draw] 图站发布失败：%s", e)
        return ""


# ── 压图（仅用于展示预览，不用于 ZIP 内原图）────────
def _compress_image(data: bytes, max_side: int = 1440, quality: int = 90) -> bytes:
    """压缩图片（发给聊天窗口预览用）。"""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        if im.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", im.size, (255, 255, 255))
            im_rgba = im.convert("RGBA")
            bg.paste(im_rgba, mask=im_rgba.split()[-1])
            im = bg
        elif im.mode != "RGB":
            im = im.convert("RGB")
        w, h = im.size
        if max(w, h) > max_side:
            if w >= h:
                im = im.resize((max_side, max(1, int(h * max_side / w))), Image.LANCZOS)
            else:
                im = im.resize((max(1, int(w * max_side / h)), max_side), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=quality, optimize=True)
        out = buf.getvalue()
        return out if 0 < len(out) < len(data) else data
    except Exception as e:
        logger.warning("[draw] 压图失败：%s", e)
        return data


def _is_send_timeout(e: Exception) -> bool:
    msg = str(e).lower()
    return ("send_msg timeout" in msg
            or ("websocket" in msg and "timeout" in msg)
            or ("networkerror" in msg and "timeout" in msg))


# ── AI 提示词构建 ─────────────────────────────────
def _merge_negative(base: str, extra: str) -> str:
    """合并负向词，去重（2026-11-07）。

    base: 固定质量负面词（QUALITY_NEG，858 字）
    extra: AI 生成的针对性排除词（如画风景时给 "1girl, 1boy, people"）

    返回：base + 不重复的 extra
    """
    seen = set()
    out = []
    for src_text in (base or "", extra or ""):
        for t in src_text.split(","):
            t = t.strip()
            if not t:
                continue
            k = t.lower()
            # 跳过裸的 nsfw 类词（用户 2026-11-07 要求）
            if k in ("nsfw", "explicit", "censored", "nude", "uncensored"):
                continue
            if k in seen:
                continue
            seen.add(k)
            out.append(t)
    return ", ".join(out)


_LAST_DRAW: dict[str, dict] = {}


def _sid(event: MessageEvent) -> str:
    if isinstance(event, GroupMessageEvent):
        return f"group_{event.group_id}"
    return f"private_{event.user_id}"


async def _prepare_chars(user_desc: str) -> tuple[list[dict], list[tuple[str, bytes, str]]]:
    """查全库角色视觉档案 + 联网补全 + 并发拉取/缓存官方参考图（最多 2 张）。"""
    chars = prompt_gen._find_characters(user_desc)
    if not chars:
        return [], []
    try:
        chars = list(await asyncio.gather(*(
            char_lookup.lookup_online(i["name"], i) for i in chars
        )))
    except Exception as e:
        logger.debug("[draw] 角色联网补全失败（忽略）：%s", e)

    refs: list[tuple[str, bytes, str]] = []
    try:
        got = await asyncio.gather(*(char_lookup.get_ref_image(c) for c in chars[:2]), return_exceptions=True)
        for ch, res in zip(chars[:2], got):
            if isinstance(res, tuple) and res[0]:
                refs.append((ch.get("name") or "角色", res[0], res[1]))
    except Exception as e:
        logger.debug("[draw] 参考图拉取失败（忽略）：%s", e)
    return chars, refs


async def _build_prompts(user_desc: str, chars: list[dict] | None = None) -> dict | None:
    """单步流式 LLM 生成 Anima 2.9B 正负提示词，失败退回本地词表。"""
    try:
        result = await prompt_gen.build(user_desc, analysis=None, char_info=chars)
        if result and result.get("positive"):
            logger.warning("[draw] Anima 提示词已生成（单步流式，正 %d / 负 %d 字）",
                           len(result["positive"]), len(result["negative"]))
            return result
        logger.warning("[draw] LLM 返回空，准备兜底")
    except Exception as e:
        logger.warning("[draw] 提示词生成失败：%s", e)

    logger.warning("[draw] LLM 生成失败，退回本地词表")
    try:
        result = prompt_gen.build_local(user_desc)
        if result and result.get("positive"):
            return result
    except Exception as e:
        logger.warning("[draw] 本地兜底也失败：%s", e)
    return None


# ── 命令拦截 ──────────────────────────────────────
_DRAW_PREFIXES = ("画：", "画:")
_GEMINI_PREFIXES = ("精画：", "精画:", "参考画：", "参考画:")
_ANIMA_PREFIXES = ("自由画：", "自由画:", "Anima画：", "Anima画:", "anima画：", "anima画:")
_EDIT_PREFIXES = ("改图：", "改图:", "修图：", "修图:", "重绘：", "重绘:", "二创：", "二创:")
_RAW_PREFIXES = ("正向提示词：", "正向提示词:",
                 "正面提示词：", "正面提示词:",
                 "正向词：", "正向词:")
_INFO_CMDS = ("画图信息", "上次画图", "画图提示词")


def _is_draw_cmd(event: MessageEvent) -> bool:
    text = event.get_plaintext().strip()
    if text in _INFO_CMDS:
        return True
    return (
        any(text.startswith(p) for p in _DRAW_PREFIXES)
        or any(text.startswith(p) for p in _GEMINI_PREFIXES)
        or any(text.startswith(p) for p in _ANIMA_PREFIXES)
        or any(text.startswith(p) for p in _EDIT_PREFIXES)
        or any(text.startswith(p) for p in _RAW_PREFIXES)
    )


async def _safe_send(msg, label: str = "") -> bool:
    """发送提示消息，失败不抛异常。"""
    try:
        await draw_cmd.send(msg)
        return True
    except Exception as e:
        _m = str(e)
        if "120" in _m or "rejected" in _m.lower():
            logger.warning("[draw] 提示消息被风控拦截（%s），继续出图", label or "?")
        else:
            logger.warning("[draw] 提示消息发送失败（%s）: %s", label or "?", _m[:80])
        return False


draw_cmd = on_message(rule=to_me() & Rule(_is_draw_cmd), priority=98, block=True)


@draw_cmd.handle()
async def _handle_draw(bot: Bot, event: MessageEvent):
    text = event.get_plaintext().strip()

    # 查看上次画图信息
    if text in _INFO_CMDS:
        info = _LAST_DRAW.get(_sid(event))
        if not info:
            await draw_cmd.finish("这个聊天里最近还没有画过图哦~")
        refs_str = "、".join(info.get("refs") or []) or "无"
        msg = (
            f"【最近一次生图信息】\n"
            f"时间：{info.get('time','')}\n"
            f"引擎：{info.get('engine','')}（{info.get('model','')}）\n"
            f"参考立绘：{refs_str}\n"
            f"分级：{info.get('level','')} | 尺寸：{info.get('size','')}\n"
            f"实际提示词：\n{info.get('prompt','')[:650]}"
        )
        await draw_cmd.finish(msg)

    # 1) 英文正向词直出（Anima）
    if any(text.startswith(p) for p in _RAW_PREFIXES):
        prefix = next(p for p in _RAW_PREFIXES if text.startswith(p))
        raw_prompt = text[len(prefix):].strip()
        if not raw_prompt:
            await draw_cmd.finish(
                "用法：@机器人 正向提示词：<英文提示词>\n"
                "例如：@机器人 正向提示词：1girl, silver hair, kimono, cherry blossom, masterpiece"
            )
        return await _run(bot, event, raw_prompt, is_raw=True, force_engine="latent")

    # 2) 手动强制精画（Gemini 3.1 + 官方参考图）
    if any(text.startswith(p) for p in _GEMINI_PREFIXES):
        prefix = next(p for p in _GEMINI_PREFIXES if text.startswith(p))
        desc = text[len(prefix):].strip()
        if not desc:
            await draw_cmd.finish("用法：@机器人 精画：<中文描述>（强制使用 Gemini 3.1 + 官方立绘参考图）")
        return await _run(bot, event, desc, is_raw=False, force_engine="gemini")

    # 3) 手动强制自由画（Anima 2.9B）
    if any(text.startswith(p) for p in _ANIMA_PREFIXES):
        prefix = next(p for p in _ANIMA_PREFIXES if text.startswith(p))
        desc = text[len(prefix):].strip()
        if not desc:
            await draw_cmd.finish("用法：@机器人 自由画：<中文描述>（强制使用 Anima 2.9B 引擎）")
        return await _run(bot, event, desc, is_raw=False, force_engine="latent")

    # 3.5) 带图/回复图片 改图与二创（Gemini 3.1 图生图）
    if any(text.startswith(p) for p in _EDIT_PREFIXES):
        prefix = next(p for p in _EDIT_PREFIXES if text.startswith(p))
        desc = text[len(prefix):].strip()
        if not desc:
            await draw_cmd.finish("用法：带图或回复一张图片，发 `@机器人 改图：<修改要求>`\n例如：回复图片后发 `@机器人 改图：改成夜晚赛博朋克风格`")
        return await _run_edit(bot, event, desc)

    # 4) 默认智能双引擎
    prefix = next(p for p in _DRAW_PREFIXES if text.startswith(p))
    desc = text[len(prefix):].strip()
    if not desc:
        await draw_cmd.finish(
            "用法：\n"
            "　@机器人 画：<中文描述>　　　　（智能双引擎：日常走 Gemini 参考图，成人向走 Anima）\n"
            "　@机器人 精画：<中文描述>　　　（强制 Gemini 3.1 + 官方立绘高还原）\n"
            "　@机器人 自由画：<中文描述>　　（强制 Anima 2.9B 二次元模型）\n"
            "　@机器人 正向提示词：<英文>　　（跳过 AI 直接出图）\n"
            "　@机器人 画图信息　　　　　　　（查看上次所用引擎与提示词）"
        )
    return await _run(bot, event, desc, is_raw=False, force_engine="")


async def _run(bot: Bot, event: MessageEvent, desc: str, is_raw: bool, force_engine: str = ""):
    """统一的智能双引擎生图流程：
      - auto（默认）：safe/suggestive 优先 Gemini 3.1 + 官方立绘参考图（拒出自动降级 Anima 2.9B）；
                     nsfw 与英文正向词直出直接走 Anima 2.9B。
    """
    limit_err = await _check_limits()
    if limit_err == "4":
        await draw_cmd.finish(f"今日生图已达上限（{await _daily_limit()} 张），明天再来~")
    if limit_err == "5":
        await draw_cmd.finish("当前同时生图的请求已满（2 个），稍后再试~")

    try:
        cfg_engine = (await database.get_setting("draw_engine", "auto") or "auto").strip().lower()
        pre_level, pre_matched = draw_censor.classify(desc if is_raw else "", original="" if is_raw else desc)

        if is_raw:
            chosen = "latent"
        elif force_engine:
            chosen = force_engine
        elif cfg_engine == "pollinations":
            chosen = "pollinations"
        elif cfg_engine == "latent":
            chosen = "latent"
        elif cfg_engine == "gemini":
            chosen = "gemini"
        else:
            # auto 智能路由：显式成人向直走 Anima，其余优先 Gemini 参考图
            chosen = "latent" if pre_level == "nsfw" else "gemini"

        # 尽早发「正在画图」动图，减少用户等待焦虑
        if not await _safe_send(MessageSegment.image(_gif_url(2)), "2.gif"):
            await _safe_send("开始画图……", "文字提示")

        chars: list[dict] = []
        refs: list[tuple[str, bytes, str]] = []
        if not is_raw:
            chars, refs = await _prepare_chars(desc)

        img_bytes: bytes | None = None
        used_engine = chosen
        used_model = ""
        positive = ""
        negative = ""
        note = ""
        analysis: dict = {}
        level, matched = pre_level, pre_matched
        w, h = 0, 0

        # ═══ 引擎 A：Gemini 3.1 Flash Image + 官方立绘参考图 ═══
        if chosen == "gemini":
            try:
                img_bytes, positive = await gemini_draw.generate(
                    desc, chars=chars, ref_images=refs
                )
                used_engine = "gemini"
                used_model = (await database.get_setting("gemini_draw_model", "") or gemini_draw.DEFAULT_MODEL).strip()
                note = f"Gemini 参考图模式（参考立绘：{', '.join(r[0] for r in refs) or '无'}）"
                try:
                    from PIL import Image as _PILImg
                    _im = _PILImg.open(io.BytesIO(img_bytes))
                    w, h = _im.size
                except Exception:
                    w, h = 0, 0
                logger.warning("[draw] Gemini 出图成功：%d KB (%dx%d, refs=%d) | 原文：%s",
                               len(img_bytes) // 1024, w, h, len(refs), desc[:40])
            except Exception as ge:
                logger.warning("[draw] Gemini 拒出/失败（%s），自动降级 Anima 2.9B", str(ge)[:120])
                if force_engine == "gemini":
                    await _safe_send(f"Gemini 精画未能生成（{str(ge)[:60]}），已自动改用 Anima 引擎重画……", "降级提示")
                chosen = "latent"

        # ═══ 引擎 B：Anima 2.9B (latent.moe) / Pollinations ═══
        if img_bytes is None:
            if is_raw:
                positive = desc
                negative = latent_draw.undesired_for_model(latent_draw.DEFAULT_MODEL)
                note = "（用户直接提供的提示词，未经 AI 改写）"
            else:
                prompts = await _build_prompts(desc, chars=chars)
                if not prompts:
                    try:
                        await draw_cmd.send(MessageSegment.image(_gif_url(1)))
                    except Exception:
                        await _safe_send("提示词生成失败", "失败提示")
                    return
                positive = prompts["positive"]
                note = prompts.get("note") or ""
                analysis = prompts.get("analysis") or {}
                _ai_neg = (prompts.get("negative") or "").strip()
                # 使用精简的 Anima 负向词，不再硬塞 858 字旧版 QUALITY_NEG
                negative = _merge_negative(latent_draw.undesired_for_model(latent_draw.DEFAULT_MODEL), _ai_neg)

            level, matched = draw_censor.classify(positive, original=desc)
            logger.warning("[draw] Anima 分级=%s（命中 %s）| 正向前120字：%s",
                           level, matched or "无", positive[:120])

            if chosen == "pollinations":
                w, h = pollinations_draw.pick_size(desc + " " + positive)
                img_bytes = await pollinations_draw.generate(positive, seed=0, width=w, height=h)
                used_engine = "pollinations"
                used_model = "sana"
            else:
                w, h = latent_draw.pick_size(desc + " " + positive)
                img_bytes = await latent_draw.generate(positive, negative, width=w, height=h, level=level)
                used_engine = "latent"
                used_model = latent_draw.DEFAULT_MODEL

            logger.info("[draw] 出图 %d KB（引擎 %s, %dx%d）", len(img_bytes) // 1024, used_engine, w, h)

        # 记录本次画图信息供 @机器人 画图信息 查询
        _LAST_DRAW[_sid(event)] = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "engine": used_engine,
            "model": used_model,
            "refs": [r[0] for r in refs] if used_engine == "gemini" else [],
            "size": f"{w}x{h}" if w and h else "自动",
            "level": f"{level}（{draw_censor.LEVEL_CN.get(level, level)}）",
            "prompt": positive,
        }

        meta = {
            "生成时间": time.strftime("%Y-%m-%d %H:%M:%S"),
            "模式": "直接提示词" if is_raw else f"{used_engine} ({used_model})",
            "原始输入": desc[:200],
            "引擎": used_engine,
            "参考立绘": ", ".join(r[0] for r in refs) if (used_engine == "gemini" and refs) else "无",
            "尺寸": f"{w}x{h}" if w and h else "自动",
            "内容分级": f"{level}（{draw_censor.LEVEL_CN.get(level, level)}）",
            "说明": note,
        }
        if matched:
            meta["命中标签"] = ", ".join(matched)

        zip_bytes = _build_zip(img_bytes, positive, negative, meta)

        # ═══ 按分级决定发送方式 ═══
        if draw_censor.should_send_as_zip(level):
            site_url = await _publish_to_image_site(
                img_bytes, positive, negative, desc, level, meta)
            if site_url:
                try:
                    await draw_cmd.send("图片已生成")
                    logger.warning("[draw] 成人向内容已存图站（不发链接）")
                except Exception as e:
                    logger.warning("[draw] 提示发送失败：%s", e)
            else:
                ts = time.strftime("%m%d_%H%M%S")
                ok = await _send_zip(bot, event, zip_bytes, "生图_%s.zip" % ts)
                if not ok:
                    try:
                        await draw_cmd.send("（成人向内容）发送失败，请稍后重试。\n提示词：\n" + positive[:600])
                    except Exception:
                        pass
        else:
            try:
                small = _compress_image(img_bytes)
                await draw_cmd.send(MessageSegment.image(io.BytesIO(small)))
                logger.info("[draw] 直接发图 %d KB（引擎 %s，分级 %s）", len(small) // 1024, used_engine, level)
            except Exception as send_err:
                if _is_send_timeout(send_err):
                    logger.warning("[draw] 发图超时（可能已发出）：%s", send_err)
                else:
                    logger.warning("[draw] 发图失败（%s），改发压缩包", send_err)
                    ts = time.strftime("%m%d_%H%M%S")
                    await _send_zip(bot, event, zip_bytes, "生图_%s.zip" % ts)

    except Exception as e:
        logger.warning("[draw] 生图失败：%s: %s", type(e).__name__, e)
        try:
            await draw_cmd.send(MessageSegment.image(_gif_url(3)))
        except Exception:
            await _safe_send(f"画图失败：{type(e).__name__}", "失败提示")
    finally:
        await _release_queue()


async def _extract_source_images(bot: Bot, event: MessageEvent) -> list[tuple[bytes, str]]:
    """从当前消息或被回复的消息中提取 1~2 张待修改原图，转为 <=1280px JPEG。"""
    import httpx
    urls: list[str] = []

    def _collect_from_segs(segs):
        for seg in segs or []:
            stype = seg.get("type") if isinstance(seg, dict) else getattr(seg, "type", "")
            sdata = seg.get("data") if isinstance(seg, dict) else getattr(seg, "data", {})
            if stype == "image" and isinstance(sdata, dict):
                u = sdata.get("url") or sdata.get("file") or ""
                if isinstance(u, str) and u.startswith("http") and u not in urls:
                    urls.append(u)

    _collect_from_segs(event.message)
    if not urls and getattr(event, "reply", None):
        _collect_from_segs(event.reply.message)
    if not urls:
        for seg in event.message:
            if seg.type == "reply":
                rid = seg.data.get("id")
                if rid:
                    try:
                        msg_info = await bot.call_api("get_msg", message_id=int(rid))
                        _collect_from_segs((msg_info or {}).get("message") or [])
                    except Exception:
                        pass
                break

    out: list[tuple[bytes, str]] = []
    if not urls:
        return out
    async with httpx.AsyncClient(timeout=18, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://qun.qq.com/"}) as cli:
        for u in urls[:2]:
            try:
                r = await cli.get(u)
                if r.status_code == 200 and len(r.content) >= 2000:
                    jpg = char_lookup._normalize_ref_bytes(r.content, max_side=1280)
                    if jpg:
                        out.append((jpg, "image/jpeg"))
            except Exception as e:
                logger.debug("[draw] 改图原图下载失败: %s", e)
    return out


async def _run_edit(bot: Bot, event: MessageEvent, desc: str):
    """基于原图的图生图 / 改图 / 二创流程（Gemini 3.1 Flash Image）。"""
    limit_err = await _check_limits()
    if limit_err == "4":
        await draw_cmd.finish(f"今日生图已达上限（{await _daily_limit()} 张），明天再来~")
    if limit_err == "5":
        await draw_cmd.finish("当前同时生图的请求已满（2 个），稍后再试~")

    try:
        src_imgs = await _extract_source_images(bot, event)
        if not src_imgs:
            await _safe_send("请带图发消息，或**回复一张带图的消息**后再发送 `@机器人 改图：<要求>` 哦~", "改图缺图")
            return

        if not await _safe_send(MessageSegment.image(_gif_url(2)), "2.gif"):
            await _safe_send("正在改图……", "改图提示")

        # 若修改要求里提到了库内角色（例如“把人物换成芙宁娜”），自动附带其官方立绘参考图
        chars, refs = await _prepare_chars(desc)
        img_bytes, actual_prompt = await gemini_draw.edit_image(
            desc, src_imgs, chars=chars, ref_images=refs[:1],
        )
        w, h = 0, 0
        try:
            from PIL import Image as _PILImg
            w, h = _PILImg.open(io.BytesIO(img_bytes)).size
        except Exception:
            pass

        _LAST_DRAW[_sid(event)] = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "engine": "gemini-edit",
            "model": (await database.get_setting("gemini_draw_model", "") or gemini_draw.DEFAULT_MODEL).strip(),
            "refs": [f"原图×{len(src_imgs)}"] + [r[0] for r in refs[:1]],
            "size": f"{w}x{h}" if w and h else "自动",
            "level": "safe（改图/二创）",
            "prompt": actual_prompt,
        }

        small = _compress_image(img_bytes)
        await draw_cmd.send(MessageSegment.image(io.BytesIO(small)))
        logger.warning("[draw] 改图成功 %d KB (%dx%d, src=%d, refs=%d) | 要求：%s",
                       len(small) // 1024, w, h, len(src_imgs), len(refs[:1]), desc[:40])
    except Exception as e:
        logger.warning("[draw] 改图失败：%s: %s", type(e).__name__, e)
        await _safe_send(f"改图未能生成（{str(e)[:60]}），可以换个描述或换一张图试试~", "改图失败")
    finally:
        await _release_queue()
