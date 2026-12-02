# -*- coding: utf-8 -*-
"""bwiki_gap3.py —— 用上一轮已存下的缺失清单算真实缺口（不再全站拉取，避开限流）。

/tmp/bwiki_missing.txt 是 bwiki_gap.py 写下的 3,992 个「wiki 有、库里没有」的原始标题。
这一版：规范化标题 + 用 lore_filter 判据分类 + 少量取样验证能否取到正文。
"""
from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, "/opt/qq-roleplay-bot/tools")
sys.path.insert(0, "/opt/qq-roleplay-bot/lore_v2")
import lore_filter as LF  # noqa: E402

_orig = socket.getaddrinfo
socket.getaddrinfo = lambda h, p, f=0, t=0, pr=0, fl=0: _orig(h, p, socket.AF_INET, t, pr, fl)

API = "https://wiki.biligame.com/sr/api.php"
UA = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"),
    "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": "https://wiki.biligame.com/sr/",
}
DB = "/opt/qq-roleplay-bot/data/lore_v2/lore_v2.db"
MISSING = "/tmp/bwiki_missing.txt"
_FORBID = re.compile(r'[/:*?"<>|\\]')


def norm(t: str) -> str:
    return _FORBID.sub("-", (t or "").strip())


def api(params: dict, tries: int = 4) -> dict:
    url = API + "?" + urllib.parse.urlencode(dict(params, format="json"))
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=45) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            wait = 3.0 * (i + 1)
            print("   重试 %d/%d（%s），等 %.0fs" % (i + 1, tries, str(e)[:40], wait), flush=True)
            time.sleep(wait)
    return {}


def main() -> None:
    if not os.path.exists(MISSING):
        print("缺 %s，请先跑 bwiki_gap.py" % MISSING)
        return
    raw = [t.strip() for t in open(MISSING, encoding="utf-8") if t.strip()]
    print("上轮记录的「wiki 有、库里没有」原始标题：%d 个" % len(raw))

    con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    have = set()
    for (path,) in con.execute("SELECT path FROM doc WHERE world='hsr' AND kind='wiki'"):
        p = path.split("hsr/wiki/", 1)[-1]
        p = p[6:] if p.startswith("bwiki/") else p
        p = p[:-3] if p.endswith(".md") else p
        have.add(norm(p))
    con.close()

    # 规范化后重新判断：有些「缺失」其实是同一条目换了写法
    still, fixed = [], 0
    for t in raw:
        if norm(t) in have:
            fixed += 1
        else:
            still.append(t)
    print("  其中因标题规范化其实已入库：%d 个" % fixed)
    print("  真实缺失：%d 个" % len(still))

    signal, noise = [], []
    for t in still:
        (signal if LF._is_signal_page(t) else noise).append(t)
    print("\n=== 真实缺失条目的性质（按 lore_filter 判据）===")
    print("  机制/资讯类（前瞻直播、更新专题、攻略…）：%5d  %.0f%%" % (
        len(noise), 100.0 * len(noise) / max(1, len(still))))
    print("  **剧情/世界观候选（值得补）**：        %5d  %.0f%%" % (
        len(signal), 100.0 * len(signal) / max(1, len(still))))
    print("\n  值得补的样例（前 50）：")
    for t in sorted(signal)[:50]:
        print("     ", t)

    print("\n=== 取样验证：这些页面能不能通过 API 取到正文 ===")
    ok = 0
    for t in sorted(signal)[:4]:
        time.sleep(3.0)          # 放慢，避开限流
        d = api({"action": "parse", "page": t, "prop": "wikitext"})
        wt = ((d.get("parse") or {}).get("wikitext") or {}).get("*", "")
        clean = LF.filter_page(t, wt, min_chars=60) if wt else None
        print("   %-30s wikitext %6d 字 → %s" % (
            t[:30], len(wt), ("过滤后 %d 字 ✓" % len(clean)) if clean else "丢弃/取不到"))
        if clean:
            ok += 1
    print("   取样 %d/4 可用" % ok)

    with open("/tmp/bwiki_signal.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(sorted(signal)))
    print("\n   清单已写入 /tmp/bwiki_signal.txt")


if __name__ == "__main__":
    main()
