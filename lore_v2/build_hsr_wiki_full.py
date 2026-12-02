# -*- coding: utf-8 -*-
"""build_hsr_wiki_full.py —— 用 B站 wiki 的 MediaWiki API 补全崩铁 wiki 层。

背景：当初爬虫被限流只入了 4,187 篇，而 B站 wiki 全站有 7,888 页。
这里用官方 API 批量取正文（generator=allpages + prop=revisions，每次 50 页），
过 lore_filter 两层判据，跳过已入库的，把剩下的补进来。

  · 标题按 MediaWiki 禁字符规则规范化成 - （与库里既有命名一致，避免重复）
  · 遇 HTTP 567（B站 反爬）指数退避重试
  · 可断点续跑（按 path 去重）
用法：python build_hsr_wiki_full.py [--limit N]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, "/opt/qq-roleplay-bot/tools")
import lore_lib as L          # noqa: E402
import lore_filter as LF      # noqa: E402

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
_FORBID = re.compile(r'[/:*?"<>|\\]')


def norm(t: str) -> str:
    return _FORBID.sub("-", (t or "").strip())


def api(params: dict, tries: int = 5) -> dict:
    url = API + "?" + urllib.parse.urlencode(dict(params, format="json"))
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            wait = min(40.0, 3.0 * (i + 1) ** 1.5)
            print("    重试 %d/%d（%s）等 %.0fs" % (i + 1, tries, str(e)[:44], wait), flush=True)
            time.sleep(wait)
    return {}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 批（调试用）")
    ap.add_argument("--sleep", type=float, default=1.5)
    args = ap.parse_args()

    con = L.connect()
    have = set()
    for (path,) in con.execute("SELECT path FROM doc WHERE world='hsr' AND kind='wiki'"):
        p = path.split("hsr/wiki/", 1)[-1]
        p = p[6:] if p.startswith("bwiki/") else p
        p = p[:-3] if p.endswith(".md") else p
        have.add(norm(p))
    print("库里已有 %d 个 wiki 条目，开始补齐…" % len(have), flush=True)

    cont: dict = {}
    calls = made = existed = dropped = empty = 0
    chars = 0
    t0 = time.time()
    while True:
        p = {"action": "query", "generator": "allpages", "gaplimit": "50",
             "prop": "revisions", "rvprop": "content", "rvslots": "main"}
        p.update(cont)
        d = api(p)
        pages = (d.get("query") or {}).get("pages") or {}
        if not pages:
            print("   本批无数据，结束", flush=True)
            break
        for _pid, page in pages.items():
            title = (page.get("title") or "").strip()
            if not title:
                continue
            nt = norm(title)
            if nt in have:
                existed += 1
                continue
            try:
                wt = page["revisions"][0]["slots"]["main"]["*"]
            except Exception:
                wt = ""
            if not wt:
                empty += 1
                continue
            clean = LF.filter_page(title, wt, min_chars=60)
            if not clean:
                dropped += 1
                continue
            n = L.add_doc(
                con, world="hsr", kind="wiki", source="wiki-bwiki", src_id=title,
                path="hsr/wiki/bwiki/%s.md" % nt, title=title,
                text="# %s\n\n- 类别：崩铁考据（B站WIKI，非官方）\n\n%s" % (title, clean),
                min_chars=60, entities=[title])
            if n:
                made += 1
                chars += len(clean)
            have.add(nt)
        calls += 1
        con.commit()
        print("   批次 %3d：新增 %4d 篇（%.1f 万字）｜已存在 %5d｜过滤掉 %5d｜用时 %.0fs"
              % (calls, made, chars / 10000, existed, dropped, time.time() - t0), flush=True)
        c = d.get("continue") or {}
        if not c or (args.limit and calls >= args.limit):
            break
        cont = c
        time.sleep(args.sleep)

    L.log(con, "hsr-wiki-full", "批次 %d，新增 %d 篇 / %.0f 字；过滤 %d；已存在 %d；空 %d"
          % (calls, made, chars, dropped, existed, empty))
    con.commit()
    s = L.stats(con)
    print("\n完成：新增 %d 篇（%.1f 万字），过滤掉 %d 篇，已存在 %d 篇，用时 %.0fs"
          % (made, chars / 10000, dropped, existed, time.time() - t0))
    print("库：docs=%s chunks=%s chars=%s" % (s["docs"], s["chunks"], s["chars"]))
    con.close()


if __name__ == "__main__":
    main()
