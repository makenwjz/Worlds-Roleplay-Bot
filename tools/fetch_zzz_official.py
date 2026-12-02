# -*- coding: utf-8 -*-
"""抓取米游社绝区零官方内容 → data/zzz_corpus/zzz_corpus.db

════════ 为什么用这个源而不是 B站Wiki ════════
实测（2026-10-25）：
  · bwiki（wiki.biligame.com/zzz）**持续 567 限流**，5 次重试 + 等 3 分钟仍封，
    按 IP 限流的，不适合作为主数据源
  · 米游社官方 API 完全可用、无限制流、且有**最新 3.3 版本**内容（2026-10-24 发布）

════════ 官方 API 实测结构 ════════
  base = https://api-takumi-static.mihoyo.com/content_v2_user/app/706fd13a87294881
  getContentList?iChanId=<ch>&iPageSize=200&iPage=<n>&sLangKey=zh-cn
    → data.list[]，每条含：
       sTitle     标题
       sIntro     导语（一句话）
       sContent   **正文 HTML**  ← 核心
       sExt       JSON（banner 图等）
       iInfoId    内容 id
       dtCreateTime  发布时间
       sCategoryName / sTagName

各通道实测容量（iTotal）：
  ch=271  22 条   阵营/势力介绍（怪啖屋、云岿山、反舌鸟、对空六课…）
  ch=272  65 条   代理人（角色）列表
  ch=273  1650 条 代理人档案 / 强敌侦察档案 / 版本角色头像
  ch=274  4 条    玩法介绍
  ch=275  3 条    新艾利都入住指南（城市/空洞/邦布）
  ch=278  1161 条 活动介绍 / 代理人档案
  ch=279  477 条  版本更新公告 / 剧情章节
  ch=280  12 条   网页活动

════════ 正文清洗 ════════
sContent 是 HTML（<p style="white-space: pre-wrap;">…</p>）。只去标签、
保留换行，不用通用 HTML 解析器（这类内容结构极简单，正则足够且更快）。
"""
from __future__ import annotations

import argparse
import html as html_mod
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, "/opt/qq-roleplay-bot")

from core import zzz_corpus   # noqa: E402

BASE = "https://api-takumi-static.mihoyo.com/content_v2_user/app/706fd13a87294881"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
DIR = "/opt/qq-roleplay-bot/data/zzz_corpus"
STATE = os.path.join(DIR, ".fetch_official_state.json")

# 通道 → (分类标签, 优先级)
# 优先级数字越小越重要；抓取时按优先级顺序
CHANNELS = {
    271: ("阵营势力", 1),
    272: ("代理人", 1),
    275: ("新手指南", 1),
    273: ("代理人档案", 1),
    279: ("版本公告", 2),
    278: ("活动介绍", 2),
    274: ("玩法介绍", 3),
    280: ("网页活动", 3),
}

PAGE_SIZE = 200
SLEEP = 1.2


def _get(url: str, retry: int = 4) -> dict | None:
    for i in range(retry):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            if i == retry - 1:
                print("    请求失败：%s" % str(e)[:80], flush=True)
                return None
            time.sleep(2.0 * (i + 1))
    return None


def html_to_text(s: str) -> str:
    """把 sContent 的简单 HTML 转成纯文本。

    只处理这种结构：<p …>内容</p>、<br>、若干 &nbsp; 等实体。
    不引入 BeautifulSoup（没必要，且这机器上不一定有）。
    """
    if not s:
        return ""
    t = s
    # 段落/换行 → 换行
    t = re.sub(r"(?i)<\s*br\s*/?\s*>", "\n", t)
    t = re.sub(r"(?i)</\s*p\s*>", "\n", t)
    t = re.sub(r"(?i)<\s*p[^>]*>", "", t)
    t = re.sub(r"(?i)</\s*div\s*>", "\n", t)
    t = re.sub(r"(?i)<\s*div[^>]*>", "", t)
    # 图片：保留一个标记（正文里常有图，标出来让模型知道这里有图）
    t = re.sub(r"(?i)<\s*img[^>]*>", "[图]", t)
    # 其余标签全部去掉
    t = re.sub(r"<[^>]+>", "", t)
    # 实体
    t = html_mod.unescape(t)
    t = t.replace("\u00a0", " ")
    # 压缩空行
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def list_channel(ch: int, max_pages: int = 20) -> list[dict]:
    """列出一个通道的全部条目（分页）。"""
    out: list[dict] = []
    page = 1
    while page <= max_pages:
        url = "%s/getContentList?%s" % (BASE, urllib.parse.urlencode({
            "iChanId": str(ch), "iPageSize": str(PAGE_SIZE),
            "iPage": str(page), "sLangKey": "zh-cn",
        }))
        d = _get(url)
        if not d:
            break
        data = d.get("data") or {}
        lst = data.get("list") or []
        if not lst:
            break
        out.extend(lst)
        total = int(data.get("iTotal") or 0)
        print("    ch=%s 第 %d 页：+%d（累计 %d / 总 %s）"
              % (ch, page, len(lst), len(out), total or "?"), flush=True)
        if total and len(out) >= total:
            break
        if len(lst) < PAGE_SIZE:
            break
        page += 1
        time.sleep(SLEEP)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--channels", default="", help="逗号分隔，默认全部")
    ap.add_argument("--limit", type=int, default=0, help="每个通道最多处理 N 条")
    args = ap.parse_args()

    os.makedirs(DIR, exist_ok=True)
    chans = ([int(x) for x in args.channels.split(",") if x.strip()]
             if args.channels else sorted(CHANNELS, key=lambda c: CHANNELS[c][1]))

    print("=== 1. 列条目 ===")
    all_items: dict[int, list] = {}
    for ch in chans:
        tag = CHANNELS.get(ch, ("其他", 9))[0]
        print("  [%s] ch=%s" % (tag, ch))
        items = list_channel(ch)
        all_items[ch] = items
        print("    → %d 条" % len(items), flush=True)
        time.sleep(SLEEP)

    print("=== 2. 入库 ===")
    ok = skip = 0
    t0 = time.time()
    for ch, items in all_items.items():
        tag = CHANNELS.get(ch, ("其他", 9))[0]
        todo = items[:args.limit] if args.limit else items
        for it in todo:
            title = (it.get("sTitle") or "").strip()
            if not title:
                skip += 1
                continue
            body = html_to_text(it.get("sContent") or "")
            intro = (it.get("sIntro") or "").strip()
            # 正文太短就把导语拼进去（有些公告正文只有图）
            if len(body) < 30 and intro:
                body = intro + ("\n\n" + body if body else "")
            if len(body) < 20:
                skip += 1
                continue
            iid = it.get("iInfoId") or ""
            safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", title).strip()[:110]
            path = "official/zzz/%s/%s.md" % (tag, safe)
            if zzz_corpus.read(path):
                skip += 1
                continue
            # 正文前加一行来源与标题，便于检索时标题也参与匹配
            content = "%s\n\n%s" % (title, body)
            if zzz_corpus.store(path, content, name=title, type_="官方数据",
                                category=tag, path_hash=str(iid),
                                total_lines=content.count("\n") + 1):
                ok += 1
            else:
                skip += 1
        print("  [%s] 完成：入库 %d 跳过 %d（累计 %.0fs）"
              % (tag, ok, skip, time.time() - t0), flush=True)

    print("=== 3. 完成 ===")
    print("   入库 %d / 跳过 %d" % (ok, skip))
    print("   本地库：%s" % zzz_corpus.stats())
    json.dump({"ok": ok, "skip": skip, "at": time.strftime("%F %T")},
              open(STATE, "w", encoding="utf-8"), ensure_ascii=False)


if __name__ == "__main__":
    main()
