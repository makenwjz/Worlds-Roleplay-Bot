#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bwiki 语料回填 —— 自适应限流版。

为什么另写一个而不是直接用 fetch_bwiki.py：
  · fetch_bwiki 的 api() 重试 4 次、退避 3s，总共 30 秒就放弃并把整批记成「失败」；
    而 bwiki 的 567 限流实测要冷却几分钟才恢复，那点退避根本不够。
  · 它遇到 567 也照样往下走，结果是把所有批次都耗光，一篇没抓到。

本脚本：
  · 单请求失败 → 指数退避（60s 起，最长 15 分钟），直到成功
  · 连续成功若干批后自动加快；一旦再遇 567 立刻放慢
  · 断点续传：每批把已入库标题写进 state，重跑自动跳过
  · 只打 revisions 一个接口（不做 search/allpages，减少被 WAF 盯上的概率）

用法：
  python tools/backfill_bwiki.py --site sr
  python tools/backfill_bwiki.py --site ys --limit 500
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime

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
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36 "
      "lore-archive/2.0 (personal lore DB; low-rate)")

MIN_GAP = 12.0      # 两次请求之间至少歇这么久
MAX_GAP = 240.0     # 被限流后最长歇这么久


def log(msg: str) -> None:
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


class Fetcher:
    def __init__(self, api: str, state_path: str):
        self.api = api
        self.gap = MIN_GAP
        self.ok_streak = 0
        self.state_path = state_path
        self.state = self._load()

    def _load(self) -> dict:
        try:
            return json.load(open(self.state_path, encoding="utf-8"))
        except Exception:
            return {"done": [], "blocks": 0}

    def _save(self) -> None:
        try:
            json.dump(self.state, open(self.state_path, "w", encoding="utf-8"),
                      ensure_ascii=False)
        except Exception:
            pass

    def call(self, params: dict, tries: int = 40):
        """带自适应退避的 API 调用。返回 dict 或 None。"""
        p = {"format": "json"}
        p.update(params)
        url = "%s?%s" % (self.api, urllib.parse.urlencode(p))
        for attempt in range(tries):
            try:
                req = urllib.request.Request(url, headers={
                    "User-Agent": UA,
                    "Accept": "application/json",
                    "Referer": self.api.replace("api.php", ""),
                })
                with urllib.request.urlopen(req, timeout=60) as r:
                    body = r.read().decode("utf-8", "replace")
                if body.lstrip().startswith("{"):
                    self.ok_streak += 1
                    # 连续顺利就逐步提速（但仍不低 MIN_GAP）
                    if self.ok_streak >= 5 and self.gap > MIN_GAP:
                        self.gap = max(MIN_GAP, self.gap * 0.8)
                        self.ok_streak = 0
                    return json.loads(body)
                # 567 / HTML 拦截页
                self._on_block()
            except Exception as e:
                # 网络层错误也当作需要退避
                if attempt % 3 == 0:
                    log("  请求异常 %s，退避中" % type(e).__name__)
                self._on_block()
        return None

    def _on_block(self) -> None:
        self.state["blocks"] = self.state.get("blocks", 0) + 1
        self.ok_streak = 0
        self.gap = min(MAX_GAP, max(self.gap * 1.8, 40.0))
        self._save()
        log("  [限流] 退避 %.0fs（累计 %d 次）" % (self.gap, self.state["blocks"]))
        time.sleep(self.gap)

    def sleep(self) -> None:
        time.sleep(self.gap)


def fetch_batch(f: Fetcher, titles: list) -> dict:
    d = f.call({"action": "query", "titles": "|".join(titles), "redirects": "1",
                "prop": "revisions", "rvprop": "content", "rvslots": "main",
                "formatversion": "2"})
    if not isinstance(d, dict):
        return {}
    q = d.get("query") or {}
    red = {r["from"]: r["to"] for r in (q.get("redirects") or [])}
    pages = {}
    for p in q.get("pages") or []:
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
        out[t] = raw
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default="sr", choices=sorted(SITES))
    ap.add_argument("--limit", type=int, default=0, help="最多入库这么多篇就停")
    ap.add_argument("--batch", type=int, default=50)
    ap.add_argument("--titles-file", default="")
    args = ap.parse_args()

    cfg = SITES[args.site]
    corpus = gi_corpus if cfg["corpus"] == "gi" else hsr_corpus
    titles_cache = os.path.join(cfg["dir"], ".titles_%s.json" % args.site)
    state_path = os.path.join(cfg["dir"], ".backfill_%s.json" % args.site)

    if args.titles_file:
        titles = json.load(open(args.titles_file, encoding="utf-8"))
        log("用指定清单 %d 条" % len(titles))
    else:
        c = json.load(open(titles_cache, encoding="utf-8"))
        titles = c["titles"] if isinstance(c, dict) else c
        log("title 缓存 %d 条" % len(titles))

    f = Fetcher(cfg["api"], state_path)
    done_db = set()
    if os.path.exists(corpus.DB):
        con = sqlite3.connect(corpus.DB)
        try:
            done_db = {r[0] for r in con.execute("select name from docs where type='B站Wiki'")}
        except Exception:
            done_db = set()
        con.close()
    done_state = set(f.state.get("done") or [])
    log("库内已有 %d 篇，回填记录 %d 篇" % (len(done_db), len(done_state)))

    todo = [t for t in titles if t not in done_db and t not in done_state]
    todo = [t for t in todo if _is_signal_page(t)]
    log("待抓 %d 篇（gap=%.0fs，batch=%d）" % (len(todo), f.gap, args.batch))
    if args.limit:
        todo = todo[:args.limit]
        log("本次上限 %d 篇" % len(todo))

    ok = skip = 0
    t0 = time.time()
    for i in range(0, len(todo), args.batch):
        chunk = todo[i:i + args.batch]
        pages = fetch_batch(f, chunk)
        for t in chunk:
            raw = pages.get(t)
            if not raw:
                skip += 1
                f.state.setdefault("done", []).append(t)   # 记下，别下次再试
                continue
            try:
                text = filter_page(t, clean_wikitext(raw))
            except Exception:
                skip += 1
                f.state.setdefault("done", []).append(t)
                continue
            if not text:
                skip += 1
                f.state.setdefault("done", []).append(t)
                continue
            p = "bwiki/%s.md" % re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", t).strip()[:120]
            try:
                if corpus.store(p, text, name=t, type_="B站Wiki",
                                category=cfg["tag"], total_lines=text.count("\n") + 1):
                    ok += 1
                    f.state.setdefault("done", []).append(t)
                else:
                    skip += 1
                    f.state.setdefault("done", []).append(t)
            except Exception:
                skip += 1
        n = min(i + len(chunk), len(todo))
        f.state["completed"] = n
        f._save()
        log("%d/%d  入库 %d 跳过 %d  gap=%.0fs  已跑 %.0f 分钟"
            % (n, len(todo), ok, skip, f.gap, (time.time() - t0) / 60))
        if args.limit and ok >= args.limit:
            break
        f.sleep()

    log("=== 结束：入库 %d / 跳过 %d ===" % (ok, skip))
    log("库：%s" % (corpus.stats(),))


if __name__ == "__main__":
    main()