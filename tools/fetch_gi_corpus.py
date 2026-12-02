# -*- coding: utf-8 -*-
"""把智慧宫问问「原神」全量文本抓下来，作为灰眸的本地数据库。

为什么不走 MCP：
  MCP 的 akasha_read 一次一篇、还要走 JSON-RPC（有配额与 token 记账）。
  而站点前端用的是普通 HTTP：
      GET /api/gi/index                → 一次返回全部文档清单（实测 23.5 MB / 94,990 篇）
      GET /api/gi/doc/raw?path=<path>  → 一次拿一篇正文
  用这两个接口能把 94,990 篇抓完，总数据量约 68 MB。

为什么存进 SQLite 而不是文件：
  单篇平均只有 0.3~1 KB（大量是对话条目），9.5 万个小文件对文件系统很不友好。
  存进库还能顺手建 FTS5(trigram) 索引，灰眸本地检索直接可用。

礼貌性：
  · 并发默认 8，带请求间隔，实测速率约 10~20 请求/秒
  · 出错退避重试；连续大量失败会自动放慢
  · 带明确 User-Agent，方便站长识别
  · 支持断点续传（status='ok' 的直接跳过）
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import time
from datetime import datetime

import httpx

BASE = "https://agent.zlb.ink/api/gi"
ROOT = "/opt/qq-roleplay-bot/data/gi_corpus"
DB = os.path.join(ROOT, "gi_corpus.db")
UA = "gi-corpus-archive/1.0 (personal QQ bot lore database; contact via owner)"
SOURCES = ["ingame_zh", "miyoushe", "bilibili", "moegirl", "bwiki", "ingame_en"]
# 抓取顺序：中文剧情/考据源优先，灰眸先能用；英文版（ingame_en 三万八千篇）放最后
SOURCE_PRIORITY = ["ingame_zh", "miyoushe", "bilibili", "moegirl", "bwiki", "ingame_en"]


def log(msg: str) -> None:
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


# ── 内容校验（血泪教训）─────────────────────────────────────────
# 第一版只判断 HTTP 200，于是把站点的限流提示当成正文收了 9.4 万份：
#   {"content":"你的操作过快，请喝杯茶再继续吧。","truncated":true,"banned":true}
# HTTP 200 + 非空 ≠ 成功。必须校验内容形态。
BAN_MARKERS = ("喝杯茶", "操作过快", '"banned"', "banned:true")


def check_content(txt: str) -> str:
    """返回 '' 表示内容正常；否则返回问题标记。"""
    s = (txt or "").strip()
    if not s:
        return "empty"
    for m in BAN_MARKERS:
        if m in s:
            return "banned"
    if s.startswith("{"):
        try:
            j = json.loads(s)
            if isinstance(j, dict) and ("banned" in j or "truncated" in j
                                        or (set(j.keys()) <= {"content", "truncated", "banned"})):
                return "banned"
        except Exception:
            pass
    return ""


class Banned(Exception):
    """站点限流/封禁 —— 立刻停止，不要继续打。"""


def init_db() -> sqlite3.Connection:
    os.makedirs(ROOT, exist_ok=True)
    con = sqlite3.connect(DB)
    con.execute("pragma journal_mode=WAL")
    con.execute("pragma synchronous=NORMAL")
    con.execute("""
        CREATE TABLE IF NOT EXISTS docs (
            path       TEXT PRIMARY KEY,
            path_hash  TEXT,
            name       TEXT,
            type       TEXT,
            category   TEXT,
            source     TEXT,
            content    TEXT,
            bytes      INTEGER DEFAULT 0,
            status     TEXT DEFAULT 'pending',
            err        TEXT,
            fetched_at TEXT
        )""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_docs_status ON docs(status)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_docs_type ON docs(type)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_docs_source ON docs(source)")
    con.commit()
    return con


def load_index(con: sqlite3.Connection, sources: list[str], limit: int = 0) -> int:
    idx_path = os.path.join(ROOT, "index.json")
    if not os.path.exists(idx_path) or os.path.getsize(idx_path) < 1000:
        log("拉取全量清单 /api/gi/index …")
        with httpx.Client(timeout=180, headers={"User-Agent": UA}) as c:
            r = c.get(BASE + "/index")
            r.raise_for_status()
            open(idx_path, "wb").write(r.content)
        log("清单已保存 %s（%.1f MB）" % (idx_path, os.path.getsize(idx_path) / 1024 / 1024))

    arr = json.load(open(idx_path, encoding="utf-8"))
    rows = []
    for d in arr:
        path = d.get("path") or ""
        src = path.split("/")[0]
        if sources and src not in sources:
            continue
        rows.append((path, d.get("pathHash") or "", d.get("name") or "",
                     d.get("type") or "", d.get("category") or "", src))
    if limit:
        rows = rows[:limit]
    con.executemany(
        "INSERT OR IGNORE INTO docs (path, path_hash, name, type, category, source) "
        "VALUES (?,?,?,?,?,?)", rows)
    con.commit()
    return len(rows)


async def fetch_one(client: httpx.AsyncClient, sem: asyncio.Semaphore,
                    path: str, retries: int = 3) -> tuple[str, str | None, str]:
    """返回 (path, content|None, err)。内容不像原文一律当失败，并且限流立即上报。"""
    url = BASE + "/doc/raw?path=" + httpx.QueryParams({"path": path})["path"]
    async with sem:
        for attempt in range(retries):
            try:
                r = await client.get(url)
                if r.status_code == 200:
                    problem = check_content(r.text)
                    if problem == "banned":
                        raise Banned()
                    if problem:
                        return path, None, problem
                    return path, r.text, ""
                if r.status_code in (429, 403):
                    raise Banned()
                if r.status_code in (500, 502, 503, 504):
                    await asyncio.sleep(1.0 * (2 ** attempt))
                    continue
                return path, None, "HTTP %d" % r.status_code
            except Banned:
                raise
            except Exception as e:
                if attempt == retries - 1:
                    return path, None, "%s: %s" % (type(e).__name__, str(e)[:60])
                await asyncio.sleep(1.0 * (2 ** attempt))
    return path, None, "重试耗尽"


async def run(sources: list[str], concurrency: int, delay: float, limit: int,
              batch: int = 400) -> None:
    con = init_db()
    total = load_index(con, sources, limit)
    log("清单载入 %d 篇（来源：%s）" % (total, ",".join(sources) if sources else "全部"))

    done = con.execute("select count(*) from docs where status='ok'").fetchone()[0]
    pend = con.execute("select count(*) from docs where status='pending'").fetchone()[0]
    log("已完成 %d，待抓 %d" % (done, pend))
    if not pend:
        log("没有待抓的文档，直接构建索引")
        build_fts(con)
        return

    sem = asyncio.Semaphore(concurrency)
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    t0 = time.time()
    n_ok = n_err = 0

    async with httpx.AsyncClient(timeout=60, limits=limits, headers={"User-Agent": UA}) as client:
        try:
            while True:
                rows = con.execute(
                    "select path from docs where status='pending' "
                    "order by case source " +
                    " ".join("when '%s' then %d" % (s, i) for i, s in enumerate(SOURCE_PRIORITY)) +
                    " else 99 end, rowid limit ?", (batch,)).fetchall()
                if not rows:
                    break
                paths = [r[0] for r in rows]
                if delay:
                    await asyncio.sleep(delay)
                results = await asyncio.gather(*(fetch_one(client, sem, p) for p in paths))

                now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                ok_rows, err_rows = [], []
                for path, content, err in results:
                    if content is not None:
                        ok_rows.append((content, len(content.encode("utf-8")), now, path))
                        n_ok += 1
                    else:
                        err_rows.append((err, path))
                        n_err += 1
                con.executemany(
                    "update docs set content=?, bytes=?, status='ok', err=NULL, fetched_at=? where path=?",
                    ok_rows)
                con.executemany(
                    "update docs set status='fail', err=? where path=?", err_rows)
                con.commit()

                el = time.time() - t0
                rate = (n_ok + n_err) / el if el else 0
                left = con.execute("select count(*) from docs where status='pending'").fetchone()[0]
                eta = left / rate if rate else 0
                log("已抓 %d/%d  失败 %d  速率 %.2f 篇/秒  剩余 %d  预计还需 %.0f 分钟"
                    % (n_ok, total, n_err, rate, left, eta / 60))
        except Banned:
            log("")
            log("！！站点限流/封禁：返回「%s」" % BAN_MARKERS[0])
            log("！！已立即停止，不再继续请求。剩余 %d 篇保持 pending，稍后可续传。"
                % con.execute("select count(*) from docs where status='pending'").fetchone()[0])
            log("！！把并发和速率降到更低再来（默认已是 1 并发 + 1.5 秒间隔）")
            raise SystemExit(3)

    log("抓取结束：成功 %d，失败 %d，用时 %.0f 分钟" % (n_ok, n_err, (time.time() - t0) / 60))
    build_fts(con)


def build_fts(con: sqlite3.Connection) -> None:
    """建 FTS5(trigram) 索引，供灰眸本地检索用。"""
    log("构建 FTS5 索引 …")
    con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5("
                "content, name, path UNINDEXED, path_hash UNINDEXED, tokenize='trigram')")
    have = con.execute("select count(*) from docs_fts").fetchone()[0]
    todo = con.execute("""
        select path, name, content, path_hash from docs
        where status='ok' and content is not null and path not in (select path from docs_fts)""")
    buf = []
    n = 0
    for path, name, content, ph in todo:
        buf.append((content or "", name or "", path, ph or ""))
        if len(buf) >= 500:
            con.executemany("insert into docs_fts (content,name,path,path_hash) values (?,?,?,?)", buf)
            con.commit()
            n += len(buf)
            buf = []
            log("  已索引 %d 篇" % n)
    if buf:
        con.executemany("insert into docs_fts (content,name,path,path_hash) values (?,?,?,?)", buf)
        con.commit()
        n += len(buf)
    con.execute("INSERT INTO docs_fts(docs_fts) VALUES('optimize')")
    con.commit()
    log("索引完成，本次新增 %d 篇（之前已有 %d）" % (n, have))
    tot = con.execute("select count(*) from docs where status='ok'").fetchone()[0]
    byt = con.execute("select sum(bytes) from docs where status='ok'").fetchone()[0] or 0
    log("库里共 %d 篇，%.1f MB" % (tot, byt / 1024 / 1024))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sources", default="ingame_zh,miyoushe,bilibili,moegirl,bwiki",
                    help="逗号分隔；all=全部（含 ingame_en 英文）")
    ap.add_argument("--concurrency", type=int, default=1,
                    help="默认 1：实测 50 并发会被站点限流封禁，宁可慢")
    ap.add_argument("--delay", type=float, default=1.5,
                    help="每批前的额外间隔（秒），默认 1.5")
    ap.add_argument("--limit", type=int, default=0, help="只抓前 N 篇（测试用）")
    ap.add_argument("--fts-only", action="store_true", help="只建索引不抓取")
    ap.add_argument("--probe", action="store_true", help="只发一个请求，看是否仍被限流")
    a = ap.parse_args()

    sources = SOURCES if a.sources.strip() == "all" else [s for s in a.sources.split(",") if s]
    if a.probe:
        # 只发一个请求，判断是否仍在限流（每次探测仅 1 次请求，尊重对方）
        with httpx.Client(timeout=30, headers={"User-Agent": UA}) as c:
            r = c.get(BASE + "/doc/raw", params={"path": "bwiki/挪德卡莱/哥伦比娅.md"})
            problem = check_content(r.text)
            log("探测：HTTP %s，%d 字节，判定=%s" % (
                r.status_code, len(r.text), problem or "正常（未被限流）"))
            if problem:
                log("  返回内容：%s" % r.text[:160].replace("\n", " "))
        return
    if a.fts_only:
        build_fts(init_db())
        return
    asyncio.run(run(sources, max(1, a.concurrency), a.delay, a.limit))


if __name__ == "__main__":
    main()
