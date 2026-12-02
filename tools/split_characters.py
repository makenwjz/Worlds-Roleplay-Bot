#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把角色主条目拆分出独立的「设定条目」。

════ 问题 ════
bwiki 的角色页是一个 1.2 万字的大文本块，里面混着：
  名称/称号/种族/介绍（基础信息）
  角色详细（官方人设叙述）
  角色故事1~10（官方短篇，最有考据价值）
  神之眼（设定说明）
  命之座（设定说明）
  语音/突破材料/属性表（数值，灰眸不要）

灰眸检索命中「钟离」时，只会拿到整块 1.2 万字，然后按 max_chars 截断——
**往往截到的是属性表，而不是角色故事**。

════ 怎么做 ════
按行首的「字段名：」模式切分，把有价值的字段拆成独立条目：
  角色详细  → 「<角色>·角色详细」
  角色故事N → 「<角色>·角色故事N」
  神之眼    → 「<角色>·神之眼」
  命之座    → 「<角色>·命之座」

数值类字段（属性/材料/技能/语音）不拆，留在主条目里。

════ 为什么这么做 ════
拆开后：
  · 检索「钟离的神之眼」能直接命中那一段，而不是整块
  · 向量索引能对「角色故事」单独算 embedding，语义匹配更准
  · 不会被属性表稀释

用法：
  python tools/split_characters.py --dry-run
  python tools/split_characters.py --world gi
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
import time

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import gi_corpus, hsr_corpus, zzz_corpus  # noqa: E402

CORPORA = {
    "gi": (gi_corpus, "/opt/qq-roleplay-bot/data/gi_corpus/gi_corpus.db",
           ["原神WIKI"]),
    "hsr": (hsr_corpus, "/opt/qq-roleplay-bot/data/hsr_corpus/hsr_corpus.db",
            ["崩坏：星穹铁道WIKI", "崩铁WIKI"]),
    "zzz": (zzz_corpus, "/opt/qq-roleplay-bot/data/zzz_corpus/zzz_corpus.db",
            ["代理人档案"]),
}

# 要拆出来的字段（叙事向）
KEEP_FIELDS = ("角色详细", "角色定位", "神之眼", "命之座",
               "神之眼描述", "命之座描述", "卷首语")
# 角色故事N 单独处理
STORY_RE = re.compile(r"^(角色故事)(\d+)\s*[：:]")

def log(m: str) -> None:
    print("[%s] %s" % (time.strftime("%H:%M:%S"), m), flush=True)


def split_blocks(text: str) -> list[tuple[str, str]]:
    """按「字段名：」切块。返回 [(字段名, 正文)]。"""
    blocks = []
    cur_name, cur_buf = None, []

    for line in text.split("\n"):
        s = line.rstrip()
        m = STORY_RE.match(s.strip())
        if m:
            if cur_name is not None:
                blocks.append((cur_name, "\n".join(cur_buf).strip()))
            cur_name = "角色故事%s" % m.group(2)
            cur_buf = [s.split("：", 1)[-1].split(":", 1)[-1]]
            continue
        m2 = re.match(r"^([\u4e00-\u9fff]{2,8})\s*[：:]", s.strip())
        if m2:
            fname = m2.group(1)
            # 任何字段都是分界；只有 KEEP_FIELDS 里的才产出条目
            if cur_name is not None:
                blocks.append((cur_name, "\n".join(cur_buf).strip()))
            if fname in KEEP_FIELDS:
                cur_name = fname
                cur_buf = [s.split("：", 1)[-1].split(":", 1)[-1]]
            else:
                cur_name = None
                cur_buf = []
            continue
        if cur_name is not None:
            cur_buf.append(s)

    if cur_name is not None:
        blocks.append((cur_name, "\n".join(cur_buf).strip()))
    out = []
    for n, b in blocks:
        if not b:
            continue
        if len(re.sub(r"\s", "", b)) < 40:
            continue
        # 单块上限 3500 字：超过说明切分没断开，截断并标记
        if len(b) > 3500:
            b = b[:3500] + "\n…（后略）"
        out.append((n, b))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--world", default="gi", choices=sorted(CORPORA))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()

    corpus, db, cats = CORPORA[a.world]

    con = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    ph = ",".join("?" * len(cats))
    rows = con.execute(
        f"select name, content, category from docs "
        f"where category in ({ph}) and length(content)>3000 "
        f"order by length(content) desc", cats).fetchall()
    con.close()
    if a.limit:
        rows = rows[:a.limit]

    log("%s：候选 %d 个角色主条目" % (a.world, len(rows)))

    total_new = total_skip = 0
    for name, content, category in rows:
        blocks = split_blocks(content or "")
        if not blocks:
            continue
        for field, body in blocks:
            # 只拆叙事向字段
            if not (field.startswith("角色故事") or field in KEEP_FIELDS):
                continue
            new_name = "%s·%s" % (name, field)
            path = "split/%s/%s.md" % (a.world, new_name.replace("/", "-")[:110])
            if a.dry_run:
                total_new += 1
                continue
            try:
                if corpus.store(path, body, name=new_name, type_="角色设定",
                                category=category, total_lines=body.count("\n") + 1):
                    total_new += 1
                else:
                    total_skip += 1
            except Exception as e:
                log("  失败 %s：%s" % (new_name[:30], str(e)[:40]))
                total_skip += 1

    log("=== 新增 %d / 跳过 %d ===" % (total_new, total_skip))
    if not a.dry_run and total_new:
        log("库：%s" % (corpus.stats(),))


if __name__ == "__main__":
    main()