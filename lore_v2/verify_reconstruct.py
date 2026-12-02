# -*- coding: utf-8 -*-
"""verify_reconstruct.py —— 用归档库原文做真值，检验「从切片还原原文」的保真度。

重建（rechunk）依赖还原：把重叠前缀剥掉就能拿回原文。如果剥离不准，
重叠会一层层叠上去（已经在第二轮发现过）。这里用 GI 归档库的 content 做真值，
对随机 120 篇算相似度，决定"继续重建"还是"必须从源重抓"。
"""
from __future__ import annotations

import difflib
import random
import re
import sqlite3
import sys

DB = "/opt/qq-roleplay-bot/data/lore_v2/lore_v2.db"
ARCHIVE = ("/opt/qq-roleplay-bot/data/archive/20260928-1951/legacy/"
           "gi_corpus.official-710-20260926090645.db")

_WS = re.compile(r"\s+")


def norm(s: str) -> str:
    s = re.sub(r"<[^>]{1,200}>", "", s or "")
    return _WS.sub("", s)


def strip_overlap(prev: str, cur: str, cap: int = 200) -> str:
    """剥掉 cur 开头与前一片结尾重叠的部分（兼容按字符/按行两种历史格式）。

    取「prev 的最长后缀 且 是 cur 的前缀」，最长 200 字。
    """
    if not prev or not cur:
        return cur
    hi = min(len(prev), len(cur), cap)
    for k in range(hi, 9, -1):
        if cur.startswith(prev[-k:]):
            return cur[k:].lstrip("\n")
    return cur


def reconstruct(rows) -> str:
    out, prev_stored, prev_head = [], None, None
    for _cid, _ord, heading, text in rows:
        t = strip_overlap(prev_stored, text or "")
        if heading and heading != prev_head:
            out.append("# %s" % heading)
            out.append("")
        out.append(t)
        out.append("")
        prev_stored = text or ""
        prev_head = heading
    return "\n".join(out)


def main() -> None:
    con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    arc = sqlite3.connect("file:%s?mode=ro" % ARCHIVE, uri=True)
    arc.row_factory = sqlite3.Row

    paths = [r[0] for r in con.execute(
        "SELECT path FROM doc WHERE world='gi' AND source='official-excel'"
        " AND path LIKE 'gi/archive/gi/%'")]
    random.seed(11)
    sample = random.sample(paths, min(120, len(paths)))
    ratios, bad = [], []
    for path in sample:
        ap = path[len("gi/archive/"):]          # 归档库里的原始 path
        row = arc.execute("SELECT name, content FROM docs WHERE path=?", (ap,)).fetchone()
        if not row:
            continue
        did = con.execute("SELECT id FROM doc WHERE path=?", (path,)).fetchone()[0]
        rows = con.execute("SELECT id,ord,heading,text FROM chunk WHERE doc_id=? ORDER BY ord",
                           (did,)).fetchall()
        got = reconstruct(rows)
        # 归档原文只经过 clean_text + 加了抬头，所以取"包含关系"的相似度
        a, b = norm(row["content"]), norm(got)
        r = difflib.SequenceMatcher(None, a, b).ratio()
        ratios.append(r)
        if r < 0.9:
            bad.append((ap, len(a), len(b), r))

    if not ratios:
        print("没有可比对的样本")
        return
    ratios.sort()
    print("样本 %d 篇" % len(ratios))
    print("  相似度 中位 %.4f　均值 %.4f　最低 %.4f" % (
        ratios[len(ratios) // 2], sum(ratios) / len(ratios), ratios[0]))
    print("  <0.90 的篇数：%d（%.0f%%）" % (
        len(bad), 100.0 * len(bad) / len(ratios)))
    for ap, la, lb, r in bad[:8]:
        print("     %.3f  原文 %d 字 → 还原 %d 字（%+.1f%%）  %s" % (
            r, la, lb, 100.0 * (lb - la) / max(1, la), ap[:60]))
    con.close()
    arc.close()


if __name__ == "__main__":
    main()
