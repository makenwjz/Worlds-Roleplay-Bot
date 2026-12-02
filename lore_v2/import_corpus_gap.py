#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""import_corpus_gap.py —— 把 gi_corpus 里 lore_v2 缺失的高价值内容导入 lore_v2。

背景（2026-10-25 实测）：
  lore_v2.db 的 48430 篇 gi 文档全部来自两个源：
    · 归档官方库  data/archive/.../gi_corpus.official-710-...db  → official-excel
    · 线上 wiki    gi_corpus.db 的 bwiki / 日月全事                 → wiki-bwiki / wiki-riyue
  但 data/gi_corpus/gi_corpus.db 里还有两个源**从未进过 lore_v2**：
    · ingame_zh  5801 篇（游戏内文本：任务对白/书籍/阅读物/教程/地理志/灰眸通讯…）
    · miyoushe   5165 篇（米游社：任务剧情整理/地图文本/角色/组织…）
  实测 29/30 抽样任务在 lore_v2 里完全缺失 —— 这是 7.1「空月之歌」主线对白
  与「至冬」地区文本缺失的直接原因。

筛选标准（写在 FILTER 里，可审）：
  1. 只取 source ∈ {ingame_zh, miyoushe, 日月全事, 萌娘百科类 doc_*}；
  2. basename 已在 lore_v2（world=gi）里出现的 → 跳过（幂等 + 去重）；
  3. 正文字数 >= MINC[type]（按类型定阈值，见 TYPE_MAP）；
  4. 剔除纯装饰性条目（洞天/装扮/食物/幻想真境剧诗）：家园摆设与食物描述，
     实测 2263 篇 / 99 万字，对「剧情·世界观」检索是噪声。

写入策略（对齐 lore_lib 既有约定）：
  · world=gi；path = "gi/" + 原始 path（如 gi/ingame_zh/02-任务/...），
    doc.path 有 UNIQUE 约束 → 重复执行不会产生重复数据；
  · source 用 official-excel / official-curated / wiki-riyue / wiki-moegirl：
    这些值都在 core/lore_v2.py 的 _OFFICIAL 白名单里（或 wiki 前缀），
    检索时能被正确判为「官方」并优先注入 —— 不用改线上代码、不用重启服务；
  · 正文前加 build_gi.py 同款的 markdown 抬头（类别/来源/快照），
    之后交给 lore_lib.add_doc() 统一切片、写 chunk_fts、写 entity；
  · 每 BATCH 篇 commit 一次，可断点续跑。

用法：
  python import_corpus_gap.py --dry-run          # 只统计，不写库
  python import_corpus_gap.py --limit 50         # 小样本试跑
  python import_corpus_gap.py                    # 全量
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lore_lib as L  # noqa: E402

GI_DB = "/opt/qq-roleplay-bot/data/gi_corpus/gi_corpus.db"

SNAPSHOT = "ingame-snapshot-20261016"   # gi_corpus 实际抓取区间 2026-09-28 ~ 2026-10-16

# (source, type) -> (kind, lore_v2 source, 最低正文字数)
# 最低字数按「这类条目的典型信息量」定，太短的（成就一句话/教程两行）不单独成篇，
# 它们已经在归档库里有对应条目。
TYPE_MAP = {
    ("ingame_zh", "任务"):      ("dialogue",    "official-excel",   120),
    ("ingame_zh", "日常委托"):  ("dialogue",    "official-excel",   120),
    ("ingame_zh", "灰眸通讯"):  ("dialogue",    "official-excel",   60),
    ("ingame_zh", "书籍"):      ("book",        "official-excel",   80),
    ("ingame_zh", "阅读物"):    ("book",        "official-excel",   80),
    ("ingame_zh", "教程"):      ("loading",     "official-excel",   80),
    ("ingame_zh", "地理志"):    ("lore",        "official-excel",   40),
    ("ingame_zh", "敌人"):      ("lore",        "official-excel",   60),
    ("ingame_zh", "过场提示"):  ("subtitle",    "official-excel",   40),
    ("ingame_zh", "成就"):      ("achievement", "official-excel",   90),
    ("ingame_zh", "武器"):      ("weapon",      "official-excel",   60),
    ("ingame_zh", "圣遗物"):    ("relic",       "official-excel",   60),
    ("ingame_zh", "角色"):      ("character",   "official-excel",   120),
    ("ingame_zh", "向导笔记"):  ("lore",        "official-excel",   60),

    ("miyoushe", "任务"):       ("dialogue",    "official-curated", 120),
    ("miyoushe", "地图文本"):   ("subtitle",    "official-curated", 60),
    ("miyoushe", "角色"):       ("character",   "official-curated", 120),
    ("miyoushe", "组织"):       ("faction",     "official-curated", 80),
    ("miyoushe", "冒险家协会"): ("faction",     "official-curated", 80),
    ("miyoushe", "秘境"):       ("place",       "official-curated", 60),
    ("miyoushe", "敌人"):       ("lore",        "official-curated", 60),
    ("miyoushe", "动物"):       ("lore",        "official-curated", 60),
    ("miyoushe", "书籍"):       ("book",        "official-curated", 80),
    ("miyoushe", "背包"):       ("lore",        "official-curated", 100),

    ("日月全事", "日月全事·网页版"):        ("wiki", "wiki-riyue",    80),
    ("日月全事", "日月全事·至冬史略一(Rev.1)"): ("wiki", "wiki-riyue",   80),
    ("doc_ce44b554e3e7", "萌娘百科"):       ("wiki", "wiki-moegirl",  200),
    ("doc_4228547b0046", "萌娘百科"):       ("wiki", "wiki-moegirl",  200),
    ("doc_095708a6f1ee", "B站Wiki"):        ("wiki", "wiki-bwiki",    200),
}
DEFAULT_MAP = ("lore", "official-curated", 150)

# 明确不导入：家园摆设 / 装扮 / 食物 / 幻想真境剧诗（纯装饰，非剧情世界观）
SKIP_TYPES = {"洞天", "装扮", "食物", "幻想真境剧诗"}

TYPE_CN = {
    "任务": "任务剧情", "日常委托": "每日委托", "灰眸通讯": "灰眸通讯",
    "书籍": "书籍", "阅读物": "阅读物", "教程": "教程", "地理志": "地理志",
    "敌人": "敌人", "过场提示": "过场提示", "成就": "成就", "武器": "武器",
    "圣遗物": "圣遗物", "角色": "角色", "向导笔记": "向导笔记",
    "地图文本": "地图文本", "组织": "组织", "冒险家协会": "冒险家协会",
    "秘境": "秘境", "动物": "动物", "背包": "道具",
    "日月全事·网页版": "日月全事考据", "日月全事·至冬史略一(Rev.1)": "日月全事考据",
    "萌娘百科": "萌娘百科", "B站Wiki": "B站Wiki",
}

MULTI_PART = re.compile(r"[·・\-\u2014/]")


def base_name(p: str) -> str:
    b = (p or "").rsplit("/", 1)[-1]
    return b[:-3] if b.endswith(".md") else b


def entities_for(name: str, typ: str) -> list[str]:
    """实体表用：整名 + 按分隔符拆出的子名（每个 >=2 字）。

    match_entities() 是拿问句去 `name in 问句` 匹配的，所以：
      · 「白夜似梦初醒」这种完整词必须原样进表；
      · 「空月之歌-第十幕-虚空劫灰往世书」拆开后，子名也能被问句命中。
    """
    out = []
    n = (name or "").strip()
    if n:
        out.append(n)
    for seg in MULTI_PART.split(n):
        seg = seg.strip()
        if len(seg) >= 2 and seg not in out:
            out.append(seg)
    return out[:8]


def build_header(name, typ, src, path, extra=""):
    lines = ["# %s" % (name or path), "",
             "- 类别：原神%s（游戏内文本快照）" % TYPE_CN.get(typ, typ or "文本"),
             "- 数据源：%s / %s" % (src, path),
             "- 快照：%s" % SNAPSHOT]
    if extra:
        lines.append("- 备注：%s" % extra)
    lines.append("")
    return "\n".join(lines)


def iter_candidates(con_src, lv_base, minc_override=None):
    """按 (source,type) 稳定顺序产出候选，便于断点续跑与日志定位。"""
    rows = con_src.execute(
        "SELECT source, type, path, name, content FROM docs"
        " ORDER BY source, type, path").fetchall()
    skipped = {"dup": 0, "short": 0, "skiptype": 0, "nomap": 0}
    for src, typ, path, name, content in rows:
        typ = typ or ""
        if typ in SKIP_TYPES:
            skipped["skiptype"] += 1
            continue
        kind, lv_src, minc = TYPE_MAP.get((src, typ), DEFAULT_MAP)
        if minc_override is not None:
            minc = minc_override
        if base_name(path) in lv_base:
            skipped["dup"] += 1
            continue
        body = (content or "").strip()
        if len(body) < minc:
            skipped["short"] += 1
            continue
        yield src, typ, path, name, body, kind, lv_src, minc
    print("  过滤统计:", skipped, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--batch", type=int, default=200)
    ap.add_argument("--minc", type=int, default=None)
    args = ap.parse_args()

    if not os.path.exists(GI_DB):
        print("源库不存在: %s" % GI_DB)
        return 2
    con = L.connect()
    src_con = sqlite3.connect("file:%s?mode=ro" % GI_DB, uri=True)

    lv_base = set()
    for (p,) in con.execute("select path from doc where world='gi'"):
        lv_base.add(base_name(p))
    print("lore_v2 gi 现有唯一 basename: %d" % len(lv_base), flush=True)

    t0 = time.time()
    made = 0
    created_docs = 0
    created_chunks = 0
    n = 0
    before_chunks = con.execute("SELECT COUNT(*) FROM chunk").fetchone()[0]

    for (src, typ, path, name, body, kind, lv_src, minc) in iter_candidates(src_con, lv_base, args.minc):
        n += 1
        if args.limit and n > args.limit:
            break
        out_path = "gi/" + path
        head = build_header(name, typ, src, path)
        ents = entities_for(name, typ)
        if args.dry_run:
            if n <= 20 or n % 500 == 0:
                print("  [dry] %-11s %-12s %-6s %-14s %6d字 %s" % (
                    src, typ, kind, lv_src, len(body), path[:60]), flush=True)
            made += 1
            continue
        try:
            did = L.add_doc(con, world="gi", kind=kind, source=lv_src,
                            canon_version=SNAPSHOT, src_id=path, path=out_path,
                            title=(name or base_name(path))[:300],
                            text=head + body, min_chars=minc, entities=ents)
        except Exception as e:
            print("  ! 失败 %s: %s" % (path, e), flush=True)
            con.rollback()
            continue
        if did:
            made += 1
            created_docs += 1
        if n % args.batch == 0:
            con.commit()
            print("  进度 %d（%s/%s）入库 %d，用时 %.0fs" % (
                n, src, typ, made, time.time() - t0), flush=True)

    if not args.dry_run:
        con.commit()
        after_chunks = con.execute("SELECT COUNT(*) FROM chunk").fetchone()[0]
        created_chunks = after_chunks - before_chunks
        L.log(con, "gi-corpus-gap",
              "扫描 %d，新增 doc %d，新增 chunk %d" % (n, created_docs, created_chunks))
        con.commit()
        print("\n== 完成 ==")
        print("  扫描候选: %d" % n)
        print("  新增 doc: %d" % created_docs)
        print("  新增 chunk: %d" % created_chunks)
        print("  用时: %.0fs" % (time.time() - t0))
        s = L.stats(con)
        print("  库现状: docs=%s chunks=%s chars=%s" % (s["docs"], s["chunks"], s["chars"]))
        for row in con.execute("select world, kind, count(*), sum(chars) from doc"
                               " group by world,kind order by 1,3 desc"):
            print("    %-4s %-12s %6d 篇 %10d 字" % row)
    else:
        print("\n== DRY RUN == 候选 %d 篇（未写库）" % made)

    con.close()
    src_con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
