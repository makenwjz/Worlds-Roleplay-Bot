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

from core import latent_draw, pollinations_draw, prompt_gen, database, draw_censor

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
def _compress_image(data: bytes, max_side: int = 1280, quality: int = 88) -> bytes:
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


async def _build_prompts(user_desc: str) -> dict | None:
    """分析需求 → 生成正负提示词组。

    ═══ 2026-11-01 18:00 修订 ═══
    之前按分级分流：nsfw 直接走本地词表。那是**流式破限成功之前**的策略 ——
    当时 LLM 调不动，只能靠词表。

    但 17:32 已实测确认「流式 + 破限词」能正常生成成人向提示词
    （6/6 成功，标签带权重、有场景构图细节）。旧分流成了瓶颈：
    用户描述的「一手提裙角」「半脱」「床边」全被词表丢掉了。

    所以现在统一：**所有内容都先走 LLM 流式**，失败才退回本地词表。
    分级只决定「发图还是发图站」，不决定「怎么生成提示词」。
    """
    # ① 主路径：LLM 流式（对成人向同样有效，破限词已就位）
    try:
        analysis = await prompt_gen.analyze(user_desc)
        result = await prompt_gen.build(user_desc, analysis)
        if result and result.get("positive"):
            logger.warning("[draw] 提示词已生成（LLM流式，正 %d / 负 %d 字）",
                           len(result["positive"]), len(result["negative"]))
            return result
        logger.warning("[draw] LLM 返回空，准备兜底")
    except Exception as e:
        logger.warning("[draw] 提示词生成失败：%s", e)

    # ④ LLM 失败 → 本地词表兜底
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
# 2026-11-06：加「正面提示词」「提示词」等别名
# （用户实际打过「正面提示词：」，但原来只认「正向」，没匹配上）
_RAW_PREFIXES = ("正向提示词：", "正向提示词:",
                 "正面提示词：", "正面提示词:",
                 "正向词：", "正向词:")


def _is_draw_cmd(event: MessageEvent) -> bool:
    text = event.get_plaintext().strip()
    return (any(text.startswith(p) for p in _DRAW_PREFIXES)
            or any(text.startswith(p) for p in _RAW_PREFIXES))


async def _safe_send(msg, label: str = "") -> bool:
    """发送提示消息，失败不抛异常。

    2026-11-05：QQ 风控会返回 result=120 拒绝发送。
    这类失败不该中断出图流程 —— 提示消息发不出去顶多用户看不到进度，
    但图还是要画出来的。
    """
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

    # ═══ 模式判断 ═══
    is_raw = any(text.startswith(p) for p in _RAW_PREFIXES)
    if is_raw:
        prefix = next(p for p in _RAW_PREFIXES if text.startswith(p))
        raw_prompt = text[len(prefix):].strip()
        if not raw_prompt:
            await draw_cmd.finish(
                "用法：@机器人 正向提示词：<英文提示词>\n"
                "例如：@机器人 正向提示词：1girl, silver hair, kimono, cherry blossom, masterpiece\n"
                "（这个模式不走 AI，直接把提示词拿去出图）")
        return await _run(bot, event, raw_prompt, is_raw=True)

    prefix = next(p for p in _DRAW_PREFIXES if text.startswith(p))
    desc = text[len(prefix):].strip()
    if not desc:
        await draw_cmd.finish(
            "用法：\n"
            "　@机器人 画：<中文描述>　　　　（AI 分析后出图）\n"
            "　@机器人 正向提示词：<英文>　　（跳过 AI 直接出图）\n"
            "例如：@机器人 画：银发少女站在樱花树下")
    return await _run(bot, event, desc, is_raw=False)


async def _run(bot: Bot, event: MessageEvent, desc: str, is_raw: bool):
    """统一的生图流程。is_raw=True 时跳过 AI 分析。"""
    limit_err = await _check_limits()
    if limit_err == "4":
        await draw_cmd.finish(f"今日生图已达上限（{await _daily_limit()} 张），明天再来~")
    if limit_err == "5":
        await draw_cmd.finish("当前同时生图的请求已满（2 个），稍后再试~")

    try:
        # ═══ 提示词 ═══
        if is_raw:
            positive = desc
            negative = latent_draw.QUALITY_NEG
            note = "（用户直接提供的提示词，未经 AI 改写）"
            analysis = {}
        else:
            prompts = await _build_prompts(desc)
            if not prompts:
                try:
                    await draw_cmd.send(MessageSegment.image(_gif_url(1)))
                except Exception:
                    await _safe_send("提示词生成失败", "失败提示")
                return
            positive = prompts["positive"]
            note = prompts.get("note") or ""
            analysis = prompts.get("analysis") or {}

            # ═══ 负向提示词（2026-11-07 改）═══
            # 原来：固定串 + AI 负向词只写进 note（等于扔了）
            # 现在：固定串 + AI 的针对性排除（去重合并）
            #   例如画风景时 AI 会给 "1girl, 1boy, people, humans"
            #   画单人时给 "multiple girls, multiple boys, crowd"
            # 用户要求：负向不要 nsfw 相关词（QUALITY_NEG 里已无）
            _ai_neg = (prompts.get("negative") or "").strip()
            negative = _merge_negative(latent_draw.QUALITY_NEG, _ai_neg)
            if _ai_neg:
                note = (note + " | 已合并 AI 负向词").strip(" |")

        logger.info("[draw] 正向：%s", positive[:200])

        # ═══ 画图中提示（失败不影响出图）═══
        # 2026-11-05 修：原来 except 里又 send 一次，第二次失败直接崩。
        if not await _safe_send(MessageSegment.image(_gif_url(2)), "2.gif"):
            await _safe_send("开始画图……", "文字提示")

        # ═══ 内容分级（2026-11-07 移到出图之前）═══
        # 必须先分级再出图 —— 因为分级决定用哪个模型（双模型切换）。
        # 2026-11-06 的 bug：这里原来在出图之后，导致 `level` 未定义就传进 generate()。
        #
        # 2026-11-01 修：**同时检查用户原始输入**。
        # 之前只查 LLM 改写后的英文，中文露骨请求被改写成干净英文后漏判，
        # 导致成人向内容直接在群里发图（用户实际遇到的 bug）。
        level, matched = draw_censor.classify(positive, original=desc)
        logger.warning("[draw] 分级=%s（命中 %s）| 原文前40字：%s",
                       level, matched or "无", (desc or "")[:40])

        # ═══ 出图 ═══
        engine = (await database.get_setting("draw_engine", "latent") or "latent").strip().lower()
        if engine == "pollinations":
            w, h = pollinations_draw.pick_size(desc + " " + positive)
            img_bytes = await pollinations_draw.generate(positive, seed=0, width=w, height=h)
        else:
            w, h = latent_draw.pick_size(desc + " " + positive)
            img_bytes = await latent_draw.generate(positive, negative, width=w, height=h, level=level)

        logger.info("[draw] 出图 %d 字节（引擎 %s，%dx%d）", len(img_bytes), engine, w, h)

        # ═══ 打包 ═══
        meta = {
            "生成时间": time.strftime("%Y-%m-%d %H:%M:%S"),
            "模式": "直接提示词" if is_raw else "AI 分析",
            "原始输入": desc[:200],
            "引擎": engine,
            "尺寸": "%dx%d" % (w, h),
            "内容分级": "%s（%s）" % (level, draw_censor.LEVEL_CN.get(level, level)),
            "说明": note,
        }
        if matched:
            meta["命中标签"] = ", ".join(matched)
        if analysis:
            # 把 AI 拆解的字段也写进去，方便调参
            cn = {"subject": "主体", "count": "数量", "appearance": "外貌",
                  "outfit": "服饰", "expression": "表情", "pose": "动作",
                  "scene": "场景", "lighting": "光线", "composition": "构图",
                  "style": "风格", "orientation": "画幅", "mood": "情绪"}
            for k, v in analysis.items():
                if v and v != "无":
                    meta[cn.get(k, k)] = str(v)[:80]

        zip_bytes = _build_zip(img_bytes, positive, negative, meta)

        # ═══ 按分级决定发送方式 ═══
        # nsfw（成人向）→ 压缩包（避免群里直接露骨）
        # safe/suggestive → 直接发图
        if draw_censor.should_send_as_zip(level):
            # ═══ 成人向：发图站链接（2026-11-01 改）════
            # 压缩包在 QQ 群里「点击下载提示失效」，不可靠。
            # 改为存到独立图站，群里只发短链接，点开直接看。
            site_url = await _publish_to_image_site(
                img_bytes, positive, negative, desc, level, meta)

            if site_url:
                # 2026-11-01 19:20：用户要求不发链接，只回一句已生成
                try:
                    await draw_cmd.send("图片已生成")
                    logger.warning("[draw] 成人向内容已存图站（不发链接）")
                except Exception as e:
                    logger.warning("[draw] 提示发送失败：%s", e)
            else:
                # 图站失败 → 退回压缩包
                ts = time.strftime("%m%d_%H%M%S")
                ok = await _send_zip(bot, event, zip_bytes, "生图_%s.zip" % ts)
                if ok:
                    logger.warning("[draw] 图站失败，已退回压缩包")
                else:
                    # 都失败 → 只发文字，绝不直接发原图
                    try:
                        await draw_cmd.send(
                            "（成人向内容）发送失败，请稍后重试。\n提示词：\n"
                            + positive[:600])
                        logger.warning("[draw] 图站+压缩包都失败，已退回文字")
                    except Exception as e:
                        logger.warning("[draw] 退回文字也失败：%s", e)
        else:
            # 全年龄 / 轻度暗示 → 直接发图
            try:
                small = _compress_image(img_bytes)
                await draw_cmd.send(MessageSegment.image(io.BytesIO(small)))
                logger.info("[draw] 直接发图 %d 字节（分级 %s）", len(small), level)
            except Exception as send_err:
                if _is_send_timeout(send_err):
                    logger.warning("[draw] 发图超时（可能已发出）：%s", send_err)
                else:
                    # 发图失败 → 退回压缩包（至少内容能送达）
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
