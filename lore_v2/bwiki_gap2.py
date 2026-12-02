# -*- coding: utf-8 -*-
"""bwiki_gap2.py —— 按「剧情/世界观」口径算 B站崩铁 wiki 的真实缺口。

上一版直接把标题集合作差，得出的 49.4% 是错的：库里多出来的条目说明
爬虫对标题做过规范化（/ : * 等替换成 -），而且缺失的大部分是
「版本前瞻直播总结/更新专题」这类机制噪声 —— 正是 lore_filter 要丢的东西。

这一版：规范化标题 + 用 lore_filter 的两层判据分类，给出真实可补量，
并实测能否通过 API 直接取到正文。
"""
from __future__ import annotations

import json
import re
import socket
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, "/opt/qq-roleplay-bot/tools")
import lore_filter as LF  # noqa: E402

_orig = socket.getaddrinfo
socket.getaddrinfo = lambda h, p, f=0, t=0, pr=0, fl=0: _orig(h, p, socket.AF_INET, t, pr, fl)

API = "https://wiki.biligame.com/sr/api.php"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) gap-check/2.0"}
DB = "/opt/qq-roleplay-bot/data/lore_v2/lore_v2.db"

# MediaWiki 标题里不能出现的字符，爬虫当时替换成了 -
_FORBID = re.compile(r'[/:*?"<>|\\]')


def norm(t: str) -> str:
    return _FORBID.sub("-", (t or "").strip())


def api(params: dict) -> dict:
    params = dict(params, format="json")
    url = API + "?" + urllib.parse.urlencode(params)
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            if i == 2:
                print("   取失败: %s" % e)
                return {}
            time.sleep(1.5 * (i + 1))
    return {}


def all_titles() -> list:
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
    return out


def wikitext(title: str) -> str:
    d = api({"action": "parse", "page": title, "prop": "wikitext"})
    return ((d.get("parse") or {}).get("wikitext") or {}).get("*", "")


def main() -> None:
    titles = all_titles()
    tset = {norm(t): t for t in titles}
    print("wiki 条目（规范化后）: %d" % len(tset))

    con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    have = set()
    for (path,) in con.execute("SELECT path FROM doc WHERE world='hsr' AND kind='wiki'"):
        p = path.split("hsr/wiki/", 1)[-1]
        p = p[6:] if p.startswith("bwiki/") else p
        p = p[:-3] if p.endswith(".md") else p
        have.add(norm(p))
    con.close()
    print("本地库条目（规范化后）: %d" % len(have))

    missing = sorted(set(tset) - have)
    both = set(tset) & have
    print("\n规范化后：共有 %d，缺失 %d，覆盖率 %.1f%%" % (
        len(both), len(missing), 100.0 * len(both) / max(1, len(tset))))

    # 用 lore_filter 的页面级判据分类缺失条目
    signal, noise = [], []
    for m in missing:
        (signal if LF._is_signal_page(tset[m]) else noise).append(tset[m])
    print("\n=== 缺失条目的性质 ===")
    print("  机制/资讯类（lore_filter 会丢）: %5d" % len(noise))
    print("  **剧情/世界观候选（值得补）**  : %5d" % len(signal))
    print("\n  值得补的样例（前 45 个）：")
    for t in sorted(signal)[:45]:
        print("     ", t)

    # 实测能不能通过 API 拿到正文
    print("\n=== 实测 API 取正文（抽 5 个剧情/世界观候选）===")
    okc = 0
    for t in sorted(signal)[:5]:
        wt = wikitext(t)
        clean = LF.filter_page(t, wt, min_chars=60)
        print("   %-28s wikitext %6d 字 → 过滤后 %s" % (
            t[:28], len(wt), ("%d 字" % len(clean)) if clean else "丢弃(判为机制页)"))
        if clean:
            okc += 1
    print("   %d/5 能直接被 API 取到可用正文" % okc)

    # 估算补齐后的体量
    print("\n=== 补齐量估算 ===")
    print("  若把 %d 个剧情/世界观候选全部按 API 抓取：" % len(signal))
    print("  预计新增 %.1f 万字（按每页平均 800 字、过滤后保留 70%% 估算）" % (
        len(signal) * 800 * 0.7 / 10000))

    with open("/tmp/bwiki_signal.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(sorted(signal)))
    print("  清单已写入 /tmp/bwiki_signal.txt")


if __name__ == "__main__":
    main()
