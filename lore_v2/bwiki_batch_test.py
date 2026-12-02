#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证 bwiki 批量取正文：generator=allpages + prop=revisions（每次 50 页）。"""
import json, socket, sys, time, urllib.parse, urllib.request
sys.path.insert(0, "/opt/qq-roleplay-bot/tools")
import lore_filter as LF

_o = socket.getaddrinfo
socket.getaddrinfo = lambda h, p, f=0, t=0, pr=0, fl=0: _o(h, p, socket.AF_INET, t, pr, fl)

API = "https://wiki.biligame.com/sr/api.php"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
      "Accept-Language": "zh-CN,zh;q=0.9", "Referer": "https://wiki.biligame.com/sr/"}

def call(params, tries=4):
    url = API + "?" + urllib.parse.urlencode(dict(params, format="json"))
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            print("  重试 %d: %s" % (i + 1, str(e)[:50]), flush=True)
            time.sleep(4 * (i + 1))
    return {}

print("=== 批量取 50 页正文（一次请求）===")
t0 = time.time()
d = call({"action": "query", "generator": "allpages", "gaplimit": "50",
          "prop": "revisions", "rvprop": "content", "rvslots": "main"})
pages = ((d.get("query") or {}).get("pages") or {})
print("  拿到 %d 页，用时 %.1fs" % (len(pages), time.time() - t0))
ok = drop = 0
chars = 0
for pid, p in list(pages.items())[:12]:
    title = p.get("title") or ""
    try:
        wt = p["revisions"][0]["slots"]["main"]["*"]
    except Exception:
        wt = ""
    clean = LF.filter_page(title, wt, min_chars=60) if wt else None
    if clean:
        ok += 1
        chars += len(clean)
    else:
        drop += 1
    print("   %-34s %6d 字 → %s" % (title[:34], len(wt),
                                    ("保留 %d 字" % len(clean)) if clean else "丢弃"))
print("\n  抽 12 页：保留 %d，丢弃 %d，保留正文共 %d 字（均 %.0f 字/页）" % (
    ok, drop, chars, chars / max(1, ok)))
print("  按此估算：3,087 个候选 ≈ %.0f 页正文 / %.1f 万字" % (
    3087 * ok / 12, (3087 * ok / 12) * (chars / max(1, ok)) / 10000))
print("  抓取请求数 ≈ %d 次（每次 50 页）" % (3087 // 50 + 1))
print("\n  续传标记:", list((d.get("continue") or {}).keys()) or "无（已到末页）")
