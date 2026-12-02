# -*- coding: utf-8 -*-
"""受控速率探测：找出 MCP 通道真正能承受的请求频率。

目的：全量的瓶颈是额度不是技术。如果能从 0.33 请求/秒 提到 0.6+，T1 时间直接减半。
做法：从温和的间隔开始试，**一碰到限流就立刻停**，不硬冲。
每次探测只发少量请求（<=25），并且只在我们自己的抓取任务停下时跑。
"""
import json
import sys
import time

import httpx

sys.path.insert(0, "/opt/qq-roleplay-bot")
idx = json.load(open("/opt/qq-roleplay-bot/data/gi_corpus/index.json", encoding="utf-8"))
# 用几篇不同的文档，避免命中服务端缓存造成假象
samples = [d for d in idx if d.get("type") == "Bwiki"][:40]
hashes = [d["pathHash"] for d in samples]


def one(client, ph, timeout=30):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "akasha_read",
                       "arguments": {"world": "gi", "pathHash": ph, "offset": 1, "limit": 60}}}
    try:
        r = client.post("https://agent.zlb.ink/api/mcp/", json=body, timeout=timeout,
                        headers={"Accept": "application/json, text/event-stream",
                                 "Content-Type": "application/json",
                                 "User-Agent": "gi-corpus-archive/1.0"})
        if r.status_code in (403, 429):
            return "blocked"
        if "喝杯茶" in r.text:
            return "blocked"
        return "ok"
    except Exception as e:
        return "err:%s" % type(e).__name__


def trial(interval, n=20):
    """以 interval 秒的间隔连发 n 个请求，返回（成功数, 首次被限流的位置）。"""
    ok_n = 0
    with httpx.Client() as client:
        for i in range(n):
            st = one(client, hashes[i % len(hashes)])
            if st == "blocked":
                return ok_n, i + 1
            if st == "ok":
                ok_n += 1
            time.sleep(interval)
    return ok_n, None


print("MCP 速率探测（每轮最多 20 个请求；一碰限流立即停）\n")
for interval in (1.5, 1.0):
    t0 = time.time()
    ok_n, blocked_at = trial(interval)
    dt = time.time() - t0
    rate = ok_n / dt if dt else 0
    if blocked_at:
        print("  间隔 %.1fs → 成功 %d 个后被限流（第 %d 个请求）；用时 %.0fs"
              % (interval, ok_n, blocked_at, dt))
        print("     结论：这个频率太快，不可持续。停止探测。")
        break
    print("  间隔 %.1fs → 20/20 全部成功，用时 %.0fs，速率 %.2f 请求/秒（%.0f/分钟）"
          % (interval, dt, rate, rate * 60))
    print("     结论：可持续。可以再试更快的。")
    time.sleep(20)     # 轮次之间留出余量
