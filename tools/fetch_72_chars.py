#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抓取 7.2 新角色（米提亚/瓦列里）的完整角色页并入 gi_corpus。

════ 现状 ════
米提亚只有 2 条（87+119 字），瓦列里只有 1 条（149 字），
都只是「人物初见」的简介，没有角色详细/角色故事/语音。

════ bwiki 实况 ════
  米提亚  页面 id=176399  22382 字符 wikitext
  瓦列里  页面 id=176398
  都有 /攻略  /语音  子页面

════ 策略 ════
只取叙事内容（角色详细/角色故事N），过滤掉属性表、技能数值。
和之前 split_characters 的思路一致。
"""
import json
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import gi_corpus

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

API = "https://wiki.biligame.com/ys/api.php"


def fetch_wikitext(title: str) -> str:
    params = {"action": "parse", "page": title, "prop": "wikitext",
              "format": "json", "redirects": 1}
    url = API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=45) as r:
        d = json.loads(r.read().decode())
    return d.get("parse", {}).get("wikitext", {}).get("*", "")


def strip_wiki(s: str) -> str:
    """去掉 wiki 标记，保留可读文本。"""
    s = re.sub(r"<[^>]+>", "", s)
    s = re.sub(r"\{\{[^{}]*\}\}", "", s)
    s = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]+)\]\]", r"\1", s)
    s = re.sub(r"'{2,}", "", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


FIELDS = ["名称", "称号", "全名", "英文名称", "稀有度", "所属", "出身", "种族",
          "介绍", "神之眼描述", "元素属性", "武器类型", "命之座", "性别",
          "实装日期", "实装版本", "TAG"]


def parse_char(wt: str) -> dict:
    """解析角色页 → {字段: 值} + {章节: 正文}。"""
    out = {"info": {}, "sections": {}}
    for f in FIELDS:
        m = re.search(rf"\|{f}=([^\n|}}]+)", wt)
        if m:
            v = strip_wiki(m.group(1)).strip()
            if v:
                out["info"][f] = v

    # 角色详细
    m = re.search(r"\|?角色详细=?(.{40,6000}?)(?=\n\||\n\}\}\s*$)", wt, re.S)
    if m:
        t = strip_wiki(m.group(1))
        if len(t) > 40:
            out["sections"]["角色详细"] = t

    # 角色故事 1~10
    for i in range(1, 11):
        pat = (r"\|?角色故事" + str(i) + r"=?(.{40,4000}?)(?=\n\|\s*角色故事|\n\}\})")
        m = re.search(pat, wt, re.S)
        if m:
            t = strip_wiki(m.group(1))
            if len(t) > 40:
                out["sections"][f"角色故事{i}"] = t

    # 神之眼
    m = re.search(r"\|?神之眼=?(.{20,3000}?)(?=\n\||\n\}\})", wt, re.S)
    if m:
        t = strip_wiki(m.group(1))
        if len(t) > 20:
            out["sections"]["神之眼"] = t

    return out


def main() -> None:
    targets = ["米提亚", "瓦列里"]
    total = 0

    for name in targets:
        log = lambda m: print(f"[{name}] {m}", flush=True)
        try:
            wt = fetch_wikitext(name)
        except Exception as e:
            log(f"抓取失败：{type(e).__name__}: {e}")
            continue
        log(f"wikitext {len(wt)} 字符")
        if not wt:
            continue

        parsed = parse_char(wt)
        info = parsed["info"]
        secs = parsed["sections"]

        # 1) 主条目：基本信息 + 角色详细
        head = []
        for k in ["名称", "称号", "全名", "英文名称", "稀有度", "所属", "种族",
                  "元素属性", "武器类型", "命之座", "性别", "实装版本", "实装日期"]:
            if k in info:
                head.append(f"{k}：{info[k]}")
        if info.get("介绍"):
            head.append(f"介绍：{info['介绍']}")
        if info.get("TAG"):
            head.append(f"定位：{info['TAG']}")
        if secs.get("角色详细"):
            head.append("")
            head.append("角色详细：")
            head.append(secs["角色详细"])

        body = "\n".join(head)
        if body:
            path = f"bwiki/{name}.md"
            if gi_corpus.store(path, body, name=name, type_="角色",
                               category="原神WIKI",
                               total_lines=body.count("\n") + 1):
                total += 1
                log(f"主条目入库 {len(body)} 字")

        # 2) 拆分章节
        for sec, text in secs.items():
            if sec == "角色详细":
                continue
            new_name = f"{name}·{sec}"
            path = f"split/gi/{new_name}.md"
            if gi_corpus.store(path, text, name=new_name, type_="角色设定",
                               category="原神WIKI",
                               total_lines=text.count("\n") + 1):
                total += 1
                log(f"  {sec} 入库 {len(text)} 字")

        time.sleep(2)

    print()
    print(f"=== 共新增 {total} 条 ===")
    print(f"库：{gi_corpus.stats()}")


if __name__ == "__main__":
    main()