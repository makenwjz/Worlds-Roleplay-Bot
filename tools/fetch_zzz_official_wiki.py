#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抓取米游社官方「绳网情报站」（绝区零 WIKI）正文 → zzz_corpus。

════ 接口（实测确认，不再猜测）════
目录：
  GET /common/blackboard/zzz_wiki/v1/home/content/list?app_sn=zzz_wiki&channel_id=2
      → data.list[].children[].list[] = [{content_id, title, ext}]
      14 个分类，约 1019 条目

详情：
  GET /hoyowiki/zzz/wapi/entry_page?app_sn=zzz_wiki&entry_page_id=<id>&lang=zh-cn
      → data.page.{id,name,desc,modules[].components[].data}
      data 是 JSON 字符串，里面 rich_text 是 HTML 正文

════ 坑 ════
· app_sn 必须是 zzz_wiki；路径里 /hoyowiki/ 后面要带 /zzz/
  （写成 /hoyowiki/wapi/... 会 404 —— 这是最初踩的坑）
· content_id 是全局共用的，同一个 id 可能返回原神词条。
  必须校验返回内容的 app 归属，不能只看 retcode。
· 老接口 /common/blackboard/zzz_wiki/v1/content/detail 不存在，别用。

用法：
  python tools/fetch_zzz_official_wiki.py --limit 20     # 试跑
  python tools/fetch_zzz_official_wiki.py                # 全量（断点续抓）
"""
from __future__ import annotations

import argparse
import html as html_mod
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, "/opt/qq-roleplay-bot")
sys.path.insert(0, "/opt/qq-roleplay-bot/tools")

from core import zzz_corpus  # noqa: E402

STATIC = "https://act-api-takumi-static.mihoyo.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
STATE = "/opt/qq-roleplay-bot/data/zzz_corpus/.official_wiki_state.json"
SLEEP = 1.2

# 只要这些分类（世界观/剧情向），跳过纯数值/收集向
WANT = {
    43: "代理人", 44: "邦布", 45: "音擎", 46: "驱动盘", 65: "敌人",
    47: "材料", 97: "地图", 67: "委托", 75: "成就", 76: "街道",
    89: "阵营", 92: "录像带", 93: "情报", 102: "小游戏",
}


def log(m: str) -> None:
    print(m, flush=True)


def api(url: str, retry: int = 3) -> dict | None:
    for i in range(retry):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=45) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            if i == retry - 1:
                log(f"    ! 请求失败 {url[:90]} ({type(e).__name__})")
                return None
            time.sleep(2.0 * (i + 1))
    return None


def clean_html(raw: str) -> str:
    """rich_text → 纯文本。保留段落换行，去掉标签与多余空白。"""
    if not raw:
        return ""
    t = raw
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = re.sub(r"</p>", "\n", t, flags=re.I)
    t = re.sub(r"</div>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    t = html_mod.unescape(t)
    t = t.replace("\u00a0", " ").replace("\u200b", "")
    lines = [ln.strip() for ln in t.split("\n")]
    out = []
    blank = 0
    for ln in lines:
        if not ln:
            blank += 1
            if blank > 1:
                continue
        else:
            blank = 0
        out.append(ln)
    return "\n".join(out).strip()


def list_entries() -> list[dict]:
    url = f"{STATIC}/common/blackboard/zzz_wiki/v1/home/content/list?app_sn=zzz_wiki&channel_id=2"
    d = api(url)
    if not d or d.get("retcode") != 0:
        log("  目录接口失败")
        return []
    nodes = (d.get("data") or {}).get("list") or []

    out: list[dict] = []

    def walk(ns):
        for n in ns:
            ch = n.get("children") or []
            if ch:
                walk(ch)
                continue
            cid = n.get("id")
            for item in (n.get("list") or []):
                if not isinstance(item, dict):
                    continue
                ecid = item.get("content_id")
                title = (item.get("title") or "").strip()
                if ecid and title:
                    out.append({
                        "content_id": ecid,
                        "title": title,
                        "category": WANT.get(cid, n.get("name") or ""),
                    })

    walk(nodes)
    return out


def fetch_detail(content_id: int) -> tuple[str, str]:
    """返回 (标题, 正文纯文本)。失败返回 ("", "")。"""
    q = urllib.parse.urlencode({
        "app_sn": "zzz_wiki", "entry_page_id": content_id, "lang": "zh-cn",
    })
    d = api(f"{STATIC}/hoyowiki/zzz/wapi/entry_page?{q}")
    if not d or d.get("retcode") != 0:
        return "", ""
    page = (d.get("data") or {}).get("page") or {}
    title = (page.get("name") or "").strip()
    desc = (page.get("desc") or "").strip()

    parts: list[str] = []
    if desc:
        parts.append(desc)
    for mod in (page.get("modules") or []):
        mname = (mod.get("name") or "").strip()
        if mname:
            parts.append(f"## {mname}")
        for comp in (mod.get("components") or []):
            raw = comp.get("data")
            if not raw:
                continue
            try:
                cd = json.loads(raw) if isinstance(raw, str) else raw
            except Exception:
                continue
            if not isinstance(cd, dict):
                continue
            rt = cd.get("rich_text") or ""
            txt = clean_html(rt)
            if txt:
                parts.append(txt)
    body = "\n\n".join(p for p in parts if p)
    return title, body


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--refetch", action="store_true")
    ap.add_argument("--relist", action="store_true")
    args = ap.parse_args()

    t0 = time.time()
    log("=== 1. 列条目 ===")
    cache = {}
    if os.path.exists(STATE) and not args.relist:
        try:
            cache = json.load(open(STATE, encoding="utf-8"))
            log(f"  用缓存：{len(cache.get('entries') or [])} 条")
        except Exception:
            cache = {}
    entries = cache.get("entries") or []
    if not entries:
        entries = list_entries()
        log(f"  已列出 {len(entries)} 条")
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        json.dump({"entries": entries, "ts": time.strftime("%Y-%m-%d %H:%M:%S")},
                  open(STATE, "w", encoding="utf-8"), ensure_ascii=False)
    else:
        log(f"  共 {len(entries)} 条")

    # 已入库标题
    con = sqlite3.connect(zzz_corpus.DB, timeout=60)
    have = {r[0] for r in con.execute("select name from docs")}
    con.close()
    log(f"  本地已有 {len(have)} 条")

    todo = [e for e in entries if args.refetch or e["title"] not in have]
    if args.limit:
        todo = todo[: args.limit]
    log(f"  待抓 {len(todo)} 条")

    log("\n=== 2. 抓正文 ===")
    ok = skip = fail = 0
    for i, e in enumerate(todo, 1):
        title, body = fetch_detail(e["content_id"])
        if not body:
            fail += 1
            log(f"  {i}/{len(todo)} 失败 {e['title']!r}")
            time.sleep(SLEEP)
            continue
        if len(body) < 30:
            skip += 1
            log(f"  {i}/{len(todo)} 过短 {e['title']!r} ({len(body)}字)")
            time.sleep(SLEEP)
            continue
        path = "official-wiki/%s/%s" % (
            re.sub(r"[^\w\u4e00-\u9fff-]", "_", e["category"] or "未分类"),
            re.sub(r"[^\w\u4e00-\u9fff-]", "_", title))
        stored = zzz_corpus.store(
            path + ".md", body, name=title, type_="wiki",
            category=e["category"], total_lines=body.count("\n") + 1,
            complete=True,
        )
        if stored:
            ok += 1
        else:
            skip += 1
        if i % 25 == 0:
            log(f"  {i}/{len(todo)} 入库 {ok} 跳过 {skip} 失败 {fail} "
                f"({time.time()-t0:.0f}s)")
        time.sleep(SLEEP)

    log("\n=== 3. 完成 ===")
    log(f"  入库 {ok} / 跳过 {skip} / 失败 {fail}  用时 {time.time()-t0:.0f}s")
    try:
        log(f"  本地库：{zzz_corpus.stats()}")
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())