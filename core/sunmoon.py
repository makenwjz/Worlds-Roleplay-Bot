#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""日月全事检索层 —— FTS + LIKE 双路，解决 2 字中文失配。

════ 为什么需要这层 ════
实测：FTS5 的 trigram 分词器对 **2 字中文完全失效**。
    「天使」在库里 38 条，FTS 命中 0；
    「白垩」在库里 3 条，FTS 命中 0；
    「降临者」「法涅斯」这种 3 字以上正常。
原因：trigram 按 3 字符滑窗建索引，查询串短于 3 字符时无法构造 trigram。

════ 这不是只影响日月全事 ════
gi_corpus / hsr_corpus / zzz_corpus 用的是同一个 tokenize='trigram'，
意味着「钟离」「派蒙」「流萤」这类 2 字人名在**所有库**里 FTS 都失配，
只是它们的 search() 里还有 LIKE 兜底（_candidates），才没暴露出来。

════ 本层设计 ════
  · 长于 2 字 → FTS（快、带 bm25 排序）
  · 恰好 2 字 → LIKE（走索引前缀）
  · 两路结果按「章节完整度 + 段落长度」重排
"""
from __future__ import annotations

import os
import sqlite3

DB = "/opt/qq-roleplay-bot/data/sunmoon/sunmoon.db"

# 各国别名 → slug，用于判域
_NATION_SLUGS = {
    "蒙德": "Mondstadt", "璃月": "Liyue", "稻妻": "Inazuma", "须弥": "Sumeru",
    "枫丹": "Fontaine", "纳塔": "Natlan", "至冬": "Snezhnaya",
    "坎瑞亚": "Khaenriah", "通史": "Teyvathis", "提瓦特": "Teyvathis",
}


# ── 问句分诊 ────────────────────────────────────────────────────
# 疑问词与功能词，抽词时要去掉
_STOP = (
    "为什么", "是什么", "怎么样", "怎么", "如何", "哪些", "哪个", "什么",
    "是不是", "有没有", "能不能", "可不可以", "请问", "想问", "告诉我",
    "的话", "呢", "吗", "吧", "啊", "呀", "了", "的", "和", "与", "及",
    "在", "是", "有", "会", "能", "要", "就", "都", "也", "还",
)

# 已知的原神专名/概念（命中优先）
_KNOWN = (
    "降临者", "法涅斯", "尼伯龙根", "天理", "葬火之战", "三月", "月亮", "恒月",
    "霜月", "虹月", "神之心", "深渊", "坎瑞亚", "愚人众", "冰之女皇", "魔神",
    "七执政", "世界树", "地脉", "天使", "仙灵", "白垩", "黑土", "炼金术",
    "阿贝多", "哥伦比娅", "库塔尔", "戴因斯雷布", "丝柯克", "旅行者", "派蒙",
    "钟离", "雷电将军", "温迪", "寒天之钉", "虚假之空", "禁忌知识", "燃素",
    "记忆", "赤王", "大慈树王", "花神", "水仙十字院", "挪德卡莱", "亥珀波瑞亚",
    "白沙皇", "莫诺马赫", "妖僧", "焚城者", "奥罗巴斯", "厄歌莉娅", "天钉",
    "天空岛", "月之轮", "神之眼", "凯瑞亚", "五罪人", "预言家", "极恶骑",
)


def extract_terms(question: str, max_terms: int = 3) -> list[str]:
    """从问句抽检索词。优先已知专名，其次去疑问词后的片段。"""
    q = (question or "").strip()
    if not q:
        return []

    out = []
    # 1) 已知专名，长的优先（「葬火之战」优先于「葬火」）
    for k in sorted(_KNOWN, key=len, reverse=True):
        if k in q and k not in out:
            out.append(k)
            if len(out) >= max_terms:
                return out

    # 2) 去疑问词后切片段
    rest = q
    for s in _STOP:
        rest = rest.replace(s, " ")
    frags = [f for f in rest.split() if len(f) >= 2]
    for f in frags:
        # 长片段再切：取前 2~6 字逐个试
        cands = [f] if len(f) <= 6 else [f[:n] for n in (4, 3, 2)]
        for c in cands:
            if c and c not in out and len(c) >= 2:
                out.append(c)
            if len(out) >= max_terms:
                return out[:max_terms]

    return out[:max_terms]


def available() -> bool:
    return os.path.exists(DB)


def _conn():
    return sqlite3.connect("file:%s?mode=ro" % DB, uri=True, timeout=20)


def stats() -> dict:
    if not available():
        return {"ok": False}
    try:
        con = _conn()
        out = {
            "ok": True,
            "books": con.execute("select count(*) from book").fetchone()[0],
            "sections": con.execute("select count(*) from section").fetchone()[0],
            "passages": con.execute("select count(*) from passage").fetchone()[0],
            "chars": con.execute("select sum(chars) from passage").fetchone()[0] or 0,
        }
        con.close()
        return out
    except Exception as e:
        return {"ok": False, "err": str(e)[:80]}


def _like_search(con, q: str, limit: int) -> list:
    """2 字短词的兜底。

    ⚠️ 不要用 `order by chars desc` 取候选 ——
    实测「天使」时，4454 字的尾注块（只提 1 次）永远排第一，
    真正的设定条目（58 字，提 3 次）根本进不了候选。
    LIKE 阶段只负责「把命中的都捞出来」，排序交给后面的打分函数。
    """
    like = "%" + q + "%"
    return con.execute(
        "select p.id, p.text, s.path, s.title, b.title, p.chars, p.uncertain "
        "from passage p join section s on s.id=p.section_id "
        "join book b on b.id=s.book_id "
        "where p.text like ? limit ?",
        (like, max(limit, 300))).fetchall()


def _fts_search(con, q: str, limit: int) -> list:
    # FTS 语法转义
    qq = '"' + q.replace('"', '""') + '"'
    try:
        return con.execute(
            "select p.id, p.text, s.path, s.title, b.title, p.chars, p.uncertain "
            "from passage_fts f "
            "join passage p on p.id=f.rowid "
            "join section s on s.id=p.section_id "
            "join book b on b.id=s.book_id "
            "where passage_fts match ? order by rank limit ?",
            (qq, limit)).fetchall()
    except Exception:
        return []


def search(query: str, limit: int = 5, nation: str = "") -> list[dict]:
    """检索日月全事。返回 [{text, path, section, book, chars, uncertain, score}]。"""
    q = (query or "").strip()
    if not q or not available():
        return []

    # 长问句先抽词再检索 —— 「天空为什么只有一个月亮」整串 LIKE 是 0 命中，
    # 拆出「月亮」才能命中《提瓦特通史 / 天空的大战-三月毁灭》。
    terms = [q]
    if len(q) >= 6:
        got = extract_terms(q)
        if got:
            terms = got

    try:
        con = _conn()
    except Exception:
        return []

    # 抽词成功（哪怕只有 1 个）就用抽出来的词，不要再用原问句
    if terms and terms != [q]:
        q_terms = terms
    else:
        q_terms = [q]

    # 多词：各取一批，按出现顺序合并
    if len(q_terms) > 1:
        merged, seen_pid = [], set()
        for t in q_terms:
            for r in _search_one(con, t, limit * 3):
                if r[0] not in seen_pid:
                    merged.append(r)
                    seen_pid.add(r[0])
        con.close()
        return _rank_rows(merged, q_terms[0], q_terms, limit, nation)

    # 单词：直接用抽出来的那个词检索
    rows = _search_one(con, q_terms[0], limit * 4)
    con.close()
    return _rank_rows(rows, q_terms[0], q_terms, limit, nation)


def _search_one(con, q: str, cap: int) -> list:
    rows = []
    if len(q) >= 3:
        rows = _fts_search(con, q, cap)
    if len(rows) < cap:
        seen = {r[0] for r in rows}
        for r in _like_search(con, q, cap * 4):
            if r[0] not in seen:
                rows.append(r)
                seen.add(r[0])
    return rows


def _rank_rows(rows, q: str, terms: list[str], limit: int, nation: str) -> list[dict]:
    """对候选段落打分排序。q 是主词，terms 是全部检索词。"""
    if not rows:
        return []

    # 判域加权：问句提到某国，该国的段落优先
    want_slug = ""
    for k, v in _NATION_SLUGS.items():
        if k in q:
            want_slug = v
            break
    if not want_slug and nation:
        want_slug = _NATION_SLUGS.get(nation, "")

    out = []
    for pid, text, path, stitle, btitle, chars, unc in rows:
        score = 0.0
        # 标题命中加分
        if q in (stitle or "") or q in (path or ""):
            score += 2.0
        # 段落长度：中等长度最好（太短没信息，太长稀释）
        n = chars or 0
        if 60 <= n <= 1500:
            score += 1.2          # 设定条目 / 段落的常见长度
        elif 1500 < n <= 3000:
            score += 0.9
        elif n > 3000:
            score += 0.4          # 超长块信息被稀释
        else:
            score += 0.2
        # 判域
        if want_slug and want_slug in (path or ""):
            score += 1.2
        # 有原文引用加分
        if "「" in (text or "") or "」" in (text or ""):
            score += 0.4

        # ── 可读性修正（实测踩坑）──
        # 「天使」曾命中一张魔女会表格，「哥伦比娅」命中一串尾注编号。
        # 这类块虽然含关键词，但对回答问题毫无帮助，必须降权。
        tb = text or ""
        pipe_ratio = tb.count("|") / max(1, len(tb))
        if pipe_ratio > 0.03 or "|---" in tb or "|------" in tb:
            score -= 1.5                       # 表格块
        # 尾注/编号块：「> 2 xxx > 3 yyy」连续编号
        import re as _re
        if len(_re.findall(r"(^|\n)>\s*\d+\s", tb)) >= 3:
            score -= 1.2
        # ── 关键词密度（核心信号）──
        # 「天使」曾命中一段 2000 字的无关对话（天使只出现 1 次），
        # 而真正讲天使的段落里它出现 5 次。密度比长度更能代表相关性。
        nq = tb.count(q)
        dens = nq / max(1.0, len(tb) / 200.0)     # 每 200 字出现几次
        score += min(3.5, dens * 1.6)
        if nq >= 3:
            score += 0.6

        # 散文加分：存在 40 字以上的连续句子
        if any(len(seg) >= 40 for seg in _re.split(r"[。！？\n]", tb)):
            score += 0.8
        # 脚注块（[^1] [^2] 形式）降权
        # 「资金支持」那种整段 4000 多字的尾注表，必须狠狠压下去
        fn = tb.count("[^")
        if fn >= 2:
            score -= min(4.0, 1.0 + fn * 0.3)
        # 关键词只出现 1 次的长块（>800 字）基本无关
        if nq <= 1 and len(tb) > 800:
            score -= 2.0
        # 短段落：不再一律降权 —— 设定条目本身就是短的。
        # 只对「极短且关键词只出现 1 次」的碎片降权。
        if len(tb) < 80 and nq <= 1:
            score -= 1.0

        # 存疑内容小幅降权（不是排除）
        if unc:
            score -= 0.3

        out.append({
            "text": text, "path": path, "section": stitle, "book": btitle,
            "chars": n, "uncertain": bool(unc), "score": round(score, 3),
        })

    out.sort(key=lambda x: -x["score"])
    return out[:limit]


def build_evidence(query: str, max_docs: int = 3, max_chars: int = 4000) -> str:
    """生成可注入 prompt 的证据块。"""
    docs = search(query, limit=max_docs)
    if not docs:
        return ""
    parts = ["【《日月全事》考据手册】"]
    used = 0
    for d in docs:
        block = "── 《%s》%s\n%s" % (
            d["book"], ("· " + d["section"]) if d["section"] else "",
            str(d["text"])[:1400])
        if d["uncertain"]:
            block = "[存疑] " + block
        if used + len(block) > max_chars and used > 0:
            break
        used += len(block)
        parts.append(block)
    return "\n\n".join(parts)