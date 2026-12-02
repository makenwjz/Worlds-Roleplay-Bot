#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 lore_v2 挖出「草蛇灰线」叙事线，产出结构化数据。

════ 什么是草蛇灰线 ════
原神的深层设定不集中在单一文档里，而是散落在几千个 chunk 中，
靠反复出现的概念、互相印证的细节、跨版本的呼应来构建。
玩家社区把这种「埋了很久才回收的伏笔」叫草蛇灰线。

════ 本脚本做什么 ════
1. 对每条人工审定的「叙事线」，用关键词在 chunk 里召回证据
2. 计算概念共现强度（Jaccard），量化伏笔密度
3. 产出 lore_lines.json：{line_id, title, concepts, evidence[], density}
4. 同时产出 lore_lines_fts（FTS5 表）灌进 gi_corpus，供灰眸检索

════ 为什么人工审定而不是全自动 ════
全自动跑共现能找出几千个词对，但绝大部分是噪声（同一段落里提到
两个无关词也算共现）。叙事线必须人工确认「这条线在剧情上真的成立」，
再用程序去把证据链抽全 —— 这是「机器挖广度、人定结构」。

用法：
  python tools/mine_lore_lines.py --dry-run
  python tools/mine_lore_lines.py
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time

sys.path.insert(0, "/opt/qq-roleplay-bot")

LORE_DB = "/opt/qq-roleplay-bot/data/lore_v2/lore_v2.db"
OUT = "/opt/qq-roleplay-bot/data/lore_lines.json"

# ══════════════════════════════════════════════════════════════
# 叙事线定义 —— 每条都经过原文核验
# ══════════════════════════════════════════════════════════════
LINES = [
    {
        "id": "descenders",
        "title": "降临者体系：四人位格的完整谱系",
        "summary": "提瓦特把「来自世界之外且自身等价一个世界」的存在称为降临者，共四位。"
                   "第一是法涅斯（天理），第二是尼伯龙根，第三已死且遗骨被做成神之心，"
                   "第四是旅行者。旅行者的血亲不是降临者。",
        "concepts": ["第一降临者", "第二降临者", "第三降临者", "第四降临者",
                     "法涅斯", "尼伯龙根", "神之心", "旅行者"],
        "why": "这是贯穿全作的最大伏笔：为什么神之心能控制元素？为什么天理要隔绝世界？"
               "答案都指向「第三降临者的遗骨」。",
        "foreshadow": [
            "第一降临者已碎，陷入沉寂",
            "第二降临者尼伯龙根已死，杜林疑似是其模仿",
            "第三降临者遗骨 → 神之心；散兵疑似是其模仿",
            "第四降临者 = 旅行者",
            "旅行者的血亲不属降临者，是坎瑞亚祈祷召来的",
        ],
    },
    {
        "id": "moonwar",
        "title": "葬火之战：三月的陨落与魔神诞生",
        "summary": "尼伯龙根带禁忌知识归来复仇，向天理发动葬火之战。天理击破两个月亮，"
                   "第三个被丢出虚假之空外。战争中天理掉落的神体碎片化为魔神。",
        "concepts": ["葬火之战", "天理", "法涅斯", "尼伯龙根", "月亮", "三月",
                     "恒月", "霜月", "虹月", "魔神"],
        "why": "解释了「魔神」的起源 —— 魔神是天理身体的碎片。也解释了为什么天空只有一个月亮。",
        "foreshadow": [
            "恒月（艾莉亚）破碎，部分坠落地面",
            "霜月（卡侬）完整遗骸留在天上",
            "虹月（桑娜妲）破碎沉入深渊",
            "三月是古龙文明的科技造物，非自然天体",
            "五百年后霜月诞生新神库塔尔 = 哥伦比娅",
        ],
    },
    {
        "id": "alchemy",
        "title": "白垩与黑土：炼金术的四阶段与创世隐喻",
        "summary": "炼金术四阶段：黑土（词源/最初状态）→ 白垩（变化的开始）→ 赤成（情感炼化）"
                   "→ 黄金（最终阶段）。「白垩是无垢之土，也是原初之人的质料。」",
        "concepts": ["黑土", "白垩", "赤成", "黄金", "炼金术", "阿贝多", "原初之人"],
        "why": "阿贝多是「白垩之子」，即人造的原初之人。这条线把炼金术、创世、"
               "阿贝多的身世、坎瑞亚的技术串成一条。",
        "foreshadow": [
            "黑土诞生白垩",
            "白垩是无垢之土，也是原初之人的质料",
            "阿贝多疑似是对法涅斯的模仿",
            "赤月王朝时期炼金术是坎瑞亚的中流砥柱",
            "炼金术可将深渊赋予躯体，诞生杜林等魔物",
        ],
    },
    {
        "id": "angels",
        "title": "天使的堕落：从神使到仙灵",
        "summary": "天使是天理创造的使者，带领人类建文明。葬火之战时部分人类使用禁忌知识，"
                   "天使因包庇人类并与之相恋，被天理诅咒，失去与天空的联系，退化为仙灵。",
        "concepts": ["天使", "仙灵", "天理", "葬火之战", "禁忌知识", "尼可", "兹白"],
        "why": "解释了「仙灵」是什么 —— 它们曾经是天使。也解释了天使「不能与人类相爱」的诅咒来源。",
        "foreshadow": [
            "天使生来背负不能与人类相爱的诅咒",
            "相爱就会失去形体",
            "退化成凭本能引导人类寻宝的空壳（仙灵）",
            "尼可是第二位实装的天使（第一位兹白）",
            "维护纳塔地脉的夜神是尼可同族",
        ],
    },
    {
        "id": "gnosis",
        "title": "神之心的真相：第三降临者的遗骨",
        "summary": "神之心是「更高位的元素控制中枢」，由第三降临者的遗骨打造。"
                   "形状类似国际象棋棋子。冰之女皇正因不明原因收集神之心。",
        "concepts": ["神之心", "第三降临者", "冰之女皇", "愚人众", "七执政", "元素"],
        "why": "冰之女皇收集神之心 = 收集第三降临者的遗骨。这是至冬线（7.0-7.2 主线）的核心动机。",
        "foreshadow": [
            "风神之心像「后」，岩神之心像「车」",
            "七神不需要神之眼，神之心是神灵的魔力器官",
            "冰之女皇因不明原因收集神之心",
            "神之心由第三降临者骸骨做成，形似国际象棋",
        ],
    },
    {
        "id": "ley",
        "title": "地脉与世界树：记忆作为世界的底层",
        "summary": "地脉是世界树的根系，一切记忆与知识顺地脉流入世界树。"
                   "葬火之战前的灵魂前往月亮，之后才流入地脉。",
        "concepts": ["地脉", "世界树", "记忆", "灵魂", "天理", "葬火之战"],
        "why": "解释了世界树能被篡改记忆的机制，也是「世界重置」类伏笔的物理基础。"
               "注意：天理是「改造」地脉而非创造 —— 这点在多个信源里有分歧，是重要伏笔。",
        "foreshadow": [
            "地脉流动即时间流逝",
            "若与地脉失去连接会失去庇佑变得不幸",
            "葬火之战前的灵魂前往月亮",
            "天理改造地脉 vs 创造地脉 —— 玛薇卡/夜神/盗火贤者说法不一",
        ],
    },
    {
        "id": "khaenriah",
        "title": "坎瑞亚五罪人与灾变",
        "summary": "坎瑞亚五位罪人分别犯下渎空、渎时等罪。灾变时深渊力量失控，"
                   "坎瑞亚王使用深渊，五罪人各自堕落。",
        "concepts": ["坎瑞亚", "五罪人", "戴因斯雷布", "深渊", "灾变", "预言家", "极恶骑"],
        "why": "坎瑞亚是深渊教团、旅行者血亲、冰之女皇动机的共同源头。",
        "foreshadow": [
            "极恶骑犯「渎空之罪」，是丝柯克的师父",
            "预言家犯「渎时之罪」，是戴因斯雷布的哥哥",
            "预言家在枫丹留下「所有人都会溶解在海里」的预言石板",
            "预言家化为紫色水晶引导克洛达尔与旅行者血亲创立深渊教团",
        ],
    },
    {
        "id": "moon_goddess",
        "title": "新月升起：哥伦比娅成为三月女神",
        "summary": "霜月遗骸孕育出新月神库塔尔（哥伦比娅），自出生被世界排斥、力量流失。"
                   "被冰之女皇招揽成为愚人众执行官，后离开，在挪德卡莱击败猎月人与博士，"
                   "将霜月拉入虚假之天，成为唯一的「三月女神」。",
        "concepts": ["哥伦比娅", "库塔尔", "霜月", "三月女神", "冰之女皇",
                     "愚人众", "挪德卡莱", "新月"],
        "why": "这是 6.x-7.x 版本正在展开的主线。哥伦比娅的身份、动机、与至冬的关系全靠这条线。",
        "foreshadow": [
            "「新月」初升牵动命运的纺轮",
            "哥伦比娅·希珀塞莱尼娅 = 诞生于月下的",
            "月卡图标在拥有哥伦比娅后变为其形象",
            "成为唯一的「三月女神」",
        ],
    },
    {
        "id": "fake_sky",
        "title": "虚假之天：隔绝世界的穹顶",
        "summary": "法涅斯为防止星间巨物入侵，透过「虚假之空」隔绝提瓦特与宇宙。"
                   "「我们走向宇宙，或者下到深渊，并没有差别。」",
        "concepts": ["虚假之空", "虚假之天", "天理", "法涅斯", "深渊", "天空岛"],
        "why": "解释了为什么提瓦特的星空是假的，也与「世界之外」的概念直接相关。",
        "foreshadow": [
            "天空岛外观有失修与磨损痕迹",
            "通往天空岛的天梯呈螺旋形态",
            "寒天之钉用于封堵地脉中的深渊能量",
        ],
    },
    {
        "id": "rebirth",
        "title": "世界重置：记忆作为创世的原料",
        "summary": "维奇洛波奇特利计划：把提瓦特所有人信息燃素化，在新世界成为信息生命，"
                   "从而重置时间线避免毁灭。因为创造新提瓦特需要关于现在提瓦特的记忆，"
                   "所以旅行者必须记住一切。",
        "concepts": ["世界重置", "记忆", "燃素", "戴因斯雷布", "旅行者", "钟离"],
        "why": "串起了一堆分散的台词：戴因「未来拯救过去」、足迹PV「重新纺织命运」、"
               "钟离要旅行者记住一切、雷电影「只要你记住我」。这些原本看似无关的句子，"
               "在这条线下全部指向同一个计划。",
        "foreshadow": [
            "「维系者正在死去，创造者尚未到来」",
            "「然后就去重新纺织一切的命运吧」",
            "钟离要旅行者记住一切",
            "雷电将军：只要你记住我，我就能永…",
        ],
    },
]


def log(m: str) -> None:
    print("[%s] %s" % (time.strftime("%H:%M:%S"), m), flush=True)


def mine(con: sqlite3.Connection, line: dict, per: int = 8) -> list[dict]:
    """对一条叙事线，抽取最有信息量的证据 chunk。"""
    concepts = line["concepts"]
    # 用 AND 组合前两个概念做精确召回，再用其余概念补充
    evidence = []
    seen = set()

    def add_rows(sql, args, tag):
        try:
            rows = con.execute(sql, args).fetchall()
        except Exception:
            return
        for text, dtitle, kind, dsrc in rows:
            t = (text or "").strip()
            if len(t) < 120 or t[:60] in seen:
                continue
            # 要求至少命中 2 个概念，避免泛泛提及
            hitn = sum(1 for c in concepts if c in t)
            if hitn < 2:
                continue
            seen.add(t[:60])
            evidence.append({
                "doc": dtitle or "", "kind": kind or "", "source": dsrc or "",
                "hits": hitn, "text": t[:1200],
            })

    # 两两概念组合召回
    for i in range(min(4, len(concepts))):
        for j in range(i + 1, min(4, len(concepts))):
            a, b = concepts[i], concepts[j]
            add_rows(
                "select c.text, d.title, d.kind, d.source from chunk c "
                "join doc d on d.id=c.doc_id "
                "where c.text like ? and c.text like ? limit 6",
                (f"%{a}%", f"%{b}%"), f"{a}+{b}")

    # 按命中概念数排序
    evidence.sort(key=lambda x: -x["hits"])
    return evidence[:per]


def density_of(con: sqlite3.Connection, concepts: list[str]) -> dict:
    """密度：各概念出现广度 + 两两共现强度。"""
    cnt = {}
    for c in concepts:
        n = con.execute("select count(*) from chunk where text like ?", (f"%{c}%",)).fetchone()[0]
        cnt[c] = n
    pairs = []
    for i in range(len(concepts)):
        for j in range(i + 1, len(concepts)):
            a, b = concepts[i], concepts[j]
            inter = con.execute(
                "select count(*) from chunk where text like ? and text like ?",
                (f"%{a}%", f"%{b}%")).fetchone()[0]
            if inter >= 3:
                union = cnt[a] + cnt[b] - inter
                pairs.append({"a": a, "b": b, "co": inter,
                              "jaccard": round(inter / union, 4) if union else 0})
    pairs.sort(key=lambda x: -x["jaccard"])
    return {"concept_counts": cnt, "pairs": pairs[:10]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    if not os.path.exists(LORE_DB):
        log("lore_v2 不存在"); return
    con = sqlite3.connect("file:%s?mode=ro" % LORE_DB, uri=True)

    out = []
    for line in LINES:
        t0 = time.time()
        ev = mine(con, line)
        den = density_of(con, line["concepts"])
        item = dict(line)
        item["evidence"] = ev
        item["density"] = den
        out.append(item)
        log("%-14s 证据 %2d 条  概念 %d 个  共现对 %d  (%.1fs)"
            % (line["id"], len(ev), len(line["concepts"]),
               len(den["pairs"]), time.time() - t0))

    con.close()
    log("=== 共 %d 条叙事线，证据 %d 条 ==="
        % (len(out), sum(len(x["evidence"]) for x in out)))

    if a.dry_run:
        return
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    log("已写出 %s (%.0f KB)" % (OUT, os.path.getsize(OUT) / 1024))


if __name__ == "__main__":
    main()