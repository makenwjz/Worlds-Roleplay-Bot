# -*- coding: utf-8 -*-
"""知识库质检：格式、质量、重复、事实密度。

不只是查格式合法，还要查「内容有没有灌水」：
  · 空泛赞美词（璀璨/辉煌/博大精深…）
  · 事实密度（有没有年代/数字/专名）
  · 内容重复（多条目正文高度相似）
  · 覆盖度（领域分布是否失衡）

用法：
  ./venv/bin/python tools/qc_proto.py
"""
from __future__ import annotations

import difflib
import glob
import importlib
import os
import re
import sys
from collections import Counter

BASE = "/opt/qq-roleplay-bot"
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "tools"))

# ── 空泛赞美词（出现即警告）──
PRAISE = (
    "璀璨", "辉煌", "博大精深", "无与伦比", "登峰造极", "不朽", "瑰宝",
    "源远流长", "灿烂", "智慧的结晶", "劳动人民的智慧", "艺术价值极高",
    "具有极高的", "影响深远", "意义重大", "波澜壮阔", "传世之作",
    "堪称一绝", "举世闻名", "独树一帜", "极大丰富", "重要组成部分",
    "不可或缺", "高度统一", "完美结合", "巧妙融合", "淋漓尽致",
)

# 事实密度的判据：有没有具体年份/世纪/数字
YEAR_RE = re.compile(r"(\d{3,4}\s*年|公元|公元前|世纪|\d+\s*万|\d+\s*余|\d+\s*尊|\d+\s*件)")
# 专名密度：书名号、人名常见后缀、地名
NAME_RE = re.compile(r"(《[^》]{2,20}》|「[^」]{2,12}」)")


def load_all() -> list[dict]:
    entries = []
    for fp in sorted(glob.glob(os.path.join(BASE, "tools", "proto_seed*.py"))):
        mod = os.path.basename(fp)[:-3]
        try:
            m = importlib.import_module(mod)
        except Exception as e:
            print("!! 导入 %s 失败：%s" % (mod, e))
            continue
        for a in dir(m):
            if a.startswith("ENTRIES_PART"):
                v = getattr(m, a)
                if isinstance(v, list):
                    entries.extend(v)
    return entries


def main():
    entries = load_all()
    print("=== 知识库质检：%d 条 ===\n" % len(entries))

    # ── 1. 领域分布 ──
    print("--- 1. 领域分布 ---")
    c = Counter(e.get("domain") for e in entries)
    for d, n in c.most_common():
        print("  %-8s %3d  %s" % (d, n, "█" * (n // 3)))
    if len(c) < 6:
        print("  ⚠️ 领域偏少（<6 类）")

    # ── 2. 确定度分布 ──
    print("\n--- 2. 确定度分布 ---")
    for d, n in Counter(e.get("certainty") for e in entries).most_common():
        print("  %-12s %3d" % (d, n))

    # ── 3. 字数分布 ──
    print("\n--- 3. 正文长度 ---")
    lens = [len(e.get("content") or "") for e in entries]
    lens_s = sorted(lens)
    print("  最短 %d / 中位 %d / 最长 %d / 平均 %d" % (
        lens_s[0], lens_s[len(lens_s) // 2], lens_s[-1], sum(lens) // len(lens)))
    short = [e for e in entries if len(e.get("content") or "") < 180]
    if short:
        print("  ⚠️ 少于 180 字的 %d 条：" % len(short))
        for e in short[:10]:
            print("     %s（%d 字）" % (e.get("name"), len(e.get("content") or "")))

    # ── 4. 空泛赞美词 ──
    print("\n--- 4. 空泛赞美词检查 ---")
    hits = []
    for e in entries:
        c2 = e.get("content") or ""
        found = [w for w in PRAISE if w in c2]
        if found:
            hits.append((e.get("name"), found))
    if hits:
        print("  ⚠️ %d 条含空泛词：" % len(hits))
        for nm, ws in hits[:20]:
            print("     %-24s %s" % (nm, "、".join(ws)))
    else:
        print("  ✅ 无空泛赞美词")

    # ── 5. 事实密度 ──
    print("\n--- 5. 事实密度（有无具体年代/数字）---")
    no_fact = []
    for e in entries:
        c3 = e.get("content") or ""
        if not YEAR_RE.search(c3):
            no_fact.append(e.get("name"))
    if no_fact:
        print("  ⚠️ %d 条没有具体年份/数字（哲学类可接受）：" % len(no_fact))
        for nm in no_fact[:15]:
            print("     " + str(nm))
    else:
        print("  ✅ 全部含具体年代/数字")

    # ── 6. 内容重复 ──
    print("\n--- 6. 内容重复检查（相似度 > 0.8）---")
    dups = []
    for i in range(len(entries)):
        for j in range(i + 1, len(entries)):
            a = (entries[i].get("content") or "")[:1200]
            b = (entries[j].get("content") or "")[:1200]
            if not a or not b:
                continue
            r = difflib.SequenceMatcher(None, a, b).ratio()
            if r > 0.8:
                dups.append((entries[i].get("name"), entries[j].get("name"), r))
    if dups:
        print("  ⚠️ %d 对高度相似：" % len(dups))
        for a, b, r in dups[:15]:
            print("     %.2f  %s ↔ %s" % (r, a, b))
    else:
        print("  ✅ 无高度重复")

    # ── 7. 覆盖度抽查：常见主题有没有 ──
    print("\n--- 7. 主题覆盖抽查 ---")
    topics = ["唐诗", "宋词", "印象派", "文艺复兴", "巴洛克", "古希腊",
              "唐朝", "宋朝", "书法", "瓷器", "戏曲", "京剧", "园林",
              "康德", "黑格尔", "佛教", "禅宗", "节气", "婚礼", "科幻"]
    names = " ".join((e.get("name") or "") + " " + (e.get("aliases") or "")
                     for e in entries)
    miss = [t for t in topics if t not in names]
    print("  抽查 %d 个主题，缺失 %d 个" % (len(topics), len(miss)))
    if miss:
        print("  缺：" + "、".join(miss))

    # ── 8. 总字数 ──
    print("\n--- 8. 规模 ---")
    total = sum(lens)
    print("  条目 %d / 正文 %d 字 / 平均 %d 字" % (len(entries), total, total // len(entries)))


if __name__ == "__main__":
    main()
