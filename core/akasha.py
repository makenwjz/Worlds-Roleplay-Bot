# -*- coding: utf-8 -*-
"""智慧宫问问（虚空终端）MCP 客户端 —— 灰眸的资料后端。

协议：Streamable HTTP + JSON-RPC 2.0。实测**不需要握手**，
可以直接 `tools/call`；所以这里不维护 session，一次请求一个往返。

三条纪律（都是被实测逼出来的）：
1. **不镜像**：`maxResults` 上限 200/次，而 gi 光「大世界对话」就 21,484 篇，
   全量镜像要上千次调用 —— 既不可行也不礼貌。只做按需检索 + 短期缓存。
2. **不刷**：按天配额（内存计数 + 日志）。别人的公益服务，超了就不再打，退回本地资料。
3. **不硬依赖**：任何异常都返回空结果，调用方必须能降级到本地资料库。

端点：https://agent.zlb.ink/api/mcp/
工具：akasha_search / akasha_books / akasha_read / akasha_catalog / akasha_skill
域（world）：gi 原神 / hsr 崩坏星穹铁道 / bh3 崩坏3（古籍已下线）
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import os
import time
from datetime import date

import httpx

logger = logging.getLogger("huimou.akasha")

DEFAULT_URL = "https://agent.zlb.ink/api/mcp/"
# 只留米哈游作品。古籍（guji）已整体下线：灰眸不做古籍检索 ——
# 而且正是它把「白沙皇」匹配成了明代陈献章的《白沙语录》。
WORLDS = ("gi", "hsr", "bh3")
WORLD_NAMES = {"gi": "原神", "hsr": "崩坏：星穹铁道", "bh3": "崩坏3"}

# 聊天侧活动标记：后台抓取器据此给群里的实时查询让路
_ACTIVITY_FILE = "/opt/qq-roleplay-bot/data/gi_corpus/.chat_activity"

# ── 缓存 ──────────────────────────────────────────────────────
# 群里反复问同一件事很常见，缓存能显著减少对上游的调用。
_CACHE: dict[str, tuple[float, object]] = {}
_CACHE_TTL = {"search": 3600.0, "read": 21600.0, "skill": 86400.0}
_CACHE_MAX = 400

# ── 每日配额 ──────────────────────────────────────────────────
_QUOTA_DAY: date | None = None
_QUOTA_USED = 0
_QUOTA_DENIED = 0


def _cache_get(key: str):
    hit = _CACHE.get(key)
    if not hit:
        return None
    ts, val = hit
    if time.monotonic() - ts > _CACHE_TTL.get(key.split(":", 1)[0], 3600.0):
        _CACHE.pop(key, None)
        return None
    return val


def _cache_put(key: str, val) -> None:
    if len(_CACHE) >= _CACHE_MAX:
        # 简单粗暴地丢掉最早插入的 1/4，避免无界增长
        for k in list(_CACHE.keys())[: _CACHE_MAX // 4]:
            _CACHE.pop(k, None)
    _CACHE[key] = (time.monotonic(), val)


def quota_state() -> dict:
    return {"day": str(_QUOTA_DAY or date.today()), "used": _QUOTA_USED, "denied": _QUOTA_DENIED}


async def _cfg() -> dict:
    """配置全部走 settings，不改就用默认值。"""
    from core import database

    async def _num(key: str, default: str) -> float:
        try:
            return float(await database.get_setting(key, default) or default)
        except Exception:
            return float(default)

    return {
        "url": (await database.get_setting("huimou_akasha_url", DEFAULT_URL) or DEFAULT_URL).strip(),
        "key": (await database.get_setting("huimou_akasha_key", "") or "").strip(),
        "daily_limit": int(await _num("huimou_akasha_daily_limit", "400")),
        "timeout": await _num("huimou_akasha_timeout_sec", "45"),
    }


def _touch_chat_activity() -> None:
    """记录一次「聊天侧在用上游」，供后台语料抓取器让路。

    灰眸的实时查询和后台抓取**共用同一份匿名额度**。
    这里留一个时间戳文件，抓取器看到最近有聊天请求就暂停等一会儿，
    保证群友提问优先于批量抓取。
    """
    try:
        os.makedirs(os.path.dirname(_ACTIVITY_FILE), exist_ok=True)
        with open(_ACTIVITY_FILE, "w") as f:
            f.write(str(int(time.time())))
    except Exception:
        pass


async def _rpc(tool: str, arguments: dict, *, use_cache: str = "", timeout: float = 45.0) -> object | None:
    """调用一个 MCP 工具，返回 payload（工具返回的 JSON 对象）；失败返回 None。"""
    global _QUOTA_DAY, _QUOTA_USED, _QUOTA_DENIED

    if use_cache:
        key = "%s:%s" % (use_cache, json.dumps(arguments, ensure_ascii=False, sort_keys=True))
        cached = _cache_get(key)
        if cached is not None:
            return cached
    else:
        key = ""

    cfg = await _cfg()
    today = date.today()
    if _QUOTA_DAY != today:
        _QUOTA_DAY, _QUOTA_USED, _QUOTA_DENIED = today, 0, 0
    if _QUOTA_USED >= cfg["daily_limit"]:
        _QUOTA_DENIED += 1
        if _QUOTA_DENIED in (1, 10, 100):
            logger.warning(
                f"[huimou] akasha 今日配额已用完（{_QUOTA_USED}/{cfg['daily_limit']}），"
                f"后续 {_QUOTA_DENIED} 次调用被拒，改用本地资料"
            )
        return None

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if cfg["key"]:
        headers["Authorization"] = "Bearer " + cfg["key"]

    body = {
        "jsonrpc": "2.0",
        "id": int(time.time() * 1000) % 2_000_000_000,
        "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    }

    _QUOTA_USED += 1
    _touch_chat_activity()
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(cfg["url"], headers=headers, json=body)
        if resp.status_code != 200:
            logger.warning(f"[huimou] akasha {tool} HTTP {resp.status_code}")
            return None
        data = resp.json()
    except Exception as e:  # 网络/解析异常一律降级
        logger.warning(f"[huimou] akasha {tool} 调用失败：{type(e).__name__}: {e}")
        return None

    if isinstance(data, dict) and data.get("error"):
        logger.warning(f"[huimou] akasha {tool} 返回错误：{str(data['error'])[:160]}")
        return None

    payload = _extract(data)
    if payload is None:
        return None
    if key:
        _cache_put(key, payload)
    return payload


def _extract(data: dict):
    """把 MCP 的 result.content[0].text 解出来；text 里通常又是一段 JSON。"""
    try:
        content = (data.get("result") or {}).get("content") or []
        if not content:
            return None
        text = content[0].get("text")
        if not isinstance(text, str):
            return None
        stripped = text.strip()
        try:
            return json.loads(stripped)
        except Exception:
            return {"_text": stripped}     # 非 JSON（例如技能指引是纯文本）
    except Exception as e:
        logger.warning(f"[huimou] akasha 响应解析失败：{e}")
        return None



# ── 上游 markdown 文本返回的兜底解析 ──────────────────────────
# 2026-10-15 起上游 tools/call 返回的 content[0].text 不再是 JSON，
# 而是人读的清单文本，例如：
#   [akasha_search]\n查询: 神之眼\n命中 10 个文件\n- 神之眼 | doc_095708a6f1ee | 184行 | 来源=B站Wiki | [北陆图书馆/词条]
#   [akasha_read]\n文件: 神之眼 | doc_095708a6f1ee\n标签: [...]\n范围: 1-12\n总行数: 184\n正文:\n<正文>
# 原先只认结构化 JSON，导致 search/read/skill 全部静默返回空。
_TEXT_ITEM_RE = re.compile(
    r"^-\s*(?P<file>[^|\n]+?)\s*\|\s*(?P<hash>doc_[0-9a-fA-F]+)\s*\|\s*(?P<lines>\d+)\s*行"
    r"(?:\s*\|\s*(?P<rest>[^\n]*))?$", re.M)
_READ_HEAD_RE = re.compile(r"文件:\s*(?P<file>[^|\n]*)\|\s*(?P<hash>doc_[0-9a-fA-F]+)")
_READ_TAG_RE = re.compile(r"标签:\s*(?P<t>[^\n]*)")
_READ_RANGE_RE = re.compile(r"范围:\s*(?P<r>[^\n]*)")
_READ_TOTAL_RE = re.compile(r"总行数:\s*(?P<n>\d+)")
_READ_BODY_RE = re.compile(r"正文:\s*\n(?P<b>.*)", re.S)


def _parse_search_text(text: str) -> list[dict]:
    """把 akasha_search / akasha_books 的文本清单解析成候选文档列表。"""
    out = []
    for m in _TEXT_ITEM_RE.finditer(text or ""):
        rest = m.group("rest") or ""
        ms = re.search(r"来源\s*=\s*([^|\n]*)", rest)
        mf = re.search(r"\[([^\]]+)\]", rest)
        out.append({
            "file": m.group("file").strip(),
            "hash": m.group("hash"),
            "lines": int(m.group("lines")),
            "tags": {"来源": (ms.group(1).strip() if ms else ""),
                     "文件目录": (mf.group(1).strip() if mf else "")},
            "score": 0,
        })
    return out


def _parse_read_text(text: str) -> dict | None:
    """把 akasha_read 的文本返回解析成 read() 的返回结构。"""
    m = _READ_HEAD_RE.search(text or "")
    if not m:
        return None
    tag = _READ_TAG_RE.search(text)
    rng = _READ_RANGE_RE.search(text)
    tot = _READ_TOTAL_RE.search(text)
    body = _READ_BODY_RE.search(text)
    try:
        total = int(tot.group("n")) if tot else 0
    except Exception:
        total = 0
    return {
        "file": m.group("file").strip(),
        "path": "",
        "hash": m.group("hash"),
        "content": (body.group("b") if body else "").rstrip(),
        "line_range": (rng.group("r").strip() if rng else ""),
        "total_lines": total,
        "tags": {"原始标签": (tag.group("t").strip() if tag else "")},
    }


# ── 对上层暴露的四个动作 ────────────────────────────────────────

async def search(world: str, keyword: str, max_results: int = 6) -> list[dict]:
    """全文检索，返回候选文档列表。"""
    if not keyword or not keyword.strip():
        return []
    p = await _rpc("akasha_search", {"world": world, "keyword": keyword.strip(),
                                     "maxResults": max(1, min(int(max_results), 50))},
                   use_cache="search")
    if not isinstance(p, dict):
        return []
    docs = p.get("results") or p.get("titles") or []
    if not docs and isinstance(p.get("_text"), str):
        return _parse_search_text(p["_text"])
    out = []
    for d in docs:
        if not isinstance(d, dict):
            continue
        out.append({
            "file": d.get("fileName") or "",
            "hash": d.get("pathHash") or "",
            "lines": d.get("totalLines") or 0,
            "tags": d.get("tags") or {},
            "score": d.get("score") or 0,
        })
    return out


async def read(world: str, path_hash: str, offset: int = 1, limit: int = 160) -> dict | None:
    """读原文片段。注意 offset 从 **1** 开始（传 0 会被后端校验拒绝）。"""
    if not path_hash:
        return None
    p = await _rpc("akasha_read", {"world": world, "pathHash": path_hash,
                                   "offset": max(1, int(offset)), "limit": max(1, min(int(limit), 400))},
                   use_cache="read")
    if not isinstance(p, dict):
        return None
    if not p.get("content") and isinstance(p.get("_text"), str):
        parsed = _parse_read_text(p["_text"])
        if parsed:
            return parsed
    return {
        "file": p.get("fileName") or "",
        "path": p.get("path") or "",
        "content": p.get("content") or "",
        "line_range": p.get("lineRange") or "",
        "total_lines": p.get("totalLines") or 0,
        "tags": p.get("tags") or {},
    }


async def skill(world: str, mode: str = "search") -> str:
    """取该域的作答指引（讲述 storytelling / 查证 search / 解读 subtext）。"""
    p = await _rpc("akasha_skill", {"world": world, "mode": mode}, use_cache="skill")
    if isinstance(p, dict):
        if p.get("content"):
            return str(p["content"])
        t = p.get("_text")
        if isinstance(t, str) and t.strip():
            return t.strip()
    return ""


async def books(world: str, keyword: str, max_results: int = 5) -> list[dict]:
    """按书名找书（古籍场景常用）。"""
    p = await _rpc("akasha_books", {"world": world, "keyword": keyword.strip(),
                                    "maxResults": max(1, min(int(max_results), 50))},
                   use_cache="search")
    if not isinstance(p, dict):
        return []
    docs = p.get("results") or []
    if not docs and isinstance(p.get("_text"), str):
        return _parse_search_text(p["_text"])
    return docs


async def healthy() -> bool:
    """轻量探活：拿一次技能指引（有缓存，平时不产生真实请求）。"""
    try:
        return bool(await skill("gi", "search"))
    except Exception:
        return False


async def warm_cache() -> None:
    """启动时预热：把四个域的「查证」指引拉进缓存，之后基本不再打上游。"""
    for w in WORLDS:
        try:
            await skill(w, "search")
            await asyncio.sleep(0.3)
        except Exception:
            pass
    logger.info(f"[huimou] akasha 缓存预热完成 {quota_state()}")
