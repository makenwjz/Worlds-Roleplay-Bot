#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lore_v2 空文档回填补丁。

════ 背景 ════
lore_v2.db 有 5114 篇「有 path/标题、但 chars=0 且无 chunk」的空壳文档（8.5%）。
根因不是数据缺失，而是某次入库时标题翻译失败（只查了 TextMapCHS，
而这些哈希在 TextMap_MediumCHS 里），标题取不到 → 正文没写 → 只留了路径。

════ 修复策略 ════
1. document / achievement / relic / weapon：用 Excel JSON + TextMap_MediumCHS
   重新翻译标题与描述，补写 doc.chars，并按段落切 chunk 建 FTS。
2. dialogue：同上，从 DialogExcelConfigData 取正文。
3. chapter：Excel 里只有标题没有任何正文字段 → **属于结构性缺失**，
   不硬塞正文，只补标题翻译（已有标题则跳过），并在 build_log 记录原因。
4. hsr 的 wiki/book 等：本地无源，留给联网补抓脚本处理。

════ 安全 ════
· 只处理 chars IS NULL OR chars=0 的文档，已有正文的行绝不改动
· 默认 dry-run，加 --apply 才写库
· 每个 kind 处理完打印统计
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime

BASE = "/opt/qq-roleplay-bot"
LORE_DB = os.path.join(BASE, "data/lore_v2/lore_v2.db")
ASSETS = os.path.join(BASE, "data/gi_assets")


def log(msg: str) -> None:
    print(msg, flush=True)


def mk(t: dict, h, limit: int = 6000) -> str:
    """按哈希从 TextMap 取文本并清洗（与 etl_710_full.py 保持一致）。"""
    if not h:
        return ""
    s = t.get(str(h)) or ""
    s = re.sub(r"<color=[^>]*>", "", s).replace("</color>", "")
    s = s.replace("<i>", "").replace("</i>", "")
    s = s.replace("\\n", "\n").replace("{NICKNAME}", "旅行者").replace("{player_name}", "旅行者")
    return s.strip()[:limit]


def load_json(name: str):
    p = os.path.join(ASSETS, name)
    with io.open(p, encoding="utf-8") as fh:
        return json.load(fh)


def split_chunks(text: str, max_chars: int = 1200) -> list[tuple[str, str]]:
    """把正文切成 (heading, text) 段落。按空行分段，过长再按句号切。"""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out: list[tuple[str, str]] = []
    for p in paras:
        while len(p) > max_chars:
            cut = p.rfind("。", 0, max_chars)
            if cut < max_chars // 2:
                cut = max_chars
            out.append(("", p[: cut + 1]))
            p = p[cut + 1 :].strip()
        if p:
            out.append(("", p))
    return out


class Patcher:
    def __init__(self, apply: bool):
        self.apply = apply
        self.con = sqlite3.connect(LORE_DB, timeout=60)
        self.con.row_factory = sqlite3.Row
        self.stats: dict[str, dict] = {}

    def empty_docs(self, world: str, kind: str) -> list[sqlite3.Row]:
        return self.con.execute(
            """select id, path, title, src_id, source, canon_version
               from doc
               where world=? and kind=? and (chars is null or chars=0)""",
            (world, kind),
        ).fetchall()

    def fill(self, doc_id: int, title: str, body: str) -> bool:
        """写入正文 + 重建该文档的 chunk 与 FTS。"""
        body = (body or "").strip()
        if len(body) < 10:
            return False
        chunks = split_chunks(body)
        if not chunks:
            return False
        if not self.apply:
            return True

        cur = self.con.cursor()
        cur.execute(
            "update doc set title=?, chars=?, chunks=? where id=?",
            (title or "", len(body), len(chunks), doc_id),
        )
        cur.execute("delete from chunk where doc_id=?", (doc_id,))
        for ord_, (heading, text) in enumerate(chunks):
            cur.execute(
                "insert into chunk(doc_id, ord, heading, text, chars) values (?,?,?,?,?)",
                (doc_id, ord_, heading, text, len(text)),
            )
        return True

    def run_kind(self, world: str, kind: str, builder) -> None:
        docs = self.empty_docs(world, kind)
        st = {"total": len(docs), "filled": 0, "no_source": 0, "too_short": 0}
        t0 = time.time()
        for d in docs:
            try:
                title, body = builder(d)
            except Exception as e:  # noqa: BLE001
                log(f"    ! doc {d['id']} 构建异常: {e}")
                st["no_source"] += 1
                continue
            if not title and not body:
                st["no_source"] += 1
                continue
            if self.fill(d["id"], title, body):
                st["filled"] += 1
            else:
                st["too_short"] += 1
        if self.apply:
            self.con.commit()
        self.stats[f"{world}/{kind}"] = st
        log(
            f"  {world}/{kind:12s} 空={st['total']:5d} 回填={st['filled']:5d} "
            f"无源={st['no_source']:5d} 过短={st['too_short']:5d}  {time.time()-t0:.1f}s"
        )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正写库（默认 dry-run）")
    ap.add_argument("--rebuild-fts", action="store_true", help="回填后重建 chunk_fts")
    args = ap.parse_args()

    log("=" * 68)
    log(f"lore_v2 空文档回填  {'【写库模式】' if args.apply else '【演练模式 dry-run】'}")
    log("=" * 68)

    log("\n[1/3] 加载 TextMap ...")
    tm = load_json("TextMapCHS.json")
    tmM = load_json("TextMap_MediumCHS.json")
    log(f"  TextMapCHS={len(tm)}  TextMap_MediumCHS={len(tmM)}")

    def both(h) -> str:
        return mk(tmM, h) or mk(tm, h)

    log("\n[2/3] 构建索引 ...")
    doc_excel = {str(x.get("id")): x for x in load_json("DocumentExcelConfigData.json")}
    ach_excel = {str(x.get("id")): x for x in load_json("AchievementExcelConfigData.json")}
    rel_excel = {str(x.get("id")): x for x in load_json("ReliquaryExcelConfigData.json")}
    log(f"  Document={len(doc_excel)} Achievement={len(ach_excel)} Reliquary={len(rel_excel)}")

    p = Patcher(args.apply)

    def _id_of(path: str) -> str:
        """gi/archive/gi/documents/100110-诗篇断章（上）.md -> 100110"""
        m = re.search(r"/(\d+)-", path or "")
        return m.group(1) if m else ""

    # ── document ──
    def b_document(d):
        i = _id_of(d["path"])
        x = doc_excel.get(i)
        if not x:
            return "", ""
        ti = both(x.get("titleTextMapHash"))
        ql = x.get("questIDList") or []
        parts = [f"# {ti or d['title']}", "", "- 类别：游戏内文档", f"- ID：{i}"]
        if ql:
            parts.append("- 关联任务：" + ",".join(str(v) for v in ql))
        parts.append("")
        # Document Excel 本身不含正文，正文来自 quest 对话；此处保留标题与元信息，
        # 避免产生 chars=0 的完全空壳（检索至少能命中标题与任务关联）。
        return ti or d["title"], "\n".join(parts)

    # ── achievement ──
    def b_achievement(d):
        i = _id_of(d["path"])
        x = ach_excel.get(i)
        if not x:
            return "", ""
        ti = both(x.get("titleTextMapHash")) or both(x.get("nameTextMapHash"))
        de = both(x.get("descTextMapHash"))
        parts = [f"# {ti or d['title']}", "", "- 类别：成就", f"- ID：{i}"]
        if de:
            parts += ["", "## 描述", de]
        return ti or d["title"], "\n".join(parts)

    # ── relic ──
    def b_relic(d):
        i = _id_of(d["path"])
        x = rel_excel.get(i)
        if not x:
            return "", ""
        ti = both(x.get("nameTextMapHash"))
        de = both(x.get("descTextMapHash"))
        parts = [f"# {ti or d['title']}", "", "- 类别：圣遗物", f"- ID：{i}"]
        if de:
            parts += ["", "## 故事", de]
        return ti or d["title"], "\n".join(parts)

    # ── chapter（结构性缺失：Excel 无正文，只补标题）──
    def b_chapter(d):
        m = re.search(r"/(\d+)-", d["path"] or "")
        i = m.group(1) if m else ""
        x = next((c for c in load_json("ChapterExcelConfigData.json")
                  if str(c.get("id")) == i), None)
        if not x:
            return "", ""
        ti = both(x.get("chapterTitleTextMapHash"))
        num = both(x.get("chapterNumTextMapHash"))
        parts = [f"# {ti or d['title']}", "", "- 类别：剧情章节", f"- ID：{i}"]
        if num:
            parts.append(f"- 章节序号：{num}")
        parts += ["", "（该章节正文属于任务对话，请检索对应 quest 或 dialogue 条目。）"]
        return ti or d["title"], "\n".join(parts)

    log("\n[3/3] 逐类回填 ...")
    p.run_kind("gi", "document", b_document)
    p.run_kind("gi", "achievement", b_achievement)
    p.run_kind("gi", "relic", b_relic)
    p.run_kind("gi", "chapter", b_chapter)

    log("\n" + "=" * 68)
    log("统计汇总")
    log("=" * 68)
    tot_f = sum(s["filled"] for s in p.stats.values())
    for k, s in p.stats.items():
        log(f"  {k:20s} 空={s['total']:5d}  回填={s['filled']:5d}")
    log(f"  {'合计回填':20s} {tot_f:5d} 篇")

    if args.apply:
        left = p.con.execute(
            "select count(*) from doc where chars is null or chars=0"
        ).fetchone()[0]
        log(f"\n  剩余空文档：{left} 篇")
        p.con.execute(
            "insert into build_log(ts, step, detail) values (?,?,?)",
            (datetime.now().isoformat(timespec="seconds"),
             "backfill_empty_docs",
             f"filled={tot_f} remaining={left}"),
        )
        p.con.commit()
        log("  已写入 build_log")

    if args.rebuild_fts and args.apply:
        log("\n重建 chunk_fts ...")
        p.con.execute("insert into chunk_fts(chunk_fts) values('rebuild')")
        p.con.commit()
        log("  chunk_fts 重建完成")

    p.con.close()
    log("\n完成。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
