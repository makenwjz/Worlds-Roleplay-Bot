# -*- coding: utf-8 -*-
"""补齐对话：用「普通版 TextMap」配 DialogExcel（两套文本表各管一摊）。

实测配对关系：
    TextMapCHS.json        ↔ DialogExcelConfigData  命中 41%（对话要用这份）
    TextMap_MediumCHS.json ↔ 其余所有 Excel 表      命中 ~100%
所以对话单独用普通版文本表来做。

DialogExcel 仓库里最新只到 6.7.0（7.1 没有更新版），所以这批对话文本是 6.7.0 的，
但结构（dialogId/talkerId/nextDialogs）与 7.1 主线剧情是连续的。
分组方式：talkId = dialogId // 100（游戏里的约定，已用 4.8 预制库交叉验证过）。
"""
from __future__ import annotations

import io
import json
import os
import sys
import time

import ijson

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import gi_corpus   # noqa: E402

ASSETS = "/opt/qq-roleplay-bot/data/gi_assets"
TM = "/opt/qq-roleplay-bot/data/gi_assets/TextMapCHS.json"       # 普通版（配对话）
DIALOG = os.path.join(ASSETS, "DialogExcelConfigData.json")
LIMIT = int(os.environ.get("LIMIT", "0"))


def main() -> None:
    t0 = time.time()
    T = json.load(io.open(TM, encoding="utf-8"))
    print("普通版 TextMap：%s 条（这份是配对话表的）" % format(len(T), ","))

    groups: dict[int, list] = {}
    total = joined = 0
    with io.open(DIALOG, "rb") as f:
        for e in ijson.items(f, "item"):
            total += 1
            h = e.get("talkContentTextMapHash")
            if not h:
                continue
            text = T.get(str(h))
            if not text:
                continue
            did = e.get("GFLDJMJKIKE")
            if not isinstance(did, int):
                continue
            joined += 1
            groups.setdefault(did // 100, []).append((did, e.get("talkRole") or {}, text.strip()))
            if LIMIT and len(groups) >= LIMIT:
                break

    print("扫了 %s 条对话，配上文本 %s 条，归入 %s 个对话组"
          % (format(total, ","), format(joined, ","), format(len(groups), ",")))

    made = 0
    lines_total = 0
    for talk_id, items in groups.items():
        items.sort(key=lambda x: x[0])
        if len(items) < 2:
            continue
        L = ["# 对话剧本 %s" % talk_id, "", "- 版本：原神 6.7.0 对话表（官方发布数据，仓库最新版）",
             "- 类别：游戏内对话", "- talkId：%s" % talk_id, ""]
        for did, role, text in items:
            rtype = (role or {}).get("type") or ""
            rid = (role or {}).get("id") or ""
            who = ("NPC%s" % rid) if "NPC" in rtype else ("玩家" if "PLAYER" in rtype else "旁白")
            L.append("**%s**：%s" % (who, text))
            lines_total += 1
        content = "\n".join(L).strip()
        if len(content) < 80:
            continue
        if gi_corpus.store("gi/dialogue710/%s.md" % talk_id, content,
                           name="对话 %s" % talk_id, type_="对话", category="官方对话剧本 6.7",
                           total_lines=content.count("\n") + 1, complete=True):
            made += 1

    print("生成 %d 份对话剧本，含台词 %s 行，用时 %.0f 秒"
          % (made, format(lines_total, ","), time.time() - t0))
    print("本地库：%s" % gi_corpus.stats())


if __name__ == "__main__":
    main()
