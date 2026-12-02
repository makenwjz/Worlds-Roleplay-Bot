#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 genshin-story-data 的六类官方文本灌进 gi_corpus。

════ 为什么只导「地图文本」为主 ════
实测重叠分析（2026-11-08）：
  · 书籍 93 条 → 89 条同名已在库，且现有库更深（24 条）→ 增量只有 4 条
  · 角色 134 条 → 120 条同名，现有库平均更深（119 条）→ 增量是空条目
  · 武器 246 条 → 246 条全部同名，现有库更深（243 条）
  · 圣遗物 63 条 → 63 条全部同名
  · **地图文本 706 条 → 只有 38 条同名，668 条全新**  ← 这才是真增量

所以本脚本默认**只导地图文本 + 少量确实新增的书籍条目**，
其余类别默认跳过（可用 --all 强制覆盖导入）。

════ 为什么地图文本有价值 ════
它是游戏内可交互文本（公告板、实验日志、部族导览、遗迹刻文），
bwiki 基本不收录。这类文本常常藏着世界观细节和剧情伏笔，
对「灰眸」考据正好是补充。

用法：
  python tools/import_story_data.py --dry-run
  python tools/import_story_data.py
  python tools/import_story_data.py --all      # 强制六类全导
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import gi_corpus  # noqa: E402

DB = "/opt/qq-roleplay-bot/data/gi_corpus/gi_corpus.db"
SRC_DIR = "/tmp"

FILES = {
    "map_text":  ("地图文本", "genshin-story-data", False),
    "book":      ("书籍",     "genshin-story-data", True),
    "character": ("角色资料", "genshin-story-data", True),
    "weapon":    ("武器",     "genshin-story-data", True),
    "artifact":  ("圣遗物",   "genshin-story-data", True),
    "mission":   ("任务对白", "genshin-story-data", True),
}


def log(m: str) -> None:
    print("[%s] %s" % (time.strftime("%H:%M:%S"), m), flush=True)


def load(kind: str):
    p = os.path.join(SRC_DIR, "gsd_%s_filtered.json" % kind)
    if not os.path.exists(p):
        return None
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception as e:
        log("  %s 解析失败：%s" % (kind, str(e)[:60]))
        return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--all", action="store_true", help="六类全导（会覆盖同名条目）")
    ap.add_argument("--only", default="", help="只导某一类，如 map_text")
    a = ap.parse_args()

    con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    existing = {}
    for n, c in con.execute("select name, length(content) from docs"):
        n = (n or "").strip()
        if n and (n not in existing or c > existing[n]):
            existing[n] = c
    con.close()
    log("现有条目 %d 个" % len(existing))

    kinds = [a.only] if a.only else list(FILES)
    total_add = total_skip = total_drop = 0

    for kind in kinds:
        if kind not in FILES:
            log("未知类型 %s" % kind); continue
        cn, src, skip_same = FILES[kind]
        if skip_same and not a.all and not a.only:
            log("%s：默认跳过（同名率高，用 --all 强制导入）" % cn)
            continue
        data = load(kind)
        if not data:
            log("%s：源文件缺失或损坏" % cn)
            continue

        add = skip = drop = 0
        for x in data:
            name = (x.get("name") or "").strip()
            text = str(x.get("text") or "").strip()
            if not name or len(text) < 30:
                drop += 1
                continue
            # 同名已在库 → 默认跳过（现有库通常更深）
            if skip_same and name in existing and not a.all:
                skip += 1
                continue
            path = "story-data/%s/%s.md" % (kind, name.replace("/", "-")[:100])
            if a.dry_run:
                add += 1
                continue
            try:
                gi_corpus.store(path, text, name=name, type_=cn,
                                category=cn, total_lines=text.count("\n") + 1)
                add += 1
            except Exception as e:
                log("  入库失败 %s：%s" % (name[:20], str(e)[:50]))
                drop += 1

        log("%s：新增 %d / 跳过同名 %d / 丢弃 %d" % (cn, add, skip, drop))
        total_add += add; total_skip += skip; total_drop += drop

    log("=== 合计 新增 %d / 跳过 %d / 丢弃 %d ===" % (total_add, total_skip, total_drop))
    if not a.dry_run and total_add:
        log("库：%s" % (gi_corpus.stats(),))


if __name__ == "__main__":
    main()