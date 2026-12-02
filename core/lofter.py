# -*- coding: utf-8 -*-
"""LOFTER（乐乎）帖子解析。

════════ 技术调研（2026-11-04）════════

❌ 走过的死路：
  · yt-dlp 不支持（1751 个提取器里没有）
  · 桌面 UA → 返回登录页 SPA 壳（__initialize_data__ 里只有 loginPageData）
  · RSS / DWR API / api.lofter.com → 全部 404 或空
  · HTML 正则 → SPA，页面里没有内容

✅ 突破口：
  **移动端 UA**（iPhone Safari）→ LOFTER 返回**服务端渲染**的数据，
  完整内容在 `window.__initialize_data__` 这个 JSON 里。

════════ 数据结构 ════════

## 单篇帖子
/data/postData/data/
    blogInfo.blogNickName      作者名
    postData.postView
        title                  标题
        tagList                标签
        type                   1=文字 2=图片
        photoCount             图片数
        photoPostView.photoLinks[]  图片（orign=带参数, raw=原图）
        digest / content       正文（HTML）

## 合集
/data/
    collection.name            合集名
    collection.postCount       篇数
    collection.tags            标签
    blogInfo.blogNickName      作者
    posts[]                    帖子列表
        title                  标题
        digest                 正文 HTML
        permalink              可拼成单篇 URL
        image                  封面图

════════ 图片 URL ════════
`orign` 带 `?imageView&...` 参数（可限制尺寸）
`raw` 是原图，更适合发送。

════════ 反爬 ════════
· 必须用移动端 UA，桌面 UA 拿不到数据
· 图片有防盗链 → 发送时给 NapCat 的 URL，QQ 服务器去取，一般没问题
"""
from __future__ import annotations

import json
import re

try:
    from nonebot.log import logger
except Exception:
    import logging
    logger = logging.getLogger("lofter")

# 移动端 UA（关键：桌面 UA 会拿到登录页）
_MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 "
    "Mobile/15E148 Safari/604.1"
)

# URL 识别
_POST_RE = re.compile(
    r"https?://([a-zA-Z0-9\-]+)\.lofter\.com/post/([A-Za-z0-9_]+)")
_COLLECTION_RE = re.compile(
    r"https?://(?:www\.)?lofter\.com/front/blog/collection/share\?.*?collectionId=(\d+)")
_ANY_LOFTER = re.compile(r"https?://[^\s]*lofter\.com[^\s]*")


def is_lofter(url: str) -> bool:
    return bool(url and "lofter.com" in url)


def parse_url(url: str) -> dict:
    """解析 LOFTER 链接类型。

    返回：
        {"type": "post", "blog": ..., "permalink": ...}
        {"type": "collection", "id": ...}
        {"type": None}
    """
    u = (url or "").strip()
    m = _COLLECTION_RE.search(u)
    if m:
        return {"type": "collection", "id": m.group(1)}
    m = _POST_RE.search(u)
    if m:
        return {"type": "post", "blog": m.group(1), "permalink": m.group(2)}
    # 兜底：www.lofter.com/post/xxx
    m2 = re.search(r"lofter\.com/post/([A-Za-z0-9_]+)", u)
    if m2:
        return {"type": "post", "blog": "", "permalink": m2.group(1)}
    return {"type": None}


def clean_url(url: str) -> str:
    """去掉 incantation 等分享追踪参数，保留规范化链接。"""
    u = (url or "").strip()
    info = parse_url(u)
    if info["type"] == "post" and info.get("blog"):
        return "https://%s.lofter.com/post/%s" % (info["blog"], info["permalink"])
    if info["type"] == "collection":
        return "https://www.lofter.com/front/blog/collection/share?collectionId=%s" % info["id"]
    return u


def _extract_state(html: str) -> dict | None:
    """从 HTML 里抽出 window.__initialize_data__ 的 JSON。

    用括号配对而不是正则 —— JSON 里嵌套很深，非贪婪正则必然截断。
    """
    i = html.find("window.__initialize_data__")
    if i < 0:
        return None
    i = html.find("{", i)
    if i < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for j in range(i, len(html)):
        c = html[j]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(html[i:j + 1])
                except Exception as e:
                    logger.warning("[lofter] JSON 解析失败: {}", str(e)[:80])
                    return None
    return None


def _pick_image_url(lk) -> str:
    """从 photoLinks/firstImage 里挑可用的图片 URL。

    优先级：
      1. orign（新 CDN，imglf*.lf127.net）—— 实测可用
      2. raw 转换后的 lf127 地址
      3. raw 原样（可能 403）

    raw 是老 CDN（nos.netease.com），2026-11 实测返回 403。
    """
    if not isinstance(lk, dict):
        return ""
    # ① orign 优先
    u = (lk.get("orign") or "").strip()
    if u and "lf127.net" in u:
        return u
    # ② raw 尝试转换域名
    raw = (lk.get("raw") or "").strip()
    if raw:
        if "nos.netease.com" in raw:
            # http://nos.netease.com/imglf4/img/xxx → https://imglf4.lf127.net/img/xxx
            fixed = raw.replace("http://nos.netease.com/", "https://")
            fixed = fixed.replace("https://nos.netease.com/", "https://")
            if "lf127.net" not in fixed:
                # 域名里没有 lf127，补上
                m = __import__("re").search(r"nos\.netease\.com/(imglf\d+)/", raw)
                if m:
                    fixed = "https://%s.lf127.net/" % m.group(1) + raw.split(m.group(1) + "/", 1)[-1]
            return fixed
        return raw
    # ③ 兜底 orign
    return u


def _html_to_text(s: str) -> str:
    """HTML 正文转纯文本。"""
    s = s or ""
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"</p>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = (s.replace("&nbsp;", " ").replace("&amp;", "&")
          .replace("&lt;", "<").replace("&gt;", ">")
          .replace("&quot;", '"').replace("&#39;", "'"))
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


# ══════════════════════════════════════════════════
# 限流保护（2026-11-04）
# ══════════════════════════════════════════════════
# 实测：连续请求 3-4 次后，LOFTER 会 302 到
#   /front/post-redirect/rate-limiting
# 那个页面状态 200、没数据，很容易被误判成"风控"。
import asyncio as _asyncio
import time as _time

_MIN_INTERVAL = 4.0          # 两次请求至少隔 4 秒
_rlock = None                # 延迟创建（避免 import 时建锁）
_last_req = 0.0
_ratelimit_until = 0.0       # 被限流后静默到什么时候
_RL_COOLDOWN = 300.0         # 被限流后停 5 分钟


def _get_lock():
    global _rlock
    if _rlock is None:
        _rlock = _asyncio.Lock()
    return _rlock


def is_ratelimited_page(final_url: str, html: str) -> bool:
    """判断是不是被限流了。"""
    if "rate-limiting" in (final_url or ""):
        return True
    if "post-redirect" in (final_url or ""):
        return True
    # 页面里也没有结构化数据，且很短
    if "window.__initialize_data__" not in (html or "") and len(html or "") < 8000:
        return True
    return False


def rate_limited() -> bool:
    """当前是否处于限流冷却期。"""
    return _time.time() < _ratelimit_until


def ratelimit_remaining() -> int:
    return max(0, int(_ratelimit_until - _time.time()))


async def _fetch_html(url: str) -> tuple:
    """抓页面（必须移动端 UA）。

    返回 (html, final_url)。被限流时 html 为空串。
    """
    global _last_req, _ratelimit_until

    if rate_limited():
        logger.warning("[lofter] 限流冷却中，还剩 %d 秒", ratelimit_remaining())
        return "", ""

    import httpx
    async with _get_lock():
        # 强制间隔
        now = _time.time()
        wait = _MIN_INTERVAL - (now - _last_req)
        if wait > 0:
            await _asyncio.sleep(wait)
        try:
            async with httpx.AsyncClient(timeout=25, follow_redirects=True) as c:
                r = await c.get(url, headers={
                    "User-Agent": _MOBILE_UA,
                    "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
                               "*/*;q=0.8"),
                    "Accept-Language": "zh-CN,zh;q=0.9",
                    "Referer": "https://www.lofter.com/",
                })
                html = r.text or ""
                final = str(r.url)
        except Exception as e:
            logger.warning("[lofter] 请求失败: {}", str(e)[:80])
            return "", ""
        finally:
            _last_req = _time.time()

    if is_ratelimited_page(final, html):
        _ratelimit_until = _time.time() + _RL_COOLDOWN
        logger.warning("[lofter] 被限流（{}），冷却 {} 秒",
                       final[:60], int(_RL_COOLDOWN))
        return "", final

    return html, final


async def fetch_post(url: str) -> dict | None:
    """解析单篇帖子。

    返回：
        {
          "kind": "post",
          "title": ..., "author": ..., "tags": [...],
          "images": [原图 URL...],
          "text": 纯文本正文,
          "url": 规范链接,
        }
    """
    info = parse_url(url)
    if info["type"] != "post":
        return None
    target = clean_url(url)
    try:
        html, _final = await _fetch_html(target)
    except Exception as e:
        logger.warning("[lofter] 抓取失败: {}", str(e)[:80])
        return None
    if not html:
        logger.warning("[lofter] 页面为空（限流或风控）")
        return None

    data = _extract_state(html)
    if not data:
        logger.warning("[lofter] 拿不到结构化数据（可能被风控）")
        return None

    inner = ((data.get("postData") or {}).get("data")) or {}
    if not inner:
        logger.warning("[lofter] postData 为空")
        return None

    blog = inner.get("blogInfo") or {}
    pv = ((inner.get("postData") or {}).get("postView")) or {}
    if not pv:
        logger.warning("[lofter] postView 为空")
        return None

    # 图片
    # 2026-11-04 修：orign 是新 CDN（imglf*.lf127.net，可用），
    # raw 是老 CDN（nos.netease.com，403）。必须 orign 优先！
    images = []
    ppv = pv.get("photoPostView") or {}
    for lk in (ppv.get("photoLinks") or []):
        u = _pick_image_url(lk)
        if u and u not in images:
            images.append(u)
    # 首图兜底
    if not images:
        fi = pv.get("firstImage") or {}
        u = _pick_image_url(fi)
        if u:
            images.append(u)

    # 正文
    text = ""
    for key in ("content", "htmlContent", "digest", "textContent"):
        v = pv.get(key)
        if v and isinstance(v, str):
            text = _html_to_text(v)
            if text:
                break

    return {
        "kind": "post",
        "title": (pv.get("title") or "").strip(),
        "author": (blog.get("blogNickName") or "").strip(),
        "tags": list(pv.get("tagList") or []),
        "images": images,
        "text": text,
        "url": target,
        "post_type": pv.get("type"),
    }


async def fetch_collection(url: str, limit: int = 3) -> dict | None:
    """解析合集。

    返回：
        {
          "kind": "collection",
          "name": ..., "author": ..., "tags": [...],
          "post_count": N,
          "posts": [{"title", "text", "url", "image"}, ...]  # 前 limit 篇
          "url": ...
        }
    """
    info = parse_url(url)
    if info["type"] != "collection":
        return None
    target = clean_url(url)
    try:
        html, _final = await _fetch_html(target)
    except Exception as e:
        logger.warning("[lofter] 合集抓取失败: {}", str(e)[:80])
        return None
    if not html:
        logger.warning("[lofter] 合集页面为空（限流或风控）")
        return None

    data = _extract_state(html)
    if not data:
        return None

    inner = data.get("data") or {}
    col = inner.get("collection") or {}
    blog = inner.get("blogInfo") or {}
    posts_raw = inner.get("posts") or []

    if not col and not posts_raw:
        logger.warning("[lofter] 合集数据为空")
        return None

    posts = []
    for p in posts_raw[:limit]:
        permalink = p.get("permalink") or ""
        blog_name = blog.get("blogName") or ""
        purl = ("https://%s.lofter.com/post/%s" % (blog_name, permalink)
                if blog_name and permalink else "")
        posts.append({
            "title": (p.get("title") or "").strip(),
            "text": _html_to_text(p.get("digest") or ""),
            "url": purl,
            "image": _pick_image_url(p) or (p.get("image") or ""),
        })

    return {
        "kind": "collection",
        "name": (col.get("name") or "").strip(),
        "author": (blog.get("blogNickName") or "").strip(),
        "tags": list(col.get("tags") or []),
        "post_count": col.get("postCount") or len(posts_raw),
        "view_count": col.get("viewCount") or 0,
        "posts": posts,
        "url": target,
    }


async def fetch(url: str) -> dict | None:
    """统一入口：自动判断是单篇还是合集。"""
    info = parse_url(url)
    if info["type"] == "post":
        return await fetch_post(url)
    if info["type"] == "collection":
        return await fetch_collection(url)
    return None
