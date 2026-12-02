# -*- coding: utf-8 -*-
"""tune_meta.py —— 量名单行阈值的影响：阈值 25 vs 15 时各类型有多少被判成名条。"""
from __future__ import annotations

import sqlite3
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot/lore_v2")
import lore_lib as L  # noqa: E402

ARC = ("/opt/qq-roleplay-bot/data/archive/20260928-1951/legacy/"
       "gi_corpus.official-710-20260926090645.db")

Q_OLD = L._KEYLINE
DIALOG = L._DIALOG


def meta_with(text: str, line_min: int) -> bool:
    lines = [ln.strip() for ln in (text or "").split("\n") if ln.strip()]
    if not lines:
        return True
    cc = 0
    for ln in lines:
        if ln.startswith("#"):
            continue
        m = DIALOG.match(ln)
        if m:
            body = ln[m.end():].strip()
            if len(body) >= 12:
                return False
            cc += len(body)
            continue
        if Q_OLD.match(ln):
            continue
        if len(ln) >= line_min:
            return False
        cc += len(ln)
    return cc < 60


def main() -> None:
    arc = sqlite3.connect("file:%s?mode=ro" % ARC, uri=True)
    print("%-8s %6s   %-14s %-14s" % ("type", "总数", "阈值25→名条", "阈值15→名条"))
    for t, n in arc.execute("SELECT type, COUNT(*) FROM docs GROUP BY type ORDER BY 2 DESC"):
        rows = arc.execute("SELECT name, content FROM docs WHERE type=?", (t,)).fetchall()
        a = b = 0
        for name, c in rows:
            txt = L.clean_wikitext(L.clean_text("# %s\n\n- 版本：原神 7.1.0\n- 类别：%s\n\n%s" % (name, t, c or "")))
            parts = L.split_chunks(txt)
            if not parts:
                a += 1
                b += 1
                continue
            if all(meta_with(p[1], 25) for p in parts):
                a += 1
            if all(meta_with(p[1], 15) for p in parts):
                b += 1
        print("%-8s %6d   %6d(%4.0f%%)   %6d(%4.0f%%)" % (
            t, n, a, 100.0 * a / max(1, n), b, 100.0 * b / max(1, n)))
    arc.close()


if __name__ == "__main__":
    main()
