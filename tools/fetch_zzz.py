# -*- coding: utf-8 -*-
"""抓取 B站Wiki「绝区零」正文 → data/zzz_corpus/zzz_corpus.db

════════ 为什么单独写一个 ════════
tools/fetch_bwiki.py 只配了 ys（原神）和 sr（崩铁），且它 import 的
core.gi_corpus / core.hsr_corpus 是写死的。绝区零要用 core.zzz_corpus，
表结构和 FTS 完全一致，只是目标和站点不同。

════════ 实测依据（2026-10-25）════════
  · https://wiki.biligame.com/zzz/api.php 可用（MediaWiki 1.37）
  · search 正常：「妮可」→ 妮可 / 妮可的名片 / 妮可·德马拉
  · 单页 wikitext 10783 字（妮可页，含角色图鉴模板 + 剧情 + 语音）
  · 站内条目含：世界观、空洞、零号空洞、地图/新艾利都、邦布图鉴、
    各角色页、各版本前瞻总结 —— 足够撑起一个考据系统

════════ 抓取策略（照抄 fetch_bwiki 已验证的坑位处理）════════
  · 列表用 apfrom 字典序推进（apcontinue 会被 B站 限流成 HTTP 567）
  · 每批 50 页 wikitext（MediaWiki 上限），批间 sleep 2.5s（1.2s 会被限流）
  · 断点续抓：标题缓存 + 已入库检查
  · 过滤走 tools/lore_filter.py（只要剧情/世界观/考据，不要数值养成）
  · 正文清洗走 tools/wiki_text.clean_wikitext

用法：
  ./venv/bin/python tools/fetch_zzz.py --limit 50      # 试跑 50 条
  ./venv/bin/python tools/fetch_zzz.py                 # 全量
  ./venv/bin/python tools/fetch_zzz.py --relist        # 重新列条目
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

from core import zzz_corpus                      # noqa: E402
from lore_filter import filter_page, _is_signal_page   # noqa: E402
from wiki_text import clean_wikitext             # noqa: E402

API = "https://wiki.biligame.com/zzz/api.php"
DIR = "/opt/qq-roleplay-bot/data/zzz_corpus"
TITLES_CACHE = os.path.join(DIR, ".titles_zzz.json")
STATE = os.path.join(DIR, ".fetch_state.json")

UA = "lore-archive-bot/1.0 (private QQ lore bot; rate-limited, api.php only)"
SLEEP = 2.5
BATCH = 50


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
    raise last if last else RuntimeError("api 失败")


def all_titles(limit: int = 0, relist: bool = False) -> list[str]:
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
    """取一批页面的 wikitext。"""
    if not titles:
        return {}
    out: dict[str, str] = {}
    # MediaWiki 单次最多 50 个 titles
    for i in range(0, len(titles), 50):
        chunk = titles[i:i + 50]
        d = api({"action": "query", "prop": "revisions", "rvprop": "content",
                 "rvslots": "main", "titles": "|".join(chunk), "format": "json",
                 "formatversion": "2", "redirects": "1"})
        for p in (d.get("query") or {}).get("pages") or []:
            t = p.get("title") or ""
            if p.get("missing"):
                continue
            try:
                out[t] = p["revisions"][0]["slots"]["main"]["content"]
            except Exception:
                continue
        time.sleep(SLEEP)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 条")
    ap.add_argument("--relist", action="store_true", help="重新列条目")
    args = ap.parse_args()

    os.makedirs(DIR, exist_ok=True)
    print("=== 1. 列条目 ===")
    titles = all_titles(limit=args.limit, relist=args.relist)
    print("   共 %d 条" % len(titles))

    # 标题级过滤
    before = len(titles)
    titles = [t for t in titles if not _is_signal_page(t)]
    print("   标题阶段剔除 %d 条" % (before - len(titles)))

    print("=== 2. 抓正文 ===")
    ok = skip = fail = 0
    t0 = time.time()
    for i in range(0, len(titles), BATCH):
        chunk = titles[i:i + BATCH]
        # 跳过已入库
        todo = []
        for t in chunk:
            p = "bwiki/%s.md" % re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", t).strip()[:120]
            if zzz_corpus.read(p):
                skip += 1
                continue
            todo.append(t)
        if not todo:
            continue
        try:
            pages = fetch_batch(todo)
        except Exception as e:
            print("   [批失败] %s" % str(e)[:90], flush=True)
            fail += len(todo)
            time.sleep(5)
            continue
        for t in todo:
            raw = pages.get(t)
            if not raw:
                skip += 1
                continue
            try:
                text = filter_page(t, clean_wikitext(raw))
            except Exception:
                text = None
            if not text:
                skip += 1
                continue
            p = "bwiki/%s.md" % re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", t).strip()[:120]
            if zzz_corpus.store(p, text, name=t, type_="B站Wiki",
                                category="绝区零WIKI",
                                total_lines=text.count("\n") + 1):
                ok += 1
            else:
                skip += 1
        n = min(i + len(chunk), len(titles))
        print("   %d/%d  入库 %d 跳过 %d 失败 %d  (%.0fs)"
              % (n, len(titles), ok, skip, fail, time.time() - t0), flush=True)

    print("=== 3. 完成 ===")
    print("   入库 %d / 跳过 %d / 失败 %d" % (ok, skip, fail))
    print("   本地库：%s" % zzz_corpus.stats())
    json.dump({"site": "zzz", "titles": len(titles), "ok": ok,
               "at": time.strftime("%F %T")},
              open(STATE, "w", encoding="utf-8"), ensure_ascii=False)


if __name__ == "__main__":
    main()
