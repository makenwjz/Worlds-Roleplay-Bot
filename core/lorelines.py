# -*- coding: utf-8 -*-
"""给灰眸加「叙事线」检索能力 —— 从散落的原文里拼出伏笔链。

════ 解决什么问题 ════
灰眸原来是「关键词 → 文档片段 → 喂给 LLM」。
问「第三降临者是谁」它能答，但问「为什么神之心能控制元素」
「天空为什么只有一个月亮」「钟离为什么要旅行者记住一切」，
它就答不出来 —— 因为这些问题的答案**不在任何单一文档里**，
而是分散在几十个 chunk 中，需要跨文档串联。

════ 怎么做 ════
1. 载入 lore_lines.json（10 条人工审定的叙事线）
2. 问句与叙事线做匹配：
   · 概念命中数（问句里出现几个该线的 concepts）
   · 伏笔点命中（问句与 foreshadow 文本的字符重叠）
   · 语义相似度（用已有的 embedding 模型）
3. 命中后，把「叙事线摘要 + 伏笔链 + 原文证据」一起作为证据注入

════ 为什么不是纯向量检索 ════
向量检索找的是「语义相近的片段」，但伏笔的特征恰恰是**语义上不相近**：
「钟离要旅行者记住一切」和「世界重置需要记忆」字面毫无关系。
必须先有人把这条线串起来，机器才能按图索骥。
"""
from __future__ import annotations

import json
import os
import re
import threading

from . import embed

LINES_PATH = "/opt/qq-roleplay-bot/data/lore_lines.json"
_lock = threading.Lock()
_lines = None
_line_vecs = None


def available() -> bool:
    return os.path.exists(LINES_PATH)


def _load():
    global _lines, _line_vecs
    if _lines is not None:
        return
    with _lock:
        if _lines is not None:
            return
        try:
            _lines = json.load(open(LINES_PATH, encoding="utf-8"))
        except Exception:
            _lines = []
        return


def _ensure_vectors():
    """给每条叙事线算一个 embedding（标题+摘要+伏笔）。"""
    global _line_vecs
    _load()
    if _line_vecs is not None or not _lines:
        return
    texts = []
    for ln in _lines:
        parts = [ln.get("title") or "", ln.get("summary") or ""]
        parts += ln.get("foreshadow") or []
        texts.append("\n".join(parts)[:1500])
    try:
        _line_vecs = embed.embed_batch(texts, batch_size=4)
    except Exception:
        _line_vecs = None


def _char_overlap(a: str, b: str) -> float:
    """中文按 2-gram 算重叠率，不依赖分词。"""
    def grams(s):
        s = re.sub(r"\s+", "", s or "")
        return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) >= 2 else set()
    ga, gb = grams(a), grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / min(len(ga), len(gb))


def match_lines(question: str, top_k: int = 2, min_score: float = 0.22) -> list[dict]:
    """把问句匹配到叙事线。返回按分数排序的命中。"""
    _load()
    if not _lines:
        return []
    _ensure_vectors()

    q = (question or "").strip()
    if not q:
        return []

    qvec = None
    if _line_vecs is not None:
        try:
            qvec = embed.embed(q)
        except Exception:
            qvec = None

    out = []
    for i, ln in enumerate(_lines):
        concepts = ln.get("concepts") or []
        # ① 概念命中 —— 按稀有度加权
        # 稀有概念（葬火之战 207 chunk）比常见概念（天理 795 chunk）
        # 更能定位到具体叙事线，所以权重按 log(1/count) 拉开。
        hit = [c for c in concepts if c and c in q]
        concept_s = 0.0
        if hit:
            import math
            counts = (ln.get("density") or {}).get("concept_counts") or {}
            w = 0.0
            for c in hit:
                n = counts.get(c) or 1
                # sqrt 压缩跨度：15 chunk → 5.9，795 chunk → 1.6，差 3.7 倍
                # （原来 log 是 18 倍，一个稀有词压过整条线）
                base = math.sqrt(100.0 / max(1, n))
                # 概念在线内的位置权重：作者把它写在 concepts 前面 = 是这条线的主轴。
                # 「第三降临者」在 descenders 排第 3，在 gnosis 排第 2；
                # 位置权重让主轴线拿到应得的分数。
                try:
                    pos = concepts.index(c)
                except ValueError:
                    pos = 9
                base *= max(0.5, 1.0 - pos * 0.07)
                w += base
            # 再叠加命中数量，命中 2 个概念应该明显优于 1 个
            concept_s = min(1.0, (w / 4.0) * (1.0 + 0.35 * (len(hit) - 1)))

        # ①' 标题命中 —— 问句里直接出现叙事线标题的关键字，几乎必然是该线
        title_s = _char_overlap(q, ln.get("title") or "")

        # ①'' 别名/常见问法命中
        # 有些线的核心问法不含 concepts 里的稀有词（「阿贝多的身世」只提人名，
        # 「天空为什么只有一个」不提葬火之战），靠 aliases 兜住。
        alias_s = 0.0
        for al in (ln.get("aliases") or []):
            alias_s = max(alias_s, _char_overlap(q, al))

        # ② 伏笔文本重叠
        best_overlap = 0.0
        for f in (ln.get("foreshadow") or []):
            best_overlap = max(best_overlap, _char_overlap(q, f))
        # ③ 摘要重叠
        summary_s = _char_overlap(q, ln.get("summary") or "")
        # ④ 语义相似
        sem = 0.0
        if qvec is not None:
            import numpy as np
            sem = float(np.dot(qvec, _line_vecs[i]))

        score = (concept_s * 0.32 + best_overlap * 0.12
                 + summary_s * 0.07 + max(0.0, sem) * 0.20
                 + title_s * 0.17 + alias_s * 0.22)

        if score >= min_score:
            out.append({
                "id": ln.get("id"), "title": ln.get("title"),
                "score": round(score, 4),
                "concept_hits": hit,
                "line": ln,
            })

    out.sort(key=lambda x: -x["score"])
    return out[:top_k]


def build_evidence(question: str, max_lines: int = 2,
                   max_chars: int = 5000) -> tuple[str, list[dict]]:
    """生成可直接注入 prompt 的叙事线证据块。

    返回 (evidence_text, matched_lines)
    """
    hits = match_lines(question, top_k=max_lines)
    if not hits:
        return "", []

    blocks = []
    used = 0
    for h in hits:
        ln = h["line"]
        buf = []
        buf.append("【叙事线】%s" % ln.get("title"))
        buf.append("概述：%s" % (ln.get("summary") or ""))
        if ln.get("why"):
            buf.append("为什么重要：%s" % ln["why"])
        fs = ln.get("foreshadow") or []
        if fs:
            buf.append("伏笔链：")
            for f in fs:
                buf.append("  · %s" % f)
        # 证据：取命中概念最多的两条
        evs = sorted(ln.get("evidence") or [], key=lambda x: -x.get("hits", 0))[:2]
        if evs:
            buf.append("原文佐证：")
            for e in evs:
                buf.append("  出自《%s》：%s" % (e.get("doc", ""), str(e.get("text", ""))[:700]))
        block = "\n".join(buf)
        if used + len(block) > max_chars and blocks:
            break
        used += len(block)
        blocks.append(block)

    return "\n\n".join(blocks), hits