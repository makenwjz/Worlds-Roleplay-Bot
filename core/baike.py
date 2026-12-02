#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""百度百科检索 —— 官方 JSON API，不怕改版。

════ 为什么加这一层 ════
现在只有「必应搜索 HTML 抓取」，两个问题：
  1. 必应改版就失效（2026-11 刚从 h3 改成 h2，静默挂了很久没人发现）
  2. 必应会拆中文词：「原神 7.2」被拆成「原」→ 返回汉字词条

百科 API 是官方 JSON 接口，返回结构化字段，不受改版影响。

════ 能力边界（实测 11/14 覆盖）════
擅长：人物、作品、公司、概念 —— 「这是什么」
不擅长：
  · 时效性（股价、今天新闻）→ 那是必应的活
  · 有歧义的词（「钟离」返回姓氏词条，不是原神角色）
  · 不存在/太新的词条

所以它是**补充**，不是替代。websearch 那边继续跑，两边结果合并。

════ 接口 ════
https://baike.baidu.com/api/openapi/BaikeLemmaCardApi
  ?scope=103&format=json&appid=379020&bk_key=<词条>&bk_length=800

appid=379020 是百度公开的开放平台示例 id，长期可用。
"""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.parse
import urllib.request

logger = logging.getLogger("websearch.baike")

_API = ("https://baike.baidu.com/api/openapi/BaikeLemmaCardApi"
        "?scope=103&format=json&appid=379020&bk_key=%s&bk_length=800")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

_MIN_INTERVAL = 3.0        # 百科限流比搜索引擎宽松，3 秒够
_last_call = 0.0


def _fetch(key: str, timeout: int = 12) -> dict:
    """调百科 API，返回原始 dict（失败返回空 dict）。"""
    url = _API % urllib.parse.quote(key)
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/json",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="ignore"))


_TAG_RE = re.compile(r"<[^>]+>")
_REF_RE = re.compile(r"<sup>.*?</sup>|<a [^>]*></a>", re.S)


def _plain(s: str) -> str:
    """去掉百科返回里的 HTML 标签和脚注标记。

    实测信息框会返回：
      「别名：Genshin Impact<sup>5</sup><a name="ref_5"></a>、원신<sup>139</sup>...」
    直接注入 prompt 很难看，也会浪费 token。
    """
    s = str(s or "")
    s = _REF_RE.sub("", s)
    s = _TAG_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _clean_card(card) -> list[str]:
    """信息框 → ['中文名: 黄仁勋', '外文名: Jensen Huang', ...]"""
    out = []
    if not isinstance(card, list):
        return out
    for it in card[:8]:
        if not isinstance(it, dict):
            continue
        name = _plain(it.get("name"))
        val = it.get("value")
        if isinstance(val, list):
            val = "、".join(_plain(x) for x in val if _plain(x))
        val = _plain(val)
        # 过滤纯图片项和无意义项
        if not name or not val or len(val) > 120:
            continue
        if val.startswith("http"):
            continue
        out.append("%s：%s" % (name, val))
    return out


def lookup(key: str, timeout: int = 12) -> dict | None:
    """查一个词条。返回 {title, desc, abstract, card, url} 或 None。

    调用方负责判断「这个词条是不是用户想问的」——
    百科对歧义词会返回最常用的义项（「钟离」→ 姓氏），
    这里不做语义判断，只负责取数据。
    """
    global _last_call
    k = (key or "").strip()
    if not k or len(k) < 2 or len(k) > 30:
        return None

    # 限流
    now = time.monotonic()
    wait = _MIN_INTERVAL - (now - _last_call)
    if wait > 0:
        time.sleep(wait)

    try:
        d = _fetch(k, timeout=timeout)
    except Exception as e:
        logger.debug("[baike] %r 请求失败：%s: %s", k[:16], type(e).__name__, e)
        _last_call = time.monotonic()
        return None
    _last_call = time.monotonic()

    abstract = _plain(d.get("abstract"))
    desc = _plain(d.get("desc"))
    title = _plain(d.get("title"))
    if not (abstract or desc):
        return None

    return {
        "title": title or k,
        "desc": desc,
        "abstract": abstract,
        "card": _clean_card(d.get("card")),
        "url": (d.get("url") or "").strip(),
    }


def search(query: str, limit: int = 2) -> list[dict]:
    """从查询串里猜词条并查百科。返回 [{title, snippet, source, url}]。

    和 websearch.search 返回同样的结构，方便合并。
    """
    q = (query or "").strip()
    if not q:
        return []

    # 查询串可能是「黄仁勋出轨」这种多词组合，逐个词试
    cands = _candidates(q)
    out = []
    for c in cands[:max(limit, 3)]:
        info = lookup(c)
        if not info:
            continue
        # 歧义检测：查到「XX姓」「XX市」这类词条但用户问的是游戏角色时跳过，
        # 让后面的候选（如「摩拉克斯」）有机会命中。
        if _is_wrong_sense(c, info):
            continue
        # 摘要拼成 snippet：先一句话定义，再长摘要
        parts = []
        if info["desc"]:
            parts.append(info["desc"])
        if info["abstract"]:
            parts.append(info["abstract"])
        snippet = "　".join(parts)[:320]
        out.append({
            "title": "【百科】%s" % info["title"],
            "snippet": snippet,
            "url": info["url"],
            "source": "baike",
            "card": info["card"],
        })
        if len(out) >= limit:
            break
    return out


# 查询串里常见的非词条成分
_NOISE = re.compile(
    r"(出轨|最近|现在|今天|昨天|新闻|消息|怎么样|如何|什么|为什么|"
    r"知道吗|听说|怎么回事|发生了什么|出什么事|股价|市值|"
    r"是谁|在哪|介绍|资料|背景|设定|故事)", re.I)


# 原神/崩铁/绝区零的角色常与日常词条同名（「钟离」是姓氏、「雷电将军」是官职）。
# 命中这些词时优先带游戏名去查，避免返回姓氏/词典词条。
_GAME_CHARS = {
    # 原神
    "钟离": "摩拉克斯", "温迪": "温迪 原神", "雷电将军": "雷电将军 原神",
    "纳西妲": "纳西妲", "芙宁娜": "芙宁娜", "胡桃": "胡桃 原神",
    "甘雨": "甘雨", "魈": "魈 原神", "夜兰": "夜兰", "八重神子": "八重神子",
    # 崩铁
    "流萤": "流萤 崩坏星穹铁道", "黄泉": "黄泉 崩坏星穹铁道",
    "花火": "花火 崩坏星穹铁道", "镜流": "镜流",
    # 绝区零
    "仪玄": "仪玄", "星见雅": "星见雅",
}


# 明显不是用户想问的义项后缀
_BAD_SENSE = re.compile(r"(姓|氏|市|县|镇|村|区|省|路|桥|河|山)$")


def _is_wrong_sense(cand: str, info: dict) -> bool:
    """判断百科返回的义项是否明显不对。

    实测：「钟离」→「钟离姓」（姓氏词条），但用户问的是原神角色。
    判据：候选词本身不以姓氏/地名结尾，但返回的 title 是。
    """
    title = (info.get("title") or "").strip()
    if not title or title == cand:
        return False
    if _BAD_SENSE.search(title) and not _BAD_SENSE.search(cand):
        return True
    return False


def _candidates(q: str) -> list[str]:
    """从查询串猜可能的百科词条。

    优先整串，其次去掉噪声词后的主干，最后按空格切分。
    """
    out = []
    seen = set()

    def add(s: str) -> None:
        s = s.strip(" 　:：,，。.、!！?？")
        if s and 2 <= len(s) <= 20 and s not in seen:
            out.append(s)
            seen.add(s)

    # 游戏角色别名**优先**于原名 —— 原名常与姓氏/日常词同名。
    # 实测「钟离」原名查到的是姓氏词条，「摩拉克斯」才是原神角色。
    for name, alias in _GAME_CHARS.items():
        if name in q and alias != name:
            add(alias)
    add(q)
    # 去噪声词
    stripped = _NOISE.sub(" ", q)
    stripped = re.sub(r"\s+", " ", stripped).strip()
    if stripped and stripped != q:
        add(stripped)
        for part in stripped.split(" "):
            add(part)
    # 原串按空格切
    for part in q.split():
        add(part)
    return out


def format_block(items: list[dict], query: str = "") -> str:
    """把百科结果格式化成注入块。"""
    if not items:
        return ""
    lines = [
        "",
        "",
        "[百科资料]",
        "（来源：百度百科，是**结构化定义**，不是实时新闻；"
        "涉及最新动态时以联网搜索结果为准）",
        "",
    ]
    for i, it in enumerate(items, 1):
        lines.append("%d. %s" % (i, (it.get("title") or "").replace("【百科】", "")))
        if it.get("snippet"):
            lines.append("   %s" % it["snippet"][:300])
        card = it.get("card") or []
        if card:
            lines.append("   信息框：%s" % "；".join(card[:5]))
        lines.append("")
    return "\n".join(lines)


def stats() -> dict:
    return {"available": True, "min_interval": _MIN_INTERVAL}