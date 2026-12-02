#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原神本地库增量补齐（走 MCP，适配上游新的文本返回格式）。

为什么新写一个而不是改 fetch_via_mcp.py：
  · 旧工具用 `json.loads(content[0]["text"])` 解析 MCP 返回，而上游 2026-10 起
    改成返回 markdown 文本，旧工具现在 100% 拿到 None（等于抓不动）；
  · 旧工具断点续传按 path 判重，但库里存的是 `bwiki/xxx.md`、index 里是
    `bwiki/其他/xxx.md`，路径前缀不同 → 会重复抓；
  · 旧工具没有优先级排序，会一股脑从 T1 头开始。

这个版本：
  · 解析上游 markdown 文本（文件/标签/范围/总行数/正文）
  · 按**条目名**判重（跨来源同名只留一份）
  · 只抓中文源，按「对考据有用程度」排序
  · 限速 + 遇限流退避 + 聊天侧有请求就让路
  · 断点续传（.fetch_state_incr.json）
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime

import httpx

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import gi_corpus  # noqa: E402

MCP = "https://agent.zlb.ink/api/mcp/"
INDEX = "/opt/qq-roleplay-bot/data/gi_corpus/index.json"
UA = "gi-corpus-archive/1.0 (personal QQ bot lore database)"
ACTIVITY = "/opt/qq-roleplay-bot/data/gi_corpus/.chat_activity"
STATE = "/opt/qq-roleplay-bot/data/gi_corpus/.fetch_state_incr.json"
CHAT_QUIET_SEC = 90.0
BLOCK_MARKS = ("喝杯茶", "操作过快", '"banned"')

# 按「对剧情考据的价值」排序：世界设定 > 剧情推进 > 环境/界面文本
PRIORITY = [
    # 第一梯队：世界观与人物 —— 考据最需要
    "角色", "Character", "角色逸闻", "书籍", "Book", "阅读物", "Readable",
    "武器", "Weapon", "圣遗物", "Artifact", "地理志", "Geography", "组织",
    "向导笔记", "Guidenotes", "灰眸通讯", "Eyeofgraeae", "Bwiki",
    # 第二梯队：剧情推进与任务文本
    "任务", "Quest", "地图文本", "成就", "Achievement", "旅行日志", "Travellog",
    "过场提示", "Scenetips", "日常委托", "Dailycommission", "冒险家协会",
    "幻想真境剧诗", "教程", "Tutorial", "敌人", "Enemy", "秘境",
    # 第三梯队：环境与界面文本（量大、价值低）
    "食物", "装扮", "动物", "背包", "NPC-商店", "洞天",
    "场景提示", "Loadingtips",
]
PRIO_IDX = {t: i for i, t in enumerate(PRIORITY)}

_HEAD_RE = re.compile(r"文件:\s*(?P<file>[^|\n]*)\|\s*(?P<hash>doc_[0-9a-fA-F]+)")
_TAG_RE = re.compile(r"标签:\s*(?P<t>[^\n]*)")
_RANGE_RE = re.compile(r"范围:\s*(?P<r>[^\n]*)")
_TOTAL_RE = re.compile(r"总行数:\s*(?P<n>\d+)")
_BODY_RE = re.compile(r"正文:\s*\n(?P<b>.*)", re.S)
_NEXT_RE = re.compile(r"offset[:：]?\s*(?P<n>\d+)")


def log(m: str) -> None:
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), m), flush=True)


class Blocked(Exception):
    pass


def chat_is_active() -> bool:
    try:
        return (time.time() - os.path.getmtime(ACTIVITY)) < CHAT_QUIET_SEC
    except Exception:
        return False


def parse_read_text(text: str) -> dict | None:
    """上游返回的 markdown 文本 → 结构化。"""
    m = _HEAD_RE.search(text or "")
    if not m:
        return None
    body = _BODY_RE.search(text)
    content = (body.group("b") if body else "").rstrip()
    tot = _TOTAL_RE.search(text)
    rng = _RANGE_RE.search(text)
    tag = _TAG_RE.search(text)
    try:
        total = int(tot.group("n")) if tot else 0
    except Exception:
        total = 0
    lines_read = content.count("\n") + 1 if content else 0
    nxt = _NEXT_RE.search(text)
    return {
        "file": m.group("file").strip(),
        "hash": m.group("hash"),
        "content": content,
        "line_range": rng.group("r").strip() if rng else "",
        "total_lines": total,
        "lines_read": lines_read,
        "tags_raw": tag.group("t").strip() if tag else "",
        "next_offset": int(nxt.group("n")) if nxt else 0,
    }


async def mcp_read(client, path_hash: str, offset: int, limit: int) -> dict | None:
    body = {"jsonrpc": "2.0", "id": int(time.time() * 1000) % 2_000_000_000,
            "method": "tools/call",
            "params": {"name": "akasha_read",
                       "arguments": {"world": "gi", "pathHash": path_hash,
                                     "offset": max(1, offset), "limit": limit}}}
    r = await client.post(MCP, json=body,
                          headers={"Accept": "application/json, text/event-stream",
                                   "Content-Type": "application/json"})
    if r.status_code in (429, 403, 567):
        raise Blocked()
    if r.status_code != 200:
        return None
    txt = r.text
    if any(m in txt for m in BLOCK_MARKS):
        raise Blocked()
    try:
        j = r.json()
        raw = (j.get("result") or {}).get("content") or []
        inner = raw[0].get("text") if raw else None
    except Exception:
        return None
    if not inner:
        return None
    return parse_read_text(inner)


async def fetch_doc(client, item: dict, delay: float, read_limit: int = 3000,
                    max_parts: int = 10):
    """按 offset 续读到读完（或达到上限）。返回 (正文, 总行数, 是否读全)。"""
    parts, offset, total = [], 1, 0
    for k in range(max_parts):
        if k and delay:
            await asyncio.sleep(delay)
        d = await mcp_read(client, item["hash"], offset, read_limit)
        if not d:
            return (None, 0, False) if not parts else ("\n".join(parts), total, False)
        parts.append(d["content"])
        total = d["total_lines"] or total
        read_so_far = sum(p.count("\n") + 1 for p in parts)
        if d["next_offset"] and d["next_offset"] > offset:
            offset = d["next_offset"]
            continue
        if total and read_so_far < total - 2:
            offset = offset + d["lines_read"]
            continue
        break
    text = "\n".join(parts).strip()
    complete = bool(total and (text.count("\n") + 1) >= total - 2)
    return (text or None), total, complete


def build_todo(limit: int = 0) -> list[dict]:
    idx = json.load(open(INDEX, encoding="utf-8"))
    con = sqlite3.connect("file:%s?mode=ro" % gi_corpus.DB, uri=True)
    have_paths = {r[0] for r in con.execute("select path from docs")}
    have_names = {r[0] for r in con.execute("select name from docs")}
    con.close()

    state = {}
    if os.path.exists(STATE):
        try:
            state = json.load(open(STATE, encoding="utf-8"))
        except Exception:
            state = {}
    done = set(state.get("done_names") or [])

    out, seen = [], set()
    for d in idx:
        p = str(d.get("path") or "")
        if p.startswith("ingame_en"):        # 英文版对考据没价值
            continue
        name = (d.get("name") or "").strip()
        t = d.get("type") or ""
        if t not in PRIO_IDX:
            continue
        key = name or p
        if key in have_names or key in done or key in seen:
            continue
        seen.add(key)
        out.append({"path": p, "hash": d.get("pathHash"), "type": t,
                    "category": d.get("category") or "", "name": name,
                    "prio": PRIO_IDX[t]})
    out.sort(key=lambda r: (r["prio"], r["path"]))
    if limit:
        out = out[:limit]
    return out


async def run(delay: float, limit: int, backoff: float, max_blocks: int) -> None:
    todo = build_todo(limit)
    log("待抓 %d 篇（已按价值排序，跳过英文与已入库同名条目）" % len(todo))
    if not todo:
        return
    log("类型分布: %s" % ", ".join(
        "%s:%d" % (t, sum(1 for r in todo if r["type"] == t))
        for t in sorted({r["type"] for r in todo}, key=lambda x: PRIO_IDX.get(x, 99))[:12]))

    state = {"done_names": [], "ok": 0, "at": ""}
    if os.path.exists(STATE):
        try:
            state = json.load(open(STATE, encoding="utf-8"))
        except Exception:
            pass

    ok = fail = blocks = waited = partial = 0
    t0 = time.time()
    async with httpx.AsyncClient(timeout=90, headers={"User-Agent": UA}) as client:
        for i, item in enumerate(todo):
            if chat_is_active():
                waited += 1
                if waited in (1, 5, 20, 50):
                    log("群里刚用过上游，让路 %.0f 秒（第 %d 次）" % (CHAT_QUIET_SEC, waited))
                while chat_is_active():
                    await asyncio.sleep(20)
            try:
                text, total, complete = await fetch_doc(client, item, delay)
            except Blocked:
                blocks += 1
                if blocks > max_blocks:
                    log("限流 %d 次仍不缓解，停止（已完成 %d 篇，可续传）" % (blocks, ok))
                    break
                delay = min(delay + 0.5, 12.0)
                log("限流第 %d 次：等 %.0f 秒，间隔调到 %.1f 秒" % (blocks, backoff, delay))
                await asyncio.sleep(backoff)
                continue
            except Exception as e:
                fail += 1
                log("  异常 %s: %s: %s" % (item["path"][:60], type(e).__name__, e))
                await asyncio.sleep(delay)
                continue

            if text and gi_corpus.store(item["path"], text, name=item["name"],
                                        type_=item["type"], category=item["category"],
                                        path_hash=item["hash"], total_lines=total,
                                        complete=complete):
                ok += 1
                if not complete:
                    partial += 1
                state["done_names"].append(item["name"] or item["path"])
            else:
                fail += 1
            if (i + 1) % 25 == 0 or i + 1 == len(todo):
                el = time.time() - t0
                rate = (i + 1) / el if el else 0
                left = len(todo) - i - 1
                log("进度 %d/%d 成功 %d 失败 %d 未读全 %d 限流 %d | 库中 %d 篇 | %.2f 篇/秒 | 还需 %.0f 分钟"
                    % (i + 1, len(todo), ok, fail, partial, blocks,
                       gi_corpus.stats()["docs"], rate, (left / rate / 60) if rate else 0))
                state.update({"ok": ok, "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
                try:
                    json.dump(state, open(STATE, "w", encoding="utf-8"), ensure_ascii=False)
                except Exception:
                    pass
            await asyncio.sleep(delay)

    state.update({"ok": ok, "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    json.dump(state, open(STATE, "w", encoding="utf-8"), ensure_ascii=False)
    log("本次结束：成功 %d（未读全 %d）失败 %d 限流 %d 让路 %d 用时 %.0f 分钟 库中 %d 篇"
        % (ok, partial, fail, blocks, waited, (time.time() - t0) / 60,
           gi_corpus.stats()["docs"]))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--delay", type=float, default=1.8)
    ap.add_argument("--backoff", type=float, default=60.0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--max-blocks", type=int, default=60)
    ap.add_argument("--dry-run", action="store_true", help="只列待抓清单")
    a = ap.parse_args()
    if a.dry_run:
        todo = build_todo(a.limit)
        log("待抓 %d 篇" % len(todo))
        for r in todo[:15]:
            print("   ", r["type"], "|", r["path"])
        return
    asyncio.run(run(max(0.8, a.delay), a.limit, max(20.0, a.backoff), a.max_blocks))


if __name__ == "__main__":
    main()
