# -*- coding: utf-8 -*-
"""ETL：用「官方结构 + 官方文本」生成对话剧本库。

数据来源（全部来自官方发布数据）：
  · data.db（GenshinTextSearch 发布的预制库，从游戏文件建的）：26.6 万条对话，
    带说话人、talkId、所属任务 —— 这是**结构**
  · TextMapCHS.json（AnimeGameData 官方文本表，62 万条）：这是**文本**

实测只有约 44% 的对话哈希能在 TextMap 里查到（其余属于被改写过的旧字符串或另一套
哈希，试过 9 种数值变换都不成立）。所以这里**只产出能对上的部分**，对不上的一律跳过，
绝不编造。

产出：gi/dialogue/<talkId>.md —— 每个对话组一份剧本，含说话人、台词、所属任务。
"""
from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import time

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import gi_corpus   # noqa: E402

DB = "/opt/qq-roleplay-bot/data/gts_data/data.db"
TM = "/opt/qq-roleplay-bot/data/gi_assets/TextMapCHS.json"
LIMIT_TALKS = int(os.environ.get("LIMIT_TALKS", "0"))


def main() -> None:
    t0 = time.time()
    print("加载 TextMapCHS…")
    tm = json.load(io.open(TM, encoding="utf-8"))
    print("   %s 条" % format(len(tm), ","))

    con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)

    # 任务名（能对上的部分）
    quest_title = {}
    for qid, th in con.execute("select questId, titleTextMapHash from quest "
                               "where titleTextMapHash is not null and titleTextMapHash != 0"):
        t = tm.get(str(th))
        if t:
            quest_title[qid] = t.strip()
    print("   任务标题可解析：%d 个" % len(quest_title))

    talk_quest = {}
    for tid, qid in con.execute("select talkId, questId from questTalk"):
        talk_quest.setdefault(tid, qid)
    print("   talkId→quest 映射：%d 条" % len(talk_quest))

    rows = con.execute("""
        select talkId, dialogueId, talkerType, talkerId, textHash
        from dialogue
        where textHash is not null and textHash != 0
        order by talkId, dialogueId""")

    cur_talk, buf, made, skipped, lines_total = None, [], 0, 0, 0

    def flush(talk_id, items):
        nonlocal made, skipped, lines_total
        if talk_id is None or len(items) < 2:
            return
        qid = talk_quest.get(talk_id)
        head = ["# 对话剧本 %s" % talk_id, "", "- 类别：游戏内对话（官方数据）",
                "- talkId：%s" % talk_id]
        if qid and qid in quest_title:
            head.append("- 所属任务：%s（questId %s）" % (quest_title[qid], qid))
        head.append("")
        body = ["**%s**：%s" % (who, text) for who, text in items]
        content = "\n".join(head + body).strip()
        if len(content) < 80:
            skipped += 1
            return
        if gi_corpus.store("gi/dialogue/%s.md" % talk_id, content, name=("对话 %s" % talk_id),
                           type_="对话", category="官方对话剧本",
                           total_lines=content.count("\n") + 1, complete=True):
            made += 1
            lines_total += len(items)
        else:
            skipped += 1

    for talk_id, did, ttype, tid_, th in rows:
        text = tm.get(str(th))
        if talk_id != cur_talk:
            flush(cur_talk, buf)
            cur_talk, buf = talk_id, []
        if not text:
            continue
        who = "NPC%s" % (tid_ or "?") if (ttype or "").endswith("NPC") else "旁白"
        buf.append((who, text.strip()))
        if LIMIT_TALKS and made >= LIMIT_TALKS:
            break
    flush(cur_talk, buf)

    print("\n生成对话剧本 %d 份（跳过 %d），含台词 %s 行，用时 %.0f 秒"
          % (made, skipped, format(lines_total, ","), time.time() - t0))
    print("本地库：%s" % gi_corpus.stats())


if __name__ == "__main__":
    main()
