# -*- coding: utf-8 -*-
"""把所有 theses_*.py 里的小论文批量导入 lore_v2。

用法：
  ./venv/bin/python tools/import_theses.py            # 干跑（只统计）
  ./venv/bin/python tools/import_theses.py --apply     # 真写库
"""
from __future__ import annotations

import argparse
import glob
import importlib
import os
import sys

BASE = "/opt/qq-roleplay-bot"
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "tools"))

from core import kb_treatise   # noqa: E402


def discover() -> list[dict]:
    """扫描 tools/theses_*.py，收集所有 THESES_* 列表。"""
    all_items: list[dict] = []
    files = sorted(glob.glob(os.path.join(BASE, "tools", "theses_*.py")))
    for fp in files:
        name = os.path.splitext(os.path.basename(fp))[0]
        try:
            m = importlib.import_module(name)
        except Exception as e:
            print("  !! 导入失败 %s：%s" % (name, e))
            continue
        lst = None
        for a in dir(m):
            if a.startswith("THESES_"):
                v = getattr(m, a)
                if isinstance(v, list):
                    lst = v
                    break
        if not lst:
            print("  %-18s 无 THESES_ 列表" % name)
            continue
        print("  %-18s %2d 篇 / %6d 字" % (
            name, len(lst), sum(len(t.get('content') or '') for t in lst)))
        all_items.extend(lst)
    return all_items


def validate(items: list[dict]) -> list[str]:
    probs = []
    seen_path = {}
    for t in items:
        title = t.get("title") or t.get("path") or "(无题)"
        for k in ("path", "title", "summary", "world", "content"):
            if not t.get(k):
                probs.append("%s 缺字段 %s" % (title, k))
        if t.get("world") not in ("gi", "hsr"):
            probs.append("%s world 非法：%r" % (title, t.get("world")))
        c = t.get("content") or ""
        if len(c) < 2000:
            probs.append("%s 正文太短（%d 字）" % (title, len(c)))
        # 不得含出处标注
        for bad in ("〔原文〕", "〔二手〕", "〔存疑〕", "资料来源", "信息来源"):
            if bad in c:
                probs.append("%s 含出处标注「%s」" % (title, bad))
        p = t.get("path")
        if p in seen_path:
            probs.append("%s path 与 %s 重复：%s" % (title, seen_path[p], p))
        seen_path[p] = title
    return probs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    print("=== 1. 扫描论文文件 ===")
    items = discover()
    print("  合计 %d 篇 / %d 字（约 %.1f 万字）" % (
        len(items), sum(len(t.get('content') or '') for t in items),
        sum(len(t.get('content') or '') for t in items) / 10000))

    print()
    print("=== 2. 校验 ===")
    probs = validate(items)
    if probs:
        print("  发现 %d 个问题：" % len(probs))
        for p in probs[:20]:
            print("    · " + p)
        if len(probs) > 20:
            print("    … 还有 %d 条" % (len(probs) - 20))
    else:
        print("  无问题 ✅")

    if not args.apply:
        print()
        print("=== 干跑（未写库）。加 --apply 才真写 ===")
        return

    print()
    print("=== 3. 入库 ===")
    ok = skip = fail = 0
    total_chunks = 0
    total_ent = 0
    for i, t in enumerate(items, 1):
        r = kb_treatise.store_treatise(
            t["world"], t["path"], t["title"], t["content"],
            summary=t.get("summary", ""),
            canon_version=t.get("canon_version", "7.1.0"),
            source="treatise-generated")
        if r.get("ok"):
            ok += 1
            total_chunks += r.get("chunks", 0)
            total_ent += r.get("entities", 0)
        elif r.get("reason") == "exists":
            skip += 1
        else:
            fail += 1
            print("    ! %s：%s" % (t.get("title", "")[:30], r.get("reason")))
        if i % 10 == 0:
            print("   %d/%d  入库 %d 跳过 %d 失败 %d" % (i, len(items), ok, skip, fail),
                  flush=True)

    print()
    print("=== 4. 重建 FTS ===")
    if kb_treatise.rebuild_fts():
        print("  chunk_fts 已重建")
    else:
        print("  !! FTS 重建失败")

    print()
    print("=== 5. 完成 ===")
    print("  入库 %d / 跳过 %d / 失败 %d" % (ok, skip, fail))
    print("  新增切片 %d / 实体 %d" % (total_chunks, total_ent))
    st = kb_treatise.stats()
    print("  论文库现状：%s 篇 / %s 切片 / %s 字" % (
        st.get('docs'), st.get('chunks'), st.get('chars')))
    for w, v in (st.get('by_world') or {}).items():
        print("    %s: %d 篇 / %d 字" % (w, v.get('docs', 0), v.get('chars', 0)))


if __name__ == "__main__":
    main()
