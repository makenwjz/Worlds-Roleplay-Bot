#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""导入 starrail-data 的短信对话到 hsr_corpus。

════ 为什么只导 messageconversations ════
  · messageconversations：774 个会话 / 15164 条消息 / 21 万字
    —— 游戏内短信与聊天记录原文，bwiki **不收录**，是真增量
  · travellogs：265 条活动规则说明，价值低（机制文本，不是剧情）
  · characters：数值/命座/技能，灰眸明确不要这类
  · enemies / lightcones 等：同样是数值向

所以只导短信对话。

════ 处理方式 ════
每个会话聚成一篇文档：按消息顺序拼接，保留发送者标识。
一个会话可能只有 2 条消息（很短），太短的跳过。

用法：
  python tools/import_hsr_messages.py --dry-run
  python tools/import_hsr_messages.py
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import hsr_corpus  # noqa: E402

SRC = "/tmp/sr_messageconversations.json"
CONTACTS = "/tmp/sr_messagecontacts.json"


def log(m: str) -> None:
    print("[%s] %s" % (time.strftime("%H:%M:%S"), m), flush=True)


def load_contacts() -> dict:
    if not os.path.exists(CONTACTS):
        return {}
    try:
        d = json.load(open(CONTACTS, encoding="utf-8"))
        out = {}
        if isinstance(d, dict):
            for k, v in d.items():
                if isinstance(v, dict):
                    out[str(k)] = v.get("Name") or v.get("Nickname") or ""
        return out
    except Exception:
        return {}


def flatten(conv: dict, contacts: dict) -> str:
    """把一个会话的消息按顺序拼成正文。"""
    lines = []
    for sec in (conv.get("Sections") or []):
        msgs = sec.get("Messages") or {}
        if not isinstance(msgs, dict):
            continue
        # 按消息 Id 排序（Id 是递增的）
        for mid in sorted(msgs.keys(), key=lambda x: int(x) if str(x).isdigit() else 0):
            m = msgs[mid]
            if not isinstance(m, dict):
                continue
            text = str(m.get("Text") or "").strip()
            if not text:
                continue
            who = contacts.get(str(m.get("SenderContactId") or ""), "")
            kind = m.get("MessageType") or "Text"
            if kind != "Text":
                # 图片/表情/系统消息只留个标记
                continue
            lines.append(("%s：%s" % (who, text)) if who else text)
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--min-chars", type=int, default=60)
    a = ap.parse_args()

    if not os.path.exists(SRC):
        log("源文件缺失：%s" % SRC); return
    data = json.load(open(SRC, encoding="utf-8"))
    contacts = load_contacts()
    log("会话 %d 个，联系人 %d 个" % (len(data), len(contacts)))

    add = skip = 0
    for cid, conv in data.items():
        if not isinstance(conv, dict):
            continue
        text = flatten(conv, contacts)
        if len(text) < a.min_chars:
            skip += 1
            continue
        name = "短信会话-%s" % cid
        path = "starrail-data/message/%s.md" % cid
        if a.dry_run:
            add += 1
            continue
        try:
            if hsr_corpus.store(path, text, name=name, type_="游戏内短信",
                                category="短信对话", total_lines=text.count("\n") + 1):
                add += 1
            else:
                skip += 1
        except Exception as e:
            log("  失败 %s：%s" % (cid, str(e)[:50]))
            skip += 1

    log("=== 新增 %d / 跳过 %d ===" % (add, skip))
    if not a.dry_run and add:
        log("库：%s" % (hsr_corpus.stats(),))


if __name__ == "__main__":
    main()