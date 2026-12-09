"""B 站视频下载模块 — 用 yt-dlp 解析分享链接并下载（限制时长/大小，避免超限）。

支持：B 站普通/短链（b23.tv）、BV 号直链、其他 yt-dlp 支持站点。
"""
import logging
import os

# 整次下载的总超时（秒）
DOWNLOAD_TOTAL_TIMEOUT = 180
import re
import subprocess

logger = logging.getLogger("video_dl")

# 输出目录（服务器 bot data/videos）
_VIDEO_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "videos")

# B 站 cookie 文件（解决服务器 IP 412 风控；由用户提供登录 cookie）
_COOKIES_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "bili_cookies.txt")

_BILI_SHORT_HOSTS = ("b23.tv", "bili2233.cn", "bili22.cn", "bili23.cn", "bili33.cn", "acg.tv")
_BILI_SHORT_RE = re.compile(
    r"(b23\.tv|bili2233\.cn|bili22\.cn|bili23\.cn|bili33\.cn|acg\.tv)/([A-Za-z0-9]+)",
    re.I,
)
_BILI_RE = re.compile(
    r"(?:bilibili\.com/(?:video/|short/)?|b23\.tv/|bili2233\.cn/|bili22\.cn/|bili23\.cn/|bili33\.cn/|acg\.tv/)([A-Za-z0-9]+)",
    re.I,
)
_URL_RE = re.compile(r"https?://[^\s]+")
MAX_FILE_MB = 180
MAX_DURATION_SEC = 1800  # 30 分钟上限，防止超长视频拖垮下载队列


def _is_bili_short_url(url: str) -> bool:
    u = (url or "").lower()
    return any(h in u for h in _BILI_SHORT_HOSTS)


def clean_url(url: str) -> str:
    """清理链接跟踪参数：B 站短链只保留短码，bilibili.com/video/BV 保留 BV 号。

    减少 QQ 分享链接带的 share_medium/bbid/ts 等参数导致 yt-dlp 偶发解析失败。

    2026-11-04 修：原正则会匹配任意 `bilibili.com/xxx`，
    把 read/cv123 匹配成 "read" 再重写成 `bilibili.com/video/read`，
    导致所有 B 站非视频链接（专栏/动态/主页/收藏夹）变成垃圾链接。
    现在只在**确实有 BV/av 号**时才重写。
    """
    import re as _re

    # ① B 站短链（b23.tv / bili2233.cn 等）：保留短码
    m = _BILI_SHORT_RE.search(url)
    if m:
        return f"https://{m.group(1).lower()}/{m.group(2)}"

    # ② bilibili.com/video/BVxxx 或 /video/avxxx：保留编号，去掉跟踪参数
    m = _re.search(r"bilibili\.com/(?:s/)?video/((?:BV[A-Za-z0-9]+|av\d+))", url, _re.I)
    if m:
        return f"https://www.bilibili.com/video/{m.group(1)}"

    # ③ 其他链接（read/dynamic/space/list/live/bangumi…）：**原样返回**
    #    这些不是视频，不能重写
    return url


def extract_url(text: str) -> str | None:
    """从消息文本里提取第一个视频链接。"""
    m = _URL_RE.search(text)
    return m.group(0).strip("，。；!！?？)】】") if m else None


async def _resolve_b23(url: str) -> str:
    """把 B 站短链（b23.tv / bili2233.cn 等）解析成真实的 bilibili.com 链接。

    yt-dlp 不认 b23.tv / bili2233.cn，会走 generic 提取器直连短链、被 B 站 412 风控拒掉；
    手动跟 302 Location 拿到真实落地页（不无 cookie 请求落地页避免 412），再交给 yt-dlp + cookie。
    """
    if not _is_bili_short_url(url):
        return url
    try:
        import httpx
        from urllib.parse import urljoin
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            "Referer": "https://www.bilibili.com/",
        }
        cur = url
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            for _ in range(5):
                resp = await client.get(cur, headers=headers)
                loc = resp.headers.get("location")
                if not loc:
                    break
                nxt = urljoin(cur, loc)
                cur = nxt
                # 一旦跳离短链域名就停止，避免无 cookie 请求 B 站落地页触发 412
                if not _is_bili_short_url(cur):
                    break
        if cur != url and not _is_bili_short_url(cur):
            if "bilibili.com/video/" in cur or "bilibili.com/s/video/" in cur:
                cleaned = clean_url(cur)
                logger.warning(f"[video] B站短链已解析: {url[:45]} -> {cleaned[:60]}")
                return cleaned
            # 非视频落地页（如 /opus/ /read/）也直接返回，交由下游 _is_not_video_url 识别
            return cur
    except Exception as e:
        logger.warning(f"[video] B站短链解析失败，退回原链接: {e}")
    return url


# B 站「非视频页」的 URL 形态（不用请求就能判断）
_NOT_VIDEO_PATTERNS = [
    (r"bilibili\.com/read/cv", "这是 B站专栏文章，不是视频"),
    (r"bilibili\.com/read/mobile", "这是 B站专栏文章，不是视频"),
    (r"bilibili\.com/opus/", "这是 B站图文动态，不是视频"),
    (r"bilibili\.com/dynamic/", "这是 B站动态，不是视频"),
    (r"t\.bilibili\.com/", "这是 B站动态，不是视频"),
    (r"space\.bilibili\.com/", "这是 B站个人主页，不是视频"),
    (r"live\.bilibili\.com/", "这是 B站直播间，不是视频"),
    (r"bilibili\.com/bangumi/", "这是番剧页面，链接里没有单独的视频"),
    (r"bilibili\.com/list/", "这是 B站收藏夹/列表页，不是单个视频"),
    (r"bilibili\.com/account/", "这是 B站账号页，不是视频"),
    (r"bilibili\.com/festival/", "这是 B站活动页，不是视频"),
    (r"bilibili\.com/v/topic", "这是 B站话题页，不是视频"),
    (r"bilibili\.com/popular", "这是 B站热门页，不是视频"),
    (r"bilibili\.com/anime/", "这是番剧索引页，不是视频"),
    (r"bilibili\.com/cheese/", "这是课堂页面，不是视频"),
    (r"xiaohongshu\.com/user/profile", "这是小红书个人主页，不是笔记"),
]


def _is_not_video_url(url: str) -> str:
    """判断这个 URL 是不是「本来就不是视频」的页面。

    返回中文说明（用于回给用户），空串表示可能是视频。
    """
    import re as _re
    u = (url or "").lower()
    for pat, msg in _NOT_VIDEO_PATTERNS:
        if _re.search(pat, u):
            return msg
    return ""


async def _resolve_xhs(url: str) -> str:
    """把 xhslink.com 短链解析成真实的 xiaohongshu.com 链接。

    为什么需要：yt-dlp 收到 xhslink 短链会自己跟随重定向，
    但小红书对无 cookie 的请求会跳到 /login，导致
    「Unsupported URL: https://www.xiaohongshu.com/login?...」

    先自己解一次，拿到带 xsec_token 的真实链接，成功率会高很多。
    """
    if "xhslink.com" not in url:
        return url
    try:
        import httpx
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as c:
            r = await c.get(url, headers={
                "User-Agent": ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 "
                               "like Mac OS X) AppleWebKit/605.1.15 "
                               "(KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1"),
                "Accept-Language": "zh-CN,zh;q=0.9",
            })
            final = str(r.url)
            if "xiaohongshu.com" in final and "login" not in final:
                if "/discovery/item/" in final or "/explore/" in final:
                    logger.warning("[video] xhslink 解析成功: %s", final[:90])
                    return final
            # 解到登录页 → 从 redirectPath 里捞出原始链接
            if "redirectPath=" in final:
                import urllib.parse as _up
                qs = _up.parse_qs(_up.urlparse(final).query)
                rp = (qs.get("redirectPath") or [""])[0]
                if rp and "xiaohongshu.com" in rp:
                    logger.warning("[video] xhslink 从 redirectPath 提取: %s", rp[:90])
                    return rp
    except Exception as e:
        logger.warning("[video] xhslink 解析失败（继续原链接）: %s", str(e)[:80])
    return url


# 小红书图片缓存：{url: [img_url, ...]}
# 提取时已经花了一次请求，缓存起来让调用方直接取，不重复抓。
_XHS_IMG_CACHE: dict = {}


def _cache_xhs_images(url: str, imgs: list) -> None:
    """缓存已提取的图片直链。"""
    try:
        _XHS_IMG_CACHE[url] = list(imgs)
        if len(_XHS_IMG_CACHE) > 50:
            for k in list(_XHS_IMG_CACHE)[:20]:
                _XHS_IMG_CACHE.pop(k, None)
    except Exception:
        pass


def get_cached_xhs_images(url: str) -> list:
    """取已缓存的图片（download_video 提取过的）。没有就返回 []。"""
    try:
        return list(_XHS_IMG_CACHE.get(url) or [])
    except Exception:
        return []


def _is_xhs_video_url(url: str) -> bool:
    """判断小红书 URL 是否显式标记了 type=video。"""
    try:
        from urllib.parse import urlparse as _up, parse_qs as _pq
        qs = _pq(_up(url).query)
        return any(v.lower() == "video" for v in qs.get("type", []))
    except Exception:
        return False


async def fetch_xhs_images(url: str, limit: int = 6, skip_if_video: bool = False) -> list:
    """从小红书图文笔记里提取图片直链。

    2026-11-04 实测：
      · iPhone UA 会被风控重定向到 /404/sec_ → 拿不到数据
      · Chrome UA + 保留 xsec_token + Referer → 能拿到 noteDetailMap
    2026-12-02 修：
      · skip_if_video=True 时，若页面 note.type == "video" 或存在 video.media，
        不把视频封面误判为图文笔记，返回 [] 交由 yt-dlp 下载视频。
    """
    if "xiaohongshu.com" not in url:
        return []
    try:
        import httpx
        import html as _html
        import json as _json
        import re as _re

        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
            r = await c.get(url, headers={
                "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/126.0.0.0 Safari/537.36"),
                "Accept-Language": "zh-CN,zh;q=0.9",
                "Referer": "https://www.xiaohongshu.com/",
                "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
                           "image/avif,image/webp,*/*;q=0.8"),
            })
            html = r.text or ""
            final = str(r.url)

        # 被风控/登录页跳走就直接放弃
        # 2026-11-04 修：只看**路径**，不看 query。
        # 正常链接带 xsec_token=...，里面有 "sec_"，按整串判断会全部误杀。
        try:
            from urllib.parse import urlparse as _up
            _path = _up(final).path or ""
        except Exception:
            _path = final
        if "/404" in _path or "/sec_" in _path or "/website-login" in _path or _path.startswith("/login"):
            logger.warning("[video] 小红书风控/登录拦截: %s", _path[:70])
            return []
        if len(html) < 500:
            return []

        imgs = []

        # ① 优先解析 __INITIAL_STATE__
        m = _re.search(
            r"window\.__INITIAL_STATE__\s*=\s*(\{.+?\})\s*</script>",
            html, _re.S)
        if m:
            raw = m.group(1).replace("undefined", "null")
            try:
                data = _json.loads(raw)
            except Exception:
                data = None
            if data:
                note = data.get("note") or {}
                detail = note.get("noteDetailMap") or {}
                for _, v in detail.items():
                    n = (v or {}).get("note") or {}
                    if skip_if_video:
                        _ntype = str(n.get("type") or "").lower()
                        _has_vid = bool((n.get("video") or {}).get("media"))
                        if _ntype == "video" or _has_vid:
                            logger.warning("[video] 小红书页面识别为视频笔记（type=%s），交由 yt-dlp 下载", _ntype or "video")
                            return []
                    for im in (n.get("imageList") or []):
                        u = (im.get("urlDefault") or im.get("url")
                             or im.get("urlPre"))
                        if u and isinstance(u, str) and u.startswith("http"):
                            imgs.append(u)
                        if len(imgs) >= limit:
                            break
                    if imgs:
                        break

        # ② 兜底：直接正则抓 sns-webpic 图床链接
        if not imgs:
            cand = _re.findall(
                r'"(https?://sns-webpic[^"]+)"', html)
            seen = set()
            for u in cand:
                u = u.replace("\\u002F", "/").replace("\\/", "/")
                if u in seen:
                    continue
                seen.add(u)
                imgs.append(u)
                if len(imgs) >= limit:
                    break

        if imgs:
            logger.warning("[video] 小红书图文提取到 %d 张图", len(imgs))
        else:
            logger.warning("[video] 小红书图文未提取到图片（可能需登录）")
        return imgs
    except Exception as e:
        logger.warning("[video] 小红书图文提取失败: %s", str(e)[:100])
        return []


def is_bilibili(url: str) -> bool:
    return bool(_BILI_RE.search(url))


_RECENT_VIDEO_CACHE: dict[str, tuple[str, float]] = {}  # {norm_url: (filepath, ts)}
_INFLIGHT_DOWNLOADS: dict[str, object] = {}
_VIDEO_CACHE_TTL = 600.0  # 10 分钟内同视频跨群转发直接复用秒发


async def download_video(url: str) -> tuple[str | None, str]:
    """下载视频：先解析短链做去重 + 10 分钟本地缓存复用 + 并发同链共享 Future，避免同名 .part 撞车。"""
    import asyncio as _aio, time as _t

    norm = clean_url(url)
    if _is_bili_short_url(norm):
        norm = await _resolve_b23(norm)
    norm = clean_url(norm)

    # ① 命中 10 分钟内同视频缓存 → 0 秒直接复用
    cached = _RECENT_VIDEO_CACHE.get(norm)
    if cached:
        cpath, cts = cached
        if (_t.monotonic() - cts) < _VIDEO_CACHE_TTL and cpath and os.path.isfile(cpath):
            logger.warning("[video] 命中本地缓存，跨群秒发: %s", os.path.basename(cpath))
            return cpath, ""
        _RECENT_VIDEO_CACHE.pop(norm, None)

    # ② 同视频正在被另一个群下载 → 等待共享同一份结果，避免撞坏 .part 文件
    inflight = _INFLIGHT_DOWNLOADS.get(norm)
    if inflight is not None and not inflight.done():
        logger.warning("[video] 同视频并发下载中，等待复用结果: %s", norm[:60])
        try:
            return await _aio.wait_for(_aio.shield(inflight), timeout=DOWNLOAD_TOTAL_TIMEOUT)
        except _aio.TimeoutError:
            return None, "下载超时（超过 %d 秒），已放弃" % DOWNLOAD_TOTAL_TIMEOUT

    loop = _aio.get_running_loop()
    fut = loop.create_future()
    _INFLIGHT_DOWNLOADS[norm] = fut
    try:
        res = await _aio.wait_for(_download_video_inner(norm), timeout=DOWNLOAD_TOTAL_TIMEOUT)
        fp, err = res
        if fp and not err and os.path.isfile(fp):
            _RECENT_VIDEO_CACHE[norm] = (fp, _t.monotonic())
            if len(_RECENT_VIDEO_CACHE) > 80:
                for old_k in list(_RECENT_VIDEO_CACHE.keys())[:30]:
                    _RECENT_VIDEO_CACHE.pop(old_k, None)
        if not fut.done():
            fut.set_result(res)
        return res
    except _aio.TimeoutError:
        res = (None, "下载超时（超过 %d 秒），已放弃" % DOWNLOAD_TOTAL_TIMEOUT)
        if not fut.done():
            fut.set_result(res)
        return res
    except Exception as _e:
        res = (None, "下载异常：%s" % str(_e)[:100])
        if not fut.done():
            fut.set_result(res)
        return res
    finally:
        if _INFLIGHT_DOWNLOADS.get(norm) is fut:
            _INFLIGHT_DOWNLOADS.pop(norm, None)


async def _download_video_inner(url: str) -> tuple[str | None, str]:
    """实际下载逻辑（由 download_video 包装超时）。"""
    url = clean_url(url)  # 清理跟踪参数，减少解析失败
    url = await _resolve_b23(url)  # b23.tv 短链 → 真实 BV 直链，绕开 412 风控
    url = await _resolve_xhs(url)  # xhslink.com 短链 → 真实笔记链接（2026-11-04）

    # ═══ 2026-11-04：先按 URL 形态预判「本来就不是视频」═══
    # B站专栏/动态/主页/直播间这类，yt-dlp 会报各种错，
    # 但用户看到的应该是「这不是视频」，不是「下载失败」。
    _notvid = _is_not_video_url(url)
    if _notvid:
        logger.warning("[video] 非视频页面: %s → %s", url[:70], _notvid)
        return None, "NO_VIDEO_CN:" + _notvid

    # ═══ 2026-12-02：小红书区分视频笔记与图文笔记 ═══
    # 若 URL 明确带 type=video，直接走 yt-dlp 下载视频；
    # 否则先试图文提取（skip_if_video=True 防止把视频封面误判为图文）。
    if "xiaohongshu.com" in url:
        if _is_xhs_video_url(url):
            logger.warning("[video] 小红书链接带 type=video，直接走视频下载")
        else:
            _imgs = await fetch_xhs_images(url, limit=6, skip_if_video=True)
            if _imgs:
                _cache_xhs_images(url, _imgs)
                logger.warning("[video] 小红书图文（%d 张图），跳过视频下载", len(_imgs))
                return None, "NO_VIDEO:" + url

    os.makedirs(_VIDEO_DIR, exist_ok=True)

    import asyncio as _aio
    import yt_dlp

    _is_bili = "bilibili.com" in url.lower() or _is_bili_short_url(url)
    _headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    }
    if _is_bili:
        _headers["Referer"] = "https://www.bilibili.com/"
    elif "xiaohongshu.com" in url.lower():
        _headers["Referer"] = "https://www.xiaohongshu.com/"

    def _match_filter(info_dict):
        dur = info_dict.get("duration")
        if dur and dur > MAX_DURATION_SEC:
            raise yt_dlp.utils.DownloadError(f"视频时长超过上限（{int(dur)}s > {MAX_DURATION_SEC}s）")
        return None

    ydl_opts = {
        # 优先 H.264（avc/h264）且限制在 1080p 以内，避免 4K/AV1/HEVC 导致 QQ 缩略图解码失败和发送超时
        "format": (
            "bestvideo[height<=1080][vcodec~='^(avc|h264)']+bestaudio[abr<=132][ext=m4a]/"
            "bestvideo[height<=1080][vcodec~='^(avc|h264)']+bestaudio[ext=m4a]/"
            "bestvideo[height<=1080][vcodec~='^(avc|h264)']+bestaudio/"
            "bestvideo[width<=1080][vcodec~='^(avc|h264)']+bestaudio/"
            "best[vcodec~='^(avc|h264)']/"
            "bestvideo[height<=1080]+bestaudio/"
            "best[height<=1080]/best"
        ),
        "outtmpl": os.path.join(_VIDEO_DIR, f"%(id)s_{os.urandom(3).hex()}.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "socket_timeout": 30,
        "retries": 2,
        "http_headers": _headers,
        "merge_output_format": "mp4",
        "match_filter": _match_filter,
    }
    # 仅 B 站使用 B 站 cookie（解决 412 风控，不污染其他站点）
    if _is_bili and os.path.isfile(_COOKIES_FILE):
        ydl_opts["cookiefile"] = _COOKIES_FILE

    def _run_ytdlp():
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            # 直接下载。不再先 extract_info(download=False) 预解析：
            # 那样对 B 站/小红书等多发一次请求，反而更容易触发 412 风控。
            return ydl.extract_info(url, download=True)

    info = None
    try:
        # 放到线程池执行，避免同步下载阻塞 asyncio 事件循环并使 wait_for 超时生效
        info = await _aio.to_thread(_run_ytdlp)
    except Exception as e:
        _emsg = str(e)
        # 2026-11-04：区分「这条笔记没有视频」和「真的下载失败」
        # 小红书图文笔记会报 No video formats found —— 那不是失败，是内容形态
        if "No video formats found" in _emsg or "no video" in _emsg.lower():
            logger.warning("[video] 这是图文笔记（无视频）: %s", url[:80])
            return None, "NO_VIDEO:" + url
        if "Unsupported URL" in _emsg and "login" in _emsg:
            logger.warning("[video] 链接被重定向到登录页（需登录）: %s", url[:80])
            return None, "NO_VIDEO:" + url

        # ═══ B站/通用：这些错误说明「这里没有视频」，不是下载失败 ═══
        _NOV = (
            # ═══ B站动态/专栏（2026-11-04 新增）═══
            ("No valid video URL found", "这是 B站动态/图文，里面没有视频"),
            ("BiliBiliDynamic", "这是 B站动态，里面没有视频"),
            ("BiliBiliBangumi", "这是 B站番剧页面，链接里没有单独的视频"),
            ("BiliBiliSpace", "这是 B站个人主页，不是视频"),
            ("BiliBiliSearch", "这是 B站搜索页，不是单个视频"),
            ("BiliBiliArticle", "这是 B站专栏文章，不是视频"),
            # ═══ 通用 ═══
            ("There is no video", "这个页面里没有视频"),
            ("no valid video", "这个页面里没有视频"),
            ("no video", "这个页面里没有视频"),
            ("Not a video", "这个页面里没有视频"),
            ("Unsupported URL", "这个链接不支持下载"),
            ("not a valid URL", "这个链接不是视频页"),
            ("Unable to extract", "解析不出视频（可能是专栏/动态）"),
            ("This video is unavailable", "视频不可用（可能已删除或仅会员可见）"),
            ("Video unavailable", "视频不可用（可能已删除）"),
            ("Private video", "这是私密视频"),
            ("has been deleted", "视频已被删除"),
            ("playlist", "这是列表页，不是单个视频"),
            ("Unsupported", "这个链接不支持下载"),
            ("dynamic", "这是 B站动态，里面没有视频"),
            ("/opus/", "这是 B站图文动态，不是视频"),
        )
        _low = _emsg.lower()
        for _k, _cn in _NOV:
            if _k.lower() in _low:
                logger.warning("[video] 识别为「无视频」(%s): %s", _k, url[:70])
                return None, "NO_VIDEO_CN:" + _cn

        logger.warning(f"视频下载失败 {url}: {e}")
        return None, f"下载失败：{e}"

    # 找到下载的文件
    filepath = None
    if info:
        fp = info.get("requested_downloads") or []
        if fp and fp[0].get("filepath"):
            filepath = fp[0]["filepath"]
    if not filepath:
        # 按 id 找
        vid = info.get("id") if info else ""
        if vid:
            for f in os.listdir(_VIDEO_DIR):
                if f.startswith(vid) and f.endswith((".mp4", ".mkv", ".webm", ".flv")):
                    filepath = os.path.join(_VIDEO_DIR, f)
                    break
    if not filepath or not os.path.isfile(filepath):
        return None, "下载完成但找不到文件"

    # 文件大小保护（超过上限删除并返回错误，避免发送超时/撑爆磁盘）
    try:
        fsize_mb = os.path.getsize(filepath) / (1024 * 1024)
        if fsize_mb > MAX_FILE_MB:
            logger.warning("[video] 视频过大（%.1fMB > %dMB），已放弃: %s", fsize_mb, MAX_FILE_MB, os.path.basename(filepath))
            try:
                os.remove(filepath)
            except Exception:
                pass
            return None, f"视频过大（{fsize_mb:.1f}MB）"
    except Exception:
        pass

    return filepath, ""


async def download_direct(url_or_file: str) -> str | None:
    """直接下载视频文件（群里发的视频消息段），保存到 videos/ 目录，返回本地路径。"""
    import uuid
    os.makedirs(_VIDEO_DIR, exist_ok=True)
    try:
        import httpx
        ext = ".mp4"
        if url_or_file.startswith(("http://", "https://")):
            async with httpx.AsyncClient(timeout=180, follow_redirects=True) as client:
                resp = await client.get(
                    url_or_file,
                    headers={
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
                        "Referer": "https://qun.qq.com/",
                    },
                )
                if resp.status_code != 200:
                    logger.warning(f"[video] 下载 HTTP {resp.status_code}: {url_or_file[:80]}")
                    return None
                data = resp.content
        else:
            # 本地路径（file 参数可能是协议端缓存路径，无法访问则跳过）
            if os.path.isfile(url_or_file):
                return url_or_file
            logger.warning(f"[video] file 路径不可访问: {url_or_file[:80]}")
            return None
        fname = f"direct_{uuid.uuid4().hex[:8]}{ext}"
        path = os.path.join(_VIDEO_DIR, fname)
        with open(path, "wb") as f:
            f.write(data)
        logger.info(f"[video] 直接下载成功 {len(data)} 字节 -> {fname}")
        return path
    except Exception as e:
        logger.warning(f"[video] 直接下载失败: {e}")
        return None
