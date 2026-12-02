# -*- coding: utf-8 -*-
"""翻更长的提交历史，找 4.8 时代的 TextMap（预制库 data_4.8 是 4.8 版）。"""
import json
import time

import httpx

API = "https://api.github.com"
REPO = "DimbreathBot/AnimeGameData"
H = {"User-Agent": "gi-corpus-research/1.0", "Accept": "application/vnd.github+json"}

r = httpx.get("%s/repos/%s/commits" % (API, REPO),
              params={"path": "TextMap/TextMapCHS.json", "per_page": 100}, headers=H, timeout=60)
print("HTTP %s" % r.status_code)
js = r.json()
print("取到 %d 条提交记录\n" % len(js))
out = []
for c in js:
    msg = c["commit"]["message"].split("\n")[0].strip()
    out.append((c["sha"], c["commit"]["committer"]["date"][:10], msg))
for sha, date, msg in out:
    mark = " ★" if "4.8" in msg or "4.7" in msg or "4.6" in msg else ""
    print("   %s  %s  %s%s" % (sha[:12], date, msg[:56], mark))

json.dump(out, open("/opt/qq-roleplay-bot/data/gi_assets/_textmap_commits.json", "w"))
print("\n已保存提交清单")
