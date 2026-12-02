# -*- coding: utf-8 -*-
"""lore_lib.py —— 剧情/世界观数据库 v2 的公共库。

设计目标（对应线上两个问题）：
  1. 检索单位从「整篇文档」变成「400~800 字切片」——
     线上灰眸最坏一次提问注入 272,813 字符，根因就是拿整篇 wiki 页当证据。
  2. 文档层只存元数据，正文只存一份在 chunk 表里；
     FTS5 用 external content，不再复制一份正文（旧库 65.8MB 纯冗余）。
  3. 每条文档带 world / kind / source / canon_version / src_id，
     可按「剧情/世界观」类别检索，也能追溯版本与出处。

分类 kind（剧情 + 世界观为主）：
  dialogue    对话剧本（任务/短信）
  character   角色档案（官方故事 + 语音）
  book        书籍原文
  subtitle    过场字幕
  document    游戏内文档
  chapter     任务章节
  npc         NPC
  faction     势力/派系
  place       地区/星球/世界
  event       事件/历史
  lightcone   光锥故事
  relic       遗器/圣遗物故事
  weapon      武器故事
  loading     加载提示/世界观小贴士
  achievement 成就描述
  lore        其它世界观条目（材料/敌人/祝福/命途/元素…）
  wiki        社区 wiki 条目（考据层，降权）
  bbs         米游社官方稿件
"""
from __future__ import annotations

import os
import re
import sqlite3
import time

DB_DIR = "/opt/qq-roleplay-bot/data/lore_v2"
DB_PATH = os.environ.get("LORE_DB") or os.path.join(DB_DIR, "lore_v2.db")

TARGET = 480          # 目标切片字数
MAXC = 900            # 单切片硬上限
OVERLAP = 80          # 相邻切片重叠，保证跨段问题不断裂

SCHEMA = """
CREATE TABLE IF NOT EXISTS doc (
    id            INTEGER PRIMARY KEY,
    world         TEXT NOT NULL,          -- gi | hsr
    kind          TEXT NOT NULL,          -- 见模块注释
    source        TEXT NOT NULL,          -- official-excel | official-yatta | official-curated | wiki-bwiki | ...
    canon_version TEXT DEFAULT '',
    src_id        TEXT DEFAULT '',
    path          TEXT UNIQUE,
    title         TEXT DEFAULT '',
    url           TEXT DEFAULT '',
    chars         INTEGER DEFAULT 0,
    chunks        INTEGER DEFAULT 0,
    fetched_at    TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_doc_world_kind ON doc(world, kind);
CREATE INDEX IF NOT EXISTS idx_doc_title ON doc(title);

CREATE TABLE IF NOT EXISTS chunk (
    id      INTEGER PRIMARY KEY,
    doc_id  INTEGER NOT NULL,
    ord     INTEGER NOT NULL,
    heading TEXT DEFAULT '',
    text    TEXT NOT NULL,
    chars   INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_chunk_doc ON chunk(doc_id, ord);
CREATE INDEX IF NOT EXISTS idx_chunk_heading ON chunk(heading);

-- external content：正文只存 chunk 表一份，这里只有索引
CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(
    text, heading,
    content='chunk', content_rowid='id',
    tokenize='trigram'
);

-- 实体别名表：两字人名走这里做精确命中（trigram 要求 >=3 字）
CREATE TABLE IF NOT EXISTS entity (
    name     TEXT NOT NULL,
    world    TEXT NOT NULL,
    kind     TEXT DEFAULT '',
    doc_id   INTEGER NOT NULL,
    chunk_id INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_entity_name ON entity(name, world);

CREATE TABLE IF NOT EXISTS build_log (
    ts TEXT, step TEXT, detail TEXT
);
"""


def connect(path: str = DB_PATH) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path, timeout=60)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(SCHEMA)
    return con


def log(con, step: str, detail: str) -> None:
    con.execute("INSERT INTO build_log(ts,step,detail) VALUES(?,?,?)",
                (time.strftime("%Y-%m-%d %H:%M:%S"), step, detail[:500]))


# ── 文本清洗 ────────────────────────────────────────────────────
_TAG = re.compile(r"<[^>]{1,200}>")
_WS = re.compile(r"[ \t\u00a0\u3000]+")
# 官方解包数据里混着编辑器测试文本：$UNRELEASED / $HIDDEN / (test)。
# 实测归档库里 545 篇对话命中（占 2%），不清掉就会在问剧情时冒出来。
_TEST_MARKS = ("$UNRELEASED", "$HIDDEN", "(test)", "（test）", "$UNRELEASED$")


def strip_test_lines(s: str) -> str:
    if not s:
        return ""
    if not any(m in s for m in _TEST_MARKS):
        return s
    return "\n".join(ln for ln in s.split("\n")
                     if not any(m in ln for m in _TEST_MARKS))


def clean_text(s: str) -> str:
    if not s:
        return ""
    s = strip_test_lines(s)
    s = s.replace("\\n", "\n")
    s = s.replace("<br>", "\n").replace("<br/>", "\n").replace("<br />", "\n")
    s = _TAG.sub("", s)                      # 去 HTML/富文本标签
    s = s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"')
    s = s.replace("&lt;", "<").replace("&gt;", ">")
    s = _WS.sub(" ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


# ── MediaWiki 语法清洗（R2）────────────────────────────────────
_TBL_STRUCT = re.compile(r"^\s*(\{\||\|\}|\|\{|\|-)")
_CELL = re.compile(r"^\s*[|!]+\s*")
_LINK2 = re.compile(r"\[\[([^\]|]+)\|([^\]]+)\]\]")
_LINK1 = re.compile(r"\[\[([^\]]+)\]\]")
_TPL = re.compile(r"\{\{[^{}]{0,200}\}\}")
_ATTR = re.compile(r'(class|style|align|id|data-[\w-]+)\s*=\s*"[^"]*"')


def clean_wikitext(s: str) -> str:
    """去掉 MediaWiki 语法残留，保留单元格/链接里的可读文字。

    实测残留：表格结构 2.6%、CSS/JS 片段 2.8%、内链 1.1%。
    """
    if not s:
        return ""
    out = []
    for ln in s.split("\n"):
        t = ln.rstrip()
        st = t.strip()
        if not st:
            out.append("")
            continue
        if _TBL_STRUCT.match(st):
            continue                      # 表格结构行整行丢
        if st.startswith(("|", "!")):
            t = _CELL.sub("", st).replace("||", " ").replace("!!", " ")
        t = _LINK2.sub(r"\2", t)
        t = _LINK1.sub(r"\1", t)
        t = _TPL.sub("", t)
        t = _ATTR.sub("", t)
        t = re.sub(r"<[^>]{1,200}>", "", t)
        t = t.strip()
        if t:
            out.append(t)
    txt = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", txt).strip()


# ── 抬头判定（R1）：只有元数据、没有正文的片 ──────────────────────
_KEYLINE = re.compile(r"^[-*]\s*[^：:]{1,14}[：:]")
# 对话行：`**说话人**：台词` 或 `- **说话人**：台词`（短信就是这个格式）
_DIALOG = re.compile(r"^[-*]?\s*\*\*[^*]{1,24}\*\*\s*[：:]")


def meta_like(text: str) -> bool:
    """`- 版本：…/- ID：…` 这类自动抬头，不含剧情/世界观信息。

    三条判据（每一条都是踩坑换来的）：
      · 对话行 `**旁白**：这里是…` 是正文（曾把 3 万片官方对话判成元数据）
      · 单行长句（≥25 字）是正文（钟离的「角色简介」自身只有 30 字）
      · **多行短句也是正文**：字幕/诗句/短信每行只有 5~15 字，
        只按单行长度判会把整篇原神字幕（89,539 字）丢成空文档
    """
    lines = [ln.strip() for ln in (text or "").split("\n") if ln.strip()]
    if not lines:
        return True
    content_chars = 0
    for ln in lines:
        if ln.startswith("#"):
            continue
        m = _DIALOG.match(ln)
        if m:                                  # `**说话人**：台词` / `- **说话人**：台词`
            body = ln[m.end():].strip()
            if len(body) >= 12:
                return False
            content_chars += len(body)
            continue
        if _KEYLINE.match(ln):
            continue
        if len(ln) >= 15:      # 单行成句即算正文（圣遗物/材料的描述只有 20 来字）
            return False
        content_chars += len(ln)
    return content_chars < 60


# ── 机制内容判定（R3）：只用于 wiki 考据层 ────────────────────────
_MECH = re.compile(r"(模拟宇宙|活动玩法|玩法说明|概率公示|跃迁|星轨通票|星琼|"
                   r"合成材料|行迹材料|晋阶材料|遗器套装效果|命途材料|"
                   r"属性\d*LV\d+|(攻击力|生命值|防御力|暴击率|元素充能|速度)[+＋]\d)")


def is_mechanism_chunk(text: str) -> bool:
    """数值密度高且没有任何对白 → 判为机制/玩法内容（剧情库里属于噪声）。"""
    t = text or ""
    if not t:
        return False
    if re.search(r"[「『][^」』]{4,}[」』]", t):      # 有对白 → 留
        return False
    nums = len(re.findall(r"[\d.]+%", t))
    hits = len(_MECH.findall(t))
    if nums >= 6:
        return True
    if hits >= 3:
        return True
    if hits >= 1 and nums >= 3:
        return True
    return False


_SENT = re.compile(r"(?<=[。！？!?…；;\.])")


def _split_long(block: str, limit: int) -> list[str]:
    """超长段落按句号切开，再不行硬切。"""
    out, buf = [], ""
    for piece in _SENT.split(block):
        if not piece:
            continue
        if len(buf) + len(piece) <= limit:
            buf += piece
        else:
            if buf:
                out.append(buf)
            while len(piece) > limit:
                out.append(piece[:limit])
                piece = piece[limit:]
            buf = piece
    if buf:
        out.append(buf)
    return out


_HEAD = re.compile(r"^(#{1,6})\s*(.+?)\s*$")


def split_chunks(text: str, *, target: int = TARGET, maxc: int = MAXC,
                 overlap: int = OVERLAP) -> list[tuple[str, str]]:
    """把正文切成 (heading, chunk) 列表。

    先按 markdown 标题分段（标题进 heading，检索时可加权），
    再按空行成块，贪心打包到 target；超长块按句切开。
    相邻切片做 overlap 字重叠，避免答案跨切片被切断。
    """
    text = clean_text(text)
    if not text:
        return []
    # 1) 按标题切段
    sections: list[tuple[str, list[str]]] = []
    head, buf = "", []
    for ln in text.split("\n"):
        m = _HEAD.match(ln)
        if m:
            sections.append((head, buf))
            head, buf = m.group(2).strip(), []
        else:
            buf.append(ln)
    sections.append((head, buf))

    chunks: list[tuple[str, str]] = []
    for heading, lines in sections:
        body = "\n".join(lines)
        # 2) 段落块
        blocks = [b.strip() for b in re.split(r"\n\s*\n", body) if b.strip()]
        cur = ""
        for b in blocks:
            if len(b) > maxc:
                for part in _split_long(b, maxc):
                    if cur:
                        chunks.append((heading, cur))
                        cur = ""
                    chunks.append((heading, part))
                continue
            if len(cur) + len(b) + 1 <= target:
                cur = (cur + "\n" + b) if cur else b
            else:
                if cur:
                    chunks.append((heading, cur))
                cur = b
        if cur:
            chunks.append((heading, cur))

    # 3) 去重 + 重叠
    merged: list[tuple[str, str]] = []
    for heading, c in chunks:
        c = c.strip()
        if len(c) < 20:
            continue
        if merged and merged[-1][0] == heading and len(merged[-1][1]) + len(c) <= target:
            merged[-1] = (heading, merged[-1][1] + "\n" + c)
            continue
        if merged and overlap > 0 and len(merged[-1][1]) >= overlap:
            prev = merged[-1][1]
            # 重叠必须**按行对齐**：早先直接切最后 N 个字符，会把上一节的
            # 「- 稀有度：QUALITY_ORANGE」和下一节正文粘成一行，
            # 结果是正文行被当成键值行、元数据判定失效。
            lines = [ln for ln in prev.split("\n") if ln.strip()]
            tail = ""
            for ln in reversed(lines):
                if len(tail) + len(ln) + 1 > overlap:
                    break
                tail = ln + ("\n" + tail if tail else "")
            if tail and not c.startswith(tail):
                c = tail + "\n" + c        # 必须有换行：否则与上一节末行粘成一行
        merged.append((heading, c))

    # 4) 抬头片并入下一片（R1 的核心修复）
    #    官方条目开头是我自动生成的 `# 名字 / - 版本 / - 类别 / - ID` 抬头段。
    #    它自己成了独立切片（标题不同、永不与正文段合并），于是
    #    40% 的文档第一片没有正文、还制造了 13% 的完全重复片。
    #    这里把「只有元数据」的片并入紧随其后的正文片。
    final: list[tuple[str, str]] = []
    i = 0
    while i < len(merged):
        h, t = merged[i]
        if (meta_like(t) and i + 1 < len(merged)
                and len(t) + len(merged[i + 1][1]) <= maxc + 260):
            # 允许超出 maxc 一点（抬头一般 ≤200 字）：否则抬头永远合不进正文，
            # 实测有 1,833 篇因此仍是「首片纯抬头」。
            nh, nt = merged[i + 1]
            # 下一片开头已经带了本片的末 overlap 字（第三步加的重叠），
            # 这里再整体前置一次就会重复，先把那段剥掉
            tail = t[-overlap:] if overlap > 0 else ""
            if tail and nt.startswith(tail):
                nt = nt[len(tail):].lstrip("\n")
            merged[i + 1] = (nh, t.rstrip() + "\n" + nt)
            i += 1
            continue
        final.append((h, t))
        i += 1
    return final


def add_doc(con: sqlite3.Connection, *, world: str, kind: str, source: str, path: str,
            title: str, text: str, canon_version: str = "", src_id: str = "",
            url: str = "", min_chars: int = 60, entities: list[str] | None = None,
            build_fts: bool = True) -> int:
    """写入一篇文档并切片。返回 doc_id；内容太短或已存在返回 0。

    R1/R2/R3 都在这里统一生效：
      · 抬头段并入正文段（不再产生"首片纯抬头"）
      · 重叠按行对齐（不再把两行粘成一行）
      · MediaWiki 语法清洗
      · wiki 考据层剔除机制内容（模拟宇宙/玩法/数值表）
    只有"全文都是抬头"的名条会保留 doc 记录但不建切片（名字仍可索引）。
    """
    text = clean_wikitext(clean_text(text))
    if not text or len(text) < min_chars:
        return 0
    exists = con.execute("SELECT id FROM doc WHERE path=?", (path,)).fetchone()
    if exists:
        return 0
    cur = con.execute(
        "INSERT INTO doc(world,kind,source,canon_version,src_id,path,title,url,chars,chunks,fetched_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (world, kind, source, canon_version, str(src_id or ""), path, title[:300], url,
         len(text), 0, time.strftime("%Y-%m-%d %H:%M:%S")))
    doc_id = cur.lastrowid
    parts = split_chunks(text)
    if source.startswith("wiki"):
        parts = [p for p in parts if not is_mechanism_chunk(p[1])]
    if not parts or all(meta_like(p[1]) for p in parts):
        # 名条：留 doc、不建切片
        con.execute("UPDATE doc SET chunks=0, chars=0 WHERE id=?", (doc_id,))
        return doc_id
    n = 0
    for ord_, (heading, ctext) in enumerate(parts):
        c = con.execute("INSERT INTO chunk(doc_id,ord,heading,text,chars) VALUES(?,?,?,?,?)",
                        (doc_id, ord_, heading[:200], ctext, len(ctext)))
        cid = c.lastrowid
        if build_fts:
            con.execute("INSERT INTO chunk_fts(rowid,text,heading) VALUES(?,?,?)",
                        (cid, ctext, heading[:200]))
        n += 1
        for e in (entities or []):
            if e:
                con.execute("INSERT INTO entity(name,world,kind,doc_id,chunk_id) VALUES(?,?,?,?,?)",
                            (e[:80], world, kind, doc_id, cid))
    con.execute("UPDATE doc SET chunks=? WHERE id=?", (n, doc_id))
    return doc_id


def stats(con: sqlite3.Connection) -> dict:
    q = con.execute
    out = {}
    out["docs"] = q("SELECT COUNT(*) FROM doc").fetchone()[0]
    out["chunks"] = q("SELECT COUNT(*) FROM chunk").fetchone()[0]
    out["chars"] = q("SELECT COALESCE(SUM(chars),0) FROM chunk").fetchone()[0]
    out["by_world"] = q("SELECT world,COUNT(*),COALESCE(SUM(chars),0) FROM doc GROUP BY world").fetchall()
    out["by_kind"] = q("SELECT world,kind,COUNT(*),COALESCE(SUM(chars),0) FROM doc"
                       " GROUP BY world,kind ORDER BY 4 DESC").fetchall()
    return out


def search(con: sqlite3.Connection, query: str, *, world: str = "", limit: int = 8,
           kinds: list[str] | None = None) -> list[dict]:
    """切片级检索：trigram FTS + 标题/实体加权。返回带 doc 元信息的切片。"""
    q = (query or "").strip()
    if not q:
        return []
    rows: list[dict] = []
    if len(q) >= 3:
        sql = ("SELECT c.id, c.doc_id, c.heading, c.text, d.world, d.kind, d.source,"
               " d.title, d.path, d.canon_version, bm25(chunk_fts, 1.0, 3.0) AS score"
               " FROM chunk_fts JOIN chunk c ON c.id = chunk_fts.rowid"
               " JOIN doc d ON d.id = c.doc_id"
               " WHERE chunk_fts MATCH ?")
        args: list = ['"' + q.replace('"', '""') + '"']
        if world:
            sql += " AND d.world=?"
            args.append(world)
        sql += " ORDER BY score LIMIT ?"
        args.append(max(limit * 6, 40))
        try:
            rows = [dict(zip(("id", "doc_id", "heading", "text", "world", "kind", "source",
                              "title", "path", "canon_version", "score"), r))
                    for r in con.execute(sql, args)]
        except Exception:
            rows = []
    if len(rows) < limit:
        like = "%" + q + "%"
        sql = ("SELECT c.id, c.doc_id, c.heading, c.text, d.world, d.kind, d.source,"
               " d.title, d.path, d.canon_version, 0.0 AS score"
               " FROM chunk c JOIN doc d ON d.id=c.doc_id"
               " WHERE (d.title LIKE ? OR c.heading LIKE ? OR c.text LIKE ?)")
        args = [like, like, like]
        if world:
            sql += " AND d.world=?"
            args.append(world)
        sql += " LIMIT ?"
        args.append(max(limit * 4, 20))
        seen = {r["id"] for r in rows}
        for r in con.execute(sql, args):
            d = dict(zip(("id", "doc_id", "heading", "text", "world", "kind", "source",
                          "title", "path", "canon_version", "score"), r))
            if d["id"] not in seen:
                rows.append(d)
    if kinds:
        pref = [r for r in rows if r["kind"] in kinds]
        rest = [r for r in rows if r["kind"] not in kinds]
        rows = pref + rest
    # 同名文档只留最好的两片，避免整篇重复注入
    out, per_doc = [], {}
    for r in rows:
        n = per_doc.get(r["doc_id"], 0)
        if n >= 2:
            continue
        per_doc[r["doc_id"]] = n + 1
        out.append(r)
        if len(out) >= limit:
            break
    return out


def render(rows: list[dict], budget: int = 5000) -> str:
    """把切片拼成证据块，硬预算（默认 5000 字符）。"""
    lines = ["[本次检索到的资料]", ""]
    used = 0
    for i, r in enumerate(rows, 1):
        tag = "【官方】" if r["source"].startswith("official") else "【考据】"
        head = "%s资料%d · %s · %s%s" % (
            tag, i, r["world"], r["kind"],
            (" · " + r["heading"]) if r.get("heading") else "")
        head += "\n   出处：%s%s" % (r.get("title") or "", (" " + r["path"][:80]) if r.get("path") else "")
        body = r["text"]
        if used + len(head) + len(body) > budget:
            body = body[: max(0, budget - used - len(head) - 20)]
        lines.append(head)
        lines.append(body)
        lines.append("")
        used += len(head) + len(body)
        if used >= budget:
            break
    lines.append("[资料结束]")
    return "\n".join(lines)


if __name__ == "__main__":
    con = connect()
    s = stats(con)
    print("docs=%s chunks=%s chars=%s" % (s["docs"], s["chunks"], s["chars"]))
    for row in s["by_kind"][:20]:
        print("   %-4s %-12s %6d 篇 %10d 字" % row)
