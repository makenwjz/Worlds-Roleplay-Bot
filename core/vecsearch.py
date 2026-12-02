# -*- coding: utf-8 -*-
"""向量检索 + RRF 融合 —— 给 gi_corpus / hsr_corpus / zzz_corpus 加语义召回。

════ 为什么需要 ════
现有检索是纯字面的：FTS5 trigram + LIKE '%整串问句%'。
实测盲区：
    问「须弥的草神叫什么」→ 抽词得 ['须弥','草神'] → 返回「须弥」「须弥探索专题」
    真正的答案「纳西妲」一个字都匹配不到。
语义检索能补上这块 —— 实测 embedding 相似度：
    「须弥的草神叫什么」 vs 「纳西妲是须弥的草神」 = 0.775
    「须弥的草神叫什么」 vs 「钟离是璃月的岩神」 = 0.402

════ 怎么融合 ════
用 RRF（Reciprocal Rank Fusion），不调权重、不需要分数归一化：
    score(d) = Σ 1 / (k + rank_i(d))
k 取 60（业界常用值，来自 Cormack et al. 2009）。

为什么不用加权求和：字面检索的 bm25 分数和余弦相似度**量纲不同**，
硬加权要调参，RRF 只看排名，天然免疫这个问题。
"""
from __future__ import annotations

import os
import sqlite3
import struct
import threading

from . import embed

RRF_K = 60
_vec_lock = threading.Lock()
_vec_ready = {}          # db_path -> bool


def available(db_path: str) -> bool:
    """库里有向量表且非空才算可用。"""
    if not embed.available():
        return False
    if not os.path.exists(db_path):
        return False
    key = db_path
    if key in _vec_ready:
        return _vec_ready[key]
    ok = False
    try:
        # 必须加载 sqlite_vec 扩展才能访问 docs_vec 虚拟表 ——
        # 直接 sqlite3.connect 后查会报 "no such module: vec0"。
        con = _connect(db_path)
        n = con.execute("select count(*) from docs_vec").fetchone()[0]
        con.close()
        ok = n > 0
    except Exception:
        ok = False
    _vec_ready[key] = ok
    return ok


def _connect(db_path: str):
    import sqlite_vec
    con = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True, timeout=30)
    con.enable_load_extension(True)
    sqlite_vec.load(con)
    con.enable_load_extension(False)
    return con


def search_vec(db_path: str, query: str, limit: int = 20) -> list[dict]:
    """纯向量检索，返回 [{path,name,category,content,score}]，score 是余弦相似度。"""
    if not query or not available(db_path):
        return []
    try:
        qv = embed.embed(query)
    except Exception:
        return []
    blob = struct.pack("%df" % len(qv), *qv.tolist())
    rows = []
    try:
        with _vec_lock:
            con = _connect(db_path)
            has_map = True
            try:
                con.execute("select 1 from vec_map limit 1")
            except Exception:
                has_map = False
            if has_map:
                # 新结构：vec_map 做 path ↔ id 映射
                rows = con.execute("""
                    select d.path, d.name, d.category, d.content, v.distance
                    from docs_vec v
                    join vec_map m on m.id = v.rowid
                    join docs d on d.path = m.path
                    where v.embedding match ? and k = ?
                    order by v.distance
                """, (blob, limit)).fetchall()
            else:
                # 旧结构：直接按 docs.rowid 关联
                rows = con.execute("""
                    select d.path, d.name, d.category, d.content, v.distance
                    from docs_vec v
                    join docs d on d.rowid = v.rowid
                    where v.embedding match ? and k = ?
                    order by v.distance
                """, (blob, limit)).fetchall()
            con.close()
    except Exception:
        return []

    out = []
    for path, name, cat, content, dist in rows:
        # vec0 的 distance 对归一化向量是 L2，转成余弦相似度便于解释
        sim = 1.0 - (dist * dist) / 2.0
        out.append({
            "path": path, "name": name or "", "category": cat or "",
            "content": content or "", "score": float(sim),
        })
    return out


# 两路的权重。字面 > 语义的理由：
#   字面命中 = 问句里的词确实出现在文档里，是「确定相关」；
#   语义命中 = 向量空间里近，可能是「看着像但不是这个」。
# 实测：1.0/1.0 平权时「代理人档案」从第 1 掉到第 3；
#       字面 1.6 / 语义 1.0 后回到第 1，且自然语言问句的收益不变。
W_LEX = 1.6
W_SEM = 1.0


def rrf_fuse(lexical: list[dict], semantic: list[dict], k: int = 30,
             limit: int = 5) -> list[dict]:
    """RRF 融合两路结果。同一 path 只留一份，内容取字面那路的（更完整）。

    k 取 30（比业界常用的 60 小）：候选集只有几十条时，
    k=60 会让头部排名差异被压平，字面冠军容易被语义近似项挤掉。
    """
    scores: dict[str, float] = {}
    docs: dict[str, dict] = {}

    for rank, d in enumerate(lexical):
        p = d.get("path") or d.get("name") or ""
        if not p:
            continue
        scores[p] = scores.get(p, 0.0) + W_LEX / (k + rank + 1)
        docs.setdefault(p, d)

    for rank, d in enumerate(semantic):
        p = d.get("path") or d.get("name") or ""
        if not p:
            continue
        scores[p] = scores.get(p, 0.0) + W_SEM / (k + rank + 1)
        if p not in docs:
            docs[p] = d
        else:
            # 两路都命中 → 记下语义分，方便排查
            docs[p].setdefault("vec_score", d.get("score"))

    ordered = sorted(scores.items(), key=lambda x: -x[1])
    out = []
    for p, s in ordered[:limit]:
        d = dict(docs[p])
        d["rrf"] = round(s, 5)
        out.append(d)
    return out