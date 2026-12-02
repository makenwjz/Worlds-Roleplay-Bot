# -*- coding: utf-8 -*-
"""调试：用 index.json 里的 pathHash 调 MCP akasha_read，看原始返回。"""
import json
import sys

import httpx

sys.path.insert(0, "/opt/qq-roleplay-bot")

idx = json.load(open("/opt/qq-roleplay-bot/data/gi_corpus/index.json", encoding="utf-8"))
# 取一个 T1 的条目
T1 = {"Bwiki", "角色", "书籍"}
sample = None
for d in idx:
    if d.get("type") in T1:
        sample = d
        break
print("取样条目：")
print("   path      =", sample.get("path"))
print("   pathHash  =", sample.get("pathHash"))
print("   type      =", sample.get("type"))
print("   id        =", sample.get("id"))
print()

for ph in (sample.get("pathHash"), str(sample.get("id"))):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "akasha_read",
                       "arguments": {"world": "gi", "pathHash": ph, "offset": 1, "limit": 50}}}
    try:
        r = httpx.post("https://agent.zlb.ink/api/mcp/", json=body, timeout=60,
                       headers={"User-Agent": "gi-corpus-archive/1.0"})
        print("--- pathHash=%s → HTTP %s，%d 字节 ---" % (ph, r.status_code, len(r.text)))
        print(r.text[:600].replace("\n", " "))
    except Exception as e:
        print("--- pathHash=%s → 失败 %s ---" % (ph, e))
    print()
