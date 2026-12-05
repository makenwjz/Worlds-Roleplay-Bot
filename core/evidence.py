#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""证据层 —— 可回查的原文证据检索。

════ 设计来源 ════
参考 https://github.com/Andrew05213/genshin-lore-research 的五个工具设计，
适配 QQ 机器人场景精简为四个。

════ 核心原则 ════
1. **字面优先**：chunk_fts 是主力，向量只用于「发现候选」。
   向量命中的结果必须能回查到 chunk 才算数 —— 相似度高 ≠ 内容相关。
2. **一切可回查**：每条证据带 source_path / line_range / sha256 / text_sha256。
   引用能精确到「哪个文件的第几行」。
3. **只读**：本模块不做任何写入。

════ 为什么用 lore_v2 而不是 gi_corpus ════
lore_v2 有完整的证据链：
  ev_source   (path, world, source_type, sha256, line_count)
  ev_window   (chunk_id, source_id, at_line, to_line, text_sha256, raw_verified)
  chunk       (doc_id, ord, heading, text)
  entity      (name, world, kind, doc_id, chunk_id)
  ev_relation (entity_name, source_id, window_id, relation_kind)

而 gi_corpus 只有一坨 content，没有坐标。
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3
from dataclasses import dataclass, field, asdict

logger = logging.getLogger("huimou.evidence")

DB = "/opt/qq-roleplay-bot/data/lore_v2/lore_v2.db"

# 证据 ID 前缀 —— 用于区分来源，也防止模型乱编
PREFIX_WINDOW = "win:"
# 2026-11-24：新入库但还没 ev_window 的 chunk 用这个前缀。
# read() 直接按 chunk.id 读，不需要证据窗口 —— 保证「新内容即刻可查」。
PREFIX_CHUNK = "c:"

# 单条证据返回正文的默认长度
DEFAULT_READ_CHARS = 1500
MAX_READ_CHARS = 6000


# ══════════════════════════════════════════════════
# 数据结构
# ══════════════════════════════════════════════════
@dataclass
class Evidence:
    """一条可回查的证据。"""
    id: str                      # "win:038d0c74c673b454"
    title: str                   # chunk.heading
    text: str                    # chunk.text（可能被截断，看 char_count）
    world: str                   # gi / hsr / zzz
    source_path: str             # 原始文件路径
    source_type: str             # official / wiki / ...
    line_range: list[int]        # [at_line, to_line]
    sha256: str                  # 源文件哈希
    text_sha256: str             # 该片段哈希
    char_count: int              # 该片段完整字符数
    doc_kind: str = ""           # character / quest / ...
    doc_title: str = ""
    verified: bool = False       # raw_verified
    # 2026-11-24：同音命中标记。
    # 用户问「炉契烬」而库里写「卢契烬」时，
    # 拼音索引能召回来，但得告诉 AI 这是同音字。
    pinyin_hit: bool = False
    matched_by: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    def brief(self, text_limit: int = 260) -> dict:
        """给 LLM 看的精简版（不含全文），显式附带可信度 tier 与中文来源说明。"""
        d = self.to_dict()
        t = d.pop("text")
        d["text_preview"] = (t or "")[:text_limit]
        d["truncated"] = len(t or "") > text_limit
        d["tier"] = _src_tier(self.source_type)
        d["source_cn"] = _src_cn(self.source_type)
        if self.pinyin_hit:
            real = self.matched_by or ""
            d["note"] = ("同音命中：库中写作「%s」。"
                         "用户输入的词与它拼音相同，"
                         "可能是错别字，引用时请用库中的写法。"
                         % (real or "（见正文）"))
        return d


def _py_of(s: str) -> str:
    """中文 → 空格分隔拼音（与建库同一套规则），
    用来把 lore_v2 带上来的「炉契烬」转成可比对的音节串。"""
    try:
        from pypinyin import lazy_pinyin
    except Exception:
        return ""
    keep = [ch for ch in (s or "") if ch.isalnum() or "\\u4e00" <= ch <= "\\u9fff"]
    if not keep:
        return ""
    return " ".join(x for x in lazy_pinyin("".join(keep)) if x and x.isalnum())


def _find_variant(text: str, pinyin: str, width: int = 6) -> str:
    """在原文里找一个与 pinyin 同音的最短子串。
    用来告诉 AI「库里写的是「卢契烬」而不是炉契烬」。
    """
    try:
        from pypinyin import lazy_pinyin
    except Exception:
        return ""
    want = (pinyin or "").strip()
    if not want or not text:
        return ""
    # 拼音音节数 ≈ 决定字形长度
    n_syl = len(want.split())
    if n_syl <= 0:
        return ""
    # 在文本里滑窗试（长度 n_syl ± 1）
    for size in (n_syl, n_syl + 1, max(2, n_syl - 1)):
        if size < 2 or size > width:
            continue
        for i in range(len(text) - size + 1):
            seg = text[i:i + size]
            if not all("\u4e00" <= ch <= "\u9fff" for ch in seg):
                continue
            if " ".join(lazy_pinyin(seg)) == want:
                return seg
    return ""


@dataclass
class ReadResult:
    """read_evidence 的返回。"""
    id: str
    text: str
    offset: int
    returned: int
    total: int
    has_more: bool
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


# ══════════════════════════════════════════════════
# 连接
# ══════════════════════════════════════════════════
def available() -> bool:
    return os.path.exists(DB)


def _conn() -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=20)
    con.row_factory = sqlite3.Row
    return con


def stats() -> dict:
    if not available():
        return {"ok": False}
    try:
        con = _conn()
        out = {
            "ok": True,
            "sources": con.execute("select count(*) from ev_source").fetchone()[0],
            "windows": con.execute("select count(*) from ev_window").fetchone()[0],
            "chunks": con.execute("select count(*) from chunk").fetchone()[0],
            "entities": con.execute("select count(*) from entity").fetchone()[0],
            "relations": con.execute("select count(*) from ev_relation").fetchone()[0],
            "worlds": [r[0] for r in con.execute(
                "select distinct world from doc order by world")],
        }
        con.close()
        return out
    except Exception as e:
        return {"ok": False, "err": str(e)[:80]}


# ══════════════════════════════════════════════════
# 内部：从 window_id 取完整证据
# ══════════════════════════════════════════════════
_SEL = """
select w.id as win_id, w.at_line, w.to_line, w.text_sha256, w.raw_verified,
       c.heading, c.text, c.chars as chunk_chars,
       s.path, s.world, s.source_type, s.sha256,
       d.kind as doc_kind, d.title as doc_title
from ev_window w
join chunk c on c.id = w.chunk_id
join ev_source s on s.id = w.source_id
join doc d on d.id = c.doc_id
"""


def _row_to_ev(r: sqlite3.Row, text_limit: int = 0) -> Evidence:
    text = r["text"] or ""
    full_len = len(text)
    if text_limit and full_len > text_limit:
        text = text[:text_limit]
    return Evidence(
        id=PREFIX_WINDOW + r["win_id"][:16],
        title=(r["heading"] or "").strip(),
        text=text,
        world=r["world"] or "",
        source_path=r["path"] or "",
        source_type=r["source_type"] or "",
        line_range=[r["at_line"] or 0, r["to_line"] or 0],
        sha256=(r["sha256"] or "")[:16],
        text_sha256=(r["text_sha256"] or "")[:16],
        char_count=full_len,
        doc_kind=r["doc_kind"] or "",
        doc_title=r["doc_title"] or "",
        verified=bool(r["raw_verified"]),
    )


def _rank_like_rows(rows: list, q: str, cap: int) -> list:
    """给候选切片打分排序（LIKE 是无序召回，必须在这里重排）。

    为什么需要：LIKE 只判断「正文里出现过这个词」，命中面极宽。
    「钟离」在任务对话里出现一次算命中，在角色档案里出现几十次也算命中 ——
    但只有后者能回答问题。

    排序依据：
      1. 标题完全等于关键词（钟离 / 钟离.md / 钟离（须弥）） → 专门条目
      2. 标题包含关键词（钟离的对话 / 钟离语音）              → 主题相关
      3. 小节标题命中（角色故事5 / 角色语音）
      4. 正文词频（封顶 8 次，防止长文刷分）
      5. 切片长度（有实质内容 vs 只有字段行）
      6. 官方来源优先
      7. 类目优先级（角色/任务 > 考据 > 材料/成就）
    """
    qq = (q or "").strip()
    if not qq or not rows:
        return list(rows)[:cap]

    kind_pri = {"character": 0, "quest": 0, "dialogue": 1, "book": 1,
                "treatise": 1, "subtitle": 2, "wiki": 2, "quest_bulk": 2,
                "relic": 3, "lightcone": 3, "weapon": 3, "loading": 3,
                "bbs": 3, "chapter": 4, "lore": 4, "document": 5,
                "achievement": 5, "npc": 5}
    src_pri = {"official": 0, "wiki": 1}

    scored = []
    for r in rows:
        try:
            title = (r["doc_title"] or "").strip()
            head = (r["heading"] or "").strip()
            text = r["text"] or ""
            score = 0.0

            bare = title
            for suf in (".md", ".markdown"):
                if bare.endswith(suf):
                    bare = bare[:-len(suf)]
            bare = re.sub(r"[（(][^）)]*[）)]$", "", bare).strip()

            if bare == qq:
                score += 100.0                     # 标题就叫这个 → 专门条目
            elif qq in title:
                score += 40.0

            if head == qq:
                score += 25.0
            elif qq in head:
                score += 10.0

            score += min(text.count(qq), 8) * 3.0  # 词频
            score += min(len(text), 1000) / 50.0   # 长度
            score -= src_pri.get(r["source_type"] or "", 2) * 6.0
            score -= kind_pri.get(r["doc_kind"] or "", 6) * 2.0
            scored.append((score, r))
        except Exception:
            scored.append((0.0, r))

    scored.sort(key=lambda x: -x[0])
    return [r for _, r in scored[:cap]]


def _has_title_hit(rows: list, q: str) -> bool:
    """字面结果里有没有「标题就叫这个」的条目。

    有 → 命中了专门条目（钟离.md），不需要语义补；
    没有 → 只是正文顺带提到，补语义候选能救回「草神→纳西妲」这类。
    """
    qq = (q or "").strip()
    if not qq:
        return False
    try:
        for r in rows:
            if any(qq in (t or "") for t in (r["doc_title"] or "", r["heading"] or "")):
                return True
    except Exception:
        return True          # 判断不了就当命中，保持原行为
    return False


# ══════════════════════════════════════════════════
# 1. search —— 找候选
# ══════════════════════════════════════════════════
# ═════════════════════════════════════════════════
# 内部：按 chunk_id 批量取证据（带坐标）
# ═════════════════════════════════════════════════
# 注意 LEFT JOIN：新入库的 chunk 可能还没 ev_window。
# 那种情况返回 win_id=NULL，上层用 c:<chunk_id> 当 id（read 认得）。
_SEL_BY_CHUNK = """
select c.id as chunk_id, w.id as win_id, w.at_line, w.to_line,
       w.text_sha256, w.raw_verified,
       c.heading, c.text, c.chars as chunk_chars,
       s.path, s.world, s.source_type, s.sha256,
       d.kind as doc_kind, d.title as doc_title
from chunk c
join doc d on d.id = c.doc_id
left join ev_window w on w.chunk_id = c.id
left join ev_source s on s.id = w.source_id
where c.id in ({ph})
"""


def _chunks_to_evidence(con, chunk_ids: list, text_limit: int = 220,
                        world: str = "gi") -> dict:
    """chunk_id -> Evidence。保留原顺序由调用方决定。"""
    out: dict = {}
    ids = [int(x) for x in chunk_ids if x]
    if not ids:
        return out
    ph = ",".join("?" * len(ids))
    try:
        rows = con.execute(_SEL_BY_CHUNK.format(ph=ph), ids).fetchall()
    except Exception as e:
        logger.debug("[evidence] 批量取证据失败：%s", e)
        return out

    for r in rows:
        text = r["text"] or ""
        full_len = len(text)
        shown = text
        if text_limit and full_len > text_limit:
            shown = text[:text_limit]
        win = r["win_id"]
        # 有窗口 → win:<16位> ；没窗口 → c:<chunk_id>（新入库的内容）
        eid = (PREFIX_WINDOW + win[:16]) if win else ("c:%d" % r["chunk_id"])
        out[r["chunk_id"]] = Evidence(
            id=eid,
            title=(r["heading"] or "").strip(),
            text=shown,
            world=r["world"] or world or "",
            source_path=r["path"] or "",
            source_type=r["source_type"] or "",
            line_range=[r["at_line"] or 0, r["to_line"] or 0],
            sha256=(r["sha256"] or "")[:16],
            text_sha256=(r["text_sha256"] or "")[:16],
            char_count=full_len,
            doc_kind=r["doc_kind"] or "",
            doc_title=r["doc_title"] or "",
            verified=bool(r["raw_verified"]) if win else False,
        )
    return out


# ═════════════════════════════════════════════════
# 1. search —— 收敛到 lore_v2（单一排序入口）
# ═════════════════════════════════════════════════
def search(query: str, world: str = "gi", limit: int = 8,
           text_limit: int = 220) -> list[Evidence]:
    """按关键词搜证据。排序**完全交给 lore_v2**。

    2026-11-24 重构：
      原来这里自己写了一套 FTS+LIKE 排序，与 lore_v2._rank_key 不一致，
      导致「agent 搜不到角色档案」。现在直接用 lore_v2
      那套四层排序，两个入口给出的结果完全一致。

    query 应该是短关键词（「钟离」「岩王帝君」），不是整句问题。
    """
    q = (query or "").strip()
    if not q or not available():
        return []

    # ── 主路径：lore_v2 排序 ──
    try:
        from core import lore_v2
        if lore_v2.available():
            ranked = lore_v2.search(world, q, limit=max(limit, 1) * 2)
            if ranked:
                # path 形如 "gi/wiki/bwiki/钟离.md#c12345"
                pairs = []
                for d in ranked:
                    p = str(d.get("path") or "")
                    cid = 0
                    if "#c" in p:
                        try:
                            cid = int(p.rsplit("#c", 1)[1])
                        except Exception:
                            cid = 0
                    pairs.append((cid, d))
                ids = [c for c, _ in pairs if c]
                if ids:
                    try:
                        con = _conn()
                    except Exception:
                        con = None
                    evmap = {}
                    if con is not None:
                        try:
                            evmap = _chunks_to_evidence(con, ids, text_limit, world)
                        finally:
                            con.close()
                    if evmap:
                        out = []
                        for cid, d in pairs:
                            ev = evmap.get(cid)
                            if ev is None:
                                continue
                            # lore_v2 已经把切片内容拼好了（含小节标题），
                            # 这里用它的版本，保证两个入口文本一致。
                            body = str(d.get("content") or "")
                            if body:
                                ev.text = body if not text_limit else body[:text_limit]
                                ev.char_count = len(body)
                            if not ev.source_type:
                                ev.source_type = "official" if d.get("official") else "wiki"
                            # 同音命中标记（由 lore_v2 带上来）
                            if d.get("_pinyin_hit"):
                                # 2026-11-24：用**完整正文**找同音变体。
                                # 之前用截断后的 text 找不到 ——
                                # 「卢契烬」往往在正文 80 字之外。
                                ev.pinyin_hit = True
                                _hit_q = str(d.get("_pinyin_hit"))
                                _want = _py_of(_hit_q)
                                _variant = _find_variant(body or "", _want) if _want else ""
                                ev.matched_by = _variant or _hit_q
                            out.append(ev)
                            if len(out) >= limit:
                                break
                        if out:
                            return out
    except Exception as e:
        logger.warning("[evidence] lore_v2 检索失败，退回字面：%s: %s",
                       type(e).__name__, e)

    # ── 兜底：原字面检索（lore_v2 不可用时）──
    return _literal_search_evidence(q, world, limit, text_limit)


def _literal_search_evidence(query: str, world: str, limit: int,
                             text_limit: int) -> list[Evidence]:
    """字面兜底检索。仅在 lore_v2 不可用时走这里。"""
    try:
        con = _conn()
    except Exception as e:
        logger.debug("[evidence] 连接失败：%s", e)
        return []
    try:
        rows = _literal_search(con, query, world, limit)
        return [_row_to_ev(r, text_limit) for r in rows[:limit]]
    except Exception as e:
        logger.warning("[evidence] 字面检索失败：%s: %s", type(e).__name__, e)
        return []
    finally:
        con.close()


# trigram 分词器要求查询串至少 3 个字符 —— 实测：
#   FTS「钟离」（2字）→ 0 条，但 LIKE %钟离% → 1487 条
# 原神角色名大量是 2 字（钟离/温迪/派蒙/胡桃/甘雨/魈），必须走 LIKE 兜底。
#
# ⚠️ 2026-11-24 修：这个常量在重构 search() 时被整段替换切掉了，
# 导致 _literal_search 抛 NameError，所有字面兜底检索失效。
# 线上实测：「炉契烬」那次就是这个错误（详见 09:17:32 日志）。
_TRIGRAM_MIN = 3


# ═════════════════════════════════════════════════
# 索引层（2026-11-24）—— 字面检索全走索引，不再猜词
# ═════════════════════════════════════════════════
#
# 旧做法的问题：trigram 对 2 字词恒为 0 命中（实测 FTS('钟离')=0 但 LIKE=1489），
# 于是为 2 字词另写了一套「拆词 / 抽顶名词」的补丁 —— 那是错的方向。
# 现在建两张独立索引表，抓紧查不再猜。
_BIGRAM_TABLE = "chunk_bigram"
_PINYIN_TABLE = "chunk_pinyin"
_INDEX_CACHE: dict = {}


def _has_table(con, name: str) -> bool:
    if name in _INDEX_CACHE:
        return _INDEX_CACHE[name]
    ok = False
    try:
        ok = con.execute(
            "select 1 from sqlite_master where type='table' and name=?", (name,)
        ).fetchone() is not None
    except Exception:
        ok = False
    _INDEX_CACHE[name] = ok
    return ok


def _bigrams(s: str) -> list:
    """文本 → 2 字词元列表。"""
    s = "".join(ch for ch in (s or "") if ch.strip())
    return [s[i:i + 2] for i in range(len(s) - 1)] if len(s) >= 2 else []


def _pinyin_phrase(s: str) -> str:
    """中文 → 空格分隔的音节串（与建库时同一套规则）。"""
    try:
        from pypinyin import lazy_pinyin
    except Exception:
        return ""
    keep = [ch for ch in (s or "")
            if ch.isalnum() or "\u4e00" <= ch <= "\u9fff"]
    if not keep:
        return ""
    return " ".join(p for p in lazy_pinyin("".join(keep)) if p and p.isalnum())


def _fts_phrase_expr(tokens: list) -> str:
    """构造 FTS5 短语查询："a b c" 要求三个 token 连续出现。"""
    safe = [t.replace('"', '""') for t in tokens if t]
    return '"%s"' % " ".join(safe) if safe else ""


def _index_search(con, q: str, world: str, cap: int) -> tuple[list, str]:
    """走索引检索。返回 (命中的 chunk_id 列表, 命中方式)。"""
    q = (q or "").strip()
    if not q:
        return [], ""

    # ① 3 字以上：trigram FTS
    if len(q) >= 3 and _has_table(con, "chunk_fts"):
        expr = _fts_phrase_expr([q])
        if expr:
            try:
                ids = [r[0] for r in con.execute(
                    "select rowid from chunk_fts where chunk_fts match ? limit ?",
                    (expr, cap))]
                if ids:
                    return ids, "trigram"
            except Exception as e:
                logger.debug("[evidence] trigram 失败：%s", e)

    # ② 2 字：bigram 短语
    if len(q) == 2 and _has_table(con, _BIGRAM_TABLE):
        toks = _bigrams(q)
        expr = _fts_phrase_expr(toks)
        if expr:
            try:
                ids = [r[0] for r in con.execute(
                    "select rowid from %s where %s match ? limit ?"
                    % (_BIGRAM_TABLE, _BIGRAM_TABLE), (expr, cap))]
                if ids:
                    return ids, "bigram"
            except Exception as e:
                logger.debug("[evidence] bigram 失败：%s", e)

    # ③ 任意长度：拼音音节短语（同音容错，兜底）
    if _has_table(con, _PINYIN_TABLE):
        py = _pinyin_phrase(q)
        if py:
            expr = _fts_phrase_expr(py.split())
            if expr:
                try:
                    ids = [r[0] for r in con.execute(
                        "select rowid from %s where %s match ? limit ?"
                        % (_PINYIN_TABLE, _PINYIN_TABLE), (expr, cap))]
                    if ids:
                        return ids, "pinyin"
                except Exception as e:
                    logger.debug("[evidence] pinyin 失败：%s", e)

    return [], ""


def _index_status() -> dict:
    """索引层状态（供 doc_stats 展示）。"""
    out = {"trigram": False, "bigram": False, "pinyin": False}
    try:
        con = _conn()
    except Exception:
        return out
    try:
        out["trigram"] = _has_table(con, "chunk_fts")
        out["bigram"] = _has_table(con, _BIGRAM_TABLE)
        out["pinyin"] = _has_table(con, _PINYIN_TABLE)
    finally:
        con.close()
    return out


def _literal_search(con, q: str, world: str, limit: int) -> list[sqlite3.Row]:
    """字面检索：FTS（长词）+ LIKE（短词）双路。

    为什么不只用 FTS：trigram 对 2 字中文完全失效。
    为什么不只用 LIKE：长词用 FTS 更快且有 bm25 排序。
    """
    cap = limit * 3
    rows: list[sqlite3.Row] = []
    seen: set[int] = set()

    def add(rs):
        for r in rs:
            if r["win_id"] not in seen:
                rows.append(r)
                seen.add(r["win_id"])

    # ① 长度 >= 3 走 FTS
    if len(q) >= _TRIGRAM_MIN:
        fq = '"' + q.replace('"', '""') + '"'
        sql = _SEL + """
        where s.world = ? and c.id in (
            select rowid from chunk_fts where chunk_fts match ?
        )
        limit ?
        """
        try:
            add(con.execute(sql, (world, fq, cap)).fetchall())
        except Exception as e:
            logger.debug("[evidence] FTS 失败，退化 LIKE：%s", e)

    # ② 短词，或 FTS 结果不足 → 两阶段 LIKE 补充
    if len(q) < _TRIGRAM_MIN or len(rows) < limit:
        _pat = f"%{q}%"

        # ── 阶段 A：标题命中该词的文档（专门条目）──
        # doc 表只有 6 万行，title LIKE 走 idx_doc_title，14ms 左右。
        # 这一步是「钟离.md 必须排在引蝶之章前面」的关键。
        try:
            doc_ids = [r[0] for r in con.execute(
                "select id from doc where world=? and title like ? limit 24",
                (world, _pat)).fetchall()]
            if doc_ids:
                ph = ",".join("?" * len(doc_ids))
                add(con.execute(
                    _SEL + " where c.doc_id in (%s) limit ?" % ph,
                    [*doc_ids, cap * 2]).fetchall())
        except Exception as e:
            logger.debug("[evidence] 标题阶段失败：%s", e)

        # ── 阶段 B：正文 LIKE 兜底 ──
        #
        # ⚠️ 2026-11-24 修（性能）：LIKE 是**全表扫**，16 万块实测 1.5 秒。
        #   而 FTS 命中同样的词只要 1ms。原来的写法不管 FTS 结果够不够都跑一遍，
        #   于是「诗篇断章」「仅此一着」这类 4 字词每次都要 1.6 秒 —— 
        #   agent 一轮 6 次工具就是 10 秒白白烧掉。
        #
        #   现在的判据（两条都要满足才跑 LIKE）：
        #     1. 结果还不够（len(rows) < limit）—— 够了就别扫
        #     2. 查询串不太长（<= 12 字）—— 长串几乎不可能作为连续子串出现，
        #        却要全表扫（实测「钟离是谁」1572ms 且 0 命中）
        if len(rows) < limit and len(q) <= 12:
            try:
                add(con.execute(
                    _SEL + " where s.world = ? and c.text like ? limit ?",
                    (world, _pat, cap * 2)).fetchall())
            except Exception as e:
                logger.debug("[evidence] LIKE 失败：%s", e)
        elif len(rows) >= limit:
            logger.debug("[evidence] FTS 已足够（%d 条），跳过 LIKE 全表扫", len(rows))

        # ── 阶段 C：Python 侧精排 ──
        # SQL 不做 ORDER BY（太慢），但返回顺序仍是 rowid，
        # 所以必须在这里按「标题命中 > 词频 > 长度 > 来源 > 类目」重排。
        rows = _rank_like_rows(rows, q, cap) if len(rows) > cap else rows

    return rows


def _semantic_candidates(con, q: str, world: str, limit: int) -> list[sqlite3.Row]:
    """语义候选 —— 只用于发现，结果必须能回查到 chunk 才算数。

    为什么这么保守：实测向量相似度高 ≠ 内容相关。
    「原神 7.2 新角色」曾命中「原（汉语文字）_百度百科」。
    """
    if limit <= 0:
        return []
    try:
        from core import embed, vecsearch
        if not vecsearch.available():
            return []
        hits = vecsearch.search_vec(DB, q, limit=limit * 2)
        if not hits:
            return []
        # hits 里是 (path/rowid, score)，需要映射回 chunk
        # vecsearch 的表结构因库而异，这里用保守做法：拿 path 反查 chunk
        ids = []
        for h in hits:
            key = h[0] if isinstance(h, (list, tuple)) else h
            ids.append(key)
        if not ids:
            return []
        ph = ",".join("?" * len(ids))
        sql = _SEL + f" where s.world = ? and c.id in ({ph}) limit ?"
        return list(con.execute(sql, [world, *ids, limit]))
    except Exception as e:
        logger.debug("[evidence] 语义候选失败（忽略）：%s", e)
        return []


# ══════════════════════════════════════════════════
# 2. read —— 读正文（支持续读）
# ══════════════════════════════════════════════════
def read(ev_id: str, offset: int = 0,
         limit: int = DEFAULT_READ_CHARS) -> ReadResult | None:
    """按 ID 读证据正文。支持 offset 续读长档案。

    offset/limit 单位是字符，不是行。
    """
    # c:<chunk_id> —— 新入库、尚无证据窗口的内容，按 chunk 直读
    _cid = _chunk_id_of(ev_id)
    if _cid:
        return _read_by_chunk(_cid, offset, limit)

    raw = _strip_prefix(ev_id)
    if not raw or not available():
        return None

    limit = max(100, min(MAX_READ_CHARS, int(limit)))
    offset = max(0, int(offset))

    try:
        con = _conn()
    except Exception:
        return None
    try:
        row = con.execute(_SEL + " where w.id like ? limit 1", (raw + "%",)).fetchone()
        if not row:
            return None
        ev = _row_to_ev(row)
        full = ev.text
        total = len(full)
        chunk = full[offset:offset + limit]
        return ReadResult(
            id=ev.id,
            text=chunk,
            offset=offset,
            returned=len(chunk),
            total=total,
            has_more=(offset + len(chunk)) < total,
            meta={
                "title": ev.title or ev.doc_title,
                "doc_title": ev.doc_title or ev.title,
                "world": ev.world,
                "source_path": ev.source_path,
                "source_type": ev.source_type,
                "source_cn": _src_cn(ev.source_type),
                "tier": _src_tier(ev.source_type),
                "line_range": ev.line_range,
                "sha256": ev.sha256,
                "text_sha256": ev.text_sha256,
                "doc_kind": ev.doc_kind,
                "verified": ev.verified,
            },
        )
    except Exception as e:
        logger.debug("[evidence] 读取失败：%s", e)
        return None
    finally:
        con.close()


# 证据 ID 的合法长度下限 —— 16 位十六进制前缀。
# 实测过的严重 bug：过滤非 hex 字符后 'nonexistent' 只剩 'e'，
# 于是 LIKE 'e%' 匹配到了任意一条证据，read 返回了完全无关的内容。
_MIN_ID_LEN = 8


def _chunk_id_of(ev_id: str) -> int:
    """`c:12345` -> 12345；否则 0。"""
    s = (ev_id or "").strip()
    if not s.startswith(PREFIX_CHUNK):
        return 0
    tail = s[len(PREFIX_CHUNK):].strip()
    if not tail.isdigit():
        return 0
    try:
        return int(tail)
    except Exception:
        return 0


def _read_by_chunk(chunk_id: int, offset: int, limit: int) -> ReadResult | None:
    """按 chunk_id 读正文（不需要 ev_window）。"""
    if not available():
        return None
    limit = max(100, min(MAX_READ_CHARS, int(limit)))
    offset = max(0, int(offset))
    try:
        con = _conn()
    except Exception:
        return None
    try:
        got = _chunks_to_evidence(con, [chunk_id], text_limit=0)
        ev = got.get(chunk_id)
        if ev is None:
            return None
        full = ev.text
        total = len(full)
        chunk = full[offset:offset + limit]
        return ReadResult(
            id=ev.id,
            text=chunk,
            offset=offset,
            returned=len(chunk),
            total=total,
            has_more=(offset + len(chunk)) < total,
            meta={
                "title": ev.title or ev.doc_title,
                "doc_title": ev.doc_title or ev.title,
                "world": ev.world,
                "source_path": ev.source_path,
                "source_type": ev.source_type,
                "source_cn": _src_cn(ev.source_type),
                "tier": _src_tier(ev.source_type),
                "line_range": ev.line_range,
                "sha256": ev.sha256,
                "text_sha256": ev.text_sha256,
                "doc_kind": ev.doc_kind,
                "verified": ev.verified,
            },
        )
    except Exception as e:
        logger.debug("[evidence] 按 chunk 读取失败：%s", e)
        return None
    finally:
        con.close()


# ═════════════════════════════════════════════════
# 库结构导航（2026-11-24）—— 让 AI 看见「库里有什么」
# ═════════════════════════════════════════════════
# ══ 来源可靠性分档（2026-11-24 修正）══
#
# 修正原因：上一版把 wiki-bwiki 标成「官方WIKI」，
# 但它首片自述就是「- 类别：原神考据 - 来源：Bwiki」，
# 全库 13519 个切片里带着「非官方」字样。
# 这个错标签会诱导 AI 把考据当定论引用。
#
# 现在按可信度分三档，tier 小的优先：
#   1 一级·官方原文   official-excel / official-yatta / official-curated
#   1 一级·游戏内文本   gi-corpus-import（任务对话原文，但可能是旧版本）
#   2 二级·社匾考据   wiki-bwiki / wiki-riyue / wiki-moegirl
#   3 三级·综合论述   treatise-generated（推断为主，最弱）
_OFFICIAL_SRC = ("official-excel", "official-yatta", "official-curated")
_SRC_CN = {
    "official-excel": "一级·官方数据（Excel）",
    "official-yatta": "一级·官方数据（Yatta）",
    "official-curated": "一级·官方整理",
    "gi-corpus-import": "一级·游戏内对话",
    "wiki-bwiki": "二级·社区考据（Bwiki）",
    "wiki-riyue": "二级·日月全事（考据手册）",
    "wiki-moegirl": "二级·萌娘百科",
    "treatise-generated": "三级·综合论述（推断）",
}
_SRC_TIER = {
    "official-excel": 1, "official-yatta": 1, "official-curated": 1,
    "gi-corpus-import": 1,
    "wiki-bwiki": 2, "wiki-riyue": 2, "wiki-moegirl": 2,
    "treatise-generated": 3,
}


def _src_cn(src: str) -> str:
    s = (src or "").strip()
    if s in _SRC_CN:
        return _SRC_CN[s]
    sl = s.lower()
    if "official" in sl or "ingame" in sl:
        return "一级·官方原文"
    if "wiki" in sl or "miyoushe" in sl or "riyue" in sl or "moegirl" in sl:
        return "二级·社区考据"
    if "treatise" in sl:
        return "三级·综合论述"
    return "未标来源（%s）" % (s or "?")


def _src_tier(src: str) -> int:
    s = (src or "").strip()
    if s in _SRC_TIER:
        return _SRC_TIER[s]
    sl = s.lower()
    if "official" in sl or "ingame" in sl:
        return 1
    if "wiki" in sl or "miyoushe" in sl or "riyue" in sl or "moegirl" in sl:
        return 2
    return 3


def _is_official(src: str) -> bool:
    return (src or "") in _OFFICIAL_SRC


def _first_line(text: str, n: int = 60) -> str:
    """取首行有实质内容的摘要。"""
    for ln in (text or "").split("\n"):
        ln = ln.strip().lstrip("#").strip()
        if len(ln) >= 8:
            return ln[:n]
    for ln in (text or "").split("\n"):
        ln = ln.strip()
        if ln:
            return ln[:n]
    return ""


def browse_docs(world: str = "gi", kind: str = "", pattern: str = "",
                limit: int = 30) -> list[dict]:
    """列出文档目录。

    pattern 是标题包含的子串（LIKE），不是正则。
    读 idx_doc_world_kind + idx_doc_title，6 万行表上实测十几毫秒。
    """
    if not available():
        return []
    w = (world or "gi").strip() or "gi"
    k = (kind or "").strip()
    pat = (pattern or "").strip()
    try:
        n = max(1, min(200, int(limit)))
    except Exception:
        n = 30

    # 2026-11-24：用 doc_title_clean 展示，避免「钟离.md / 钟离（须弥）」
    # 这类同一条目的多种写法让 AI 以为库里有好几篇不同文档。
    sql = ("select d.id, d.world, d.kind, d.source, d.path, d.title,"
           " coalesce(nullif(d.title_clean,''), d.title) as title_clean,"
           " d.chunks, d.chars, d.canon_version, d.fetched_at "
           "from doc d where d.world = ?")
    args: list = [w]
    if k:
        sql += " and d.kind = ?"
        args.append(k)
    if pat:
        sql += " and d.title like ?"
        args.append("%" + pat + "%")
    # 有内容的优先；同类目里切片多的更可能是主条目
    sql += " order by (d.chunks > 0) desc, d.chunks desc, d.id limit ?"
    args.append(n)

    out: list[dict] = []
    try:
        con = _conn()
    except Exception:
        return []
    try:
        rows = con.execute(sql, args).fetchall()
        # 取每篇首片做摘要
        for r in rows:
            head = con.execute(
                "select heading, text from chunk where doc_id = ? order by ord limit 1",
                (r["id"],)).fetchone()
            out.append({
                "path": r["path"],
                "title": r["title"] or "",
                "title_clean": (r["title_clean"] or r["title"] or ""),
                "kind": r["kind"] or "",
                "source": r["source"] or "",
                "source_cn": _src_cn(r["source"]),
                "official": _is_official(r["source"]),
                "tier": _src_tier(r["source"]),
                "chunks": r["chunks"] or 0,
                "chars": r["chars"] or 0,
                "version": r["canon_version"] or "",
                "fetched_at": r["fetched_at"] or "",
                "summary": _first_line(head["text"] if head else ""),
            })
    except Exception as e:
        logger.debug("[evidence] browse_docs 失败：%s", e)
        return []
    finally:
        con.close()
    return out


def read_doc(path: str, offset: int = 0, limit: int = 4000) -> dict | None:
    """按路径读整篇文档（跨切片按 ord 拼接）。

    为什么要拼：一篇 wiki 被切成 10~30 片，
    只读一片堵不出上下文，AI 看不到「这个角色完整的故事线」。
    """
    if not available():
        return None
    p = (path or "").strip()
    if not p:
        return None
    offset = max(0, int(offset))
    limit = max(200, min(20000, int(limit)))

    try:
        con = _conn()
    except Exception:
        return None
    try:
        row = con.execute(
            "select id, world, kind, source, path, title, chunks, chars,"
            " canon_version, url, fetched_at,"
            " coalesce(nullif(title_clean,''), title) as title_clean"
            " from doc where path = ? limit 1",
            (p,)).fetchone()
        if not row:
            return None
        chunks = con.execute(
            "select ord, heading, text from chunk where doc_id = ? order by ord",
            (row["id"],)).fetchall()
        # 拼接：每片前加小节标题（与 lore_v2.search 的拼法一致）
        parts = []
        for c in chunks:
            h = (c["heading"] or "").strip()
            body = c["text"] or ""
            parts.append((h + "\n" + body) if h else body)
        full = "\n\n".join(parts)
        total = len(full)
        seg = full[offset:offset + limit]
        return {
            "ok": True,
            "path": row["path"],
            "title": row["title"] or "",
            "title_clean": row["title_clean"] or row["title"] or "",
            "world": row["world"] or "",
            "kind": row["kind"] or "",
            "source": row["source"] or "",
            "source_cn": _src_cn(row["source"]),
            "official": _is_official(row["source"]),
            "tier": _src_tier(row["source"]),
            "version": row["canon_version"] or "",
            "fetched_at": row["fetched_at"] or "",
            "chunks": len(chunks),
            "total": total,
            "offset": offset,
            "returned": len(seg),
            "has_more": (offset + len(seg)) < total,
            "text": seg,
            **({"hint": "还有%d字未读，用 offset=%d 续读"
                        % (total - offset - len(seg), offset + len(seg))}
               if (offset + len(seg)) < total else {}),
        }
    except Exception as e:
        logger.debug("[evidence] read_doc 失败：%s", e)
        return None
    finally:
        con.close()


def doc_stats(world: str = "gi") -> dict:
    """库的宏观画像。"""
    if not available():
        return {"ok": False}
    w = (world or "gi").strip() or "gi"
    try:
        con = _conn()
    except Exception:
        return {"ok": False}
    try:
        kinds = [{"kind": r[0], "docs": r[1], "chunks": r[2]}
                 for r in con.execute(
                     "select kind, count(*), coalesce(sum(chunks),0) from doc"
                     " where world=? group by kind order by count(*) desc", (w,))]
        srcs = [{"source": r[0], "source_cn": _src_cn(r[0]),
                 "official": _is_official(r[0]), "docs": r[1]}
                for r in con.execute(
                    "select source, count(*) from doc where world=?"
                    " group by source order by count(*) desc", (w,))]
        tot = con.execute(
            "select count(*), coalesce(sum(chunks),0), coalesce(sum(chars),0)"
            " from doc where world=?", (w,)).fetchone()
        last = con.execute(
            "select max(fetched_at) from doc where world=?", (w,)).fetchone()[0]
        # 还有多少切片没有证据窗口（影响可追溯性）
        orphan = con.execute(
            "select count(*) from chunk c join doc d on d.id=c.doc_id"
            " left join ev_window w on w.chunk_id=c.id"
            " where w.chunk_id is null and d.world=?", (w,)).fetchone()[0]
        return {
            "ok": True,
            "world": w,
            "docs": tot[0] or 0,
            "chunks": tot[1] or 0,
            "chars": tot[2] or 0,
            "last_ingest": last or "",
            "chunks_without_proof": orphan,
            "kinds": kinds,
            "sources": srcs,
        }
    except Exception as e:
        logger.debug("[evidence] doc_stats 失败：%s", e)
        return {"ok": False}
    finally:
        con.close()


def _strip_prefix(ev_id: str) -> str:
    """规范化证据 ID。返回空串表示 ID 非法。"""
    s = (ev_id or "").strip()
    if s.startswith(PREFIX_WINDOW):
        s = s[len(PREFIX_WINDOW):]
    # 只保留十六进制，防止注入
    hexpart = "".join(c for c in s if c in "0123456789abcdefABCDEF").lower()
    # 太短的一律判非法 —— 否则 LIKE 'x%' 会匹配到无关证据
    if len(hexpart) < _MIN_ID_LEN:
        return ""
    return hexpart[:16]


# ══════════════════════════════════════════════════
# 3. follow —— 沿关系导航
# ══════════════════════════════════════════════════
def follow(ev_id: str, relation: str = "",
           limit: int = 6) -> list[Evidence]:
    """找到与这条证据相关的其他证据。

    两条路径，按可靠性排序：
      ① ev_relation —— 有明确来源依据的关系（wiki/lore/book/quest/...）
      ② entity 表 —— 同实体的其他证据（退化路径）

    ⚠️ 实测 ev_relation 覆盖有限：「钟离」在关系表里 0 条，
    但 entity 表里有 3 个归属。所以必须有退化路径。
    """
    raw = _strip_prefix(ev_id)
    if not raw or not available():
        return []

    try:
        con = _conn()
    except Exception:
        return []
    try:
        # 拿到完整的 window id（16 位前缀 → 32 位全量）
        row = con.execute(
            "select id, chunk_id from ev_window where id like ? limit 1",
            (raw + "%",)).fetchone()
        if not row:
            return []
        full_win = row["id"]
        chunk_id = row["chunk_id"]

        # ── 路径①：沿 ev_relation ──
        # 注意：ev_relation.window_id 存的是 32 位完整哈希，
        # 用 16 位前缀去匹配会永远查不到。
        sql_rel = _SEL + f"""
        where w.id in (
            select window_id from ev_relation
            where entity_name in (
                select distinct entity_name from ev_relation
                where window_id = ?
            )
              {"and relation_kind = ?" if relation else ""}
            and window_id != ?
        )
        limit ?
        """
        args = [full_win]
        if relation:
            args.append(relation)
        args.extend([full_win, limit])
        rel_rows = list(con.execute(sql_rel, args))
        if rel_rows:
            return [_row_to_ev(r, 220) for r in rel_rows]

        # ── 路径②：同实体的其他证据（退化）──
        # entity 表是按 doc 级建的，不是每个 chunk 都有记录。
        # 实测「派蒙」在 entity 表有 202 条，但命中的那个 chunk 一条都没有。
        ents = [r[0] for r in con.execute(
            "select distinct name from entity where chunk_id = ? limit 5",
            (chunk_id,))]

        # 该 chunk 没标实体 → 从正文里反查
        if not ents:
            txt_row = con.execute(
                "select text from chunk where id=?", (chunk_id,)).fetchone()
            if txt_row and txt_row[0]:
                body = txt_row[0]
                # 只在正文里找「长度>=2 且出现在 entity 表里」的名字
                # 用 LIKE 反向查：先取正文里像人名的片段，再验证
                for r in con.execute(
                        "select distinct name from entity "
                        "where length(name) between 2 and 12 limit 5000"):
                    nm = r[0]
                    if nm and nm in body:
                        ents.append(nm)
                        if len(ents) >= 5:
                            break
        if not ents:
            return []

        ph = ",".join("?" * len(ents))
        sql_ent = _SEL + f"""
        where c.id in (select chunk_id from entity where name in ({ph}))
          and w.id != ?
        limit ?
        """
        return [_row_to_ev(r, 220)
                for r in con.execute(sql_ent, [*ents, full_win, limit])]
    except Exception as e:
        logger.debug("[evidence] follow 失败：%s", e)
        return []
    finally:
        con.close()


# ══════════════════════════════════════════════════
# 4. inspect —— 核验引用
# ══════════════════════════════════════════════════
def inspect(ev_ids: list[str]) -> list[dict]:
    """核验证据 ID 是否真实存在，返回坐标与哈希。

    用途：模型引用了什么，我们事后能验证它引对了没有。
    不存在的 ID 返回 status=not_found，不抛异常。
    """
    out = []
    if not available():
        return [{"id": i, "status": "unavailable"} for i in (ev_ids or [])]

    try:
        con = _conn()
    except Exception:
        return [{"id": i, "status": "error"} for i in (ev_ids or [])]

    try:
        for ev_id in (ev_ids or [])[:32]:
            raw = _strip_prefix(ev_id)
            if not raw:
                out.append({"id": ev_id, "status": "invalid_id"})
                continue
            row = con.execute(
                "select w.id, w.at_line, w.to_line, w.text_sha256, w.raw_verified, "
                "s.path, s.world, s.source_type, s.sha256, s.line_count, "
                "c.chars, c.heading "
                "from ev_window w join chunk c on c.id=w.chunk_id "
                "join ev_source s on s.id=w.source_id "
                "where w.id like ? limit 1", (raw + "%",)).fetchone()
            if not row:
                out.append({"id": ev_id, "status": "not_found"})
                continue
            out.append({
                "id": ev_id,
                "status": "ok",
                "source_path": row["path"],
                "world": row["world"],
                "source_type": row["source_type"],
                "source_cn": _src_cn(row["source_type"]),
                "tier": _src_tier(row["source_type"]),
                "line_range": [row["at_line"], row["to_line"]],
                # line_count 在 ev_source 里全是 0（建库时未填充），
                # 明确返回 None 而不是误导性的 0。
                "file_lines": (row["line_count"] or None),
                "heading": row["heading"],
                "chars": row["chars"],
                "sha256": (row["sha256"] or "")[:16],
                "text_sha256": (row["text_sha256"] or "")[:16],
                "raw_verified": bool(row["raw_verified"]),
            })
        return out
    except Exception as e:
        logger.debug("[evidence] inspect 失败：%s", e)
        return [{"id": i, "status": "error"} for i in (ev_ids or [])]
    finally:
        con.close()


# ══════════════════════════════════════════════════
# 5. 辅助：实体查询（给 agent 判断「问的是谁」）
# ══════════════════════════════════════════════════
def find_entity(name: str, world: str = "gi", limit: int = 5) -> list[dict]:
    """查一个名字在库里的实体归属。

    用途：消歧。比如「钟离」可能同时是原神角色和中国姓氏，
    这里能看出库里把它归到哪些 doc/kind。
    """
    n = (name or "").strip()
    if not n or not available():
        return []
    try:
        con = _conn()
    except Exception:
        return []
    try:
        rows = con.execute(
            "select e.name, e.kind, e.world, d.title, d.kind as doc_kind, "
            "d.source, d.path, count(*) as n "
            "from entity e join doc d on d.id = e.doc_id "
            "where e.name = ? and e.world = ? "
            "group by d.id order by n desc limit ?",
            (n, world, limit)).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        con.close()