#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从绝区零版本公告里提取「全新角色」段，建成独立的角色条目。

════ 背景 ════
绝区零的「代理人档案」只有 120~430 字，是角色台词卡片 + CV 信息，
不含设定介绍。真正的角色定位描述藏在版本公告的「【版本全新内容】一、全新角色」里：

    • S级代理人[仪玄(命破·玄墨)]
    仪玄具有特殊的【玄墨】属性，是一名能对敌人造成无视防御贯穿伤害的输出型代理人。
    她可以通过消耗其独特的能量【闪能】获取【术法值】...

════ 提取规则 ════
  1. 定位到「全新角色」小节，到下一个「二、」或「全新音擎」为止
  2. 按 `• X级代理人[名字(属性·职业)]` 切分
  3. 每条产出：`<角色名>·角色定位`

用法：
  python tools/extract_zzz_agents.py --dry-run
  python tools/extract_zzz_agents.py
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
import time

sys.path.insert(0, "/opt/qq-roleplay-bot")
from core import zzz_corpus  # noqa: E402

DB = "/opt/qq-roleplay-bot/data/zzz_corpus/zzz_corpus.db"

# • S级代理人[仪玄(命破·玄墨)]
AGENT_RE = re.compile(
    r"[•·]\s*([SAB])级代理人\s*[\[［]([^\]］]+)[\]］]")

def log(m: str) -> None:
    print("[%s] %s" % (time.strftime("%H:%M:%S"), m), flush=True)


def extract_section(content: str) -> str:
    """截取「全新角色」到下一个二级标题之间。"""
    i = content.find("全新角色")
    if i < 0:
        return ""
    # 往后找「二、」或「全新音擎」
    rest = content[i:]
    m = re.search(r"\n\s*(二[、.]|全新音擎|全新装备|全新玩法)", rest)
    if m:
        rest = rest[:m.start()]
    return rest


def parse_agents(sec: str) -> list[tuple[str, str]]:
    """返回 [(角色名, 定位描述)]。"""
    out = []
    matches = list(AGENT_RE.finditer(sec))
    for k, m in enumerate(matches):
        raw = m.group(2).strip()
        # 「仪玄(命破·玄墨)」→ 名字只取括号前
        name = re.split(r"[(（]", raw)[0].strip()
        if not name:
            continue
        start = m.end()
        end = matches[k + 1].start() if k + 1 < len(matches) else len(sec)
        body = sec[start:end].strip()
        # 去掉后续的「※」注释行
        body = re.split(r"\n\s*※", body)[0].strip()
        if len(re.sub(r"\s", "", body)) < 30:
            continue
        out.append((name, body))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    rows = con.execute(
        "select name, content from docs where content like '%全新角色%' "
        "and category='版本公告' order by length(content) desc").fetchall()
    con.close()
    log("候选版本公告 %d 篇" % len(rows))

    add = skip = 0
    seen = set()
    for title, content in rows:
        sec = extract_section(content or "")
        if not sec:
            continue
        for name, body in parse_agents(sec):
            key = name
            if key in seen:
                skip += 1
                continue          # 同一角色在多个版本公告里出现，只留第一次
            seen.add(key)
            new_name = "%s·角色定位" % name
            path = "official/zzz/角色定位/%s.md" % name
            if a.dry_run:
                log("  [dry] %-14s %d 字  (出自《%s》)" % (name, len(body), title[:24]))
                add += 1
                continue
            try:
                if zzz_corpus.store(path, body, name=new_name, type_="官方数据",
                                    category="角色定位",
                                    total_lines=body.count("\n") + 1):
                    add += 1
                else:
                    skip += 1
            except Exception as e:
                log("  失败 %s：%s" % (name, str(e)[:40]))
                skip += 1

    log("=== 新增 %d / 跳过 %d ===" % (add, skip))
    if not a.dry_run and add:
        log("库：%s" % (zzz_corpus.stats(),))


if __name__ == "__main__":
    main()