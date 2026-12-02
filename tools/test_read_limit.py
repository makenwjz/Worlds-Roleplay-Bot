# -*- coding: utf-8 -*-
"""测 akasha_read 的 limit 上限：一次到底能读多少行？这决定抓取效率。"""
import json
import sys
import time

import httpx

sys.path.insert(0, "/opt/qq-roleplay-bot")

idx = json.load(open("/opt/qq-roleplay-bot/data/gi_corpus/index.json", encoding="utf-8"))
# 找一个大文档来测（至冬.md 已确认 1600 行以上）
target = None
for d in idx:
    if d.get("path") == "bwiki/北陆图书馆/词条/至冬.md":
        target = d
        break
if not target:
    target = next(d for d in idx if d.get("type") == "Bwiki")
print("测试文档：%s\n  pathHash=%s\n" % (target.get("path"), target.get("pathHash")))


def read(limit, offset=1):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "akasha_read",
                       "arguments": {"world": "gi", "pathHash": target["pathHash"],
                                     "offset": offset, "limit": limit}}}
    t0 = time.time()
    r = httpx.post("https://agent.zlb.ink/api/mcp/", json=body, timeout=120,
                   headers={"Accept": "application/json, text/event-stream",
                            "Content-Type": "application/json",
                            "User-Agent": "gi-corpus-archive/1.0"})
    dt = time.time() - t0
    if r.status_code != 200:
        return {"err": "HTTP %s" % r.status_code, "dt": dt}
    txt = r.text
    if "喝杯茶" in txt:
        return {"err": "限流", "dt": dt}
    try:
        j = r.json()
        c = (j.get("result") or {}).get("content") or []
        d = json.loads(c[0]["text"])
        return {"file": d.get("fileName"), "totalLines": d.get("totalLines"),
                "lineRange": d.get("lineRange"), "chars": len(d.get("content") or ""),
                "remaining": d.get("remainingCharacters"), "dt": dt}
    except Exception as e:
        return {"err": "解析失败 %s" % e, "dt": dt, "head": txt[:150]}


for lim in (400, 800, 2000, 5000):
    r = read(lim)
    print("limit=%-5s → %s" % (lim, r))
    time.sleep(3)
