# -*- coding: utf-8 -*-
"""ETL：把官方数据全面组装成灰眸的语料库（书籍/武器/圣遗物/材料/角色/NPC/章节/文档/对话）。

关键：**配套的文本表是 TextMap_MediumCHS.json**，不是 TextMapCHS.json。
    同一版本（6.7.0）下，用 Medium 版各种表都能 ~100% 命中：
        Avatar 100% / FetterStory 100% / Fetters 100% / Weapon 94% /
        Reliquary 100% / Material 99.8% / Npc 100% / Chapter 99.8% / Document 100%
    用普通版则全是 0% —— 之前绕了一大圈就是栽在这里。

数据源（全部官方发布数据，同一提交 82e74382e778 = CNRELWin6.7.0）：
    data/gi_assets_670/TextMap_MediumCHS.json   23.2 万条文本
    data/gi_assets_670/*ExcelConfigData.json    各表结构
    data/gi_readable_chs/*.txt                  980 篇书籍原文
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import time

import ijson

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import gi_corpus   # noqa: E402

D = "/opt/qq-roleplay-bot/data/gi_assets_670"
BOOKS = "/opt/qq-roleplay-bot/data/gi_readable_chs"


def load_textmap():
    return json.load(io.open(os.path.join(D, "TextMap_MediumCHS.json"), encoding="utf-8"))


def stream(fn):
    p = os.path.join(D, fn)
    if not os.path.exists(p):
        return
    with io.open(p, "rb") as f:
        for e in ijson.items(f, "item"):
            yield e


def tm(t, h, limit=6000):
    if not h:
        return ""
    s = t.get(str(h)) or ""
    s = re.sub(r"<color=[^>]*>", "", s).replace("</color>", "")
    s = s.replace("<i>", "").replace("</i>", "").replace("\\n", "\n")
    s = s.replace("{NICKNAME}", "旅行者").replace("{player_name}", "旅行者")
    return s.strip()[:limit]


def save(path, content, name, kind, category="", min_len=80):
    """入库。

    min_len 分档：武器/圣遗物/材料这类有描述的文档门槛高一些；
    NPC/章节/文档**天生就很短**（就是一条名字+ID），门槛必须放低，
    否则会被整体过滤掉 —— 我第一版统一用 80 字，结果 NPC 产出 0 篇。
    """
    content = content.strip()
    if len(content) < min_len:
        return 0
    return 1 if gi_corpus.store(path, content, name=name, type_=kind, category=category,
                                total_lines=content.count("\n") + 1, complete=True) else 0


def main() -> None:
    t0 = time.time()
    T = load_textmap()
    print("Medium TextMap：%s 条" % format(len(T), ","))
    made = {}

    # ── 角色（含角色故事 + 语音）────────────────────────────
    stories, voices = {}, {}
    for e in stream("FetterStoryExcelConfigData.json"):
        aid = str(e.get("avatarId") or "")
        title = tm(T, e.get("storyTitleTextMapHash"), 100) or tm(T, e.get("storyTitle2TextMapHash"), 100)
        body = tm(T, e.get("storyContextTextMapHash")) or tm(T, e.get("storyContext2TextMapHash"))
        if aid and (title or body):
            stories.setdefault(aid, []).append((title, body))
    for e in stream("FettersExcelConfigData.json"):
        aid = str(e.get("avatarId") or "")
        title = tm(T, e.get("voiceTitleTextMapHash"), 100)
        body = tm(T, e.get("voiceFileTextTextMapHash"))
        if aid and (title or body):
            voices.setdefault(aid, []).append((title, body))
    n = 0
    for a in stream("AvatarExcelConfigData.json"):
        aid = str(a.get("id"))
        name = tm(T, a.get("nameTextMapHash"), 60)
        if not name:
            continue
        L = ["# %s" % name, "", "- 类别：原神角色（官方数据）", "- avatarId：%s" % aid,
             "- 武器类型：%s" % (a.get("weaponType") or ""),
             "- 稀有度：%s" % (a.get("qualityType") or ""), ""]
        d = tm(T, a.get("descTextMapHash"))
        if d:
            L += ["## 角色简介", d, ""]
        if stories.get(aid):
            L.append("## 角色故事")
            for i, (tt, bb) in enumerate(stories[aid], 1):
                L += ["### %s" % (tt or ("故事 %d" % i)), bb or "", ""]
        if voices.get(aid):
            L.append("## 角色语音")
            for tt, bb in voices[aid][:120]:
                L.append("- 【%s】%s" % (tt or "语音", bb))
            L.append("")
        n += save("gi/characters/%s-%s.md" % (aid, name), "\n".join(L), name, "角色",
                  a.get("weaponType") or "")
    made["角色"] = n
    print("   角色 %d 篇（带故事 %d 个、带语音 %d 个）" % (n, len(stories), len(voices)))

    # ── 武器 ────────────────────────────────────────────
    n = 0
    for w in stream("WeaponExcelConfigData.json"):
        name = tm(T, w.get("nameTextMapHash"), 60)
        if not name:
            continue
        L = ["# %s" % name, "", "- 类别：武器（官方数据）", "- ID：%s" % w.get("id"),
             "- 类型：%s" % (w.get("weaponType") or ""),
             "- 稀有度：%s 星" % (w.get("rankLevel") or ""), ""]
        d = tm(T, w.get("descTextMapHash"))
        if d:
            L += ["## 描述", d, ""]
        n += save("gi/weapons/%s-%s.md" % (w.get("id"), name), "\n".join(L), name, "武器",
                  w.get("weaponType") or "")
    made["武器"] = n
    print("   武器 %d 篇" % n)

    # ── 圣遗物 ──────────────────────────────────────────
    n = 0
    for r in stream("ReliquaryExcelConfigData.json"):
        name = tm(T, r.get("nameTextMapHash"), 60)
        if not name:
            continue
        L = ["# %s" % name, "", "- 类别：圣遗物（官方数据）", "- ID：%s" % r.get("id"),
             "- 部位：%s" % (r.get("equipType") or ""), "- 套装：%s" % (r.get("setId") or ""), ""]
        d = tm(T, r.get("descTextMapHash"))
        if d:
            L += ["## 描述", d, ""]
        n += save("gi/artifacts/%s-%s.md" % (r.get("id"), name), "\n".join(L), name, "圣遗物",
                  r.get("equipType") or "")
    made["圣遗物"] = n
    print("   圣遗物 %d 篇" % n)

    # ── 材料/物品 ───────────────────────────────────────
    n = 0
    for m in stream("MaterialExcelConfigData.json"):
        name = tm(T, m.get("nameTextMapHash"), 60)
        if not name:
            continue
        L = ["# %s" % name, "", "- 类别：材料/物品（官方数据）", "- ID：%s" % m.get("id"), ""]
        for label, key in (("描述", "descTextMapHash"), ("效果", "effectDescTextMapHash"),
                           ("特殊描述", "specialDescTextMapHash")):
            v = tm(T, m.get(key))
            if v:
                L += ["## %s" % label, v, ""]
        n += save("gi/materials/%s-%s.md" % (m.get("id"), name), "\n".join(L), name, "材料")
    made["材料"] = n
    print("   材料 %d 篇" % n)

    # ── NPC ────────────────────────────────────────────
    n = 0
    for p in stream("NpcExcelConfigData.json"):
        name = tm(T, p.get("nameTextMapHash"), 60)
        if not name or len(name) < 2 or "$UNRELEASED" in name or name.startswith("(test)"):
            continue
        L = ["# %s" % name, "", "- 类别：NPC（官方数据）", "- ID：%s" % p.get("id"), ""]
        n += save("gi/npc/%s-%s.md" % (p.get("id"), name), "\n".join(L), name, "NPC", min_len=25)
    made["NPC"] = n
    print("   NPC %d 篇" % n)

    # ── 章节 ────────────────────────────────────────────
    n = 0
    for c in stream("ChapterExcelConfigData.json"):
        title = tm(T, c.get("chapterTitleTextMapHash"), 80)
        if not title:
            continue
        num = tm(T, c.get("chapterNumTextMapHash"), 40)
        L = ["# %s" % title, "", "- 类别：任务章节（官方数据）",
             "- 章节编号：%s" % (num or c.get("id")),
             "- 起止任务：%s ~ %s" % (c.get("beginQuestId"), c.get("endQuestId")), ""]
        n += save("gi/chapters/%s-%s.md" % (c.get("id"), title), "\n".join(L), title, "章节",
                  min_len=40)
    made["章节"] = n
    print("   章节 %d 篇" % n)

    # ── 文档（书籍条目）──────────────────────────────────
    n = 0
    for d in stream("DocumentExcelConfigData.json"):
        title = tm(T, d.get("titleTextMapHash"), 80)
        if not title:
            continue
        L = ["# %s" % title, "", "- 类别：游戏内文档（官方数据）", "- ID：%s" % d.get("id"),
             "- 关联任务：%s" % (",".join(str(x) for x in (d.get("questIDList") or [])) or "无")]
        n += save("gi/documents/%s-%s.md" % (d.get("id"), title), "\n".join(L), title, "文档",
                  min_len=25)
    made["文档"] = n
    print("   文档 %d 篇" % n)

    # ── 书籍原文（官方 Readable/CHS）──────────────────────
    n = 0
    if os.path.isdir(BOOKS):
        for fn in sorted(os.listdir(BOOKS)):
            p = os.path.join(BOOKS, fn)
            try:
                body = io.open(p, encoding="utf-8").read().strip()
            except Exception:
                continue
            if len(body) < 80:
                continue
            title = fn[:-4] if fn.lower().endswith(".txt") else fn
            content = "# %s\n\n- 类别：游戏内书籍原文（官方数据）\n\n%s" % (title, body)
            n += save("gi/booktext/%s.md" % fn, content, title, "书籍", min_len=120)
    made["书籍"] = n
    print("   书籍原文 %d 篇" % n)

    print("\n── 合计 ──")
    for k, v in made.items():
        print("   %-6s %6d" % (k, v))
    print("   总计 %d 篇，用时 %.0f 秒" % (sum(made.values()), time.time() - t0))
    print("本地库：%s" % gi_corpus.stats())


if __name__ == "__main__":
    main()
