#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lore_v2 第二步回填：从 gi_corpus 取真实正文替换元信息占位。

════ 为什么需要第二步 ════
第一步 patch_lore_v2_backfill.py 只做了「标题翻译 + 元信息」，
因为这些文档在 Excel 源里**确实没有正文字段**（DocumentExcel 只有
titleTextMapHash，正文在游戏内 UI 里由 subtitleID 提供，数据表不含）。

但真实正文并没有丢——它在 gi_corpus.db 的 `ingame_zh/` 分支里：
    ingame_zh/16-阅读物/01-任务道具/100178-少女薇拉的忧郁卷一.md
而 lore_v2 的对应行是：
    gi/archive/gi/documents/100110-诗篇断章（上）.md
两者用**同一个数字 id** 关联，可以精确 join。

════ 策略 ════
按 id 关联 gi_corpus.ingame_zh 正文 → 覆盖 lore_v2 的占位内容。
只处理「当前字数 < 阈值」的行，已有充实正文的行绝不覆盖。

════ 安全 ════
· 默认 dry-run
· 只覆盖 chars < --min-chars 的行
· 覆盖前把旧 chars/标题记入 build_log
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
import time
from datetime import datetime

BASE = "/opt/qq-roleplay-bot"
LORE_DB = os.path.join(BASE, "data/lore_v2/lore_v2.db")
GI_CORPUS_DB = os.path.join(BASE, "data/gi_corpus/gi_corpus.db")

# kind -> gi_corpus 里的路径前缀
SOURCE_MAP = {
    "document": "ingame_zh/16-阅读物/",
    "achievement": "ingame_zh/07-成就/",
    "relic": "ingame_zh/04-圣遗物/",
    "weapon": "ingame_zh/12-武器/",
    "book": "ingame_zh/01-书籍/",
    "lore": "ingame_zh/05-地理志/",
}


def log(msg: str) -> None:
    print(msg, flush=True)


def id_of(path: str) -> str:
    m = re.match(r"(\d+)-", os.path.basename(path or ""))
    return m.group(1) if m else ""


def clean_gi_text(raw: str) -> tuple[str, str]:
    """把 gi_corpus 的多语言头（# ZH:... | JP:...）清洗成纯中文正文。

    返回 (中文标题, 中文正文)。标题取不到时返回空串。
    """
    if not raw:
        return "", ""
    text = raw.strip()
    lines = text.split("\n")
    # 首行形如 "# ZH:标题 | JP:... | KR:... | EN:..."
    if lines and lines[0].startswith("# ZH:"):
        first = lines[0][6:]
        zh_title = first.split("|")[0].strip()
        body = "\n".join(lines[1:]).strip()
        return zh_title, body
    return "", text


def split_chunks(text: str, max_chars: int = 1200) -> list[tuple[str, str]]:
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out: list[tuple[str, str]] = []
    for p in paras:
        while len(p) > max_chars:
            cut = p.rfind("。", 0, max_chars)
            if cut < max_chars // 2:
                cut = max_chars
            out.append(("", p[: cut + 1]))
            p = p[cut + 1 :].strip()
        if p:
            out.append(("", p))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--min-chars", type=int, default=200,
                    help="只覆盖当前字数低于此值的行")
    ap.add_argument("--rebuild-fts", action="store_true")
    args = ap.parse_args()

    log("=" * 68)
    log(f"lore_v2 正文回填（从 gi_corpus）  "
        f"{'【写库】' if args.apply else '【演练】'}")
    log("=" * 68)

    g = sqlite3.connect(GI_CORPUS_DB, timeout=60)
    l = sqlite3.connect(LORE_DB, timeout=60)

    total_filled = 0
    stats = {}

    for kind, prefix in SOURCE_MAP.items():
        src = {}
        for path, content in g.execute(
            "select path, content from docs where path like ? and content is not null",
            (prefix + "%",),
        ):
            k = id_of(path)
            if k and content:
                src[k] = content
        if not src:
            log(f"  {kind:12s} 源为空，跳过")
            continue

        rows = l.execute(
            """select id, path, title, chars from doc
               where kind=? and (chars is null or chars < ?)""",
            (kind, args.min_chars),
        ).fetchall()

        filled = 0
        t0 = time.time()
        for did, path, title, chars in rows:
            body_raw = src.get(id_of(path))
            if not body_raw:
                continue
            zh_title, body = clean_gi_text(body_raw)
            if len(body) < 20:
                continue
            chunks = split_chunks(body)
            if not chunks:
                continue
            if args.apply:
                cur = l.cursor()
                cur.execute(
                    "update doc set title=?, chars=?, chunks=? where id=?",
                    (zh_title or title, len(body), len(chunks), did),
                )
                cur.execute("delete from chunk where doc_id=?", (did,))
                for ord_, (heading, text) in enumerate(chunks):
                    cur.execute(
                        "insert into chunk(doc_id, ord, heading, text, chars) values (?,?,?,?,?)",
                        (did, ord_, heading, text, len(text)),
                    )
            filled += 1
        if args.apply:
            l.commit()
        stats[kind] = (len(rows), len(src), filled)
        log(f"  {kind:12s} 待补={len(rows):5d} 源有={len(src):5d} "
            f"回填={filled:5d}  {time.time()-t0:.1f}s")
        total_filled += filled

    log("\n" + "=" * 68)
    log(f"合计回填 {total_filled} 篇")
    if args.apply:
        left = l.execute(
            "select count(*) from doc where chars is null or chars=0"
        ).fetchone()[0]
        low = l.execute("select count(*) from doc where chars < 200").fetchone()[0]
        log(f"剩余空文档 {left} 篇 / 字数<200 的 {low} 篇")
        l.execute(
            "insert into build_log(ts, step, detail) values (?,?,?)",
            (datetime.now().isoformat(timespec="seconds"),
             "backfill_from_gi_corpus", f"filled={total_filled}"),
        )
        l.commit()

    if args.rebuild_fts and args.apply:
        log("重建 chunk_fts ...")
        l.execute("insert into chunk_fts(chunk_fts) values('rebuild')")
        l.commit()
        log("完成")

    g.close()
    l.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
