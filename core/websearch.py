# -*- coding: utf-8 -*-
"""给灰眸/德谬歌用的联网搜索。

用途只有一个：**给【现实原型】那一节找现实侧的落点**（神话人物、词源、历史事件、
文学作品）。返回的只是标题+摘要，够模型做对照，不当成设定事实。

为什么是多引擎轮询：服务器上能用的搜索入口一直在变 ——
  · 必应：200，`b_algo` 结果块正常；**2026-11 起标题标签由 <h3> 改为 <h2>**
  · 360 搜索：200，结果标题同样是 <h2>；
  · 百度：最早好用，后来开始回「百度安全验证」页（实测只剩 1.4KB），基本不可用；
  · DuckDuckGo / Mojeek / 维基百科：直接不可达（超时 / 403）。
所以按 必应 → 360 → 百度 的顺序试，谁先出结果用谁；全挂就静默返回空。

两道保险：
  · 同一进程里两次搜索强制间隔 `_MIN_INTERVAL` 秒；
  · 连续失败达到阈值就熔断一段时间，别把问答拖慢。
"""
from __future__ import annotations

import asyncio
import html as _html
import logging
import re
import time
import urllib.parse
import urllib.request

logger = logging.getLogger("huimou.websearch")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
_MIN_INTERVAL = 3.0          # 两次搜索之间至少隔这么久
_FAIL_LIMIT = 3              # 连续失败几次
_COOLDOWN = 600.0            # 就熔断多久

_last_call = 0.0
_fails = 0
_broken_until = 0.0
_LOCK = asyncio.Lock()

# 必应/360 现在用 <h2> 做结果标题（2026-11 实测），旧的 <h3> 也留着兼容。
# 只认 h3 会导致「必应有 10 个结果块却解析出 0 条」。
_H3_RE = re.compile(r"<h[23][^>]*>(.*?)</h[23]>", re.S)

# 反爬验证页 / 异常页的特征（360、百度都会返回这类页）
_BLOCKED_RE = re.compile(
    r"(请输入验证码|访问异常|百度安全验证|安全验证|"
    r"同IP短时间内大量发送请求|您的IP是|captcha)", re.I)
_A_RE = re.compile(r"<a[^>]*>(.*?)</a>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def _text(s: str) -> str:
    s = _TAG_RE.sub(" ", s or "")
    s = _html.unescape(s)
    # 结果页里混着页面级 JSON，摘要常被这些尾巴带出来
    s = re.split(r'"\s*,\s*"url"', s)[0]
    s = re.split(r'"\s*\}\s*\]', s)[0]
    return re.sub(r"\s+", " ", s).strip()


def _parse(page: str, limit: int) -> list[dict]:
    """引擎无关的解析：每个结果标题块当一条结果，标题取其中的链接文本，
    摘要取紧跟其后到下一个标题块之间的正文。

    2026-11 修正：必应和 360 已把结果标题从 <h3> 改成 <h2>，
    原实现只认 h3，导致「页面有 10 个结果块却解析出 0 条」。
    现在 h[23] 都认。百度仍可能返回反爬验证页（页长 < 5000 会被上层丢弃）。
    """
    heads = list(_H3_RE.finditer(page or ""))
    out = []
    for i, m in enumerate(heads):
        ma = _A_RE.search(m.group(1))
        title = _text(ma.group(1) if ma else m.group(1))
        if not title or len(title) < 2:
            continue
        href = ""
        mh = re.search(r'href=["\'](https?://[^"\']+)["\']', m.group(1), re.I)
        if mh:
            href = _html.unescape(mh.group(1)).strip()
        end = heads[i + 1].start() if i + 1 < len(heads) else min(len(page), m.end() + 1500)
        body = _text(page[m.end():end])
        if len(body) < 12:
            continue
        out.append({"title": title[:80], "snippet": body[:320], "url": href[:240]})
        if len(out) >= limit:
            break
    return out


_ENGINES = (
    ("bing", "https://www.bing.com/search?q=%s"),
    ("so360", "https://www.so.com/s?q=%s"),
    ("baidu", "https://www.baidu.com/s?wd=%s"),
)


def _fetch_one(name: str, tmpl: str, query: str, limit: int) -> list[dict]:
    url = tmpl % urllib.parse.quote(query)
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept-Language": "zh-CN,zh;q=0.9",
    })
    with urllib.request.urlopen(req, timeout=18) as r:
        page = r.read().decode("utf-8", errors="ignore")

    # 反爬拦截页：明确判定为该引擎不可用，返回 None 让上层区分
    if _BLOCKED_RE.search(page[:4000]):
        logger.debug("[websearch] %s 返回验证/异常页", name)
        return None
    if len(page) < 5000:                    # 过短的页面不是正常结果页
        return None
    return _parse(page, limit)


async def search(query: str, limit: int = 5) -> list[dict]:
    """失败一律返回空列表 —— 联网只是加分项，不能拖垮问答。"""
    global _last_call, _fails, _broken_until
    q = (query or "").strip()
    if not q:
        return []
    async with _LOCK:
        now = time.monotonic()
        if now < _broken_until:
            return []
        wait = _MIN_INTERVAL - (now - _last_call)
        if wait > 0:
            await asyncio.sleep(wait)

        res: list[dict] = []
        blocked = 0            # 被反爬拦截的引擎数
        tried = 0
        for name, tmpl in _ENGINES:
            tried += 1
            try:
                r = await asyncio.to_thread(_fetch_one, name, tmpl, q, limit)
            except Exception as e:
                logger.debug("[websearch] %s 失败：%s: %s", name, type(e).__name__, e)
                r = None
            if r is None:
                blocked += 1
                continue
            if r:
                res = r
                logger.info("[websearch] %r → %s %d 条", q[:20], name, len(res))
                break

        _last_call = time.monotonic()
        if res:
            _fails = 0
        elif tried and blocked >= tried:
            # 全部引擎都被反爬拦住了 —— 这是引擎不可用，不是「搜索没结果」。
            # 不要累加 _fails，否则会把仅存的可用引擎一起熔断。
            logger.debug("[websearch] %r 全部 %d 个引擎被拦截，跳过熔断计数", q[:20], tried)
        else:
            _fails += 1
            if _fails >= _FAIL_LIMIT:
                _broken_until = _last_call + _COOLDOWN
                logger.warning("[websearch] 连续 %d 次无结果，熔断 %.0f 秒", _fails, _COOLDOWN)
    return res


def format_for_evidence(items: list[dict], query: str) -> str:
    if not items:
        return ""
    lines = ["[联网搜索到的现实侧资料]",
             "（以下来自公开搜索结果的标题与摘要，**只是线索**，不是游戏内资料；",
             "  用它来做「现实原型」的对照，不要当成设定事实来引用。）", ""]
    for i, it in enumerate(items, 1):
        lines.append("%d. %s" % (i, it.get("title", "")))
        if it.get("snippet"):
            lines.append("   %s" % it["snippet"])
    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    for x in asyncio.run(search(sys.argv[1] if len(sys.argv) > 1 else "雅努斯 罗马神话")):
        print("-", x["title"])
        print("  ", x["snippet"][:160])


# ══════════════════════════════════════════════════
# B站Wiki 实时查询（用于补齐本地库尚未收录的新版本/新角色）
# ══════════════════════════════════════════════════
_BWIKI_SITE_MAP = {"gi": "ys", "ys": "ys", "hsr": "sr", "sr": "sr", "zzz": "zzz"}


def _bwiki_search_sync(site: str, query: str, limit: int = 3) -> list[dict]:
    import json as _json
    st = _BWIKI_SITE_MAP.get((site or "").lower(), "")
    if not st or not query:
        return []
    api = f"https://wiki.biligame.com/{st}/api.php"
    params = urllib.parse.urlencode({
        "action": "query",
        "list": "search",
        "srsearch": query,
        "srlimit": str(max(1, min(5, limit))),
        "format": "json",
    })
    req = urllib.request.Request(f"{api}?{params}", headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=10) as r:
        data = _json.loads(r.read().decode("utf-8", errors="ignore"))
    hits = (data.get("query") or {}).get("search") or []
    out = []
    for h in hits[:limit]:
        title = str(h.get("title") or "").strip()
        snip = _text(str(h.get("snippet") or ""))
        if title:
            out.append({
                "title": f"{title}（B站Wiki实时）",
                "snippet": snip[:320],
                "url": f"https://wiki.biligame.com/{st}/{urllib.parse.quote(title)}",
                "source": f"bwiki_live({st})",
            })
    return out


async def bwiki_search(world: str, query: str, limit: int = 3) -> list[dict]:
    """异步查询 B站Wiki 实时条目（原神 ys / 崩铁 sr / 绝区零 zzz）。"""
    q = (query or "").strip()
    if not q:
        return []
    try:
        return await asyncio.to_thread(_bwiki_search_sync, world, q, limit)
    except Exception as e:
        logger.debug("[websearch] bwiki_search(%s, %r) 失败：%s", world, q[:20], e)
        return []
