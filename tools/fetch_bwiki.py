# -*- coding: utf-8 -*-
"""B站Wiki 通用抓取器（原神 / 崩铁），灌进各自的本地库。

用法：
  python tools/fetch_bwiki.py --site ys              # 原神 → gi_corpus.db
  python tools/fetch_bwiki.py --site sr              # 崩铁 → hsr_corpus.db
  python tools/fetch_bwiki.py --site ys --limit 30   # 试跑
  python tools/fetch_bwiki.py --site ys --relist     # 重新列条目

过滤：一律走 tools/lore_filter.py —— 只要剧情、世界观、考据，不要数值养成。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, "/opt/qq-roleplay-bot")
sys.path.insert(0, "/opt/qq-roleplay-bot/tools")
from core import gi_corpus, hsr_corpus  # noqa: E402
from lore_filter import filter_page, _is_signal_page  # noqa: E402
from wiki_text import clean_wikitext  # noqa: E402

SITES = {
    "ys": {"api": "https://wiki.biligame.com/ys/api.php", "tag": "原神WIKI",
           "corpus": "gi", "dir": "/opt/qq-roleplay-bot/data/gi_corpus"},
    "sr": {"api": "https://wiki.biligame.com/sr/api.php", "tag": "崩铁WIKI",
           "corpus": "hsr", "dir": "/opt/qq-roleplay-bot/data/hsr_corpus"},
}

UA = "lore-archive-bot/1.0 (private QQ lore bot; rate-limited, api.php only)"
SLEEP = 2.5          # 每批之间歇一下。实测 1.2s 连续拉会被回 HTTP 567（B站的限流码）
BATCH = 50           # 一次取多少页 wikitext（MediaWiki 上限 50）

SITE = ""
API = ""
CORPUS = None
TITLES_CACHE = ""
STATE = ""


def _corpus():
    return gi_corpus if CORPUS is globals()["gi_corpus"] else hsr_corpus


def api(params: dict, retry: int = 4, backoff: float = 3.0):
    url = "%s?%s" % (API, urllib.parse.urlencode(params))
    last = None
    for i in range(retry):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=45) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            last = e
            time.sleep(backoff * (i + 1))
    raise RuntimeError("API 失败 %s: %s" % (url[:120], last))


def all_titles(limit: int = 0, relist: bool = False) -> list[str]:
    """列出主命名空间所有条目名。

    两个坑（都踩过）：
      · `apcontinue` 续列 token 很容易被 B站 限流成 HTTP 567，一次列不完；
      · 缓存要显式记 `done`，否则「上次只列了一半」会被当成「已经列完」。
    所以用 `apfrom=<上一个标题>` 按字典序往后推，配合标题去重做断点续列。
    """
    cache = {}
    if os.path.exists(TITLES_CACHE):
        try:
            cache = json.load(open(TITLES_CACHE, encoding="utf-8")) or {}
        except Exception:
            cache = {}
    if isinstance(cache, list):
        cache = {"titles": cache, "from": cache[-1] if cache else "", "done": False}

    titles = [] if relist else list(cache.get("titles") or [])
    seen = set(titles)
    cur = "" if relist else (cache.get("from") or (titles[-1] if titles else ""))
    done = bool(cache.get("done")) and not relist

    if done and titles:
        print("   用缓存：%d 条（已列完）" % len(titles))
        return titles[:limit] if limit else titles
    if titles:
        print("   续列：已有 %d 条，从 %r 往后推" % (len(titles), cur[:20]))

    def save(is_done: bool):
        os.makedirs(os.path.dirname(TITLES_CACHE), exist_ok=True)
        json.dump({"titles": titles, "from": cur, "done": is_done},
                  open(TITLES_CACHE, "w", encoding="utf-8"), ensure_ascii=False)

    stall = 0
    while True:
        p = {"action": "query", "list": "allpages", "apnamespace": "0",
             "aplimit": "500", "format": "json"}
        if cur:
            p["apfrom"] = cur
        try:
            d = api(p, retry=2, backoff=25.0)
        except Exception as e:
            print("   [列条目中断] %s" % str(e)[:90], flush=True)
            save(False)
            break
        batch = [x["title"] for x in d["query"]["allpages"]]
        new = [t for t in batch if t not in seen]
        for t in new:
            seen.add(t)
            titles.append(t)
        if batch:
            cur = batch[-1]
        save(False)
        print("   已列出 %d 条（本轮 +%d）" % (len(titles), len(new)), flush=True)
        if len(batch) < 500:
            save(True)
            print("   列完了")
            break
        if limit and len(titles) >= limit:
            break
        if not new:
            stall += 1
            if stall >= 2:
                save(True)
                break
        time.sleep(5.0)
    return titles[:limit] if limit else titles


def fetch_batch(titles: list[str]) -> dict[str, str]:
    """取一批页面的 wikitext，并解开重定向（顺带把别名页也存一份）。"""
    d = api({"action": "query", "titles": "|".join(titles), "redirects": "1",
             "prop": "revisions", "rvprop": "content", "rvslots": "main",
             "format": "json", "formatversion": "2"})
    q = d.get("query", {}) or {}
    red = {r["from"]: r["to"] for r in (q.get("redirects") or [])}
    pages = {}
    for p in q.get("pages", []) or []:
        if not isinstance(p, dict) or p.get("missing"):
            continue
        try:
            pages[p["title"]] = p["revisions"][0]["slots"]["main"]["content"]
        except Exception:
            continue
    out = {}
    for t in titles:
        tgt = red.get(t, t)
        raw = pages.get(tgt)
        if raw is None:
            continue
        if t != tgt:
            raw = "【别名】%s\n\n%s" % (t, raw)
        out[t] = raw
    return out


def main():
    global SITE, API, CORPUS, TITLES_CACHE, STATE, SLEEP, BATCH
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default="ys", choices=sorted(SITES))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--refetch", action="store_true")
    ap.add_argument("--relist", action="store_true")
    ap.add_argument("--no-list", dest="no_list", action="store_true",
                    help="跳过列条目，直接用标题缓存抓正文")
    ap.add_argument("--titles-file", default="",
                    help="只抓这个 JSON 文件里列的标题（一份字符串数组）")
    ap.add_argument("--batch", type=int, default=0, help="每次 API 取几页（默认 50）")
    ap.add_argument("--sleep", type=float, default=0.0, help="每批之间歇几秒（默认 2.5）")
    args = ap.parse_args()

    SITE = args.site
    cfg = SITES[SITE]
    API = cfg["api"]
    CORPUS = gi_corpus if cfg["corpus"] == "gi" else hsr_corpus
    os.makedirs(cfg["dir"], exist_ok=True)
    TITLES_CACHE = os.path.join(cfg["dir"], ".titles_%s.json" % SITE)
    STATE = os.path.join(cfg["dir"], ".fetch_state_%s.json" % SITE)
    if args.batch:
        BATCH = max(1, min(50, args.batch))
    if args.sleep:
        SLEEP = max(0.0, args.sleep)

    print("=== 站点：%s（%s）===" % (SITE, API))
    if args.titles_file:
        # 补抓精确清单：crawler 每次重算 todo 会把过滤器删掉的页也算进来，
        # 想只补「从没抓到过的那些」就把清单存成文件传进来。
        titles = json.load(open(args.titles_file, encoding="utf-8"))
        print("=== 1. 用指定清单 %d 条（batch=%d sleep=%.1fs）===" % (len(titles), BATCH, SLEEP))
    elif getattr(args, "no_list", False):
        # 清单已经列过了，直接拿缓存抓正文 —— 列条目那步被限流拖得极慢，
        # 分两件事跑能省下大量等待时间。
        cache = json.load(open(TITLES_CACHE, encoding="utf-8")) if os.path.exists(TITLES_CACHE) else {}
        titles = (cache if isinstance(cache, list) else cache.get("titles")) or []
        print("=== 1. 跳过列条目，直接用缓存 %d 条 ===" % len(titles))
    else:
        print("=== 1. 列条目 ===")
        titles = all_titles(args.limit, relist=args.relist)
    print("   共 %d 条" % len(titles))

    done = set()
    if os.path.exists(CORPUS.DB):
        import sqlite3
        con = sqlite3.connect(CORPUS.DB)
        try:
            done = {r[0] for r in con.execute("select name from docs where type='B站Wiki'")}
        except Exception:
            done = set()
        con.close()
    todo = titles if (args.refetch or args.titles_file) else [t for t in titles if t not in done]
    # 标题阶段就能判死的（Data: 命名空间、一览表、攻略…）**别浪费请求去抓正文**。
    # 原神站的 Data:Map/point/* 占了主命名空间 98%，不挡掉的话光抓它们就要半小时。
    before = len(todo)
    todo = [t for t in todo if _is_signal_page(t)]
    if before != len(todo):
        print("   标题阶段已剔除 %d 条（Data: / 攻略 / 一览 之类）" % (before - len(todo)))
    print("   已入库 %d 条，本次待抓 %d 条" % (len(done), len(todo)))

    print("=== 2. 抓正文 ===")
    ok = skip = fail = 0
    t0 = time.time()
    for i in range(0, len(todo), BATCH):
        chunk = todo[i:i + BATCH]
        try:
            pages = fetch_batch(chunk)
        except Exception as e:
            print("   [批失败] %s" % str(e)[:90], flush=True)
            fail += len(chunk)
            time.sleep(5)
            continue
        for t in chunk:
            raw = pages.get(t)
            if not raw:
                skip += 1
                continue
            text = filter_page(t, clean_wikitext(raw))
            if not text:
                skip += 1
                continue
            p = "bwiki/%s.md" % re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", t).strip()[:120]
            if CORPUS.store(p, text, name=t, type_="B站Wiki",
                            category=cfg["tag"], total_lines=text.count("\n") + 1):
                ok += 1
            else:
                skip += 1
        n = i + len(chunk)
        print("   %d/%d  入库 %d 跳过 %d 失败 %d  (%.0fs)"
              % (n, len(todo), ok, skip, fail, time.time() - t0), flush=True)
        time.sleep(SLEEP)

    print("=== 3. 完成 ===")
    print("   入库 %d / 跳过 %d / 失败 %d" % (ok, skip, fail))
    print("   本地库：%s" % CORPUS.stats())
    json.dump({"site": SITE, "titles": len(titles), "ok": ok,
               "at": time.strftime("%F %T")},
              open(STATE, "w", encoding="utf-8"), ensure_ascii=False)


if __name__ == "__main__":
    main()
