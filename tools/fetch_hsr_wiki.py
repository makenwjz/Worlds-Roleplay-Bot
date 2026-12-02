# -*- coding: utf-8 -*-
"""把 B站Wiki（崩坏：星穹铁道WIKI）全量条目灌进德谬歌的本地库。

为什么是 B站Wiki 而不是灰机wiki：
  灰机wiki 整站挂在 Cloudflare 人机校验后面 —— 服务器直连、本机直连、无头浏览器
  全部 403，api.php / robots.txt / sitemap.xml 也进不去，而且 403 是**通配**的
  （连不存在的子域也返回同一个验证页），从外面既拿不到内容也判断不了存在与否。
  B站Wiki 是 MediaWiki 1.37，robots.txt 没有挡 api.php，全站 7100+ 条目，
  一次请求最多取 50 页 wikitext —— 全量约 160 次请求，几分钟就能抓完。

用法：
  python tools/fetch_hsr_wiki.py --limit 30     # 先小批量试
  python tools/fetch_hsr_wiki.py                # 全量（断点续抓）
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
from core import hsr_corpus  # noqa: E402
from lore_filter import filter_page, _is_signal_page  # noqa: E402

API = "https://wiki.biligame.com/sr/api.php"
UA = "lore-archive-bot/1.0 (private QQ lore bot; rate-limited, api.php only)"
STATE = "/opt/qq-roleplay-bot/data/hsr_corpus/.fetch_state.json"
TITLES_CACHE = "/opt/qq-roleplay-bot/data/hsr_corpus/.titles.json"
SLEEP = 4.0          # 每次请求之间的间隔。实测 1.2s 连续拉 15 次会被回 567，
                     # 这是 B站 的限流码（HTTP Error 567: Unknown Status）。
BATCH = 50           # 一次取多少页 wikitext（MediaWiki 上限 50）


def api(params: dict, retry: int = 4, backoff: float = 3.0):
    q = urllib.parse.urlencode(params)
    url = "%s?%s" % (API, q)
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
    """列出主命名空间的所有条目名。

    两个坑（都踩过）：
      · `apcontinue` 那个续列 token 很容易被 B站 限流成 HTTP 567，一次列不完；
      · 缓存要显式记 `done`，否则「上次只列了一半」会被当成「已经列完」。
    所以改成用 `apfrom=<上一个标题>` 按字典序往后推 —— 普通查询参数，
    限流友好得多，配合标题去重也天然可以断点续列。
    """
    cache = {}
    if os.path.exists(TITLES_CACHE):
        try:
            cache = json.load(open(TITLES_CACHE, encoding="utf-8")) or {}
        except Exception:
            cache = {}
    if isinstance(cache, list):                 # 老格式：只有标题数组，没有 done 标记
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
        if len(batch) < 500:            # 不足一页 = 到尾巴了
            save(True)
            print("   列完了")
            break
        if limit and len(titles) >= limit:
            break
        if not new:                     # apfrom 没往前走，防死循环
            stall += 1
            if stall >= 2:
                save(True)
                break
        time.sleep(5.0)

    out = titles[:limit] if limit else titles
    return out


def fetch_batch(titles: list[str]) -> dict[str, str]:
    """一次取一批页面的 wikitext（顺带把重定向解开）。

    必须用 formatversion=2：v1 的 query.pages 是个「id → 页」的对象，
    直接 for 会遍历出 key 字符串，一路异常被吞掉 —— 表现是「30 条全部跳过、0 条失败」。
    """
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
        # 重定向页（例如「三月七」→「三月七•存护」）也存一份，前面挂一行别名，
        # 这样用哪个名字搜都搜得到。
        if t != tgt:
            raw = "【别名】%s\n\n%s" % (t, raw)
        out[t] = raw
    return out


# ── wikitext → 可读文本 ────────────────────────────────────────
_FILE_RE = re.compile(r"\[\[(?:File|文件|Image|图像|分类|Category):[^\[\]]*(?:\[\[[^\]]*\]\][^\[\]]*)*\]\]", re.I)
_TPL_DROP = ("面包屑", "多义词", "消歧义", "施工中", "欢迎", "提示", "需要帮助",
             "角色导航", "导航", "Navbox", "目录", "welcome", "stub", "wiki")


def _tpl(m: re.Match) -> str:
    """{{角色图鉴|名称=流萤|命途=毁灭}} → 名称：流萤 / 命途：毁灭"""
    body = m.group(0)[2:-2]
    parts = body.split("|")
    name = parts[0].strip()
    lines = []
    for p in parts[1:]:
        if "=" not in p:
            v = p.strip()
            if v:
                lines.append(v)
            continue
        k, v = p.split("=", 1)
        k, v = k.strip(), v.strip()
        if v:
            lines.append("%s：%s" % (k, v))
    if not lines:
        if any(x in name for x in _TPL_DROP):
            return ""
        return ""
    return "\n" + "\n".join(lines) + "\n"


def clean_wikitext(t: str) -> str:
    t = re.sub(r"(?s)<!--.*?-->", "", t)
    t = re.sub(r"(?is)<ref[^>/]*/>", "", t)
    t = re.sub(r"(?is)<ref[^>]*>.*?</ref>", lambda m: m.group(0)[m.group(0).find(">") + 1:-6], t)
    t = re.sub(r"(?is)</?(br|div|span|p|small|big|center|font|sup|sub|b|i|u|li|ul|ol|table|tr|td|th|"
               r"poem|blockquote|ruby|rt|rp|nowiki|noinclude|includeonly|onlyinclude|gallery|"
               r"references|section|dt|dd|dl|h1|h2|h3|h4|h5|h6)(\s[^>]*)?/?>", "\n", t)
    t = re.sub(r"(?is)<[^>]+>", "", t)
    t = _FILE_RE.sub("", t)
    t = re.sub(r"\[\[[^\[\]|]*\|([^\[\]]*)\]\]", r"\1", t)      # [[A|B]] → B
    t = re.sub(r"\[\[([^\[\]]*)\]\]", r"\1", t)                 # [[A]] → A
    t = re.sub(r"\[https?://\S+\s+([^\]]*)\]", r"\1", t)        # 外链留标题
    t = re.sub(r"\[https?://\S+\]", "", t)
    for _ in range(8):                                          # 模板可能嵌套
        new = re.sub(r"\{\{[^{}]*\}\}", _tpl, t)
        if new == t:
            break
        t = new
    t = t.replace("{{", "").replace("}}", "")
    # 表格：| 与 ! 开头的是单元格
    t = re.sub(r"(?m)^\s*[|!]\s*[-+]?\s*", "", t)
    t = re.sub(r"(?m)^\s*\{\|\s*$", "", t)
    t = re.sub(r"(?m)^\s*\|\}\s*$", "", t)
    # 标题 === xxx === → 【xxx】
    t = re.sub(r"(?m)^\s*={2,6}\s*(.*?)\s*={2,6}\s*$", r"【\1】", t)
    t = re.sub(r"'''''|'''|''", "", t)
    t = re.sub(r"__[A-Z]+__", "", t)
    t = re.sub(r"(?m)^[:;*#]+\s*", "", t)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    t = "\n".join(ln.strip() for ln in t.split("\n"))
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def safe(title: str) -> str:
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", title).strip()[:120]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只抓前 N 条（试跑用）")
    ap.add_argument("--refetch", action="store_true", help="已入库的也重抓")
    ap.add_argument("--relist", action="store_true", help="重新列条目（忽略缓存）")
    args = ap.parse_args()

    os.makedirs(os.path.dirname(hsr_corpus.DB), exist_ok=True)
    print("=== 1. 列条目 ===")
    titles = all_titles(args.limit, relist=args.relist)
    print("   共 %d 条" % len(titles))

    done = set()
    if os.path.exists(hsr_corpus.DB):
        import sqlite3
        con = sqlite3.connect(hsr_corpus.DB)
        done = {r[0] for r in con.execute("select name from docs where type='B站Wiki'")}
        con.close()
    todo = titles if args.refetch else [t for t in titles if t not in done]
    # 标题层先筛：不合格的页不必发请求（省站点额度，也省时间）
    _pre = len(todo)
    todo = [t for t in todo if _is_signal_page(t)]
    print("   已入库 %d 条，本次待抓 %d 条（标题层过滤掉 %d 条）"
          % (len(done), len(todo), _pre - len(todo)))

    print("=== 2. 抓正文 ===")
    ok = skip = fail = 0
    t0 = time.time()
    for i in range(0, len(todo), BATCH):
        chunk = todo[i:i + BATCH]
        # 站点限流是「短窗口突发额度」，被回 567 时不要丢批，退避后重试同一批
        pages = None
        for attempt in range(5):
            try:
                pages = fetch_batch(chunk)
                break
            except Exception as e:
                wait = 60 * (attempt + 1)
                print("   [批失败第 %d 次] %s → 退避 %d 秒后重试同一批"
                      % (attempt + 1, str(e)[:90], wait), flush=True)
                time.sleep(wait)
        if pages is None:
            print("   [批放弃] 连续 5 次失败，跳过这批 %d 条" % len(chunk), flush=True)
            fail += len(chunk)
            continue
        for t in chunk:
            raw = pages.get(t)
            if not raw:
                skip += 1          # 页面不存在或重定向丢失
                continue
            text = clean_wikitext(raw)
            # 只要剧情 / 世界观：数值养成字段剔掉，纯机制页整页不要
            text = filter_page(t, text)
            if not text:
                skip += 1
                continue
            p = "bwiki/%s.md" % safe(t)
            if hsr_corpus.store(p, text, name=t, type_="B站Wiki",
                                category="崩坏：星穹铁道WIKI",
                                total_lines=text.count("\n") + 1):
                ok += 1
            else:
                skip += 1
        n = i + len(chunk)
        el = time.time() - t0
        print("   %d/%d  入库 %d 跳过 %d 失败 %d  (%.0fs)"
              % (n, len(todo), ok, skip, fail, el), flush=True)
        time.sleep(SLEEP)

    print("=== 3. 完成 ===")
    print("   入库 %d / 跳过 %d / 失败 %d" % (ok, skip, fail))
    print("   本地库：%s" % hsr_corpus.stats())
    json.dump({"titles": len(titles), "ok": ok, "at": time.strftime("%F %T")},
              open(STATE, "w", encoding="utf-8"), ensure_ascii=False)


if __name__ == "__main__":
    main()
