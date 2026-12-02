# -*- coding: utf-8 -*-
"""bwiki_gap.py —— 比对 B站崩铁 wiki 的全站条目 与 本地库已入库条目。

B站 wiki 是标准 MediaWiki，有完整 API：
    /api.php?action=query&list=allpages  → 全站条目名（可分页拉全）
我们库里的 wiki 是当初用爬虫按标题抓的，可能有漏。这个脚本量化差距。
"""
from __future__ import annotations

import json
import socket
import sqlite3
import time
import urllib.parse
import urllib.request

_orig = socket.getaddrinfo
socket.getaddrinfo = lambda h, p, f=0, t=0, pr=0, fl=0: _orig(h, p, socket.AF_INET, t, pr, fl)

API = "https://wiki.biligame.com/sr/api.php"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) gap-check/1.0"}
DB = "/opt/qq-roleplay-bot/data/lore_v2/lore_v2.db"


def api(params: dict) -> dict:
    params = dict(params, format="json")
    url = API + "?" + urllib.parse.urlencode(params)
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            if i == 2:
                print("  取失败 %s: %s" % (url[-70:], e))
                return {}
            time.sleep(1.5 * (i + 1))
    return {}


def all_titles(limit_total: int = 0) -> list:
    out, cont, calls = [], {}, 0
    while True:
        p = {"action": "query", "list": "allpages", "aplimit": "500"}
        p.update(cont)
        d = api(p)
        ps = (d.get("query") or {}).get("allpages") or []
        out += [x["title"] for x in ps]
        calls += 1
        c = d.get("continue") or {}
        if not c or not ps:
            break
        cont = c
        if limit_total and len(out) >= limit_total:
            break
        if calls % 5 == 0:
            print("   已拉取 %d 条…" % len(out), flush=True)
    return out


def main() -> None:
    st = api({"action": "query", "meta": "siteinfo", "siprop": "statistics"})
    s = (st.get("query") or {}).get("statistics") or {}
    print("B站崩铁wiki 全站：pages=%s articles=%s" % (
        format(s.get("pages", 0), ","), format(s.get("articles", 0), ",")))

    print("\n拉取全站条目名…")
    titles = all_titles()
    print("  共拉到 %d 个条目" % len(titles))
    tset = set(titles)

    con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    rows = con.execute(
        "SELECT path,title FROM doc WHERE world='hsr' AND kind='wiki'").fetchall()
    con.close()
    have = {}
    for path, title in rows:
        p = path.split("hsr/wiki/", 1)[-1]
        p = p[6:] if p.startswith("bwiki/") else p
        p = p[:-3] if p.endswith(".md") else p
        have[p] = title
    hset = set(have.keys())
    print("  本地库 %d 个 wiki 条目" % len(hset))

    both = tset & hset
    missing = tset - hset
    extra = hset - tset
    print("\n=== 差距 ===")
    print("  两边都有        : %6d" % len(both))
    print("  wiki 有、库里没有: %6d   ← 可补" % len(missing))
    print("  库里有、wiki 没有: %6d   （改名/删除/非主命名空间）" % len(extra))
    cover = 100.0 * len(both) / max(1, len(tset))
    print("  覆盖率          : %.1f%%" % cover)

    print("\n  缺失条目样例（前 40 个）：")
    for t in sorted(missing)[:40]:
        print("     ", t)
    print("\n  库里多出来的样例（前 8 个）：")
    for t in sorted(extra)[:8]:
        print("     ", t)

    with open("/tmp/bwiki_missing.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(sorted(missing)))
    print("\n  缺失清单已写入 /tmp/bwiki_missing.txt")


if __name__ == "__main__":
    main()
