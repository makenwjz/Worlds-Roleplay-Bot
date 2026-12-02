# -*- coding: utf-8 -*-
"""构建现实原型 / 艺术文化历史知识库。

自动发现 tools/proto_seed*.py，把它们里面的 ENTRIES_PART* 列表全合并入库。
所以新加一批内容只要新建 proto_seedN.py，不用改这个脚本。

用法：
  ./venv/bin/python tools/build_proto.py            # 只统计（干跑）
  ./venv/bin/python tools/build_proto.py --apply    # 真写库
  ./venv/bin/python tools/build_proto.py --apply --rebuild   # 先删库再全量重建
"""
from __future__ import annotations

import argparse
import glob
import importlib
import os
import sys
import time
from collections import Counter

BASE = "/opt/qq-roleplay-bot"
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "tools"))

from core import proto_corpus   # noqa: E402


REQUIRED = ("path", "name", "content", "domain")
VALID_DOMAIN = set(proto_corpus.DOMAINS)
VALID_CERT = {"certain", "debatable", "speculation"}


def discover_seeds() -> list[dict]:
    """扫描 tools/proto_seed*.py，收集全部条目。"""
    entries: list[dict] = []
    files = sorted(glob.glob(os.path.join(BASE, "tools", "proto_seed*.py")))
    for fp in files:
        mod_name = os.path.splitext(os.path.basename(fp))[0]
        try:
            mod = importlib.import_module(mod_name)
        except Exception as e:
            print("  !! 导入失败 %s：%s" % (mod_name, e))
            continue
        got = 0
        for attr in dir(mod):
            if attr.startswith("ENTRIES_PART"):
                val = getattr(mod, attr)
                if isinstance(val, list):
                    entries.extend(val)
                    got += len(val)
        print("  %-18s %3d 条" % (mod_name, got))
    return entries


def validate(entries: list[dict]) -> list[str]:
    """校验并返回问题清单（不中止，只报告）。"""
    problems: list[str] = []

    seen_path = set()
    seen_name: dict[str, str] = {}
    for e in entries:
        nm = e.get("name") or e.get("path") or "(无名字)"
        for k in REQUIRED:
            if not e.get(k):
                problems.append("%s 缺字段 %s" % (nm, k))
        if e.get("path") in seen_path:
            problems.append("%s path 重复：%s" % (nm, e.get("path")))
        seen_path.add(e.get("path"))
        if e.get("name") in seen_name:
            problems.append("%s 名字重复（另见 %s）" % (nm, seen_name[e["name"]]))
        else:
            seen_name[e.get("name")] = e.get("path", "")
        if e.get("domain") and e["domain"] not in VALID_DOMAIN:
            problems.append("%s domain 非法：%r" % (nm, e["domain"]))
        if e.get("certainty") and e["certainty"] not in VALID_CERT:
            problems.append("%s certainty 非法：%r" % (nm, e["certainty"]))
        c = e.get("content") or ""
        if len(c) < 150:
            problems.append("%s 正文太短（%d 字）" % (nm, len(c)))
        if len(c) > 3000:
            problems.append("%s 正文过长（%d 字）" % (nm, len(c)))
    return problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rebuild", action="store_true", help="先删库再全量重建")
    args = ap.parse_args()

    print("=== 1. 扫描种子文件 ===")
    entries = discover_seeds()
    print("  合计 %d 条" % len(entries))

    print()
    print("=== 2. 领域分布 ===")
    c = Counter(e.get("domain", "未分类") for e in entries)
    for d, n in c.most_common():
        flag = "" if d in VALID_DOMAIN else "  ← 非法领域"
        print("  %-8s %3d%s" % (d, n, flag))

    print()
    print("=== 3. 确定度分布 ===")
    c2 = Counter(e.get("certainty", "未标注") for e in entries)
    for d, n in c2.most_common():
        print("  %-12s %3d" % (d, n))

    total = sum(len(e.get("content") or "") for e in entries)
    print()
    print("  正文总字数：%d" % total)

    print()
    print("=== 4. 校验 ===")
    probs = validate(entries)
    if probs:
        print("  发现 %d 个问题：" % len(probs))
        for p in probs[:30]:
            print("    · " + p)
        if len(probs) > 30:
            print("    … 还有 %d 条" % (len(probs) - 30))
    else:
        print("  无问题 ✅")

    if not args.apply:
        print()
        print("=== 干跑（未写库）。加 --apply 才真写 ===")
        return

    if args.rebuild:
        dbp = "/opt/qq-roleplay-bot/data/proto_corpus/proto_corpus.db"
        bak = dbp + ".bak.%s" % time.strftime("%Y%m%d_%H%M%S")
        if os.path.exists(dbp):
            import shutil
            shutil.copy2(dbp, bak)
            print()
            print("=== 5. 已备份旧库 → %s" % os.path.basename(bak))
            os.remove(dbp)
            print("     已删除旧库，准备全量重建")

    os.makedirs("/opt/qq-roleplay-bot/data/proto_corpus", exist_ok=True)
    print()
    print("=== 6. 入库 ===")
    ok = skip = 0
    t0 = time.time()
    for i, e in enumerate(entries, 1):
        if proto_corpus.store(
                e["path"], e["name"], e["content"],
                aliases=e.get("aliases", ""),
                domain=e.get("domain", ""),
                era=e.get("era", ""),
                certainty=e.get("certainty", "speculation"),
                game_refs=e.get("game_refs", "")):
            ok += 1
        else:
            skip += 1
        if i % 100 == 0:
            print("   %d/%d  入库 %d 跳过 %d (%.0fs)"
                  % (i, len(entries), ok, skip, time.time() - t0), flush=True)
    print("  入库 %d / 跳过 %d" % (ok, skip))
    print("  本地库：%s" % proto_corpus.stats())

    print()
    print("=== 7. 入库后按领域统计 ===")
    for d in proto_corpus.DOMAINS:
        n = len(proto_corpus.by_domain(d, limit=2000))
        if n:
            print("  %-8s %d" % (d, n))


if __name__ == "__main__":
    main()
