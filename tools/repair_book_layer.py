# -*- coding: utf-8 -*-
"""把「日月全事」这一层（网页版 + 本地 PDF 定稿）按 eTL 原样修回库里。

背景：2026-09-28 我给整个原神库跑了一遍 tools/apply_lore_filter.py，
       它本意是清 B站Wiki 的数值/机制噪声，却连手写的《日月全事》正文一起清了，
       被整篇删掉的例子：
         日月全事/网页版/Liyue/第一章：璃月·辞行久远之躯/第一幕 岩龙时代【待发现】.md
         日月全事/网页版/Liyue/第一章：璃月·辞行久远之躯/第三幕 璃月早期/（一）降妖除魔.md
       还有 4 个分类被就地缩水（about 0.891 / main 0.906 / somewords 0.832 / Liyue 0.965）。

做法：用 tools/etl_baike 从本地 GenshinLore-main + PDF 重新生成一份「干净库」到 /tmp，
      再把其中 日月全事/ 前缀的文档 upsert 回 gi_corpus.db（bwiki 那些一律不动），
      同时按需重建 FTS 行。

用法：
  python tools/repair_book_layer.py --dry     # 只报告会改哪些
  python tools/repair_book_layer.py           # 真改
"""
from __future__ import annotations

import os
import sqlite3
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
sys.path.insert(0, "/opt/qq-roleplay-bot/tools")

TMP_DB = "/tmp/pristine_baike.db"
TARGET = "/opt/qq-roleplay-bot/data/gi_corpus/gi_corpus.db"
PREFIX = "日月全事/"
DRY = "--dry" in sys.argv


def nz(s):
    import re
    return len(re.sub(r"\s", "", s or ""))


def build_pristine() -> str:
    import etl_baike
    etl_baike.DOCS.clear()
    etl_baike.OUT = TMP_DB
    n = etl_baike.build()
    etl_baike.write_db(TMP_DB)
    print("干净库：%d 篇 → %s" % (n, TMP_DB))
    return TMP_DB


def main():
    put = not DRY
    src = sqlite3.connect("file:%s?mode=ro" % build_pristine(), uri=True)
    src.row_factory = sqlite3.Row
    dst = sqlite3.connect(TARGET, timeout=60)
    dst.row_factory = sqlite3.Row

    have = {r[0]: r for r in dst.execute("select path, name, content from docs")}
    fresh = [r for r in src.execute(
        "select path,name,type,category,source,content,bytes,total_lines from docs where path like ?",
        (PREFIX + "%",))]
    print("干净库中 日月全事 篇数：%d（库里现有 %d 篇）"
          % (len(fresh), sum(1 for p in have if p.startswith(PREFIX))))

    add = upd = same = 0
    for r in fresh:
        old = have.get(r["path"])
        if old is None:
            add += 1
            print("   [新增] %s  %d 字" % (r["path"][:88], nz(r["content"])))
        elif old["content"] != r["content"]:
            upd += 1
            print("   [修回] %s  %d → %d 字"
                  % (r["path"][:70], nz(old["content"]), nz(r["content"])))
        else:
            same += 1
        if put:
            dst.execute(
                "insert or replace into docs (path,path_hash,name,type,category,source,content,"
                "bytes,status,err,fetched_at,total_lines,complete)"
                " values (?,?,?,?,?,?,?,?, 'ok', NULL, datetime('now'), ?, 1)",
                (r["path"], "", r["name"], r["type"], r["category"], r["source"], r["content"],
                 len(r["content"].encode("utf-8")), r["content"].count("\n") + 1))
            if old is None or old["content"] != r["content"]:
                dst.execute("delete from docs_fts where path=?", (r["path"],))
                dst.execute("insert into docs_fts (content,name,path,path_hash) values (?,?,?,?)",
                            (r["content"], r["name"], r["path"], ""))

    # 库里多出来的 日月全事 文档（干净库里没有）——先只报告，不擅自删
    fresh_paths = {r["path"] for r in fresh}
    extra = [p for p in have if p.startswith(PREFIX) and p not in fresh_paths]
    for p in extra:
        print("   [多余] %s" % p[:88])

    if put:
        dst.commit()
        nd = dst.execute("select count(*) from docs").fetchone()[0]
        nf = dst.execute("select count(*) from docs_fts").fetchone()[0]
        print("已写入：docs %d / fts %d（需相等）" % (nd, nf))
    dst.close()
    src.close()
    print("%s新增 %d / 修回 %d / 未变 %d / 多余 %d"
          % ("[干跑] " if not put else "", add, upd, same, len(extra)))


if __name__ == "__main__":
    main()
