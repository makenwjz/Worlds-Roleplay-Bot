# -*- coding: utf-8 -*-
"""走 MCP 通道把「原神」全量文本抓进灰眸的本地库。

为什么换成 MCP：
  站点的 `/api/gi/doc/raw` 是反爬门，我早先以 50 篇/秒打过去，被明确封禁
  （返回 {"content":"你的操作过快，请喝杯茶再继续吧。","banned":true}）。
  MCP（`/api/mcp/`）才是站点给程序化调用准备的正道，实测正常。
  这个脚本只走 MCP，严格限速，一封就立刻停。

分层抓取（灰眸真正需要的是角色与考据，环境对白最后）：
  T1 角色/考据：角色、角色逸闻、向导笔记、书籍、阅读物、武器、圣遗物、地理志、组织、
                秘境、洞天、Bwiki、灰眸通讯…      中文 6,265 篇
  T2 剧情/任务：任务、成就、地图文本、过场提示、场景提示、教程、敌人…
  T3 环境对白：大世界对话、Worldtalk
  英文版（ingame_en）在每个层内排到最后。

用法：
  python tools/fetch_via_mcp.py --tier 1 --limit 50      # 先小跑验证
  python tools/fetch_via_mcp.py --tier 1                 # 抓完 T1 中文
  python tools/fetch_via_mcp.py --tiers 1,2 --delay 1.5
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime

import httpx

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import gi_corpus   # noqa: E402

MCP = "https://agent.zlb.ink/api/mcp/"
INDEX = "/opt/qq-roleplay-bot/data/gi_corpus/index.json"
UA = "gi-corpus-archive/1.0 (personal QQ bot lore database)"

T1 = {"角色", "Character", "角色逸闻", "向导笔记", "Guidenotes", "灰眸通讯", "Eyeofgraeae",
      "地理志", "Geography", "组织", "书籍", "Book", "阅读物", "Readable", "武器", "Weapon",
      "圣遗物", "Artifact", "Bwiki", "秘境", "洞天"}
T2 = {"任务", "Quest", "成就", "Achievement", "地图文本", "冒险家协会", "过场提示", "Scenetips",
      "场景提示", "教程", "Tutorial", "敌人", "Enemy", "旅行日志", "Travellog", "Loadingtips",
      "食物", "装扮", "动物", "NPC-商店", "背包", "幻想真境剧诗", "日常委托", "Dailycommission"}

BLOCK_MARKS = ("喝杯茶", "操作过快", '"banned"')
ACTIVITY_FILE = "/opt/qq-roleplay-bot/data/gi_corpus/.chat_activity"
CHAT_QUIET_SEC = 120.0     # 聊天侧最近 120 秒内有请求，就让路


def chat_is_active() -> bool:
    """群里刚有人问过灰眸？那就先别抢额度。"""
    try:
        return (time.time() - os.path.getmtime(ACTIVITY_FILE)) < CHAT_QUIET_SEC
    except Exception:
        return False


def log(m: str) -> None:
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), m), flush=True)


class Blocked(Exception):
    pass


def build_list(tiers: set[int]) -> list[dict]:
    idx = json.load(open(INDEX, encoding="utf-8"))
    rows = []
    for d in idx:
        t = d.get("type") or ""
        tier = 1 if t in T1 else 2 if t in T2 else 3
        if tier not in tiers:
            continue
        src = str(d.get("path") or "").split("/")[0]
        rows.append({"path": d.get("path"), "hash": d.get("pathHash"), "type": t,
                     "category": d.get("category") or "", "tier": tier,
                     "en": 1 if src == "ingame_en" else 0})
    rows.sort(key=lambda r: (r["tier"], r["en"], r["path"]))
    return rows


async def mcp_read(client: httpx.AsyncClient, path_hash: str, offset: int, limit: int) -> dict | None:
    body = {"jsonrpc": "2.0", "id": int(time.time() * 1000) % 2_000_000_000,
            "method": "tools/call",
            "params": {"name": "akasha_read",
                       "arguments": {"world": "gi", "pathHash": path_hash,
                                     "offset": max(1, offset), "limit": limit}}}
    # 必须带 Accept：MCP 端点要求 application/json，缺了会 406（踩过）
    r = await client.post(MCP, json=body,
                          headers={"Accept": "application/json, text/event-stream",
                                   "Content-Type": "application/json"})
    if r.status_code == 429 or r.status_code == 403:
        raise Blocked()
    if r.status_code != 200:
        if r.status_code == 406:
            raise RuntimeError("MCP 要求 Accept: application/json 头")
        return None
    txt = r.text
    if any(m in txt for m in BLOCK_MARKS):
        raise Blocked()
    try:
        j = r.json()
        content = (j.get("result") or {}).get("content") or []
        return json.loads(content[0]["text"]) if content else None
    except Exception:
        return None


async def fetch_doc(client: httpx.AsyncClient, item: dict, max_parts: int, limit: int,
                    delay: float = 0.0):
    """读完整篇：按站点给的 nextOffset 续读。

    站点每次读取上限 30000 字符，超了会返回：
        truncated=True, nextOffset=872,
        truncationNotice='…剩余约 63189 字符。继续读取请从 offset: 872 开始。'
    第一版无视这个机制、固定读 4×400 行，导致 24+ 篇被静默截断（至冬.md 少读了 651 行）。

    **续读之间也要等 delay**：限流是按「短时间内的请求数」触发的，
    而一篇大文档会连发 2~4 个请求 —— 只在篇与篇之间等待根本没防住突发。
    返回 (正文, 总行数, 是否读全)。
    """
    parts, offset, total, complete = [], 1, 0, False
    for k in range(max_parts):
        if k and delay:
            await asyncio.sleep(delay)
        d = await mcp_read(client, item["hash"], offset, limit)
        if not d:
            return None, 0, False
        parts.append(d.get("content") or "")
        total = int(d.get("totalLines") or 0)
        if not d.get("truncated"):
            complete = True
            break
        nxt = d.get("nextOffset")
        try:
            nxt = int(nxt)
        except Exception:
            nxt = 0
        if nxt <= offset:            # 没有前进，避免死循环
            break
        offset = nxt
    text = "\n".join(parts).strip()
    return (text or None), total, complete


async def run(tiers: set[int], delay: float, limit: int, max_parts: int, read_limit: int,
              backoff: float = 90.0, max_blocks: int = 40) -> None:
    if not os.path.exists(INDEX):
        log("缺少清单 %s；先跑 fetch_gi_corpus.py 拉一次 /api/gi/index" % INDEX)
        return
    rows = build_list(tiers)
    log("清单：层 %s，共 %d 篇" % (sorted(tiers), len(rows)))

    # 已有本地库的跳过（断点续传）
    done = set()
    if gi_corpus.available():
        import sqlite3
        con = sqlite3.connect("file:%s?mode=ro" % gi_corpus.DB, uri=True)
        done = {r[0] for r in con.execute("select path from docs")}
        con.close()
    todo = [r for r in rows if r["path"] not in done]
    if limit:
        todo = todo[:limit]
    log("本地已有 %d 篇，本次待抓 %d 篇，初始间隔 %.1f 秒" % (len(done), len(todo), delay))
    if not todo:
        return

    # 自适应：碰到限流**不是退出**，而是等一会儿 + 把间隔调大再继续。
    # 实测这个站是「短窗口突发额度」，等一会儿就恢复；硬退等于永远抓不完。
    ok = fail = blocks = partial = 0
    waited = 0
    i = 0
    t0 = time.time()
    async with httpx.AsyncClient(timeout=90, headers={"User-Agent": UA}) as client:
        while i < len(todo):
            # 群里正在用上游 → 让路（额度共享，群友优先）
            if chat_is_active():
                waited += 1
                if waited in (1, 5, 20):
                    log("聊天侧刚有请求，让路等 %.0f 秒（第 %d 次）" % (CHAT_QUIET_SEC, waited))
                await asyncio.sleep(CHAT_QUIET_SEC)
                continue

            item = todo[i]
            try:
                text, total_lines, complete = await fetch_doc(client, item, max_parts,
                                                              read_limit, delay)
            except Blocked:
                blocks += 1
                if blocks > max_blocks:
                    log("！！限流 %d 次仍不缓解，停止（已完成 %d 篇，可续传）" % (blocks, ok))
                    return
                delay = min(delay + 0.5, 10.0)
                log("限流第 %d 次：等 %.0f 秒后继续，间隔调大到 %.1f 秒" % (blocks, backoff, delay))
                await asyncio.sleep(backoff)
                continue                      # 同一篇重试，不前进
            except Exception as e:
                log("   异常 %s: %s" % (item["path"][:50], type(e).__name__))
                text, total_lines, complete = None, 0, False

            if text and gi_corpus.store(item["path"], text, name=os.path.basename(item["path"]),
                                        type_=item["type"], category=item["category"],
                                        path_hash=item["hash"], total_lines=total_lines,
                                        complete=complete):
                ok += 1
                if not complete:
                    partial += 1
            else:
                fail += 1
            i += 1
            if i % 25 == 0 or i == len(todo):
                el = time.time() - t0
                rate = i / el if el else 0
                left = len(todo) - i
                log("进度 %d/%d 成功 %d 失败 %d 未读全 %d 限流 %d  本地库 %d 篇  速率 %.2f 篇/秒  还需 %.0f 分钟"
                    % (i, len(todo), ok, fail, partial, blocks, gi_corpus.stats()["docs"], rate,
                       (left / rate / 60) if rate else 0))
            await asyncio.sleep(delay)
    log("本次结束：成功 %d（其中未读全 %d），失败 %d，限流 %d 次，让路 %d 次，用时 %.0f 分钟；本地库共 %d 篇" % (
        ok, partial, fail, blocks, waited, (time.time() - t0) / 60, gi_corpus.stats()["docs"]))

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tier", type=int, default=1, help="只抓某一层（默认 T1）")
    ap.add_argument("--tiers", default="", help="多层，如 1,2（覆盖 --tier）")
    ap.add_argument("--delay", type=float, default=2.0, help="初始间隔秒数（默认 2.0，会自适应调大）")
    ap.add_argument("--backoff", type=float, default=90.0, help="遇到限流等待多少秒再继续")
    ap.add_argument("--limit", type=int, default=0, help="最多抓多少篇（0=不限）")
    ap.add_argument("--max-parts", type=int, default=8, help="长文档最多续读几次")
    ap.add_argument("--read-limit", type=int, default=3000,
                    help="每次读多少行（默认 3000；实际受站点 30000 字符上限约束）")
    ap.add_argument("--refetch", action="store_true",
                    help="清掉目标层里已抓的，全部重抓（用于修复被截断的旧数据）")
    a = ap.parse_args()
    tiers = {int(x) for x in a.tiers.split(",") if x.strip()} if a.tiers else {a.tier}
    if a.refetch:
        rows = [r for r in build_list(tiers)]
        n = 0
        for r in rows:
            if gi_corpus.drop(r["path"]):
                n += 1
        log("已清掉 %d 篇旧数据，准备重抓" % n)
    asyncio.run(run(tiers, max(0.6, a.delay), a.limit, a.max_parts, a.read_limit,
                    max(30.0, a.backoff)))


if __name__ == "__main__":
    main()
