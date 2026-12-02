# -*- coding: utf-8 -*-
"""判断 MCP 的额度是短窗口还是长周期：间隔探测，看何时恢复。"""
import json
import sys
import time

import httpx

sys.path.insert(0, "/opt/qq-roleplay-bot")
idx = json.load(open("/opt/qq-roleplay-bot/data/gi_corpus/index.json", encoding="utf-8"))
T1 = {"Bwiki", "角色", "书籍"}
sample = next(d for d in idx if d.get("type") in T1)
PH = sample.get("pathHash")


def probe():
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "akasha_read",
                       "arguments": {"world": "gi", "pathHash": PH, "offset": 1, "limit": 20}}}
    t0 = time.time()
    try:
        r = httpx.post("https://agent.zlb.ink/api/mcp/", json=body, timeout=45,
                       headers={"Accept": "application/json, text/event-stream",
                                "Content-Type": "application/json",
                                "User-Agent": "gi-corpus-archive/1.0"})
        dt = time.time() - t0
        txt = r.text
        blocked = ("喝杯茶" in txt) or ('"banned"' in txt)
        return "被限流" if blocked else ("正常（%d 字节）" % len(txt)), dt, txt[:150]
    except Exception as e:
        return "异常 %s" % type(e).__name__, time.time() - t0, str(e)[:120]


print("MCP 额度探测（每次只发 1 个请求）")
for i in range(3):
    if i:
        time.sleep(90)
    state, dt, head = probe()
    print("  第 %d 次（+%ds）：%s  用时 %.1fs" % (i + 1, i * 90, state, dt))
    print("      %s" % head.replace("\n", " "))
