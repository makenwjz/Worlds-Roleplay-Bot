# -*- coding: utf-8 -*-
"""build_gi_quest.py —— 原神「剧情任务」抽取（yatta/Project Amber 官方数据）。

为什么单独做：
    归档库里的 24,811 篇「对话」来自 DialogExcel/GTS，是按 talkId 切碎的台词，
    没有任务骨架。yatta 的 quest 给的是**任务级剧情**：
      storyList.{i}.info.title/description  = 剧情段名 + 剧情梗概
      storyList.{i}.story.{j}.title          = 任务步骤
      storyList.{i}.story.{j}.narratorData[].items[] = 实际对白（role + text）
    实测「捕风的异乡人」13 段、「为了没有眼泪的明天」15 段，单段最高 10,166 字符。

任务类型：aq 魔神任务(主线) / lq 传说任务 / wq 世界任务 / eq 活动任务 / iq 委托
可断点续跑；--limit N 只跑前 N 个（冒烟用）。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lore_lib as L  # noqa: E402

_orig_gai = socket.getaddrinfo
socket.getaddrinfo = lambda h, p, f=0, t=0, pr=0, fl=0: _orig_gai(h, p, socket.AF_INET, t, pr, fl)

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) lore-builder/2.0"}
API = "https://gi.yatta.moe/api/v2/chs"
CANON = "yatta-gi"

TYPE_CN = {"aq": "魔神任务（主线）", "lq": "传说任务", "wq": "世界任务",
           "eq": "活动任务", "iq": "委托任务"}


def http_json(url: str, tries: int = 3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            if i == tries - 1:
                print("     ! %s: %s" % (url[-50:], e), flush=True)
                return None
            time.sleep(1.2 * (i + 1))
    return None


def build_quest_text(info: dict, story_list: dict) -> str:
    """把任务的所有剧情段拼成一篇文档。"""
    title = (info.get("chapterTitle") or "").strip()
    qtype = TYPE_CN.get(info.get("type") or "", info.get("type") or "")
    lines = ["# %s" % title, "",
             "- 类别：原神剧情任务（官方数据）",
             "- 任务类型：%s" % qtype,
             "- 任务 id：%s　剧情段数：%s" % (info.get("id"), len(story_list)), ""]
    for k in sorted(story_list.keys(), key=lambda x: (len(str(x)), str(x))):
        act = story_list[k] or {}
        ainfo = act.get("info") or {}
        at = (ainfo.get("title") or "").strip()
        ad = (ainfo.get("description") or "").strip()
        if at:
            lines.append("## %s" % at)
        if ad:
            lines += [ad, ""]
        # 对白
        quotes = []
        steps = []
        for j in sorted((act.get("story") or {}).keys(),
                        key=lambda x: (len(str(x)), str(x))):
            st = (act.get("story") or {}).get(j) or {}
            if st.get("title"):
                steps.append(str(st["title"]).strip())
            if st.get("stepDescription"):
                steps.append(str(st["stepDescription"]).strip())
            nd = st.get("narratorData")
            if isinstance(nd, dict):
                nd = [nd]
            for blk in (nd or []):
                if not isinstance(blk, dict):
                    continue
                for it in (blk.get("items") or []):
                    if not isinstance(it, dict):
                        continue
                    role = (it.get("role") or "").strip()
                    text = (it.get("text") or "").strip()
                    if text:
                        quotes.append("**%s**：%s" % (role or "旁白", text))
        if quotes:
            lines.append("### 剧情对白")
            lines += quotes
            lines.append("")
        if steps:
            lines.append("### 任务步骤")
            lines += ["- %s" % s for s in steps if s]
            lines.append("")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--sleep", type=float, default=0.1)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    con = L.connect()
    d = http_json("%s/quest" % API)
    items = ((d or {}).get("data") or {}).get("items") or {}
    real = [(k, v) for k, v in items.items()
            if (v.get("chapterTitle") or "") and "$" not in (v.get("chapterTitle") or "")]
    real.sort(key=lambda kv: (len(str(kv[0])), str(kv[0])))
    if args.limit:
        real = real[: args.limit]
    print("有效任务 %d 个（总 %d），并发 %d" % (len(real), len(items), args.workers), flush=True)

    # 已入库的直接跳过，省得重跑
    done = {r[0] for r in con.execute("SELECT src_id FROM doc WHERE source='official-yatta'"
                                      " AND kind='quest'")}
    todo = [(k, v) for k, v in real if str(k) not in done]
    print("待抓取 %d 个（已有 %d）" % (len(todo), len(real) - len(todo)), flush=True)

    def fetch(kv):
        qid = kv[0]
        try:
            det = http_json("%s/quest/%s" % (API, qid), tries=2)
        except Exception:
            det = None
        time.sleep(args.sleep)
        return qid, kv[1], det

    made = skipped = 0
    t0 = time.time()
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        for i, (qid, meta, det) in enumerate(ex.map(fetch, todo), 1):
            data = (det or {}).get("data") or {}
            info = data.get("info") or {}
            sl = data.get("storyList") or {}
            if not info or not sl:
                skipped += 1
            else:
                text = build_quest_text(info, sl)
                n = L.add_doc(con, world="gi", kind="quest", source="official-yatta",
                              canon_version=CANON, src_id=str(qid),
                              path="gi/quest/%s" % qid,
                              title=(info.get("chapterTitle") or str(qid)).strip(),
                              text=text, min_chars=150,
                              entities=[(info.get("chapterTitle") or "").strip()])
                made += 1 if n else 0
            if i % 50 == 0:
                con.commit()
                print("   任务 %d/%d 入库 %d（%.0fs）" % (i, len(todo), made, time.time() - t0),
                      flush=True)
    con.commit()
    L.log(con, "gi-quest", "%d 个任务 → 入库 %d" % (len(real), made))
    print("完成：入库 %d，跳过 %d，用时 %.0fs" % (made, skipped, time.time() - t0))
    s = L.stats(con)
    print("库：docs=%s chunks=%s chars=%s" % (s["docs"], s["chunks"], s["chars"]))
    con.close()


if __name__ == "__main__":
    main()
