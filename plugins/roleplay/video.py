"""视频解析下载插件 — 群里发视频链接（B站/抖音/快手/油管等）或直接发视频消息时自动检测处理。

触发：
1. 消息包含任意视频分享链接 → 解析下载并发送视频到群里
2. 群里直接发视频消息（video 段）→ 转存到本地并重新发送（"导出来发到群里"）

规则：限制时长 5 分钟 / 200MB；失败静默不打扰。
"""

import asyncio
import io
import logging
import os
import re
import shutil
from datetime import datetime, timedelta

from nonebot import get_driver, logger, on_message
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, MessageEvent, MessageSegment

from core import database, video_dl

# 视频目录（清理用）
_VIDEO_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "videos")


# ── 每 2 小时清理所有视频（避免群太多占空间）────────────────
async def _cleanup_videos_loop():
    while True:
        try:
            await asyncio.sleep(2 * 3600)  # 每 2 小时
            # 清理 videos 目录
            try:
                if os.path.isdir(_VIDEO_DIR):
                    n = 0
                    for f in os.listdir(_VIDEO_DIR):
                        try:
                            os.remove(os.path.join(_VIDEO_DIR, f))
                            n += 1
                        except Exception:
                            pass
                    logger.info(f"[video] 定时清理完成，删除 {n} 个视频文件")
            except Exception as e:
                logger.warning(f"[video] 清理视频失败: {e}")
        except Exception as e:
            logger.warning(f"[video] 清理循环异常: {e}")
            await asyncio.sleep(3600)


_driver = get_driver()


# 持有清理任务引用，防止被 GC 回收
_cleanup_task = None


@_driver.on_startup
async def _start_cleanup():
    global _cleanup_task
    _cleanup_task = asyncio.create_task(_cleanup_videos_loop())

_dl_sem = asyncio.Semaphore(2)

_URL_RE = re.compile(r"https?://[^\s]+")

# 常见视频站点域名（有链接时优先处理这些；其他链接不打扰）
_VIDEO_HOSTS = (
    "bilibili.com", "b23.tv", "bili2233.cn", "bili22.cn", "bili23.cn", "bili33.cn", "acg.tv",
    "bilibili", "douyin.com", "iesdouyin", "kuaishou.com",
    "youtube.com", "youtu.be", "weibo.com", "xiaohongshu.com", "xhslink.com", "tiktok.com",
    # 2026-11-04：LOFTER（同人图/文，走专门的解析分支，不是视频）
    "lofter.com",
)

# 触发：含视频链接 或 视频消息段
video_matcher = on_message(priority=40, block=False)


def _is_video_url(url: str) -> bool:
    return any(h in url for h in _VIDEO_HOSTS)


def _extract_card_url(seg) -> str | None:
    """从 QQ 小程序/分享卡片（json 段）提取跳转链接（qqdocurl / url）。"""
    import json as _json
    try:
        data = seg.data.get("data") or ""
        card = _json.loads(data)
    except Exception:
        return None
    # 常见结构：meta.detail_1.qqdocurl / meta.detail_1.url / config.url / 顶层 url
    candidates = []
    meta = card.get("meta") or {}
    for v in meta.values():
        if isinstance(v, dict):
            for k in ("qqdocurl", "url", "jumpUrl", "newsUrl"):
                if v.get(k):
                    candidates.append(v[k])
    cfg = card.get("config") or {}
    if isinstance(cfg, dict):
        for k in ("url", "jumpUrl", "qqdocurl"):
            if cfg.get(k):
                candidates.append(cfg[k])
    if card.get("url"):
        candidates.append(card["url"])
    # 优先取第一个命中视频站点的链接，避免被前面的无关 URL 遮蔽
    first_url = None
    for u in candidates:
        if isinstance(u, str) and _URL_RE.search(u):
            matched = _URL_RE.search(u).group(0).strip()
            if _is_video_url(matched):
                return matched
            if first_url is None:
                first_url = matched
    return first_url


def _safe_name(s: str, n: int = 24) -> str:
    """文件名安全化（去特殊字符）。"""
    import re as _re
    s = _re.sub(r'[\\/:*?"<>|\n\r\t]', "", s or "")
    return (s.strip()[:n] or "lofter")


def _build_txt(info: dict) -> str:
    """把 LOFTER 帖子生成为 txt 文件，返回路径。"""
    try:
        import time as _t
        _dir = "/opt/qq-roleplay-bot/data/lofter_out"
        os.makedirs(_dir, exist_ok=True)
        title = (info.get("title") or "无标题").strip()
        author = (info.get("author") or "").strip()
        tags = info.get("tags") or []
        url = info.get("url") or ""
        text = (info.get("text") or "").strip()

        lines = [title, "=" * 40, ""]
        if author:
            lines.append("作者：" + author)
        if tags:
            lines.append("标签：" + " ".join("#" + t for t in tags[:10]))
        if url:
            lines.append("原文：" + url)
        lines += ["", "-" * 40, ""]
        lines.extend(text.split("\n"))

        _p = os.path.join(_dir, "lofter_%d.txt" % int(_t.time() * 1000))
        with open(_p, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        logger.debug(f"[lofter] TXT 已生成: {os.path.basename(_p)} ({len(text)} 字)")
        return _p
    except Exception as e:
        logger.warning(f"[lofter] TXT 生成失败: {str(e)[:80]}")
        return ""


async def _send_lofter(url: str) -> bool:
    """处理 LOFTER 链接。返回 True 表示已处理（不管成功失败）。

    三条分支：
      · 纯图帖   → 图合并成一条发
      · 有文帖   → 生成 PDF 发
      · 合集     → 渲染卡片发
    """
    try:
        from core import lofter, lofter_render
    except ImportError as e:
        logger.warning(f"[lofter] 模块不可用: {e}")
        return False

    if not lofter.is_lofter(url):
        return False

    logger.debug(f"[lofter] 开始处理: {url[:90]}")

    # 限流检查
    if lofter.rate_limited():
        logger.debug(f"[lofter] 限流冷却中，静默（还剩 {lofter.ratelimit_remaining()}s）")
        return True

    try:
        info = await lofter.fetch(url)
    except Exception as e:
        logger.warning(f"[lofter] 解析异常: {str(e)[:100]}")
        return True

    if not info:
        logger.warning("[lofter] 解析失败，静默")
        return True

    try:
        # ═══ 分支 ①：合集 → 卡片 ═══
        if info.get("kind") == "collection":
            logger.debug(f"[lofter] 合集: {info.get('name')} ({info.get('post_count')} 篇)")
            card = await lofter_render.render_collection_card(info)
            if card:
                # 卡片放到 web 目录，用 URL 发（比 base64 轻，且和视频一致）
                try:
                    _serve = "/opt/qq-roleplay-bot/data/lofter_web"
                    os.makedirs(_serve, exist_ok=True)
                    _fn = os.path.basename(card)
                    _dst = os.path.join(_serve, _fn)
                    try:
                        import shutil as _sh
                        _sh.copy2(card, _dst)
                    except Exception:
                        _dst = card
                    _url = f"http://host.docker.internal:8080/lofter_out/{os.path.basename(_dst)}"
                    await video_matcher.send(MessageSegment.image(_url))
                    logger.debug(f"[lofter] 合集卡片已发送: {_url}")
                except Exception as e:
                    logger.warning(f"[lofter] 卡片发送失败，改用 base64: {str(e)[:60]}")
                    try:
                        import base64 as _b64
                        with open(card, "rb") as f:
                            await video_matcher.send(MessageSegment.image(
                                "base64://" + _b64.b64encode(f.read()).decode()))
                    except Exception as e2:
                        logger.warning(f"[lofter] base64 也失败: {str(e2)[:60]}")
                finally:
                    try:
                        os.remove(card)
                    except Exception:
                        pass
            return True

        # ═══ 分支 ②：单篇（2026-11-05 重写）═══
        # 用户要求：图片以消息形式发出；文字少发消息，文字多发 txt
        images = info.get("images") or []
        text = (info.get("text") or "").strip()
        title = (info.get("title") or "").strip()

        logger.debug(f"[lofter] 单篇: {title[:40]} | 图 {len(images)} | 文 {len(text)} 字")

        # ── ②-a 先发图片（不管有没有文字，有图就发）──
        if images:
            try:
                from nonebot.adapters.onebot.v11 import Message as _MsgImg
                _mi = _MsgImg()
                _imgn = 0
                for _iu in images[:9]:
                    try:
                        _mi += MessageSegment.image(_iu)
                        _imgn += 1
                    except Exception:
                        continue
                if _imgn:
                    await video_matcher.send(_mi)
                    logger.debug(f"[lofter] 图片已发送（{_imgn} 张，1 条消息）")
                    await asyncio.sleep(0.8)      # 间隔，避免两条消息粘一起
            except Exception as e:
                logger.warning(f"[lofter] 图片发送失败: {str(e)[:80]}")

        # ── ②-b 再发文字：少发消息，多发 txt ──
        if text:
            # 读阈值（默认 300 字）
            _th = 300
            try:
                _raw = await database.get_setting("lofter_txt_threshold", "300")
                _th = max(50, int(float(_raw or 300)))
            except Exception:
                pass

            if len(text) < _th:
                # 文字少 → 直接发消息
                try:
                    _body = f"《{title}》\n\n{text}" if title else text
                    if len(_body) > 2000:
                        _body = _body[:2000] + "…"
                    await video_matcher.send(_body)
                    logger.debug(f"[lofter] 文字已发送（{len(text)} 字 < {_th}，走消息）")
                    return True
                except Exception as e:
                    logger.warning(f"[lofter] 文字发送失败: {str(e)[:80]}")
            else:
                # 文字多 → 生成 txt
                try:
                    _txt = _build_txt(info)
                    if _txt:
                        import base64 as _b64t
                        with open(_txt, "rb") as f:
                            _data = f.read()
                        await video_matcher.send(
                            MessageSegment("file", {
                                "file": "base64://" + _b64t.b64encode(_data).decode(),
                                "name": f"{_safe_name(title)}.txt",
                            }))
                        logger.debug(f"[lofter] TXT 已发送（{len(text)} 字 >= {_th}）")
                        try:
                            os.remove(_txt)
                        except Exception:
                            pass
                        return True
                except Exception as e:
                    logger.debug(f"[lofter] TXT 发送失败: {str(e)[:80]}，降级发消息")
                    try:
                        await video_matcher.send(
                            f"《{title}》\n\n{text[:1800]}…")
                        return True
                    except Exception:
                        pass
        else:
            # 没文字，只有图 → 图片已经发了
            if images:
                return True

        # ②-c 什么都没有
        logger.debug(f"[lofter] 无可用内容（图{len(images)} 文{len(text)}），静默")
        return True

    except Exception as e:
        logger.warning(f"[lofter] 处理异常: {str(e)[:120]}")
        return True


async def _download_and_send(bot: Bot, url: str):
    """下载视频（链接）并发送到当前群。成功发视频；失败静默不打扰。"""
    logger.debug(f"[video] 开始下载处理: {url[:100]}")

    # ═══ LOFTER 单独处理（2026-11-04，不占视频下载信号量）═══
    if "lofter.com" in (url or ""):
        handled = await _send_lofter(url)
        if handled:
            return

    filepath, err = None, ""
    try:
        # 仅在下载阶段占用信号量（最多 2 并发），发送上传阶段释放，避免单个大视频上传堵死其他群
        async with _dl_sem:
            filepath, err = await asyncio.wait_for(
                video_dl.download_video(url), timeout=200)
        logger.debug(f"[video] 下载结果: path={filepath} err={err!r}")

        if err and err.startswith("NO_VIDEO_CN:"):
            logger.debug(f"[video] 非视频链接，静默不回复: {err[12:60]}")
            return

        if err and err.startswith("NO_VIDEO:"):
            _u = err[len("NO_VIDEO:"):] or url
            imgs = []
            try:
                imgs = video_dl.get_cached_xhs_images(_u)
            except Exception:
                imgs = []
            if not imgs:
                try:
                    imgs = await video_dl.fetch_xhs_images(_u, limit=9)
                except Exception as _ie:
                    logger.warning(f"[video] 提取图文失败: {_ie}")
            if imgs:
                try:
                    from nonebot.adapters.onebot.v11 import Message as _Msg
                    _m = _Msg()
                    _ok = 0
                    for _iu in imgs:
                        try:
                            _m += MessageSegment.image(_iu)
                            _ok += 1
                        except Exception:
                            continue
                    if _ok:
                        await video_matcher.send(_m)
                        logger.debug(f"[video] 图文笔记已发送（{_ok} 张图，合成 1 条消息）")
                        return
                except Exception as _me:
                    logger.warning(f"[video] 多图合并发送失败，降级逐张发: {_me}")
                    _sent = 0
                    for _iu in imgs:
                        try:
                            await video_matcher.send(MessageSegment.image(_iu))
                            _sent += 1
                        except Exception as _se:
                            logger.warning(f"[video] 单张发送失败: {_se}")
                        await asyncio.sleep(0.5)
                    if _sent:
                        logger.debug(f"[video] 降级逐张发送成功 {_sent} 张")
                        return

            logger.warning("[video] 图文笔记但提取不到内容，静默不回复")
            return

        if err:
            logger.warning(f"[video] 下载失败，静默不回复: {err[:80]}")
            return
        fname = filepath.rsplit("/", 1)[-1]
        vurl = f"http://host.docker.internal:8080/videos/{fname}"
        await video_matcher.send(MessageSegment.video(file=vurl))
        logger.debug(f"[video] 视频已发送: {fname}")
    except asyncio.TimeoutError:
        logger.warning("[video] 下载超时，静默不回复（信号量已释放）")
    except Exception as e:
        logger.warning(f"[video] 视频处理失败（可能已发出）: {e}")


@video_matcher.handle()
async def _handle_video(bot: Bot, event: MessageEvent):
    # 黑白名单群：控制哪些群允许下载视频
    # mode: all=所有群 / blacklist=除黑名单外 / whitelist=仅白名单群
    # 未显式设置模式时：填了白名单→白名单模式；填了黑名单→黑名单模式；都空→all
    try:
        if isinstance(event, GroupMessageEvent):
            gid = str(event.group_id)
            mode = (await database.get_setting("video_dl_mode", "")).strip().lower()
            black = (await database.get_setting("video_blacklist_groups", "")).strip()
            white = (await database.get_setting("video_whitelist_groups", "")).strip()
            if mode not in ("all", "blacklist", "whitelist"):
                if white:
                    mode = "whitelist"
                elif black:
                    mode = "blacklist"
                else:
                    mode = "all"
            if mode == "blacklist":
                if black and gid in {g.strip() for g in black.split(",") if g.strip()}:
                    return  # 黑名单群跳过
            elif mode == "whitelist":
                if gid not in {g.strip() for g in white.split(",") if g.strip()}:
                    return  # 不在白名单的群跳过
            # mode=all：所有群都处理
    except Exception:
        pass

    # 强制调试：无条件输出（warning 级别必然可见）
    logger.debug(f"[video] handler执行 seg_types={[seg.type for seg in event.message]}")

    # 0) QQ 小程序/分享卡片（json 段）→ 解析跳转链接，若是视频则下载
    json_segs = [seg for seg in event.message if seg.type == "json"]
    if json_segs:
        # 调试：打印卡片完整 json（定位 qqdocurl 结构）
        try:
            logger.info(f"[video] 卡片完整json: {(json_segs[0].data.get('data') or '')[:1500]}")
        except Exception:
            pass
        card_url = _extract_card_url(json_segs[0])
        if card_url:
            logger.info(f"[video] 卡片解析出链接: {card_url[:150]}")
            if _is_video_url(card_url):
                await _download_and_send(bot, card_url)
            return
        # 卡片无视频链接：不打扰，放行
        return

    # 1) 群里直接发的视频消息段 → 不自动转发（避免"别人发视频、机器人又发一遍"）
    video_segs = [seg for seg in event.message if seg.type == "video"]
    if video_segs:
        return

    # 2) 视频分享链接 → 解析下载
    text = event.get_plaintext().strip()
    m = _URL_RE.search(text)
    if not m:
        return
    url = m.group(0).strip("，。；!！?？)】】")
    if not _is_video_url(url):
        return  # 非视频站点链接，放行

    await _download_and_send(bot, url)
