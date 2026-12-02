# -*- coding: utf-8 -*-
"""ETL：把官方发布数据组装成灰眸的文档库。

输入（data/gi_assets/，来自 DimbreathBot/AnimeGameData 官方数据仓库）：
  TextMapCHS.json                 62 万条游戏内文本（hash → 文本）
  AvatarExcelConfigData.json      角色（167 个可玩角色）
  WeaponExcelConfigData.json      武器（287）
  ReliquaryExcelConfigData.json   圣遗物（4352）
  MaterialExcelConfigData.json    材料/物品
  FettersExcelConfigData.json     角色语音
  FetterStoryExcelConfigData.json 角色故事
  Chapter/QuestExcelConfigData    章节与任务
  DocumentExcelConfigData.json    文档（书籍）
  NpcExcelConfigData.json         NPC

输出：写进灰眸的本地库（gi_corpus.db），路径形如
  gi/characters/10000089-芙宁娜.md
  gi/weapons/11512-静水流涌之辉.md
这样灰眸引用时能给出「文件名 + 行号」，群友看得懂。

设计取舍：
  · 官方数据是**权威原文**，比第三方整理可信；但结构是「表 + 文本哈希」，
    要做一次关联（join）才能变成可读文档 —— 这个脚本就是干这个的。
  · 内存只有约 1GB，所以 TextMap 只加载一次并全程持有，各表逐个加载、用完即释放。
"""
from __future__ import annotations

import io
import json
import os
import sys
import time

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import gi_corpus   # noqa: E402

D = "/opt/qq-roleplay-bot/data/gi_assets"


def load(name):
    p = os.path.join(D, name)
    if not os.path.exists(p):
        print("   缺少 %s" % name)
        return None
    return json.load(io.open(p, encoding="utf-8"))


def tmap_get(tm, h):
    if not h:
        return ""
    return (tm.get(str(h)) or tm.get(h) or "").strip()


def clean(s, limit=20000):
    """清掉富文本标记，限制单字段长度。"""
    if not s:
        return ""
    s = s.replace("<i>", "").replace("</i>", "").replace("<color", "\u0001<color")
    import re
    s = re.sub(r"<color=[^>]*>", "", s)
    s = s.replace("</color>", "").replace("\\n", "\n")
    s = s.replace("{NICKNAME}", "旅行者").replace("#", "")
    return s[:limit].strip()


def main() -> None:
    t0 = time.time()
    print("加载 TextMapCHS…")
    tm = load("TextMapCHS.json")
    print("   %s 条文本，用时 %.0fs" % (format(len(tm), ","), time.time() - t0))
    made = 0

    # ── 角色资料 ──────────────────────────────────────────────
    avatars = load("AvatarExcelConfigData.json") or []
    name_of = {}
    for a in avatars:
        nm = clean(tmap_get(tm, a.get("nameTextMapHash")), 60)
        if nm:
            name_of[str(a.get("id"))] = nm

    stories, voices = {}, {}
    fs = load("FetterStoryExcelConfigData.json") or []
    for e in fs:
        aid = str(e.get("avatarId") or "")
        title = clean(tmap_get(tm, e.get("storyTitleTextMapHash")), 80) or \
                clean(tmap_get(tm, e.get("storyTitle2TextMapHash")), 80)
        body = clean(tmap_get(tm, e.get("storyContextTextMapHash"))) or \
               clean(tmap_get(tm, e.get("storyContext2TextMapHash")))
        if aid and (title or body):
            stories.setdefault(aid, []).append((title, body))
    del fs

    ft = load("FettersExcelConfigData.json") or []
    for e in ft:
        aid = str(e.get("avatarId") or "")
        title = clean(tmap_get(tm, e.get("voiceTitleTextMapHash")), 80)
        body = clean(tmap_get(tm, e.get("voiceFileTextTextMapHash")))
        if aid and (title or body):
            voices.setdefault(aid, []).append((title, body))
    del ft

    for a in avatars:
        aid = str(a.get("id"))
        nm = name_of.get(aid)
        if not nm:
            continue
        lines = ["# %s" % nm, "", "- 类别：原神角色", "- ID：%s" % aid,
                 "- 武器类型：%s" % (a.get("weaponType") or ""),
                 "- 稀有度：%s" % (a.get("qualityType") or ""), ""]
        desc = clean(tmap_get(tm, a.get("descTextMapHash")))
        if desc:
            lines += ["## 角色简介", desc, ""]
        if stories.get(aid):
            lines.append("## 角色故事")
            for i, (t, b) in enumerate(stories[aid], 1):
                lines.append("### %s" % (t or ("故事 %d" % i)))
                lines.append(b or "（原文为空）")
                lines.append("")
        if voices.get(aid):
            lines.append("## 角色语音")
            for t, b in voices[aid][:80]:
                lines.append("- 【%s】%s" % (t or "语音", b))
            lines.append("")
        content = "\n".join(lines).strip()
        if len(content) > 80:
            made += gi_corpus.store("gi/characters/%s-%s.md" % (aid, nm), content,
                                    name=nm, type_="角色", category=a.get("weaponType") or "",
                                    total_lines=content.count("\n") + 1, complete=True)
    print("   角色：%d 篇（其中带故事 %d、带语音 %d）" % (
        made, len(stories), len(voices)))
    del avatars

    # ── 武器 ────────────────────────────────────────────────
    n0 = made
    for w in load("WeaponExcelConfigData.json") or []:
        nm = clean(tmap_get(tm, w.get("nameTextMapHash")), 60)
        if not nm:
            continue
        lines = ["# %s" % nm, "", "- 类别：武器", "- ID：%s" % w.get("id"),
                 "- 类型：%s" % (w.get("weaponType") or ""),
                 "- 稀有度：%s 星" % (w.get("rankLevel") or ""), ""]
        d = clean(tmap_get(tm, w.get("descTextMapHash")))
        if d:
            lines += ["## 描述", d, ""]
        c = "\n".join(lines).strip()
        made += gi_corpus.store("gi/weapons/%s-%s.md" % (w.get("id"), nm), c,
                                name=nm, type_="武器", category=w.get("weaponType") or "",
                                total_lines=c.count("\n") + 1, complete=True)
    print("   武器：%d 篇" % (made - n0))

    # ── 圣遗物 ──────────────────────────────────────────────
    n0 = made
    for r in load("ReliquaryExcelConfigData.json") or []:
        nm = clean(tmap_get(tm, r.get("nameTextMapHash")), 60)
        if not nm:
            continue
        lines = ["# %s" % nm, "", "- 类别：圣遗物", "- ID：%s" % r.get("id"),
                 "- 部位：%s" % (r.get("equipType") or ""),
                 "- 套装：%s" % (r.get("setId") or ""), ""]
        d = clean(tmap_get(tm, r.get("descTextMapHash")))
        if d:
            lines += ["## 描述", d, ""]
        c = "\n".join(lines).strip()
        made += gi_corpus.store("gi/artifacts/%s-%s.md" % (r.get("id"), nm), c,
                                name=nm, type_="圣遗物", category=r.get("equipType") or "",
                                total_lines=c.count("\n") + 1, complete=True)
    print("   圣遗物：%d 篇" % (made - n0))

    # ── 材料/物品 ────────────────────────────────────────────
    n0 = made
    for m in load("MaterialExcelConfigData.json") or []:
        nm = clean(tmap_get(tm, m.get("nameTextMapHash")), 60)
        if not nm:
            continue
        lines = ["# %s" % nm, "", "- 类别：材料/物品", "- ID：%s" % m.get("id"), ""]
        for label, key in (("描述", "descTextMapHash"), ("效果", "effectDescTextMapHash"),
                           ("特殊描述", "specialDescTextMapHash"), ("类型说明", "typeDescTextMapHash")):
            v = clean(tmap_get(tm, m.get(key)))
            if v:
                lines += ["## %s" % label, v, ""]
        c = "\n".join(lines).strip()
        if len(c) > 60:
            made += gi_corpus.store("gi/materials/%s-%s.md" % (m.get("id"), nm), c,
                                    name=nm, type_="材料", category="",
                                    total_lines=c.count("\n") + 1, complete=True)
    print("   材料：%d 篇" % (made - n0))

    # ── 章节与任务 ──────────────────────────────────────────
    n0 = made
    chapters = load("ChapterExcelConfigData.json") or []
    quests = load("QuestExcelConfigData.json") or []
    by_main = {}
    for q in quests:
        by_main.setdefault(str(q.get("mainId")), []).append(q)
    del quests
    for ch in chapters:
        title = clean(tmap_get(tm, ch.get("chapterTitleTextMapHash")), 80)
        if not title:
            continue
        lines = ["# %s" % title, "", "- 类别：任务章节", "- ID：%s" % ch.get("id"), ""]
        mids = [str(x) for x in (ch.get("KMJJJPDPLKE") or [])]
        for mid in mids:
            for q in sorted(by_main.get(mid, []), key=lambda x: x.get("order") or 0):
                st = clean(tmap_get(tm, q.get("stepDescTextMapHash")), 300)
                gt = clean(tmap_get(tm, q.get("guideTipsTextMapHash")), 300)
                txt = " / ".join(x for x in (st, gt) if x)
                if txt:
                    lines.append("- [%s-%s] %s" % (mid, q.get("order"), txt))
        c = "\n".join(lines).strip()
        if len(c) > 80:
            made += gi_corpus.store("gi/quests/%s-%s.md" % (ch.get("id"), title), c,
                                    name=title, type_="任务", category="章节",
                                    total_lines=c.count("\n") + 1, complete=True)
    print("   章节任务：%d 篇" % (made - n0))
    del chapters, by_main

    # ── 文档（书籍）──────────────────────────────────────────
    n0 = made
    for d in load("DocumentExcelConfigData.json") or []:
        title = clean(tmap_get(tm, d.get("titleTextMapHash")), 80)
        if not title:
            continue
        c = "\n".join(["# %s" % title, "", "- 类别：游戏内文档/书籍", "- ID：%s" % d.get("id"), "",
                       "- 关联任务：%s" % (",".join(str(x) for x in (d.get("questIDList") or [])) or "无")])
        made += gi_corpus.store("gi/documents/%s-%s.md" % (d.get("id"), title), c,
                                name=title, type_="文档", category="",
                                total_lines=c.count("\n") + 1, complete=True)
    print("   文档：%d 篇" % (made - n0))

    # ── 教程与加载提示 ──────────────────────────────────────
    n0 = made
    tips = (load("LoadingTipsExcelConfigData.json") or []) + (load("TutorialExcelConfigData.json") or [])
    for i, t in enumerate(tips):
        title = clean(tmap_get(tm, t.get("titleTextMapHash")), 60) or "提示 %d" % i
        body = clean(tmap_get(tm, t.get("tipsTextMapHash")) or tmap_get(tm, t.get("contentTextMapHash")))
        c = "\n".join(["# %s" % title, "", "- 类别：教程/加载提示", "", body]).strip()
        if len(c) > 60:
            made += gi_corpus.store("gi/tips/%d-%s.md" % (i, title), c, name=title,
                                    type_="教程", category="", total_lines=c.count("\n") + 1)
    print("   教程/提示：%d 篇" % (made - n0))

    print("\n合计新增 %d 篇，用时 %.0f 分钟" % (made, (time.time() - t0) / 60))
    print("本地库：%s" % gi_corpus.stats())


if __name__ == "__main__":
    main()
