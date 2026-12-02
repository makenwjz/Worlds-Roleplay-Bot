# -*- coding: utf-8 -*-
"""把 GI-Ebook（原神文本收集）载入灰眸的本地库。

来源：MIN-121/GI-Ebook（books 156 本 / characters 117 个 / weapons 235 件 / artifacts 63 件）
内容形态已经是我们想要的样子 —— 每篇就是一份 markdown 文档，文件名是中文标题，
所以灰眸引用时可以给出「纳塔-茜特菈莉.md 第 12 行」这种**群友看得懂**的出处。
"""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import gi_corpus   # noqa: E402

SRC = "/opt/qq-roleplay-bot/data/gi_ebook"
MAP = {
    "books": ("书籍", "游戏内书籍正文"),
    "characters": ("角色", "角色详细介绍与角色故事"),
    "weapons": ("武器", "武器故事"),
    "artifacts": ("圣遗物", "圣遗物故事"),
}


def main() -> None:
    t0 = time.time()
    made = 0
    for sub, (kind, note) in MAP.items():
        d = os.path.join(SRC, sub)
        if not os.path.isdir(d):
            print("   缺少 %s" % d)
            continue
        files = sorted(f for f in os.listdir(d) if f.endswith(".md"))
        n0 = made
        skipped = 0
        for fn in files:
            p = os.path.join(d, fn)
            try:
                content = open(p, encoding="utf-8").read().strip()
            except Exception as e:
                skipped += 1
                continue
            if len(content) < 60:
                skipped += 1
                continue
            title = fn[:-3]
            # 角色文件名形如「纳塔-茜特菈莉」→ 加一行来源说明，方便灰眸判断所属地区
            body = content
            if sub == "characters" and "-" in title:
                region = title.split("-")[0]
                body = content + "\n\n---\n\n资料卡：%s（来自角色档案整理，%s）" % (title, note)
            if gi_corpus.store("gi/%s/%s" % (sub, fn), body, name=title, type_=kind,
                               category=note, total_lines=body.count("\n") + 1, complete=True):
                made += 1
        print("   %-12s %3d 篇（新增 %d，跳过 %d）" % (sub, len(files), made - n0, skipped))

    print("\n合计新增 %d 篇，用时 %.0f 秒" % (made, time.time() - t0))
    print("本地库：%s" % gi_corpus.stats())


if __name__ == "__main__":
    main()
