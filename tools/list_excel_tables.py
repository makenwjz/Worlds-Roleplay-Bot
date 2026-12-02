# -*- coding: utf-8 -*-
"""列出 ExcelBinOutput 全部表，找出 ETL 需要的关联表。"""
import time

import httpx

API = "https://api.github.com"
REPO = "DimbreathBot/AnimeGameData"
H = {"User-Agent": "gi-corpus-research/1.0", "Accept": "application/vnd.github+json"}

allitems = []
for page in (1, 2, 3, 4, 5):
    r = httpx.get("%s/repos/%s/contents/ExcelBinOutput" % (API, REPO),
                  params={"per_page": 1000, "page": page}, headers=H, timeout=60)
    if r.status_code != 200:
        print("HTTP %s" % r.status_code)
        break
    items = r.json()
    if not isinstance(items, list) or not items:
        break
    allitems.extend(items)
    if len(items) < 1000:
        break
    time.sleep(1)

print("ExcelBinOutput 共 %d 张表，合计 %.0f MB\n" % (
    len(allitems), sum(x.get("size", 0) for x in allitems) / 1024 / 1024))

WANT = {
    "AvatarExcelConfigData": "角色（名字/描述）",
    "NpcExcelConfigData": "NPC",
    "ReadableExcelConfigData": "书籍/文档条目",
    "QuestTalkExcelConfigData": "任务↔对话 映射",
    "TalkExcelConfigData": "对话分组",
    "TalkSentencesExcelConfigData": "对话句子",
    "BookExcelConfigData": "书籍",
    "BookSuggestionExcelConfigData": "",
    "WeaponExcelConfigData": "武器",
    "ReliquaryExcelConfigData": "圣遗物",
    "MaterialExcelConfigData": "材料",
    "FettersExcelConfigData": "角色语音",
    "FetterStoryExcelConfigData": "角色故事",
    "DocumentExcelConfigData": "文档",
    "ChapterExcelConfigData": "章节",
    "QuestExcelConfigData": "任务",
    "PlaceFetterExcelConfigData": "地点",
    "MapAreaExcelConfigData": "地图区域",
    "LoadingTipsExcelConfigData": "加载提示",
    "TutorialExcelConfigData": "教程",
    "AchievementExcelConfigData": "成就",
    "AvatarFettersExcelConfigData": "角色羁绊",
}
sizes = {x["name"]: x.get("size", 0) for x in allitems}
print("══ 我需要的关联表 ══")
need = []
for k, desc in WANT.items():
    fn = k + ".json"
    if fn in sizes:
        print("   ✅ %-38s %7.1f MB  %s" % (fn, sizes[fn] / 1024 / 1024, desc))
        need.append(fn)
    else:
        print("   ❌ %-38s 不存在  %s" % (fn, desc))

print("\n══ 体积最大的 15 张表（可能有我漏掉的）══")
for x in sorted(allitems, key=lambda y: -y.get("size", 0))[:15]:
    print("   %-44s %7.1f MB" % (x["name"], x.get("size", 0) / 1024 / 1024))
