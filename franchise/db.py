"""franchise/db.py — 独立于 NoneBot 的 SQLite 访问 + 迁移。

与原项目 core/database.py 并存：本模块可脱离 NoneBot 运行时单独运行
（供同步 CLI / 计划任务使用），字段命名与主库完全一致。
"""
import os
import json
import sqlite3
from datetime import datetime

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(BASE, "data", "bot.db")

# personas 表需要新增的列（幂等迁移）
NEW_COLUMNS = {
    "source": "TEXT DEFAULT ''",
    "source_id": "TEXT DEFAULT ''",
    "canon_version": "TEXT DEFAULT ''",
    "story_point": "TEXT DEFAULT ''",
    "voice_lines": "TEXT DEFAULT ''",
    "relationship_map": "TEXT DEFAULT ''",
    "lore_keywords": "TEXT DEFAULT ''",
    "last_synced_at": "TEXT DEFAULT ''",
    "sync_status": "TEXT DEFAULT ''",
}

PERSONA_FIELDS = [
    "id", "name", "nickname", "avatar", "description", "system_prompt",
    "greeting", "temperature", "model", "is_active", "card_json",
    "created_at", "updated_at", "world_setting", "library",
    "source", "source_id", "canon_version", "story_point", "voice_lines",
    "relationship_map", "lore_keywords", "last_synced_at", "sync_status",

    "voice_fingerprint",]


def _connect():
    return sqlite3.connect(DB)


def migrate():
    conn = _connect()
    cur = conn.cursor()
    cols = {r[1] for r in cur.execute("PRAGMA table_info(personas)")}
    for name, decl in NEW_COLUMNS.items():
        if name not in cols:
            cur.execute(f"ALTER TABLE personas ADD COLUMN {name} {decl}")
    cur.execute("""CREATE TABLE IF NOT EXISTS franchise_sync (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        franchise TEXT NOT NULL,
        kind TEXT DEFAULT '',
        subject TEXT DEFAULT '',
        status TEXT DEFAULT 'ok',
        message TEXT DEFAULT '',
        created_at TEXT NOT NULL
    )""")
    cur.execute("""CREATE TABLE IF NOT EXISTS franchise_state (
        franchise TEXT PRIMARY KEY,
        canon_version TEXT DEFAULT '',
        last_check TEXT DEFAULT ''
    )""")
    conn.commit()
    conn.close()


def get_setting(key: str, default: str = "") -> str:
    conn = _connect()
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    conn.close()
    return row[0] if row else default


def set_setting(key: str, value: str) -> None:
    conn = _connect()
    conn.execute(
        "INSERT INTO settings(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )
    conn.commit()
    conn.close()


def get_persona_by_source(source: str, source_id: str):
    conn = _connect()
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT * FROM personas WHERE source=? AND source_id=?",
        (source, source_id),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_persona_by_name(name: str):
    conn = _connect()
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT * FROM personas WHERE name=? COLLATE NOCASE", (name,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def upsert_persona(p: dict) -> int:
    """按 source+source_id 或 name 更新；都不存在则新建。"""
    migrate()
    conn = _connect()
    cur = conn.cursor()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    data = {f: p.get(f) for f in PERSONA_FIELDS}
    data["updated_at"] = now

    existing = None
    if data.get("source") and data.get("source_id"):
        existing = cur.execute(
            "SELECT id FROM personas WHERE source=? AND source_id=?",
            (data["source"], data["source_id"]),
        ).fetchone()
    if existing is None and data.get("name"):
        existing = cur.execute(
            "SELECT id FROM personas WHERE name=? COLLATE NOCASE",
            (data["name"],),
        ).fetchone()

    if existing:
        pid = existing[0]
        # 保留原有创建时间（created_at 非空约束）
        if not data.get("created_at"):
            old = cur.execute("SELECT created_at FROM personas WHERE id=?", (pid,)).fetchone()
            data["created_at"] = (old[0] if old and old[0] else now)
        sets = ", ".join(f"{f}=?" for f in PERSONA_FIELDS if f != "id")
        vals = [data[f] for f in PERSONA_FIELDS if f != "id"]
        cur.execute(f"UPDATE personas SET {sets} WHERE id=?", (*vals, pid))
    else:
        data["created_at"] = now
        cols = [f for f in PERSONA_FIELDS if f != "id"]
        marks = ", ".join("?" for _ in cols)
        cur.execute(
            f"INSERT INTO personas ({', '.join(cols)}) VALUES ({marks})",
            [data[f] for f in cols],
        )
        pid = cur.lastrowid
    conn.commit()
    conn.close()
    return pid


def log_sync(franchise: str, kind: str, subject: str, status: str, message: str = "") -> None:
    conn = _connect()
    conn.execute(
        "INSERT INTO franchise_sync(franchise, kind, subject, status, message, created_at) "
        "VALUES (?,?,?,?,?,?)",
        (franchise, kind, subject, status, message[:2000], datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )
    conn.commit()
    conn.close()


def get_franchise_state(franchise: str):
    conn = _connect()
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT * FROM franchise_state WHERE franchise=?", (franchise,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def set_franchise_state(franchise: str, canon_version: str) -> None:
    conn = _connect()
    conn.execute(
        "INSERT INTO franchise_state(franchise, canon_version, last_check) VALUES(?,?,?) "
        "ON CONFLICT(franchise) DO UPDATE SET canon_version=excluded.canon_version, last_check=excluded.last_check",
        (franchise, canon_version, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )
    conn.commit()
    conn.close()


def list_sync_logs(limit: int = 50):
    conn = _connect()
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM franchise_sync ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def count_personas_by_source():
    """按 (source, sync_status) 统计人设数量，供数据源中心展示。"""
    conn = _connect()
    rows = conn.execute(
        "SELECT source, sync_status, COUNT(*) n FROM personas "
        "GROUP BY source, sync_status ORDER BY n DESC"
    ).fetchall()
    conn.close()
    out = {}
    for source, status, n in rows:
        key = source or "(未标记)"
        out.setdefault(key, {})[status or ""] = n
    return out
