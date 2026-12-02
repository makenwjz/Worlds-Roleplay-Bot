# -*- coding: utf-8 -*-
"""patch_lore_v2.py —— 把灰眸/德谬歌的检索切到 lore_v2（切片级、官方优先）。

策略：服务器端精确锚点替换，每个锚点必须命中且仅命中一次，否则整体不落盘。
自动备份到 *.bak.lorev2.<时间戳>。开关：settings.lore_v2_enabled（默认 false）。
用法：
    python patch_lore_v2.py --check      # 只看锚点是否命中，不写
    python patch_lore_v2.py --apply      # 备份并落盘
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time

P = "/opt/qq-roleplay-bot"
HUIMOU = os.path.join(P, "plugins/roleplay/huimou.py")
DEMIU = os.path.join(P, "plugins/roleplay/demiurge.py")

# ── huimou.py（原神 / 灰眸）─────────────────────────────────────
H_IMPORT_OLD = "from core import akasha, database, gi_corpus, huimou_render, llm, websearch"
H_IMPORT_NEW = "from core import akasha, database, gi_corpus, huimou_render, llm, lore_v2, websearch"

# 注意：锚点必须带 async —— 上次漏了，str.replace 匹配到 "def collect_akasha"，
# 把 async 留给了新插入的函数，导致 collect_akasha 里出现 await outside async。
H_ANCHOR_OLD = '''async def collect_akasha(world: str, keywords: list[str], max_docs: int, read_lines: int) -> tuple[list[dict], bool]:'''

H_ADD = '''def collect_corpus_v2(keywords: list[str], max_docs: int, budget: int = 5000) -> list[dict]:
    """v2：切片级检索（400~900 字/片），官方优先、考据降权，总注入按预算硬截。

    旧路径把整篇 wiki 塞进提示词 —— 实测「若娜瓦」一次 272,813 字符。
    v2 只取几片，且每片自带出处，回答更容易锚定。
    """
    if not lore_v2.available():
        return collect_corpus(keywords, max_docs)     # 库没建好就回落旧路径
    out, seen, used = [], set(), 0
    for kw in keywords or []:
        for d in lore_v2.search("gi", kw, limit=max(3, max_docs)):
            if d["path"] in seen:
                continue
            seen.add(d["path"])
            n = len(d.get("content") or "")
            if used + n > budget and out:
                return out
            used += n
            out.append(d)
            if len(out) >= max(8, max_docs):
                return out
    return out


async def collect_akasha(world: str, keywords: list[str], max_docs: int, read_lines: int) -> tuple[list[dict], bool]:'''

# _answer 里改用 v2（带开关）
H_USE_OLD = '''    corpus_docs = collect_corpus(keywords, max_docs) if use_corpus else []'''
H_USE_NEW = '''    use_v2 = (await database.get_setting("lore_v2_enabled", "false") or "").strip().lower() in ("1", "true", "yes", "on")
    _v2_budget = 5000
    try:
        _v2_budget = max(1500, int(await database.get_setting("lore_v2_budget", "5000")))
    except Exception:
        _v2_budget = 5000
    corpus_docs = ((collect_corpus_v2(keywords, max(6, max_docs), _v2_budget) if use_v2
                    else collect_corpus(keywords, max_docs)) if use_corpus else [])'''

# ── demiurge.py（崩铁 / 德谬歌）─────────────────────────────────
D_IMPORT_OLD = "from core import akasha, database, hsr_corpus, huimou_render, websearch"
D_IMPORT_NEW = "from core import akasha, database, hsr_corpus, huimou_render, lore_v2, websearch"

D_ANCHOR_OLD = '''def _sid(event: MessageEvent) -> str:'''

D_ADD = '''def collect_local_v2(keywords: list[str], max_docs: int, budget: int = 5000) -> list[dict]:
    """v2：切片级检索崩铁剧情/世界观（官方优先）。"""
    if not lore_v2.available():
        return []
    out, seen, used = [], set(), 0
    for kw in keywords or []:
        for d in lore_v2.search("hsr", kw, limit=max(3, max_docs)):
            if d["path"] in seen:
                continue
            seen.add(d["path"])
            n = len(d.get("content") or "")
            if used + n > budget and out:
                return out
            used += n
            out.append(d)
            if len(out) >= max(8, max_docs):
                return out
    return out


def _sid(event: MessageEvent) -> str:'''

D_USE_OLD = '''    corpus_docs = collect_local(keywords, max_docs, clip_chars) if use_local else []'''
D_USE_NEW = '''    use_v2 = (await _txt("lore_v2_enabled", "", "false")).lower() in ("1", "true", "yes", "on")
    if use_v2:
        corpus_docs = collect_local_v2(keywords, max(6, max_docs)) if use_local else []
    else:
        corpus_docs = collect_local(keywords, max_docs, clip_chars) if use_local else []'''

# (文件, 原始片段, 替换片段, 「已打过补丁」的判定标记)
# 标记必须是**新代码里独有**的字符串。只靠旧锚点判幂等是错的：
# collect_akasha / _sid / 旧的 collect_local 调用在打完补丁后依然存在，
# 再跑一次会重复插入函数（已踩过）。
EDITS = [
    (HUIMOU, H_IMPORT_OLD, H_IMPORT_NEW, "lore_v2, websearch"),
    (HUIMOU, H_ANCHOR_OLD, H_ADD, "def collect_corpus_v2("),
    (HUIMOU, H_USE_OLD, H_USE_NEW, "use_v2 = "),
    (DEMIU, D_IMPORT_OLD, D_IMPORT_NEW, "lore_v2, websearch"),
    (DEMIU, D_ANCHOR_OLD, D_ADD, "def collect_local_v2("),
    (DEMIU, D_USE_OLD, D_USE_NEW, "use_v2 = "),
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()

    texts = {f: open(f, encoding="utf-8").read() for f in (HUIMOU, DEMIU)}
    ok = True
    already = 0
    total = len(EDITS)
    for f, old, new, marker in EDITS:
        c = texts[f].count(old)
        if marker in texts[f]:
            already += 1
            print("已打 %-16s 补丁已存在（标记 %r）" % (os.path.basename(f), marker[:24]))
        elif c == 1:
            print("OK  %-18s 锚点命中 1 次：%s" % (os.path.basename(f), old.splitlines()[0][:58]))
            texts[f] = texts[f].replace(old, new, 1)
        else:
            ok = False
            print("!!  %-18s 锚点命中 %d 次且无补丁标记：%s" % (
                os.path.basename(f), c, old.splitlines()[0][:58]))

    if already == total:
        print("\n全部 %d 个补丁都已存在，无需改动（幂等）。" % total)
        return
    if args.check or not args.apply:
        print("\n检查模式：%s" % ("全部锚点就绪，可 --apply" if ok else "有锚点不匹配，请人工确认"))
        return
    if not ok:
        print("\n拒绝落盘：有锚点不匹配")
        sys.exit(1)

    stamp = time.strftime("%Y%m%d_%H%M%S")
    for f in (HUIMOU, DEMIU):
        shutil.copy2(f, "%s.bak.lorev2.%s" % (f, stamp))
        open(f, "w", encoding="utf-8").write(texts[f])
        print("已写入 %s（备份 %s.bak.lorev2.%s）" % (f, os.path.basename(f), stamp))
    print("\n完成。开关 settings.lore_v2_enabled 默认 false，需要显式开启。")


if __name__ == "__main__":
    main()
