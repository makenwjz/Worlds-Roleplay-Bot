# -*- coding: utf-8 -*-
"""把大文档的完整响应结构挖出来：找到续读位置字段（truncationNotice 之类）。"""
import json
import sys

import httpx

idx = json.load(open("/opt/qq-roleplay-bot/data/gi_corpus/index.json", encoding="utf-8"))
target = next(d for d in idx if d.get("path") == "bwiki/北陆图书馆/词条/至冬.md")

body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "akasha_read",
                   "arguments": {"world": "gi", "pathHash": target["pathHash"],
                                 "offset": 1, "limit": 3000}}}
r = httpx.post("https://agent.zlb.ink/api/mcp/", json=body, timeout=120,
               headers={"Accept": "application/json, text/event-stream",
                        "Content-Type": "application/json",
                        "User-Agent": "gi-corpus-archive/1.0"})
j = r.json()
text = j["result"]["content"][0]["text"]
d = json.loads(text)

print("响应字段：")
for k, v in d.items():
    if k == "content":
        print("   %-22s <正文 %d 字符>" % (k, len(v)))
    else:
        print("   %-22s %r" % (k, v))

print("\n正文结尾 200 字：")
print(d.get("content", "")[-200:])

# 看有没有续读提示
for k in d:
    if "trunc" in k.lower() or "notice" in k.lower() or "remain" in k.lower() or "offset" in k.lower():
        print("\n★ 续读线索字段 %s = %r" % (k, d[k]))
