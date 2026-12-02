#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把《日月全事》Markdown 建成结构化数据库。

════ 为什么单独建库而不是塞进 gi_corpus ════
日月全事是**考据手册**，不是游戏文本：
  · 它按「幕/节」组织叙事，有明确的时间顺序
  · 它区分「正史」（有原文佐证）与「推测」（标注【待发现】）
  · 它的价值在**章节结构**，不是段落检索
塞进 gi_corpus 会和游戏原文混在一起，检索时抢排名，也丢失了章节层级。

════ 数据库设计 ════
表：
  section  章节树（book / act / scene 三级），带 parent_id
  passage  段落正文，挂在 section 下
  concept  概念索引（哪些概念出现在哪些 section）

════ 章节解析规则 ════
  # 一级  → book  （如「章前引入：提瓦特·日月前事」）
  ## 二级 → act   （如「第四幕 3000多年前的葬火之战」）
  ### 三级 → scene（如「（一）天空的大战-三月毁灭」）

════ 来源标记 ════
  正文里带「【待发现】」「【存疑】」「疑似」的段落单独标记 uncertain=1，
  检索时可以按需过滤 —— 这是日月全事相对其他资料最重要的特性。
"""
from __future__ import annotations

import os
import re
import sqlite3
import sys
from datetime import datetime

SRC = "/opt/genshinlore_md"
DB = "/opt/qq-roleplay-bot/data/sunmoon/sunmoon.db"

BOOKS = {
    "Teyvathis": ("提瓦特通史", "通史"),
    "Mondstadt": ("蒙德", "蒙德"),
    "Liyue": ("璃月", "璃月"),
    "Inazuma": ("稻妻", "稻妻"),
    "Sumeru": ("须弥", "须弥"),
    "Fontaine": ("枫丹", "枫丹"),
    "Natlan": ("纳塔", "纳塔"),
    "Snezhnaya": ("至冬", "至冬"),
    "Khaenriah": ("坎瑞亚", "坎瑞亚"),
    "main": ("手册导读", "导览"),
    "preface": ("前言", "导览"),
    "aboutsite": ("关于本站", "导览"),
    "somewords": ("杂谈", "导览"),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS book (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    nation TEXT DEFAULT '',
    chars INTEGER DEFAULT 0,
    fetched_at TEXT
);
CREATE TABLE IF NOT EXISTS section (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id INTEGER NOT NULL,
    parent_id INTEGER,
    level INTEGER NOT NULL,          -- 1=book 2=act 3=scene
    ord INTEGER NOT NULL,
    title TEXT NOT NULL,
    path TEXT NOT NULL,              -- 「提瓦特通史 / 第四幕 葬火之战 / （一）天空的大战」
    chars INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_sec_book ON section(book_id, ord);
CREATE INDEX IF NOT EXISTS idx_sec_parent ON section(parent_id);
CREATE TABLE IF NOT EXISTS passage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    section_id INTEGER NOT NULL,
    ord INTEGER NOT NULL,
    text TEXT NOT NULL,
    chars INTEGER DEFAULT 0,
    uncertain INTEGER DEFAULT 0,     -- 含【待发现】/【存疑】/疑似
    has_quote INTEGER DEFAULT 0      -- 含引用块（原文佐证）
);
CREATE INDEX IF NOT EXISTS idx_pass_sec ON passage(section_id, ord);
CREATE INDEX IF NOT EXISTS idx_pass_unc ON passage(uncertain);
CREATE TABLE IF NOT EXISTS concept (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    section_id INTEGER NOT NULL,
    count INTEGER DEFAULT 1,
    UNIQUE(name, section_id)
);
CREATE INDEX IF NOT EXISTS idx_concept_name ON concept(name);
CREATE VIRTUAL TABLE IF NOT EXISTS passage_fts USING fts5(
    text, path UNINDEXED, section_id UNINDEXED, tokenize='trigram'
);
"""

UNCERTAIN_MARKS = ("【待发现】", "【存疑】", "【推测】", "【待考证】", "疑似", "存疑")


def log(m: str) -> None:
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), m), flush=True)


def split_sections(text: str):
    """把 markdown 拆成 (level, title, lines) 序列。"""
    out = []
    cur = None
    for line in text.split("\n"):
        m = re.match(r"^(#{1,3})\s+(.+?)\s*$", line)
        if m:
            if cur:
                out.append(cur)
            cur = [len(m.group(1)), m.group(2).strip(), []]
        else:
            if cur is None:
                cur = [0, "", []]
            cur[2].append(line)
    if cur:
        out.append(cur)
    return out


def to_passages(lines: list[str], min_chars: int = 60) -> list[dict]:
    """把行合并成段落：连续非空行成一段，遇到空行断开。"""
    blocks, buf = [], []
    for ln in lines:
        s = ln.rstrip()
        if not s.strip():
            if buf:
                blocks.append("\n".join(buf))
                buf = []
            continue
        buf.append(s)
    if buf:
        blocks.append("\n".join(buf))

    out = []
    for b in blocks:
        t = b.strip()
        # 去掉纯图片/纯分隔线/纯代码围栏
        if not t or re.fullmatch(r"(!\[.*?\]\(.*?\)|-{3,}|\s*)", t):
            continue
        if len(re.sub(r"\s", "", t)) < min_chars:
            continue
        out.append({
            "text": t,
            "chars": len(t),
            "uncertain": 1 if any(k in t for k in UNCERTAIN_MARKS) else 0,
            "has_quote": 1 if re.search(r"^>|\n>", b) or "```" in b else 0,
        })
    return out


CONCEPT_WORDS = [
    "法涅斯", "尼伯龙根", "天理", "葬火之战", "三月", "月亮", "降临者", "神之心",
    "深渊", "坎瑞亚", "愚人众", "冰之女皇", "魔神", "七执政", "世界树", "地脉",
    "天使", "仙灵", "白垩", "黑土", "炼金术", "阿贝多", "哥伦比娅", "库塔尔",
    "戴因斯雷布", "丝柯克", "旅行者", "派蒙", "钟离", "雷电将军", "温迪",
    "寒天之钉", "虚假之空", "禁忌知识", "燃素", "记忆", "轮洅", "世界重置",
    "赤王", "大慈树王", "花神", "水仙十字院", "挪德卡莱", "亥珀波瑞亚",
    "白沙皇", "莫诺马赫", "妖僧", "焚城者", "奥罗巴斯", "厄歌莉娅",
]


def main() -> None:
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    con = sqlite3.connect(DB, timeout=60)
    con.executescript(SCHEMA)
    # 重建：先清空
    for t in ("passage_fts", "concept", "passage", "section", "book"):
        con.execute(f"DELETE FROM {t}")
    con.commit()

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total_sec = total_pass = 0

    for slug, (title, nation) in BOOKS.items():
        p = os.path.join(SRC, slug + ".md")
        if not os.path.exists(p):
            log("跳过（不存在）：%s" % slug)
            continue
        text = open(p, encoding="utf-8").read()

        cur = con.execute(
            "INSERT INTO book(slug,title,nation,chars,fetched_at) VALUES (?,?,?,?,?)",
            (slug, title, nation, len(text), now))
        book_id = cur.lastrowid

        secs = split_sections(text)
        # 维护父节点栈：[level] -> section_id
        stack = {1: None, 2: None, 3: None}
        path_parts = {1: title, 2: "", 3: ""}
        ordn = 0
        for level, stitle, lines in secs:
            if level == 0:
                # 无标题的前置内容，挂到 book 级
                sec_title = "%s（卷首）" % title
                sec_path = "%s / 卷首" % title
                cur = con.execute(
                    "INSERT INTO section(book_id,parent_id,level,ord,title,path,chars)"
                    " VALUES (?,?,?,?,?,?,?)",
                    (book_id, None, 1, ordn, sec_title, sec_path, 0))
                sec_id = cur.lastrowid
            else:
                ordn += 1
                path_parts[level] = stitle
                for deeper in range(level + 1, 4):
                    path_parts[deeper] = ""
                parts = [path_parts[1]] if level >= 1 else []
                for lv in (2, 3):
                    if lv <= level and path_parts[lv]:
                        parts.append(path_parts[lv])
                sec_path = " / ".join(parts)
                parent = stack.get(level - 1) if level > 1 else None
                if level == 1:
                    parent = None
                cur = con.execute(
                    "INSERT INTO section(book_id,parent_id,level,ord,title,path,chars)"
                    " VALUES (?,?,?,?,?,?,?)",
                    (book_id, parent, level, ordn, stitle, sec_path, 0))
                sec_id = cur.lastrowid
                stack[level] = sec_id
                for deeper in range(level + 1, 4):
                    stack[deeper] = None

            total_sec += 1
            # 段落
            pass_rows = to_passages(lines)
            chars = 0
            for i, pr in enumerate(pass_rows):
                con.execute(
                    "INSERT INTO passage(section_id,ord,text,chars,uncertain,has_quote)"
                    " VALUES (?,?,?,?,?,?)",
                    (sec_id, i, pr["text"], pr["chars"], pr["uncertain"], pr["has_quote"]))
                con.execute(
                    "INSERT INTO passage_fts(text,path,section_id) VALUES (?,?,?)",
                    (pr["text"], sec_path, sec_id))
                chars += pr["chars"]
                total_pass += 1

            con.execute("UPDATE section SET chars=? WHERE id=?", (chars, sec_id))

            # 概念索引
            joined = "\n".join(x["text"] for x in pass_rows)
            for cw in CONCEPT_WORDS:
                n = joined.count(cw)
                if n:
                    con.execute(
                        "INSERT OR REPLACE INTO concept(name,section_id,count)"
                        " VALUES (?,?,?)", (cw, sec_id, n))

        con.commit()
        log("%-12s 章节 %d  段落 %d  %d 字"
            % (title, sum(1 for s in secs if s[0] > 0),
               sum(len(to_passages(s[2])) for s in secs), len(text)))

    con.commit()
    log("=== 完成：%d 节 / %d 段 ===" % (total_sec, total_pass))
    log("库大小 %.1f MB" % (os.path.getsize(DB) / 1024 / 1024))
    con.close()


if __name__ == "__main__":
    main()