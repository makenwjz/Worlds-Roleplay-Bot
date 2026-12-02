# -*- coding: utf-8 -*-
"""对已经入库的文档统一跑一遍「只要剧情/世界观」过滤（不用重新抓）。

用法：
  python tools/apply_lore_filter.py            # 默认崩铁库
  python tools/apply_lore_filter.py gi         # 原神库
  python tools/apply_lore_filter.py gi --dry   # 只看会怎么变，不动库
  python tools/apply_lore_filter.py gi --all   # 连「日月全事」一起清（危险，默认不动）

- 判为机制/资讯页 → 从库里删掉
- 保留但字段被收紧 → 就地更新正文（同时重建 FTS 行）

**默认只清 `bwiki/` 前缀的抓取页。** 这套规则是为 B站Wiki 的「键：值 + 数值表」
行式文本写的，对《日月全事》（网页版 + 本地 PDF 定稿）那种成篇手写正文是误伤：
2026-09-28 全库跑过一次，整篇删掉了《第一幕 岩龙时代【待发现】》《（一）降妖除魔》，
并把《结语二 未竟苍星的哲学（5／6）》从 5281 字缩到 662 字。
后来用 tools/repair_book_layer.py 从本地源修回。别再对书籍层跑它。
"""
from __future__ import annotations

import os
import sqlite3
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
sys.path.insert(0, "/opt/qq-roleplay-bot/tools")
from core import gi_corpus, hsr_corpus  # noqa: E402
from lore_filter import filter_page  # noqa: E402

WHICH = "sr"
for a in sys.argv[1:]:
    if a in ("gi", "sr"):
        WHICH = a
DB = gi_corpus.DB if WHICH == "gi" else hsr_corpus.DB
DRY = "--dry" in sys.argv
ALL = "--all" in sys.argv
GUARD = ("bwiki/",)      # 只清抓取页，书籍层（日月全事/）默认不碰


def main():
    con = sqlite3.connect(DB, timeout=30)
    rows = list(con.execute("select path, name, content from docs"))
    if not ALL:
        rows = [r for r in rows if r[0].startswith(GUARD)]
    kept = trimmed = dropped = 0
    for path, name, content in rows:
        new = filter_page(name, content)
        if new is None:
            dropped += 1
            if not DRY:
                con.execute("delete from docs where path=?", (path,))
                con.execute("delete from docs_fts where path=?", (path,))
            continue
        kept += 1
        if new != content:
            trimmed += 1
            if not DRY:
                con.execute("update docs set content=?, bytes=?, total_lines=? where path=?",
                            (new, len(new.encode("utf-8")), new.count("\n") + 1, path))
                con.execute("delete from docs_fts where path=?", (path,))
                con.execute("insert into docs_fts (content,name,path,path_hash) values (?,?,?,?)",
                            (new, name, path, ""))
    if not DRY:
        con.commit()
    con.close()
    print("%s[%s] 原 %d 篇 → 保留 %d（其中收紧 %d）/ 剔除 %d"
          % ("[干跑] " if DRY else "", WHICH, len(rows), kept, trimmed, dropped))
    if not ALL:
        print("   范围：仅 %s（书籍层不动；要连书籍层一起清加 --all）" % "/".join(GUARD))
    print("   库现状：%s" % (gi_corpus if WHICH == "gi" else hsr_corpus).stats())


if __name__ == "__main__":
    main()
