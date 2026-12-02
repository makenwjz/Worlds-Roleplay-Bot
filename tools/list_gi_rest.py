# -*- coding: utf-8 -*-
"""把原神站剩下的条目一次性列完。

背景：原神站主命名空间里 **98% 是 `Data:Map/point/*`** 结构化地图数据，而且它们
按字节序排在所有中文标题**前面**（'D'=0x44 < 「=0xE3）。原来的列条方式是老老实实
一个个翻页，于是在这坨数据里爬了半个多小时还没出来。

办法：直接从「（U+300C，0xE3 0x80 0x8C）开始列 —— 一次跳过整个 Data: 段，
中文标题（含以《》「」开头的书名、活动名）全都在这之后。
"""
from __future__ import annotations

import json
import sys
import time

sys.path.insert(0, "/opt/qq-roleplay-bot")
sys.path.insert(0, "/opt/qq-roleplay-bot/tools")
import fetch_bwiki as fb  # noqa: E402

CACHE = "/opt/qq-roleplay-bot/data/gi_corpus/.titles_ys.json"
START = "「"
fb.API = "https://wiki.biligame.com/ys/api.php"


def main():
    cache = json.load(open(CACHE, encoding="utf-8"))
    titles = list(cache.get("titles") or [])
    seen = set(titles)
    print("现有标题 %d 条，从 %r 开始补列" % (len(titles), START), flush=True)

    cur, got, stall, prev = START, 0, 0, ""
    while True:
        p = {"action": "query", "list": "allpages", "apnamespace": "0",
             "aplimit": "500", "format": "json", "apfrom": cur}
        try:
            d = fb.api(p, retry=2, backoff=20.0)
        except Exception as e:
            print("  [中断] %s" % str(e)[:90], flush=True)
            break
        batch = [x["title"] for x in d["query"]["allpages"]]
        new = [t for t in batch if t not in seen]
        for t in new:
            seen.add(t)
            titles.append(t)
        got += len(new)
        prev, cur = cur, (batch[-1] if batch else cur)
        cache["titles"] = titles
        cache["from"] = cur
        cache["done"] = len(batch) < 500
        json.dump(cache, open(CACHE, "w", encoding="utf-8"), ensure_ascii=False)
        print("  本批 %d 条（新增 %d）→ 累计 %d，游标 %r"
              % (len(batch), len(new), len(titles), cur[:24]), flush=True)
        if len(batch) < 500:
            print("  列完了", flush=True)
            break
        # 判「卡住」要看游标有没有前进，不能看有没有新标题 ——
        # 重复标题完全正常（这批本来就在缓存里覆盖着），第一版就是因此提前收工的。
        if cur == prev:
            stall += 1
            if stall >= 2:
                print("  游标不前进，收工", flush=True)
                break
        time.sleep(3.0)
    print("补列完成：新增 %d 条，标题总数 %d" % (got, len(titles)))


if __name__ == "__main__":
    main()
