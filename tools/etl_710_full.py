# -*- coding: utf-8 -*-
"""ETL v2：把整个语料库**重建到 7.1.0**（当前版本），并补齐此前缺的类别。

数据源（全部 7.1.0，同一提交 9587d1afbd9a = CNRELWin7.1.0）：
    data/gi_assets/TextMap_MediumCHS.json     ← 配套文本表（关键！普通版是另一套哈希）
    data/gi_assets/*ExcelConfigData.json      ← 角色/武器/圣遗物/材料/NPC/章节/文档/成就/教程/提示
    data/gi_readable_chs_710/*.txt            ← 书籍原文 1000 篇
    data/gi_subtitle_chs_710/*.srt            ← 过场字幕 312 篇

做法：
  · 先删掉此前用 6.7.0 数据建的文档（按路径前缀），再用 7.1.0 重建 —— 版本必须统一
  · 每篇文档头部标注版本，便于以后核对与增量更新
  · 已有的 4.8 版对话剧本保留（那是另一套结构，不冲突）
"""
from __future__ import annotations

import io
import json
import os
import re
import sqlite3
import sys
import time

import ijson

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import gi_corpus   # noqa: E402

ASSETS = "/opt/qq-roleplay-bot/data/gi_assets"
BOOKS = "/opt/qq-roleplay-bot/data/gi_readable_chs_710"
SUBS = "/opt/qq-roleplay-bot/data/gi_subtitle_chs_710"
VER = "7.1.0"

# 这些前缀下的文档要删掉重建（版本从 6.7.0 升到 7.1.0）
REBUILD = ["gi/characters/", "gi/weapons/", "gi/artifacts/", "gi/materials/",
           "gi/npc/", "gi/chapters/", "gi/documents/", "gi/booktext/"]


def load_tm():
    return json.load(io.open(os.path.join(ASSETS, "TextMap_MediumCHS.json"), encoding="utf-8"))


def stream(fn):
    p = os.path.join(ASSETS, fn)
    if not os.path.exists(p):
        return
    with io.open(p, "rb") as f:
        for e in ijson.items(f, "item"):
            yield e


def mk(t, h, limit=6000):
    if not h:
        return ""
    s = t.get(str(h)) or ""
    s = re.sub(r"<color=[^>]*>", "", s).replace("</color>", "")
    s = s.replace("<i>", "").replace("</i>", "")
    s = s.replace("\\n", "\n").replace("{NICKNAME}", "旅行者").replace("{player_name}", "旅行者")
    return s.strip()[:limit]


def save(path, content, name, kind, category="", min_len=60):
    content = content.strip()
    if len(content) < min_len:
        return 0
    return 1 if gi_corpus.store(path, content, name=name, type_=kind, category=category,
                                total_lines=content.count("\n") + 1, complete=True) else 0


def head(title, kind, extra=()):
    L = ["# %s" % title, "", "- 版本：原神 %s（官方发布数据）" % VER, "- 类别：%s" % kind]
    L += list(extra)
    L.append("")
    return L


def main() -> None:
    t0 = time.time()
    con = sqlite3.connect(gi_corpus.DB, timeout=30)
    print("══ 清理 6.7.0 版本的旧文档 ══")
    for pre in REBUILD:
        n = con.execute("select count(*) from docs where path like ?", (pre + "%",)).fetchone()[0]
        con.execute("delete from docs where path like ?", (pre + "%",))
        con.execute("delete from docs_fts where path like ?", (pre + "%",))
        print("   %-20s 删除 %5d 篇" % (pre, n))
    con.commit()
    con.close()

    T = load_tm()
    print("\n7.1.0 Medium TextMap：%s 条" % format(len(T), ","))
    made = {}

    # ── 角色（含角色故事 + 语音）────────────────────────────
    stories, voices = {}, {}
    for e in stream("FetterStoryExcelConfigData.json"):
        aid = str(e.get("avatarId") or "")
        ti = mk(T, e.get("storyTitleTextMapHash"), 100) or mk(T, e.get("storyTitle2TextMapHash"), 100)
        bd = mk(T, e.get("storyContextTextMapHash")) or mk(T, e.get("storyContext2TextMapHash"))
        if aid and (ti or bd):
            stories.setdefault(aid, []).append((ti, bd))
    for e in stream("FettersExcelConfigData.json"):
        aid = str(e.get("avatarId") or "")
        ti = mk(T, e.get("voiceTitleTextMapHash"), 100)
        bd = mk(T, e.get("voiceFileTextTextMapHash"))
        if aid and (ti or bd):
            voices.setdefault(aid, []).append((ti, bd))
    n = 0
    for a in stream("AvatarExcelConfigData.json"):
        aid = str(a.get("id"))
        nm = mk(T, a.get("nameTextMapHash"), 60)
        if not nm:
            continue
        L = head(nm, "原神角色", ["- avatarId：%s" % aid,
                                 "- 武器类型：%s" % (a.get("weaponType") or ""),
                                 "- 稀有度：%s" % (a.get("qualityType") or "")])
        d = mk(T, a.get("descTextMapHash"))
        if d:
            L += ["## 角色简介", d, ""]
        if stories.get(aid):
            L.append("## 角色故事")
            for i, (ti, bd) in enumerate(stories[aid], 1):
                L += ["### %s" % (ti or ("故事 %d" % i)), bd or "", ""]
        if voices.get(aid):
            L.append("## 角色语音")
            for ti, bd in voices[aid][:200]:
                L.append("- 【%s】%s" % (ti or "语音", bd))
            L.append("")
        n += save("gi/characters/%s-%s.md" % (aid, nm), "\n".join(L), nm, "角色",
                  a.get("weaponType") or "")
    made["角色"] = n
    print("   角色 %d 篇（带故事 %d、带语音 %d）" % (n, len(stories), len(voices)))

    # ── 武器 ──
    n = 0
    for w in stream("WeaponExcelConfigData.json"):
        nm = mk(T, w.get("nameTextMapHash"), 60)
        if not nm:
            continue
        L = head(nm, "武器（%s）" % (w.get("weaponType") or ""),
                 ["- ID：%s" % w.get("id"), "- 稀有度：%s 星" % (w.get("rankLevel") or "")])
        d = mk(T, w.get("descTextMapHash"))
        if d:
            L += ["## 描述", d, ""]
        L += ["- 来源任务：%s" % (w.get("storyId") or "无")]
        n += save("gi/weapons/%s-%s.md" % (w.get("id"), nm), "\n".join(L), nm, "武器",
                  w.get("weaponType") or "")
    made["武器"] = n
    print("   武器 %d 篇" % n)

    # ── 圣遗物 ──
    n = 0
    for r in stream("ReliquaryExcelConfigData.json"):
        nm = mk(T, r.get("nameTextMapHash"), 60)
        if not nm:
            continue
        L = head(nm, "圣遗物（%s）" % (r.get("equipType") or ""),
                 ["- ID：%s" % r.get("id"), "- 套装：%s" % (r.get("setId") or "")])
        d = mk(T, r.get("descTextMapHash"))
        if d:
            L += ["## 描述", d, ""]
        n += save("gi/artifacts/%s-%s.md" % (r.get("id"), nm), "\n".join(L), nm, "圣遗物",
                  r.get("equipType") or "")
    made["圣遗物"] = n
    print("   圣遗物 %d 篇" % n)

    # ── 材料 ──
    n = 0
    for m in stream("MaterialExcelConfigData.json"):
        nm = mk(T, m.get("nameTextMapHash"), 60)
        if not nm:
            continue
        L = head(nm, "材料/物品", ["- ID：%s" % m.get("id")])
        for label, key in (("描述", "descTextMapHash"), ("效果", "effectDescTextMapHash"),
                           ("特殊描述", "specialDescTextMapHash")):
            v = mk(T, m.get(key))
            if v:
                L += ["## %s" % label, v, ""]
        n += save("gi/materials/%s-%s.md" % (m.get("id"), nm), "\n".join(L), nm, "材料", min_len=40)
    made["材料"] = n
    print("   材料 %d 篇" % n)

    # ── NPC ──
    n = 0
    for p in stream("NpcExcelConfigData.json"):
        nm = mk(T, p.get("nameTextMapHash"), 60)
        if not nm or len(nm) < 2 or "$UNRELEASED" in nm or nm.startswith("(test)"):
            continue
        L = head(nm, "NPC", ["- ID：%s" % p.get("id")])
        n += save("gi/npc/%s-%s.md" % (p.get("id"), nm), "\n".join(L), nm, "NPC", min_len=25)
    made["NPC"] = n
    print("   NPC %d 篇" % n)

    # ── 章节 ──
    n = 0
    for c in stream("ChapterExcelConfigData.json"):
        ti = mk(T, c.get("chapterTitleTextMapHash"), 80)
        if not ti:
            continue
        num = mk(T, c.get("chapterNumTextMapHash"), 40)
        L = head(ti, "任务章节", ["- 章节编号：%s" % (num or c.get("id")),
                                  "- 起止任务：%s ~ %s" % (c.get("beginQuestId"), c.get("endQuestId"))])
        n += save("gi/chapters/%s-%s.md" % (c.get("id"), ti), "\n".join(L), ti, "章节", min_len=40)
    made["章节"] = n
    print("   章节 %d 篇" % n)

    # ── 文档 ──
    n = 0
    for d in stream("DocumentExcelConfigData.json"):
        ti = mk(T, d.get("titleTextMapHash"), 80)
        if not ti:
            continue
        L = head(ti, "游戏内文档", ["- ID：%s" % d.get("id"),
                                    "- 关联任务：%s" % (",".join(str(x) for x in (d.get("questIDList") or [])) or "无")])
        n += save("gi/documents/%s-%s.md" % (d.get("id"), ti), "\n".join(L), ti, "文档", min_len=25)
    made["文档"] = n
    print("   文档 %d 篇" % n)

    # ── 成就 ──
    n = 0
    for a in stream("AchievementExcelConfigData.json"):
        ti = mk(T, a.get("titleTextMapHash"), 80) or mk(T, a.get("nameTextMapHash"), 80)
        de = mk(T, a.get("descTextMapHash"), 500)
        if not (ti or de):
            continue
        L = head(ti or ("成就 %s" % a.get("id")), "成就", ["- ID：%s" % a.get("id")])
        if de:
            L += ["## 描述", de, ""]
        n += save("gi/achievements/%s-%s.md" % (a.get("id"), ti or "成就"), "\n".join(L),
                  ti or ("成就 %s" % a.get("id")), "成就", min_len=30)
    made["成就"] = n
    print("   成就 %d 篇" % n)

    # ── 教程 / 加载提示 ──
    n = 0
    for i, t in enumerate(list(stream("TutorialExcelConfigData.json")) +
                          list(stream("LoadingTipsExcelConfigData.json"))):
        ti = mk(T, t.get("titleTextMapHash"), 80) or mk(T, t.get("tipsTitleTextMapHash"), 80)
        bd = (mk(T, t.get("detailTextMapHash")) or mk(T, t.get("tipsTextMapHash"))
              or mk(T, t.get("contentTextMapHash")))
        if not (ti or bd):
            continue
        L = head(ti or ("提示 %d" % i), "教程/加载提示")
        if bd:
            L += [bd, ""]
        n += save("gi/tips/%d-%s.md" % (i, ti or i), "\n".join(L), ti or ("提示 %d" % i),
                  "教程", min_len=30)
    made["教程"] = n
    print("   教程/提示 %d 篇" % n)

    # ── 书籍原文 ──
    n = 0
    if os.path.isdir(BOOKS):
        for fn in sorted(os.listdir(BOOKS)):
            try:
                body = io.open(os.path.join(BOOKS, fn), encoding="utf-8").read().strip()
            except Exception:
                continue
            if len(body) < 40:
                continue
            ti = fn[:-4] if fn.lower().endswith(".txt") else fn
            L = head(ti, "游戏内书籍原文")
            L.append(body)
            n += save("gi/booktext/%s.md" % fn, "\n".join(L), ti, "书籍", min_len=60)
    made["书籍"] = n
    print("   书籍原文 %d 篇" % n)

    # ── 过场字幕 ──
    n = 0
    if os.path.isdir(SUBS):
        for fn in sorted(os.listdir(SUBS)):
            try:
                body = io.open(os.path.join(SUBS, fn), encoding="utf-8").read().strip()
            except Exception:
                continue
            if len(body) < 40:
                continue
            # srt 去时间轴，只留台词
            lines = [l.strip() for l in body.split("\n")
                     if l.strip() and not re.fullmatch(r"\d+", l.strip())
                     and "-->" not in l]
            text = "\n".join(lines)
            if len(text) < 30:
                continue
            ti = fn[:-4] if fn.lower().endswith(".srt") else fn
            L = head(ti, "过场动画字幕")
            L.append(text)
            n += save("gi/subtitle/%s.md" % fn, "\n".join(L), ti, "字幕", min_len=60)
    made["字幕"] = n
    print("   过场字幕 %d 篇" % n)

    print("\n── 7.1.0 新增 ──")
    for k, v in made.items():
        print("   %-6s %6d" % (k, v))
    print("   合计 %d 篇，用时 %.0f 秒" % (sum(made.values()), time.time() - t0))
    print("本地库：%s" % gi_corpus.stats())


if __name__ == "__main__":
    main()
