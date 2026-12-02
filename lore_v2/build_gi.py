# -*- coding: utf-8 -*-
"""build_gi.py —— 原神（灰眸）剧情 + 世界观数据库构建。

数据源：
  A. 归档官方库（2026-09-28 停用的成品，59,458 篇 / 1,540 万字）
     data/archive/20260928-1951/legacy/gi_corpus.official-710-20260926090645.db
     含：对话24,811 / NPC12,111 / 材料10,506 / 圣遗物4,352 / 文档1,861 / 成就1,855
         书籍1,643 / 教程1,004 / 章节429 / 武器271 / 字幕267 / 角色165
  B. 线上 wiki 库（考据层，降权）
     data/gi_corpus/gi_corpus.db   B站Wiki 8,644 + 日月全事 358
  C. 可选：7.1.0 官方 Excel + Medium TextMap（角色故事/语音 99.9% 可解）——
     归档库的"角色"(165篇, 均 6,722 字)已覆盖，默认不重复抽取。

纯本地导入，不发网络请求。可断点续跑（path 已存在即跳过）。
用法：python build_gi.py
"""
from __future__ import annotations

import os
import re
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lore_lib as L  # noqa: E402

ARCHIVE = ("/opt/qq-roleplay-bot/data/archive/20260928-1951/legacy/"
           "gi_corpus.official-710-20260926090645.db")
LIVE = "/opt/qq-roleplay-bot/data/gi_corpus/gi_corpus.db"

# 归档库的中文 type → (kind, source, 原始正文最低字数)
# 阈值定在「原始正文」上（不含我生成的头），理由：归档库里 NPC 12,111 篇全部
# <100 字、教程 1,004 篇同类，内容只有「名字 + ID」，对「剧情/世界观」零信息量，
# 留着只会在检索时返回空壳。有真实描述的（材料/圣遗物/武器…）全部保留。
TYPE_MAP = {
    "对话":   ("dialogue",    "official-excel", 60),
    "角色":   ("character",   "official-excel", 200),
    "书籍":   ("book",        "official-excel", 150),
    "字幕":   ("subtitle",    "official-excel", 80),
    "章节":   ("chapter",     "official-excel", 60),
    "文档":   ("document",    "official-excel", 60),
    "成就":   ("achievement", "official-excel", 70),
    "武器":   ("weapon",      "official-excel", 100),
    "圣遗物": ("relic",       "official-excel", 90),
    "材料":   ("lore",        "official-excel", 110),
    "NPC":    ("npc",         "official-excel", 90),
    "教程":   ("loading",     "official-excel", 80),
    "Bwiki":  ("wiki",        "wiki-bwiki",     200),
    "萌娘百科": ("wiki",      "wiki-moegirl",   200),
}

LIVE_MAP = {
    "B站Wiki":              ("wiki", "wiki-bwiki"),
    "日月全事·网页版":        ("wiki", "wiki-riyue"),
    "日月全事·至冬史略一(Rev.1)": ("wiki", "wiki-riyue"),
}

_VER = re.compile(r"版本[：:]\s*原神\s*([0-9][0-9.]*)")


def guess_version(text: str, fallback: str = "") -> str:
    m = _VER.search(text[:400] if text else "")
    return m.group(1) if m else fallback


def import_archive(con) -> tuple:
    if not os.path.exists(ARCHIVE):
        print("  归档库不存在，跳过")
        return 0, 0
    src = sqlite3.connect("file:%s?mode=ro" % ARCHIVE, uri=True)
    total = src.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
    made = skipped = 0
    t0 = time.time()
    for i, (path, name, typ, content) in enumerate(
            src.execute("SELECT path,name,type,content FROM docs"), 1):
        kind, source, minc = TYPE_MAP.get(typ or "", ("lore", "official-excel", 60))
        if not content or len(content) < minc:
            skipped += 1
            continue
        wiki = kind == "wiki"
        out_path = ("gi/wiki/%s" % path) if wiki else ("gi/archive/%s" % path)
        head = "# %s\n\n- 类别：原神%s\n- 来源：%s\n\n" % (
            name or path, ("考据" if wiki else "官方数据"), typ or "")
        n = L.add_doc(con, world="gi", kind=kind, source=source,
                      canon_version=guess_version(content, "7.1.0/6.7.0"),
                      src_id=path, path=out_path, title=name or path,
                      text=head + content, min_chars=minc,
                      entities=[name] if name else [])
        made += 1 if n else 0
        if i % 2000 == 0:
            con.commit()
            print("   归档 %d/%d 入库 %d（%.0fs）" % (i, total, made, time.time() - t0), flush=True)
    con.commit()
    src.close()
    return made, skipped


def import_live_wiki(con) -> int:
    if not os.path.exists(LIVE):
        print("  线上库不存在，跳过")
        return 0
    src = sqlite3.connect("file:%s?mode=ro" % LIVE, uri=True)
    total = src.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
    made = 0
    t0 = time.time()
    for i, (path, name, typ, content) in enumerate(
            src.execute("SELECT path,name,type,content FROM docs"), 1):
        kind, source = LIVE_MAP.get(typ or "", ("wiki", "wiki-bwiki"))
        if not content or len(content) < 200:
            continue
        head = "# %s\n\n- 类别：原神考据（社区 wiki，非官方）\n- 原分类：%s\n\n" % (name or path, typ or "")
        n = L.add_doc(con, world="gi", kind=kind, source=source, canon_version="",
                      src_id=path, path="gi/wiki/%s" % path, title=name or path,
                      text=head + content, min_chars=80, entities=[name] if name else [])
        made += 1 if n else 0
        if i % 2000 == 0:
            con.commit()
            print("   线上wiki %d/%d 入库 %d（%.0fs）" % (i, total, made, time.time() - t0), flush=True)
    con.commit()
    src.close()
    return made


def main() -> None:
    con = L.connect()
    t0 = time.time()
    print("== 导入归档官方库 ==", flush=True)
    a, sk = import_archive(con)
    L.log(con, "gi-archive", "入库 %d，跳过 %d" % (a, sk))
    print("   归档入库 %d，跳过 %d" % (a, sk), flush=True)

    print("== 导入线上 wiki 考据层 ==", flush=True)
    b = import_live_wiki(con)
    L.log(con, "gi-wiki", "入库 %d" % b)
    print("   wiki 入库 %d" % b, flush=True)

    con.commit()
    s = L.stats(con)
    print("\n=== 原神累计 ===")
    print("docs=%s chunks=%s chars=%s" % (s["docs"], s["chunks"], s["chars"]))
    for row in s["by_kind"]:
        if row[0] == "gi":
            print("   %-4s %-12s %6d 篇 %10d 字" % row)
    print("用时 %.0fs" % (time.time() - t0))
    con.close()


if __name__ == "__main__":
    main()
