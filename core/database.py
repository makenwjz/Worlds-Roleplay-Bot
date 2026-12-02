"""数据库操作层 — 使用 aiosqlite 异步访问 SQLite。"""
import os
import time
from contextlib import asynccontextmanager
import aiosqlite
from datetime import datetime

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS personas (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT    NOT NULL,
    nickname      TEXT    DEFAULT '',
    avatar        TEXT    DEFAULT '',
    description   TEXT    DEFAULT '',
    system_prompt TEXT    NOT NULL DEFAULT '',
    greeting      TEXT    DEFAULT '',
    world_setting TEXT    DEFAULT '',
    temperature   REAL    DEFAULT 0.8,
    model         TEXT    DEFAULT '',
    is_active     INTEGER DEFAULT 1,
    card_json     TEXT    DEFAULT '',
    library       TEXT    DEFAULT '未分类',
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT    NOT NULL DEFAULT '',
    user_id     TEXT    NOT NULL DEFAULT '',
    sender_name TEXT    DEFAULT '',
    persona_id  INTEGER NOT NULL,
    role        TEXT    NOT NULL,
    content     TEXT    NOT NULL,
    created_at  TEXT    NOT NULL,
    FOREIGN KEY (persona_id) REFERENCES personas(id)
);

CREATE TABLE IF NOT EXISTS session_state (
    session_id         TEXT PRIMARY KEY,
    current_persona_id INTEGER
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);


CREATE TABLE IF NOT EXISTS libraries (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    name   TEXT NOT NULL UNIQUE,
    parent TEXT DEFAULT ''
);

-- 全局世界观库（按作品库归属：如绝区零/原神/崩铁等，只给对应库的角色注入）
CREATE TABLE IF NOT EXISTS global_lore (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    library       TEXT    DEFAULT '',
    category      TEXT    DEFAULT 'lore',
    title         TEXT    NOT NULL,
    content       TEXT    NOT NULL DEFAULT '',
    keywords      TEXT    DEFAULT '[]',
    always_inject INTEGER DEFAULT 0,
    created_at    TEXT    NOT NULL
);

-- 角色投稿系统：任意群投稿 → 审核群审核通过后入库
CREATE TABLE IF NOT EXISTS submissions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    submitter_id  TEXT    NOT NULL,
    submitter_name TEXT   DEFAULT '',
    group_id      TEXT    DEFAULT '',
    group_name    TEXT    DEFAULT '',
    name          TEXT    DEFAULT '',
    content       TEXT    NOT NULL,
    status        TEXT    DEFAULT 'pending',
    persona_id    INTEGER DEFAULT 0,
    created_at    TEXT    NOT NULL,
    reviewed_at   TEXT    DEFAULT ''
);

-- 成就定义表（角色成就 persona_id>0；全局成就 persona_id=0）
CREATE TABLE IF NOT EXISTS achievements (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    code         TEXT    NOT NULL UNIQUE,
    title        TEXT    NOT NULL,
    descr        TEXT    DEFAULT '',
    category     TEXT    DEFAULT 'role',   -- role=角色成就 / global=全局成就
    persona_id   INTEGER DEFAULT 0,
    cond_type    TEXT    DEFAULT '',        -- favorability/milestones/submissions/approved/dialogue/voice/night...
    cond_value   INTEGER DEFAULT 0,
    icon         TEXT    DEFAULT '🏆'
);

-- 用户已解锁成就
CREATE TABLE IF NOT EXISTS user_achievements (
    user_id        TEXT NOT NULL,
    achievement_id INTEGER NOT NULL,
    unlocked_at    TEXT NOT NULL,
    PRIMARY KEY (user_id, achievement_id)
);

-- 群消息记录（用于群聊总结等）：bot 收到的群消息持久化
CREATE TABLE IF NOT EXISTS group_messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id    TEXT NOT NULL,
    user_id     TEXT DEFAULT '',
    sender_name TEXT DEFAULT '',
    content     TEXT DEFAULT '',
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_group_msgs_gid_time ON group_messages (group_id, created_at);
"""
def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _db_path() -> str:
    d = os.path.dirname(config.BOT_DB_PATH)
    if d:
        os.makedirs(d, exist_ok=True)
    return config.BOT_DB_PATH


_SETTINGS_CACHE: dict[str, str] | None = None
_SETTINGS_CACHE_TS: float = 0.0
_SETTINGS_TTL: float = 5.0


def invalidate_settings_cache() -> None:
    global _SETTINGS_CACHE, _SETTINGS_CACHE_TS
    _SETTINGS_CACHE = None
    _SETTINGS_CACHE_TS = 0.0


@asynccontextmanager
async def _connect():
    """统一打开 SQLite 连接并设置每连接必需的 PRAGMA（busy_timeout + synchronous=NORMAL）。"""
    async with aiosqlite.connect(_db_path(), timeout=30) as db:
        await db.execute("PRAGMA busy_timeout=30000")
        await db.execute("PRAGMA synchronous=NORMAL")
        yield db


async def init_db():
    async with _connect() as db:
        # 2026-11-06：WAL + busy_timeout，避免高频写时 database is locked
        try:
            await db.execute("PRAGMA journal_mode=WAL")
            await db.execute("PRAGMA busy_timeout=30000")
            await db.execute("PRAGMA synchronous=NORMAL")
        except Exception:
            pass
        await db.executescript(SCHEMA)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_conv_sess_persona_id ON conversations (session_id, persona_id, id)"
        )
        await db.commit()

        # ── 迁移：为旧表补充新列 ──────────────────────────
        cols = await _table_columns(db, "conversations")
        if "session_id" not in cols:
            await db.execute(
                "ALTER TABLE conversations ADD COLUMN session_id TEXT DEFAULT ''"
            )
        if "sender_name" not in cols:
            await db.execute(
                "ALTER TABLE conversations ADD COLUMN sender_name TEXT DEFAULT ''"
            )
        # 迁移：card_json 列
        pcols = await _table_columns(db, "personas")
        if "card_json" not in pcols:
            await db.execute(
                "ALTER TABLE personas ADD COLUMN card_json TEXT DEFAULT ''"
            )
        if "world_setting" not in pcols:
            await db.execute(
                "ALTER TABLE personas ADD COLUMN world_setting TEXT DEFAULT ''"
            )
        # 迁移：library 列（角色卡库，如 原神·蒙德 / 邦多利）
        if "library" not in pcols:
            await db.execute(
                "ALTER TABLE personas ADD COLUMN library TEXT DEFAULT '未分类'"
            )
            await db.execute(
                "UPDATE personas SET library = '未分类' WHERE library IS NULL OR library = ''"
            )
        # 迁移：voice_character 列（人设指定的语音音色角色，空则按人设名匹配）
        if "voice_character" not in pcols:
            await db.execute(
                "ALTER TABLE personas ADD COLUMN voice_character TEXT DEFAULT ''"
            )
        # 迁移：voice_fingerprint 列（说话风格指纹，由官方语音总结而来）
        if "voice_fingerprint" not in pcols:
            await db.execute(
                "ALTER TABLE personas ADD COLUMN voice_fingerprint TEXT DEFAULT ''"
            )
        # 迁移：把现有角色库名回填到 libraries 表（空库也能显示）
        await db.execute(
            "INSERT OR IGNORE INTO libraries (name) "
            "SELECT DISTINCT library FROM personas "
            "WHERE library IS NOT NULL AND TRIM(library) <> '' AND TRIM(library) <> '未分类'"
        )
        # 迁移：libraries.parent 列（二级目录），并按「父·子」命名约定自动建总库、回填归属
        lcols = await _table_columns(db, "libraries")
        if "parent" not in lcols:
            await db.execute(
                "ALTER TABLE libraries ADD COLUMN parent TEXT DEFAULT ''"
            )
        cur = await db.execute("SELECT name FROM libraries")
        for (n,) in await cur.fetchall():
            await _ensure_hierarchy(db, n)
        # 回填 session_id
        await db.execute(
            "UPDATE conversations SET session_id = 'private_' || user_id "
            "WHERE session_id = '' OR session_id IS NULL"
        )
        # 迁移旧 user_state → session_state
        try:
            await db.execute(
                "INSERT OR IGNORE INTO session_state (session_id, current_persona_id) "
                "SELECT 'private_' || user_id, current_persona_id FROM user_state "
                "WHERE current_persona_id IS NOT NULL"
            )
            await db.commit()
        except Exception:
            pass

        # 写入默认 LLM 设置（仅首次）
        defaults = {
            "llm_api_base": config.LLM_API_BASE,
            "llm_api_key": config.LLM_API_KEY,
            "llm_model": config.LLM_MODEL,
            "llm_temperature": str(config.LLM_TEMPERATURE),
            "llm_max_history": str(config.LLM_MAX_HISTORY),
            "vision_enabled": "false",
            "vision_api_base": "",
            "vision_model": "Qwen/Qwen3-VL-8B-Instruct",
            "vision_custom_key": "",
            "obey_keyword": "麦卡恩",
            "napcat_http_port": "3000",
            "napcat_http_token": "",
            "napcat_container": "napcat",
        }
        for k, v in defaults.items():
            await db.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v)
            )
        await db.commit()

    # 写入内置成就定义（幂等）
    await init_achievements()

    # 跑团模式表（幂等）
    await init_trpg_tables()


async def _table_columns(db, table: str) -> list[str]:
    cur = await db.execute(f"PRAGMA table_info({table})")
    return [row[1] for row in await cur.fetchall()]


async def _ensure_hierarchy(db, name: str) -> None:
    """确保库名存在于 libraries 表，并按「父·子」命名约定自动创建总库、设置 parent。

    例：原神·蒙德 → 自动建总库「原神」并把「原神·蒙德」挂为其子库。
    """
    if not name or not name.strip():
        return
    name = name.strip()
    if name == "未分类":
        return
    cur = await db.execute("SELECT name FROM libraries")
    names = {r[0] for r in await cur.fetchall()}
    if "·" in name:
        head = name.split("·", 1)[0].strip()
        if head and head not in names:
            await db.execute(
                "INSERT OR IGNORE INTO libraries (name, parent) VALUES (?, '')", (head,)
            )
            names.add(head)
        if head and head != name:
            await db.execute(
                "UPDATE libraries SET parent = ? WHERE name = ?", (head, name)
            )
    if name not in names:
        parent = ""
        if "·" in name:
            head = name.split("·", 1)[0].strip()
            if head and head != name:
                parent = head
        await db.execute(
            "INSERT OR IGNORE INTO libraries (name, parent) VALUES (?, ?)", (name, parent)
        )


# ── Personas ──────────────────────────────────────────────

async def create_persona(data: dict) -> dict:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        now = _now()
        cursor = await db.execute(
            """INSERT INTO personas
               (name, nickname, avatar, description, system_prompt,
                greeting, world_setting, temperature, model, is_active, card_json, library, voice_character, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                data.get("name", ""),
                data.get("nickname", ""),
                data.get("avatar", ""),
                data.get("description", ""),
                data.get("system_prompt", ""),
                data.get("greeting", ""),
                data.get("world_setting", ""),
                float(data.get("temperature", 0.8)),
                data.get("model", ""),
                int(data.get("is_active", 1)),
                data.get("card_json", ""),
                data.get("library", "未分类"),
                data.get("voice_character", ""),
                now, now,
            ),
        )
        await db.commit()
        await _touch_library(data.get("library", ""))
        return await get_persona(cursor.lastrowid)


async def get_persona(pid: int) -> dict | None:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM personas WHERE id = ?", (pid,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def get_persona_by_name(name: str) -> dict | None:
    q = (name or "").strip()
    if not q:
        return None
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        # 1) 支持 "库名 角色名" 或 "库名/角色名" 精确区分同名角色（如：崩坏3 希儿）
        for sep in ("/", " "):
            if sep in q:
                lib_part, char_part = q.split(sep, 1)
                lib_part, char_part = lib_part.strip(), char_part.strip()
                if lib_part and char_part:
                    cur = await db.execute(
                        "SELECT * FROM personas WHERE name = ? COLLATE NOCASE AND library LIKE ?",
                        (char_part, f"%{lib_part}%"),
                    )
                    row = await cur.fetchone()
                    if row:
                        return dict(row)
        # 2) 精确匹配角色名
        cur = await db.execute(
            "SELECT * FROM personas WHERE name = ? COLLATE NOCASE ORDER BY id ASC", (q,)
        )
        row = await cur.fetchone()
        if row:
            return dict(row)
        # 3) 匹配别名（nickname 字段，支持逗号/斜杠分隔）
        cur = await db.execute("SELECT * FROM personas WHERE TRIM(COALESCE(nickname, '')) != ''")
        ql = q.lower()
        for r in await cur.fetchall():
            aliases = [a.strip().lower() for a in r["nickname"].replace("，", ",").replace("/", ",").split(",") if a.strip()]
            if ql in aliases:
                return dict(r)
        return None


async def list_personas(active_only: bool = False, library: str | None = None) -> list[dict]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        sql = "SELECT * FROM personas"
        conds, vals = [], []
        if active_only:
            conds.append("is_active = 1")
        if library:
            conds.append("library = ?")
            vals.append(library)
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        sql += " ORDER BY id"
        cur = await db.execute(sql, vals)
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def list_libraries() -> list[dict]:
    """返回全部角色库及其角色数量（含空库）与上级库 parent。"""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT name, parent FROM libraries ORDER BY id"
        )
        lib_rows = await cur.fetchall()
        cur = await db.execute(
            "SELECT COALESCE(NULLIF(TRIM(library), ''), '未分类') AS lib, COUNT(*) FROM personas GROUP BY 1"
        )
        counts = {lib: cnt for lib, cnt in await cur.fetchall()}
        libs = [{"name": r[0], "parent": r[1], "count": counts.get(r[0], 0)} for r in lib_rows]
        # 兜底：保证「未分类」一定存在。
        # 但**必须先判断是否已存在** —— libraries 表里本来就有这条记录时，
        # 无条件 append 会让同一个名字出现两次（后台左侧、QQ /库列表 都会重复）。
        if not any(l["name"] == "未分类" for l in libs):
            libs.append({"name": "未分类", "parent": "", "count": counts.get("未分类", 0)})
        return libs


async def create_library(name: str, parent: str = "") -> None:
    """创建角色库（已存在则忽略），parent 可显式指定，留空则按命名约定自动推断。"""
    async with _connect() as db:
        name = name.strip()
        await _ensure_hierarchy(db, name)
        if parent and parent.strip() and parent.strip() != name:
            await db.execute(
                "UPDATE libraries SET parent = ? WHERE name = ?",
                (parent.strip(), name),
            )
        await db.commit()


async def rename_library(old_name: str, new_name: str) -> int:
    async with _connect() as db:
        await db.execute(
            "UPDATE libraries SET name = ? WHERE name = ?", (new_name, old_name)
        )
        # 子库跟随父库改名
        await db.execute(
            "UPDATE libraries SET parent = ? WHERE parent = ?", (new_name, old_name)
        )
        await db.execute(
            "UPDATE personas SET library = ? WHERE library = ?", (new_name, old_name)
        )
        # 改名后重新推断归属（如 原神·蒙德 → 邦多利·蒙德）
        await _ensure_hierarchy(db, new_name)
        await db.commit()
        cur = await db.execute(
            "SELECT COUNT(*) FROM personas WHERE library = ?", (new_name,)
        )
        (n,) = await cur.fetchone()
        return n


async def delete_library(name: str) -> int:
    """删除库：库内角色移回「未分类」，子库的 parent 清空（自动升为顶级），不删除角色本身。"""
    async with _connect() as db:
        await db.execute("DELETE FROM libraries WHERE name = ?", (name,))
        await db.execute("UPDATE libraries SET parent = '' WHERE parent = ?", (name,))
        cur = await db.execute(
            "UPDATE personas SET library = '未分类' WHERE library = ?", (name,)
        )
        await db.commit()
        return cur.rowcount


async def _touch_library(name: str) -> None:
    """确保库名存在于 libraries 表（导入/编辑指定新库名时自动建库并推断 parent）。"""
    if not name or not name.strip() or name.strip() == "未分类":
        return
    async with _connect() as db:
        await _ensure_hierarchy(db, name)
        await db.commit()


async def update_persona(pid: int, data: dict) -> dict | None:
    fields = (
        "name", "nickname", "avatar", "description", "system_prompt",
        "greeting", "world_setting", "temperature", "model", "is_active", "card_json",
        "library", "voice_character",
    )
    sets = [f"{f} = ?" for f in fields if f in data]
    vals = [data[f] for f in fields if f in data]
    if not sets:
        return await get_persona(pid)
    sets.append("updated_at = ?")
    vals.append(_now())
    vals.append(pid)
    async with _connect() as db:
        await db.execute(
            f"UPDATE personas SET {', '.join(sets)} WHERE id = ?", vals
        )
        await db.commit()
    if "library" in data:
        await _touch_library(data["library"])
    return await get_persona(pid)


async def delete_persona(pid: int) -> bool:
    async with _connect() as db:
        cur = await db.execute("DELETE FROM personas WHERE id = ?", (pid,))
        await db.execute("DELETE FROM conversations WHERE persona_id = ?", (pid,))
        await db.commit()
        return cur.rowcount > 0


# ── Conversations ─────────────────────────────────────────

async def add_message(
    session_id: str, user_id: str, sender_name: str,
    persona_id: int, role: str, content: str,
):
    async with _connect() as db:
        await db.execute(
            """INSERT INTO conversations
               (session_id, user_id, sender_name, persona_id, role, content, created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (session_id, user_id, sender_name, persona_id, role, content, _now()),
        )
        await db.commit()


async def get_history(
    session_id: str, persona_id: int, limit: int = 20, user_id: str = ""
) -> list[dict]:
    """取会话历史。

    user_id 留空 → 返回整个会话；群聊下这是正确的，角色本来就该看见整群人在说什么。
    user_id 传入 → 只返回该用户自己说过的话。
    记忆分析必须传 user_id：session_id 是群级的（group_<群号>），
    不按用户过滤就会把别人的发言当成TA说的话，导致不同用户被总结成同一个人。
    """
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        if user_id:
            cur = await db.execute(
                """SELECT role, content FROM conversations
                   WHERE session_id = ? AND persona_id = ? AND user_id = ?
                   ORDER BY id DESC LIMIT ?""",
                (session_id, persona_id, user_id, limit),
            )
        else:
            cur = await db.execute(
                """SELECT role, content FROM conversations
                   WHERE session_id = ? AND persona_id = ?
                   ORDER BY id DESC LIMIT ?""",
                (session_id, persona_id, limit),
            )
        rows = await cur.fetchall()
        return [dict(r) for r in reversed(rows)]


async def clear_history(session_id: str, persona_id: int | None = None):
    async with _connect() as db:
        if persona_id:
            await db.execute(
                "DELETE FROM conversations WHERE session_id = ? AND persona_id = ?",
                (session_id, persona_id),
            )
        else:
            await db.execute(
                "DELETE FROM conversations WHERE session_id = ?", (session_id,)
            )
        await db.commit()


async def list_conversations(
    session_id: str | None = None, limit: int = 100
) -> list[dict]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        if session_id:
            cur = await db.execute(
                """SELECT c.*, p.name as persona_name FROM conversations c
                   LEFT JOIN personas p ON c.persona_id = p.id
                   WHERE c.session_id = ? ORDER BY c.id DESC LIMIT ?""",
                (session_id, limit),
            )
        else:
            cur = await db.execute(
                """SELECT c.*, p.name as persona_name FROM conversations c
                   LEFT JOIN personas p ON c.persona_id = p.id
                   ORDER BY c.id DESC LIMIT ?""",
                (limit,),
            )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


# ── Session State ─────────────────────────────────────────

async def get_current_persona(session_id: str) -> dict | None:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            """SELECT p.* FROM session_state s
               JOIN personas p ON s.current_persona_id = p.id
               WHERE s.session_id = ? AND p.is_active = 1""",
            (session_id,),
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def set_current_persona(session_id: str, persona_id: int):
    async with _connect() as db:
        await db.execute(
            """INSERT INTO session_state (session_id, current_persona_id) VALUES (?, ?)
               ON CONFLICT(session_id) DO UPDATE SET current_persona_id = ?""",
            (session_id, persona_id, persona_id),
        )
        await db.commit()


# ── Settings ──────────────────────────────────────────────

async def _load_settings_cached() -> dict[str, str]:
    global _SETTINGS_CACHE, _SETTINGS_CACHE_TS
    now = time.monotonic()
    if _SETTINGS_CACHE is not None and (now - _SETTINGS_CACHE_TS) < _SETTINGS_TTL:
        return _SETTINGS_CACHE
    async with _connect() as db:
        cur = await db.execute("SELECT key, value FROM settings")
        rows = await cur.fetchall()
        data = {k: v for k, v in rows}
    _SETTINGS_CACHE = data
    _SETTINGS_CACHE_TS = now
    return data


async def get_setting(key: str, default: str = "") -> str:
    data = await _load_settings_cached()
    return data.get(key, default)


async def set_setting(key: str, value: str):
    async with _connect() as db:
        await db.execute(
            """INSERT INTO settings (key, value) VALUES (?, ?)
               ON CONFLICT(key) DO UPDATE SET value = ?""",
            (key, value, value),
        )
        await db.commit()
    invalidate_settings_cache()


async def get_all_settings() -> dict:
    return dict(await _load_settings_cached())




# ── Special Mode（特化人格，与角色扮演完全隔离）────────────────────

async def init_special_tables():
    """特化人格：会话级开关 + 独立对话历史。"""
    async with _connect() as db:
        await db.execute(
            """CREATE TABLE IF NOT EXISTS special_state (
                session_id TEXT PRIMARY KEY,
                persona    TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )"""
        )
        await db.execute(
            """CREATE TABLE IF NOT EXISTS special_conversations (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role       TEXT NOT NULL,
                content    TEXT NOT NULL,
                created_at TEXT NOT NULL
            )"""
        )
        await db.commit()


async def get_special_state(session_id: str) -> str:
    """返回当前会话激活的特化人格名，未激活返回空串。"""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT persona FROM special_state WHERE session_id = ?", (session_id,)
        )
        row = await cur.fetchone()
        return row[0] if row else ""


async def set_special_state(session_id: str, persona: str):
    async with _connect() as db:
        now = _now()
        await db.execute(
            "INSERT INTO special_state (session_id, persona, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT(session_id) DO UPDATE SET persona = ?, created_at = ?",
            (session_id, persona, now, persona, now),
        )
        await db.commit()


async def clear_special_state(session_id: str):
    async with _connect() as db:
        await db.execute(
            "DELETE FROM special_state WHERE session_id = ?", (session_id,)
        )
        await db.commit()


async def add_special_message(session_id: str, role: str, content: str):
    async with _connect() as db:
        await db.execute(
            """INSERT INTO special_conversations (session_id, role, content, created_at)
               VALUES (?,?,?,?)""",
            (session_id, role, content, _now()),
        )
        await db.commit()


async def get_special_history(session_id: str, limit: int = 20) -> list[dict]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            """SELECT role, content FROM special_conversations
               WHERE session_id = ? ORDER BY id DESC LIMIT ?""",
            (session_id, limit),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in reversed(rows)]


async def clear_special_history(session_id: str):
    async with _connect() as db:
        await db.execute(
            "DELETE FROM special_conversations WHERE session_id = ?", (session_id,)
        )
        await db.commit()


# ── 用户画像（对用户的积累分析，全局记忆）───────────────────

async def init_user_profiles_table():
    async with _connect() as db:
        await db.execute(
            """CREATE TABLE IF NOT EXISTS user_profiles (
                user_id    TEXT PRIMARY KEY,
                name       TEXT NOT NULL DEFAULT '',
                msg_count  INTEGER NOT NULL DEFAULT 0,
                analysis   TEXT NOT NULL DEFAULT '',
                attitude   TEXT NOT NULL DEFAULT '',
                favorability INTEGER NOT NULL DEFAULT 0,
                score      INTEGER NOT NULL DEFAULT 50,
                updated_at TEXT NOT NULL DEFAULT ''
            )"""
        )
        # 迁移：旧库补 attitude / favorability / score 列
        cols = [r[1] for r in await (await db.execute("PRAGMA table_info(user_profiles)")).fetchall()]
        if "attitude" not in cols:
            await db.execute("ALTER TABLE user_profiles ADD COLUMN attitude TEXT NOT NULL DEFAULT ''")
        if "favorability" not in cols:
            await db.execute("ALTER TABLE user_profiles ADD COLUMN favorability INTEGER NOT NULL DEFAULT 0")
        if "score" not in cols:
            await db.execute("ALTER TABLE user_profiles ADD COLUMN score INTEGER NOT NULL DEFAULT 50")
        # 角色专属记忆表：每个角色对每个用户的印象独立存储，防止人设相互污染
        await db.execute(
            """CREATE TABLE IF NOT EXISTS persona_user_memory (
                persona_id   INTEGER NOT NULL,
                user_id      TEXT NOT NULL,
                analysis     TEXT NOT NULL DEFAULT '',
                attitude     TEXT NOT NULL DEFAULT '',
                favorability INTEGER NOT NULL DEFAULT 50,
                relationship_stage TEXT NOT NULL DEFAULT '',
                gong_shou    TEXT NOT NULL DEFAULT '',
                updated_at   TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (persona_id, user_id)
            )"""
        )
        # 迁移：旧表补 relationship_stage 列
        _pcols = [r[1] for r in await (await db.execute("PRAGMA table_info(persona_user_memory)")).fetchall()]
        if "relationship_stage" not in _pcols:
            await db.execute("ALTER TABLE persona_user_memory ADD COLUMN relationship_stage TEXT NOT NULL DEFAULT ''")
        if "gong_shou" not in _pcols:
            await db.execute("ALTER TABLE persona_user_memory ADD COLUMN gong_shou TEXT NOT NULL DEFAULT ''")
        # 里程碑事件表：角色与用户之间值得记住的共同经历
        await db.execute(
            """CREATE TABLE IF NOT EXISTS persona_milestones (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                persona_id INTEGER NOT NULL,
                user_id    TEXT NOT NULL,
                content    TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT ''
            )"""
        )
        # 长期记忆（语义层）：从多次互动沉淀下来的稳定事实。
        # 与「气质性」的 analysis 分开存 —— analysis 每 5 条被整体覆盖，
        # 而事实是累积的：同一条重复出现只累加 weight，说明它稳定。
        await db.execute(
            """CREATE TABLE IF NOT EXISTS persona_user_facts (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                persona_id INTEGER NOT NULL,
                user_id    TEXT NOT NULL,
                category   TEXT NOT NULL DEFAULT '',
                fact       TEXT NOT NULL DEFAULT '',
                weight     INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT '',
                UNIQUE (persona_id, user_id, fact)
            )"""
        )
        await db.commit()


async def record_user_interaction(user_id: str, name: str):
    async with _connect() as db:
        now = _now()
        await db.execute(
            """INSERT INTO user_profiles (user_id, name, msg_count, updated_at)
               VALUES (?,?,1,?)
               ON CONFLICT(user_id) DO UPDATE SET
                   name = CASE WHEN excluded.name != '' THEN excluded.name ELSE name END,
                   msg_count = msg_count + 1,
                   updated_at = ?""",
            (user_id, name, now, now),
        )
        await db.commit()


async def get_user_profile(user_id: str) -> dict | None:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT user_id, name, msg_count, analysis, attitude, favorability, score, updated_at FROM user_profiles WHERE user_id = ?",
            (user_id,),
        )
        row = await cur.fetchone()
        return dict(row) if row else None


# ── 角色专属记忆（按 persona_id + user_id 隔离，防人设污染）──────────

async def get_persona_user_memory(persona_id: int, user_id: str) -> dict | None:
    """某角色对某用户的专属长期记忆（分析 + 心里话 + 好感度 + 关系阶段），附用户昵称。"""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT m.persona_id, m.user_id, m.analysis, m.attitude, m.favorability, m.relationship_stage, m.gong_shou, u.name "
            "FROM persona_user_memory m LEFT JOIN user_profiles u ON m.user_id = u.user_id "
            "WHERE m.persona_id = ? AND m.user_id = ?",
            (persona_id, user_id),
        )
        row = await cur.fetchone()
        return dict(row) if row else None


def _fb_to_stage(favorability: int) -> str:
    """好感度 → 关系阶段（规则映射，随好感度同步变化）。"""
    if favorability >= 90:
        return "亲密"
    if favorability >= 75:
        return "挚友"
    if favorability >= 55:
        return "朋友"
    if favorability >= 35:
        return "认识"
    if favorability >= 15:
        return "陌生"
    return "反感"


async def update_persona_user_analysis(persona_id: int, user_id: str, analysis: str):
    async with _connect() as db:
        await db.execute(
            """INSERT INTO persona_user_memory (persona_id, user_id, analysis, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(persona_id, user_id) DO UPDATE SET
                   analysis = excluded.analysis, updated_at = excluded.updated_at""",
            (persona_id, user_id, analysis, _now()),
        )
        await db.commit()


async def update_persona_user_attitude(persona_id: int, user_id: str, attitude: str, favorability: int):
    """某角色更新对某用户的主观态度（心里话 + 好感度 0-100 + 关系阶段）。"""
    favorability = max(0, min(100, int(favorability)))
    stage = _fb_to_stage(favorability)
    async with _connect() as db:
        await db.execute(
            """INSERT INTO persona_user_memory (persona_id, user_id, attitude, favorability, relationship_stage, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(persona_id, user_id) DO UPDATE SET
                   attitude = excluded.attitude, favorability = excluded.favorability,
                   relationship_stage = excluded.relationship_stage, updated_at = excluded.updated_at""",
            (persona_id, user_id, attitude, favorability, stage, _now()),
        )
        await db.commit()


async def update_persona_relationship(persona_id: int, user_id: str, stage: str):
    """手动更新某角色对某用户的关系阶段。"""
    async with _connect() as db:
        await db.execute(
            """INSERT INTO persona_user_memory (persona_id, user_id, relationship_stage, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(persona_id, user_id) DO UPDATE SET
                   relationship_stage = excluded.relationship_stage, updated_at = excluded.updated_at""",
            (persona_id, user_id, stage, _now()),
        )
        await db.commit()


async def set_persona_gong_shou(persona_id: int, user_id: str, gong_shou: str) -> None:
    """记录某角色给某用户打的攻受印象。

    只接受这三种值：'1'=攻、'0'=受、'?'=角色自己也拿不准。
    这是角色的主观印象，不是客观事实，注入提示词时必须标明这一点。
    """
    v = (gong_shou or "").strip()
    # 归一化全角/半角：分析提示词要求模型「拿不准就填 ？」，但写库只认半角，
    # 不归一化的话所有「拿不准」都会被静默丢掉。
    if v in ("？", "?"):
        v = "?"
    elif v in ("１", "1"):
        v = "1"
    elif v in ("０", "0"):
        v = "0"
    if v not in ("0", "1", "?"):
        return
    async with _connect() as db:
        await db.execute(
            """INSERT INTO persona_user_memory (persona_id, user_id, gong_shou, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(persona_id, user_id) DO UPDATE SET
                   gong_shou = excluded.gong_shou, updated_at = excluded.updated_at""",
            (persona_id, user_id, v, _now()),
        )
        await db.commit()


PROACTIVE_MARK = "[机器人主动加入群聊]"


async def get_proactive_stats(session_id: str, today_prefix: str = "") -> dict:
    """主动搭话用的状态查询（从 conversations 表算，重启不丢）。

    返回 {"today": 今日主动发言次数, "last_at": 最后一次主动发言时间（全时段）}
    last_at 必须全时段，否则每天零点一过最短间隔就失效。
    """
    async with _connect() as db:
        cur = await db.execute(
            "SELECT "
            "  (SELECT COUNT(*) FROM conversations "
            "     WHERE session_id = ? AND content = ? AND created_at >= ?), "
            "  (SELECT MAX(created_at) FROM conversations "
            "     WHERE session_id = ? AND content = ?)",
            (session_id, PROACTIVE_MARK, today_prefix or "9999",
             session_id, PROACTIVE_MARK),
        )
        row = await cur.fetchone()
    return {"today": int(row[0] or 0), "last_at": row[1] or None}


async def get_recent_proactive_replies(session_id: str, limit: int = 3) -> list[str]:
    """该群最近几次主动搭话说了什么。

    用来在提示词里明确告诉模型「你已经说过这些了」—— 这是治逐字复读的关键，
    旧版上下文里完全没有自己刚说过的话，实测出现连续 7 次几乎逐字重复。
    """
    async with _connect() as db:
        cur = await db.execute(
            "SELECT content FROM conversations "
            "WHERE session_id = ? AND role = 'assistant' AND content != '' "
            "ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        )
        rows = await cur.fetchall()
    return [r[0] for r in rows if r[0]]


async def get_persona_milestones(persona_id: int, user_id: str, limit: int = 3) -> list[str]:
    """某角色对某用户最近值得记住的共同经历（里程碑）。"""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT content FROM persona_milestones WHERE persona_id = ? AND user_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (persona_id, user_id, limit),
        )
        rows = await cur.fetchall()
        return [r[0] for r in reversed(rows)]


async def add_persona_milestone(persona_id: int, user_id: str, content: str):
    """记录一条里程碑（共同经历），保留最近若干条。"""
    content = (content or "").strip()
    if not content:
        return
    async with _connect() as db:
        await db.execute(
            "INSERT INTO persona_milestones (persona_id, user_id, content, created_at) VALUES (?, ?, ?, ?)",
            (persona_id, user_id, content[:200], _now()),
        )
        # 每人每角色只保留最近 12 条里程碑。
        # 注意：外层 DELETE 必须也限定 (persona_id, user_id) ——
        # 旧写法漏了这两个条件，等于「写一条就把别的所有用户的里程碑全删掉」。
        await db.execute(
            "DELETE FROM persona_milestones WHERE persona_id = ? AND user_id = ? AND id NOT IN ("
            "SELECT id FROM persona_milestones WHERE persona_id = ? AND user_id = ? "
            "ORDER BY id DESC LIMIT 12)",
            (persona_id, user_id, persona_id, user_id),
        )
        await db.commit()


async def add_persona_user_facts(persona_id: int, user_id: str, facts: list) -> int:
    """把这次互动里确认下来的稳定事实沉淀进长期记忆。

    同一条事实重复出现时只累加 weight（说明它稳定），不重复存。
    每个 (角色, 用户) 最多保留 60 条，超出时丢掉 weight 最低、最久没被提到的。
    返回真正写入/加权的条数。
    """
    cleaned = []
    seen = set()
    for f in facts or []:
        if isinstance(f, dict):
            fact = str(f.get("fact") or f.get("内容") or "").strip()
            cat = str(f.get("category") or f.get("类别") or "").strip()
        elif isinstance(f, str):
            fact, cat = f.strip(), ""
        else:
            continue
        if len(fact) < 2:
            continue
        fact = fact[:120]
        cat = cat[:16]
        if fact in seen:
            continue
        seen.add(fact)
        cleaned.append((cat, fact))
    if not cleaned:
        return 0
    now = _now()
    n = 0
    async with _connect() as db:
        for cat, fact in cleaned:
            await db.execute(
                """INSERT INTO persona_user_facts
                       (persona_id, user_id, category, fact, weight, created_at, updated_at)
                   VALUES (?, ?, ?, ?, 1, ?, ?)
                   ON CONFLICT(persona_id, user_id, fact) DO UPDATE SET
                       weight     = weight + 1,
                       category   = CASE WHEN excluded.category != '' THEN excluded.category ELSE category END,
                       updated_at = excluded.updated_at""",
                (persona_id, user_id, cat, fact, now, now),
            )
            n += 1
        await db.execute(
            "DELETE FROM persona_user_facts WHERE persona_id = ? AND user_id = ? AND id NOT IN ("
            "SELECT id FROM persona_user_facts WHERE persona_id = ? AND user_id = ? "
            "ORDER BY weight DESC, updated_at DESC LIMIT 60)",
            (persona_id, user_id, persona_id, user_id),
        )
        await db.commit()
    return n


async def get_persona_user_facts(persona_id: int, user_id: str, limit: int = 60) -> list:
    """某角色对某用户长期沉淀下来的事实，按「反复出现程度」降序。"""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT id, category, fact, weight, created_at, updated_at "
            "FROM persona_user_facts WHERE persona_id = ? AND user_id = ? "
            "ORDER BY weight DESC, updated_at DESC LIMIT ?",
            (persona_id, user_id, limit),
        )
        return [dict(r) for r in await cur.fetchall()]


async def set_persona_user_favorability(persona_id: int, user_id: str, favorability: int):
    """管理员手动设置某角色对某用户的好感度（0-100），保留心里话，同步关系阶段。"""
    favorability = max(0, min(100, int(favorability)))
    stage = _fb_to_stage(favorability)
    async with _connect() as db:
        await db.execute(
            """INSERT INTO persona_user_memory (persona_id, user_id, favorability, relationship_stage, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(persona_id, user_id) DO UPDATE SET
                   favorability = excluded.favorability, relationship_stage = excluded.relationship_stage,
                   updated_at = excluded.updated_at""",
            (persona_id, user_id, favorability, stage, _now()),
        )
        await db.commit()


async def get_active_persona_profiles(persona_id: int, limit: int = 6, exclude: str | None = None) -> list:
    """群像：某角色认识的人群（该角色对TA有专属印象的用户）。"""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        if exclude:
            cur = await db.execute(
                "SELECT m.user_id, u.name, m.analysis, m.attitude, m.favorability "
                "FROM persona_user_memory m LEFT JOIN user_profiles u ON m.user_id = u.user_id "
                "WHERE m.persona_id = ? AND m.user_id != ? "
                "ORDER BY (m.attitude != '') DESC, m.updated_at DESC LIMIT ?",
                (persona_id, exclude, limit),
            )
        else:
            cur = await db.execute(
                "SELECT m.user_id, u.name, m.analysis, m.attitude, m.favorability "
                "FROM persona_user_memory m LEFT JOIN user_profiles u ON m.user_id = u.user_id "
                "WHERE m.persona_id = ? "
                "ORDER BY (m.attitude != '') DESC, m.updated_at DESC LIMIT ?",
                (persona_id, limit),
            )
        return [dict(r) for r in await cur.fetchall()]


async def find_user_by_name(name: str) -> list:
    """按昵称查找用户档案（同名可能有多个，按互动数降序）。"""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT user_id, name, msg_count, analysis, attitude, favorability, score "
            "FROM user_profiles WHERE name = ? ORDER BY msg_count DESC",
            (name,),
        )
        return [dict(r) for r in await cur.fetchall()]


async def get_analyze_groups() -> set[str]:
    raw = (await get_setting("analyze_groups", "")).strip()
    return {s.strip() for s in raw.split(",") if s.strip()}


async def get_known_user_facts() -> dict[str, str]:
    """用户铁律：配置格式「称呼=QQ号:事实」每行一条，返回 {qq: (称呼, 事实)}。"""
    raw = (await get_setting("known_user_facts", "")).strip()
    facts: dict[str, tuple[str, str]] = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line or "=" not in line or ":" not in line and "：" not in line:
            continue
        head, _, rest = line.partition("=")
        name = head.strip()
        qq, _, fact = rest.partition(":") if ":" in rest else rest.partition("：")
        qq = qq.strip()
        fact = fact.strip()
        if qq and fact:
            facts[qq] = (name, fact)
    return facts


# ── 全局世界观库（global_lore）────────────────────────

async def add_global_lore(library: str, category: str, title: str, content: str, keywords: list | None = None,
                         always_inject: int = 0) -> int:
    """写入一条全局世界观条目（归属某作品库），返回 id。"""
    import json as _json
    kw = _json.dumps(keywords or [], ensure_ascii=False)
    async with _connect() as db:
        cur = await db.execute(
            "INSERT INTO global_lore (library, category, title, content, keywords, always_inject, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (library, category, title, content, kw, int(always_inject), _now()),
        )
        await db.commit()
        return cur.lastrowid


async def clear_global_lore(category: str | None = None):
    """清空全局世界观库（可按分类清）。"""
    async with _connect() as db:
        if category:
            await db.execute("DELETE FROM global_lore WHERE category = ?", (category,))
        else:
            await db.execute("DELETE FROM global_lore")
        await db.commit()


async def count_global_lore() -> int:
    async with _connect() as db:
        r = await db.execute("SELECT COUNT(*) FROM global_lore")
        row = await r.fetchone()
        return row[0] if row else 0


async def get_global_lore_inject(user_message: str, library: str = "", max_items: int = 8, max_chars: int = 2200) -> str:
    """生成注入到 LLM 系统提示词里的全局世界观块。

    - 只注入归属当前角色库（library）的世界观；library 为空则不注入
    - always_inject=1 的条目（世界观核心）总是注入
    - 其余条目按 user_message 中的关键词匹配注入（最多 max_items 条、max_chars 字符）
    - 避免一次对话塞入过多，控制上下文长度。
    """
    if not library:
        return ""
    import json as _json
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT category, title, content, keywords, always_inject FROM global_lore "
            "WHERE library = ? ORDER BY always_inject DESC, id ASC",
            (library,),
        )
        rows = await cur.fetchall()
    if not rows:
        return ""

    picked: list[dict] = []
    used_chars = 0
    kw_chars = 0        # 关键词条目单独一份预算，不与核心条目共用（见下方注释）

    # 1) 核心世界观（总是注入）
    for r in rows:
        if r["always_inject"]:
            content = r["content"]
            if used_chars + len(content) > max_chars * 2:  # 核心条目不占关键词预算
                continue
            picked.append({"title": r["title"], "content": content, "cat": r["category"]})
            used_chars += len(content)

    # 2) 关键词匹配
    kw_items = [r for r in rows if not r["always_inject"]]
    msg = user_message or ""
    matched = 0
    for r in kw_items:
        if matched >= max_items:
            break
        try:
            kws = _json.loads(r["keywords"] or "[]")
        except Exception:
            kws = []
        if any(k and k in msg for k in kws):
            content = r["content"]
            # 用 kw_chars 而不是 used_chars：核心世界观「不占关键词预算」（原注释就是这么写的，
            # 但代码共用了变量。常驻条目一多，关键词条目就一条都进不来了）
            if kw_chars + len(content) > max_chars:
                continue
            picked.append({"title": r["title"], "content": content, "cat": r["category"]})
            kw_chars += len(content)
            used_chars += len(content)
            matched += 1

    if not picked:
        return ""

    blocks = []
    for p in picked:
        title = p["title"]
        blocks.append(f"【{title}】\n{p['content']}")
    return "\n\n[全局世界观库·本作设定]\n" + "\n\n".join(blocks)


async def search_global_lore(query: str, max_items: int = 4, max_chars: int = 3000) -> list[dict]:
    """跨库检索本地资料（不区分 library）—— 灰眸专用。

    与 get_global_lore_inject 的区别：那个是「按当前角色的库」注入的，library 为空就不注入；
    灰眸要跨库找智慧宫问问没覆盖的内容（绝区零、Re0 等），所以单独一个只读查询。

    命中规则：条目的 keywords 命中提问文本，或条目标题出现在提问里。
    按 max_chars 控制总量，避免把整库塞进上下文。
    """
    q = (query or "").strip()
    if not q:
        return []
    import json as _json

    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT library, category, title, content, keywords FROM global_lore "
            "ORDER BY id ASC"
        )
        rows = await cur.fetchall()

    picked: list[dict] = []
    used = 0
    for r in rows:
        try:
            kws = _json.loads(r["keywords"] or "[]")
        except Exception:
            kws = []
        title = r["title"] or ""
        hit = any(k and k in q for k in kws) or (title and title in q)
        if not hit:
            continue
        content = r["content"] or ""
        if used + len(content) > max_chars:
            continue
        picked.append({
            "library": r["library"] or "",
            "category": r["category"] or "",
            "title": title,
            "content": content,
        })
        used += len(content)
        if len(picked) >= max_items:
            break
    return picked


# ── 角色投稿系统（submissions）────────────────────────

async def add_submission(submitter_id: str, submitter_name: str, group_id: str, group_name: str,
                         name: str, content: str) -> int:
    """记录一条投稿，返回稿件 id。"""
    async with _connect() as db:
        cur = await db.execute(
            "INSERT INTO submissions (submitter_id, submitter_name, group_id, group_name, name, content, status, created_at) "
            "VALUES (?,?,?,?,?,?, 'pending', ?)",
            (submitter_id, submitter_name, group_id, group_name, name, content, _now()),
        )
        await db.commit()
        return cur.lastrowid


async def get_submission(sid: int) -> dict | None:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM submissions WHERE id = ?", (sid,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def get_submission_by_no(no: str) -> dict | None:
    """按稿件编号（如 SUB-12）查找。"""
    if no.upper().startswith("SUB-"):
        no = no[4:]
    if not no.isdigit():
        return None
    return await get_submission(int(no))


async def approve_submission(sid: int, persona_id: int) -> bool:
    """审核通过：标记稿件状态并关联生成的角色。"""
    async with _connect() as db:
        cur = await db.execute(
            "UPDATE submissions SET status='approved', persona_id=?, reviewed_at=? WHERE id=? AND status='pending'",
            (persona_id, _now(), sid),
        )
        await db.commit()
        return cur.rowcount > 0


async def reject_submission(sid: int) -> bool:
    async with _connect() as db:
        cur = await db.execute(
            "UPDATE submissions SET status='rejected', reviewed_at=? WHERE id=? AND status='pending'",
            (_now(), sid),
        )
        await db.commit()
        return cur.rowcount > 0


async def list_submissions(status: str | None = None, limit: int = 20) -> list[dict]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        if status:
            cur = await db.execute(
                "SELECT * FROM submissions WHERE status = ? ORDER BY id DESC LIMIT ?", (status, limit)
            )
        else:
            cur = await db.execute(
                "SELECT * FROM submissions ORDER BY id DESC LIMIT ?", (limit,)
            )
        return [dict(r) for r in await cur.fetchall()]


# ── 成就系统（achievements）─────────────────────────

DEFAULT_ACHIEVEMENTS = [
    # 角色成就（per persona，cond_type + cond_value）
    dict(code="role_first_milestone", title="初识", descr="与角色产生了第一条共同回忆", category="role", cond_type="milestones", cond_value=1, icon="🌱"),
    dict(code="role_milestone5", title="共同的回忆", descr="与角色积累了 5 条共同回忆", category="role", cond_type="milestones", cond_value=5, icon="📖"),
    dict(code="role_milestone12", title="岁月如歌", descr="与角色积累了 12 条共同回忆（满）", category="role", cond_type="milestones", cond_value=12, icon="📚"),
    dict(code="role_fb60", title="缘起", descr="好感度达到 60", category="role", cond_type="favorability", cond_value=60, icon="🤝"),
    dict(code="role_fb75", title="挚友", descr="好感度达到 75", category="role", cond_type="favorability", cond_value=75, icon="💞"),
    dict(code="role_fb90", title="生死之交", descr="好感度达到 90", category="role", cond_type="favorability", cond_value=90, icon="❤️‍🔥"),
    dict(code="role_fb20", title="被讨厌了", descr="好感度低至 20", category="role", cond_type="favorability_low", cond_value=20, icon="🥀"),
    dict(code="role_fb0_back", title="破镜重圆", descr="好感度从 0 恢复到 50 以上", category="role", cond_type="fb_recover", cond_value=50, icon="🕊️"),
    # 全局成就
    dict(code="global_first_dialogue", title="初来乍到", descr="完成了第一次对话", category="global", cond_type="dialogue", cond_value=1, icon="👋"),
    dict(code="global_dialogue100", title="畅聊达人", descr="累计对话 100 次", category="global", cond_type="dialogue", cond_value=100, icon="💬"),
    dict(code="global_dialogue500", title="话痨", descr="累计对话 500 次", category="global", cond_type="dialogue", cond_value=500, icon="🗣️"),
    dict(code="global_submit1", title="初投稿", descr="完成了第一次投稿", category="global", cond_type="submissions", cond_value=1, icon="📮"),
    dict(code="global_approved1", title="过稿", descr="第一篇稿件审核通过", category="global", cond_type="approved", cond_value=1, icon="✅"),
    dict(code="global_approved3", title="妙笔生花", descr="3 篇稿件审核通过", category="global", cond_type="approved", cond_value=3, icon="✍️"),
    dict(code="global_voice10", title="天籁之音", descr="触发语音回复 10 次", category="global", cond_type="voice", cond_value=10, icon="🎵"),
    dict(code="global_night", title="夜猫子", descr="在凌晨 0-5 点互动", category="global", cond_type="night", cond_value=1, icon="🌙"),
    # 跑团称号（category=trpg）
    dict(code="trpg_first_join", title="跃入星海", descr="第一次参与匕首心跑团（创建角色）", category="trpg", cond_type="trpg_join", cond_value=1, icon="⚔️"),
    dict(code="trpg_first_ending", title="凯旋而归", descr="完成第一局跑团冒险", category="trpg", cond_type="trpg_ending", cond_value=1, icon="🏅"),
    dict(code="trpg_sessions3", title="传奇旅者", descr="累计完成 3 局跑团", category="trpg", cond_type="trpg_sessions", cond_value=3, icon="🗺️"),
    dict(code="trpg_sessions10", title="不朽传说", descr="累计完成 10 局跑团", category="trpg", cond_type="trpg_sessions", cond_value=10, icon="👑"),
]


async def trpg_unlock_by_code(user_id: str, code: str) -> bool:
    """按 code 解锁一个跑团称号（未定义则静默跳过）。"""
    try:
        d = await get_achievement_by_code(code, persona_id=0)
        if not d:
            return False
        return await unlock_achievement(user_id, d["id"])
    except Exception:
        return False


async def init_achievements():
    """写入内置成就定义（幂等）。"""
    async with _connect() as db:
        for a in DEFAULT_ACHIEVEMENTS:
            await db.execute(
                "INSERT OR IGNORE INTO achievements (code, title, descr, category, persona_id, cond_type, cond_value, icon) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (a["code"], a["title"], a["descr"], a["category"], a.get("persona_id", 0),
                 a["cond_type"], a["cond_value"], a.get("icon", "🏆")),
            )
        await db.commit()


async def get_achievement_by_code(code: str, persona_id: int = 0) -> dict | None:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM achievements WHERE code=? AND persona_id=?", (code, persona_id)
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def unlock_achievement(user_id: str, achievement_id: int) -> bool:
    """解锁成就；已解锁返回 False。"""
    async with _connect() as db:
        try:
            cur = await db.execute(
                "INSERT OR IGNORE INTO user_achievements (user_id, achievement_id, unlocked_at) VALUES (?,?,?)",
                (user_id, achievement_id, _now()),
            )
            await db.commit()
            return cur.rowcount > 0
        except Exception:
            return False


async def get_user_achievements(user_id: str) -> list[dict]:
    """用户已解锁的成就（带成就定义信息）。"""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT a.*, u.unlocked_at FROM user_achievements u "
            "JOIN achievements a ON a.id = u.achievement_id "
            "WHERE u.user_id = ? ORDER BY a.category, a.persona_id, a.id",
            (user_id,),
        )
        return [dict(r) for r in await cur.fetchall()]


async def check_role_achievements(user_id: str, persona_id: int, favorability: int, milestones: int) -> list[dict]:
    """检查并解锁该用户在某角色下的角色成就，返回新解锁的成就列表。"""
    if not persona_id:
        return []
    new = []
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM achievements WHERE category='role' AND persona_id=?", (persona_id,)
        )
        defs = [dict(r) for r in await cur.fetchall()]
    if not defs:
        return []
    for d in defs:
        met = False
        ct, cv = d["cond_type"], d["cond_value"]
        if ct == "milestones":
            met = milestones >= cv
        elif ct == "favorability":
            met = favorability >= cv
        elif ct == "favorability_low":
            met = favorability <= cv
        # fb_recover 破镜重圆：当前好感度>=阈值 且 之前有归零记录（由调用方决定，这里仅按当前值判定，调用方传入 favorability 已恢复值）
        elif ct == "fb_recover":
            met = favorability >= cv
        if met:
            if await unlock_achievement(user_id, d["id"]):
                new.append(d)
    return new


async def check_global_achievements(user_id: str, counts: dict) -> list[dict]:
    """检查并解锁全局成就。counts 包含 dialogue/submissions/approved/voice/night 等当前值。"""
    new = []
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM achievements WHERE category='global'")
        defs = [dict(r) for r in await cur.fetchall()]
    for d in defs:
        met = False
        ct, cv = d["cond_type"], d["cond_value"]
        if ct == "dialogue":
            met = (counts.get("dialogue") or 0) >= cv
        elif ct == "submissions":
            met = (counts.get("submissions") or 0) >= cv
        elif ct == "approved":
            met = (counts.get("approved") or 0) >= cv
        elif ct == "voice":
            met = (counts.get("voice") or 0) >= cv
        elif ct == "night":
            met = bool(counts.get("night"))
        if met:
            if await unlock_achievement(user_id, d["id"]):
                new.append(d)
    return new


async def get_user_dialogue_count(user_id: str) -> int:
    """用户在 conversations 里的消息总数（含各角色）。"""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT COUNT(*) FROM conversations WHERE user_id=? AND role='user'", (user_id,)
        )
        row = await cur.fetchone()
        return row[0] if row else 0


async def get_persona_dialogue_count(user_id: str, persona_id: int) -> int:
    async with _connect() as db:
        cur = await db.execute(
            "SELECT COUNT(*) FROM conversations WHERE user_id=? AND persona_id=? AND role='user'",
            (user_id, persona_id),
        )
        row = await cur.fetchone()
        return row[0] if row else 0


async def get_user_submission_count(user_id: str) -> int:
    async with _connect() as db:
        cur = await db.execute(
            "SELECT COUNT(*) FROM submissions WHERE submitter_id=?", (user_id,)
        )
        row = await cur.fetchone()
        return row[0] if row else 0


async def get_user_approved_count(user_id: str) -> int:
    async with _connect() as db:
        cur = await db.execute(
            "SELECT COUNT(*) FROM submissions WHERE submitter_id=? AND status='approved'", (user_id,)
        )
        row = await cur.fetchone()
        return row[0] if row else 0


async def get_user_voice_count(user_id: str) -> int:
    """用户触发的语音回复次数（从对话内容统计 [语音] 记录，简化：按 voice 标记消息数）。"""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT COUNT(*) FROM conversations WHERE user_id=? AND role='assistant' AND content LIKE '%[语音]%'",
            (user_id,),
        )
        row = await cur.fetchone()
        return row[0] if row else 0


# ── 群消息记录（group_messages，用于群聊总结）───────────

async def record_group_message(group_id: str, user_id: str, sender_name: str, content: str):
    """记录一条群消息（供群聊总结等使用）。空内容跳过。"""
    content = (content or "").strip()
    if not content:
        return
    async with _connect() as db:
        await db.execute(
            "INSERT INTO group_messages (group_id, user_id, sender_name, content, created_at) VALUES (?,?,?,?,?)",
            (str(group_id), user_id, sender_name, content[:500], _now()),
        )
        await db.commit()


async def get_group_messages_since(group_id: str, hours: int = 24, limit: int = 3000) -> list[dict]:
    """取某群最近 N 小时的消息（按时间升序，最多 limit 条）。"""
    from datetime import datetime, timedelta
    since = (datetime.now() - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT sender_name, content, created_at FROM group_messages "
            "WHERE group_id = ? AND created_at >= ? ORDER BY id ASC LIMIT ?",
            (str(group_id), since, limit),
        )
        return [dict(r) for r in await cur.fetchall()]


# ══════════════════════════════════════════════════════════════════
# 跑团模式（Daggerheart）数据库层
# ══════════════════════════════════════════════════════════════════

async def init_trpg_tables():
    """跑团模式：房间 / 角色卡 / 战斗 / 房间历史。幂等建表。"""
    async with _connect() as db:
        await db.execute(
            """CREATE TABLE IF NOT EXISTS trpg_rooms (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id  TEXT NOT NULL UNIQUE,
                owner       TEXT NOT NULL DEFAULT '',
                phase       TEXT NOT NULL DEFAULT 'recruiting',
                status      TEXT NOT NULL DEFAULT 'active',
                fear        INTEGER NOT NULL DEFAULT 0,
                short_rests INTEGER NOT NULL DEFAULT 0,
                scene       TEXT NOT NULL DEFAULT '',
                scene_log   TEXT NOT NULL DEFAULT '[]',
                vows        TEXT NOT NULL DEFAULT '[]',
                environment TEXT NOT NULL DEFAULT '',
                kp_notes    TEXT NOT NULL DEFAULT '',
                created_at  TEXT NOT NULL,
                updated_at  TEXT NOT NULL
            )"""
        )
        await db.execute(
            """CREATE TABLE IF NOT EXISTS trpg_characters (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id   TEXT NOT NULL,
                user_id      TEXT NOT NULL,
                name         TEXT NOT NULL DEFAULT '',
                cls          TEXT NOT NULL DEFAULT '',
                subclass     TEXT NOT NULL DEFAULT '',
                ancestry     TEXT NOT NULL DEFAULT '',
                community    TEXT NOT NULL DEFAULT '',
                level        INTEGER NOT NULL DEFAULT 1,
                proficiency  INTEGER NOT NULL DEFAULT 1,
                evasion      INTEGER NOT NULL DEFAULT 0,
                hp_max       INTEGER NOT NULL DEFAULT 0,
                hp_marks     INTEGER NOT NULL DEFAULT 0,
                stress_max   INTEGER NOT NULL DEFAULT 6,
                stress_marks INTEGER NOT NULL DEFAULT 0,
                hope         INTEGER NOT NULL DEFAULT 2,
                hope_max     INTEGER NOT NULL DEFAULT 6,
                hope_slots   INTEGER NOT NULL DEFAULT 6,
                armor_name   TEXT NOT NULL DEFAULT '',
                armor_score  INTEGER NOT NULL DEFAULT 0,
                armor_marks  INTEGER NOT NULL DEFAULT 0,
                major_thresh INTEGER NOT NULL DEFAULT 0,
                severe_thresh INTEGER NOT NULL DEFAULT 0,
                attrs        TEXT NOT NULL DEFAULT '{}',
                experiences  TEXT NOT NULL DEFAULT '[]',
                domains_conf TEXT NOT NULL DEFAULT '[]',
                vault        TEXT NOT NULL DEFAULT '[]',
                subclass_cards TEXT NOT NULL DEFAULT '[]',
                subclass_data  TEXT NOT NULL DEFAULT '[]',
                gear         TEXT NOT NULL DEFAULT '[]',
                states       TEXT NOT NULL DEFAULT '[]',
                upgrades     TEXT NOT NULL DEFAULT '{}',
                alive        INTEGER NOT NULL DEFAULT 1,
                created_at   TEXT NOT NULL,
                updated_at   TEXT NOT NULL,
                UNIQUE(session_id, user_id)
            )"""
        )
        await db.execute(
            """CREATE TABLE IF NOT EXISTS trpg_battles (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL UNIQUE,
                enemies    TEXT NOT NULL DEFAULT '[]',
                focus      TEXT NOT NULL DEFAULT '',
                turn_log   TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL
            )"""
        )
        await db.execute(
            """CREATE TABLE IF NOT EXISTS trpg_history (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role       TEXT NOT NULL,
                content    TEXT NOT NULL,
                created_at TEXT NOT NULL
            )"""
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_trpg_hist_sid ON trpg_history (session_id, id) "
        )
        # 跑团局记录（一局一条，结局/总结/称号，后台独立列表）
        await db.execute(
            """CREATE TABLE IF NOT EXISTS trpg_sessions (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                area       TEXT NOT NULL DEFAULT '',
                status     TEXT NOT NULL DEFAULT 'active',
                started_at TEXT NOT NULL,
                ended_at   TEXT NOT NULL DEFAULT '',
                ending     TEXT NOT NULL DEFAULT '',
                summary    TEXT NOT NULL DEFAULT '',
                players    TEXT NOT NULL DEFAULT '[]',
                titles     TEXT NOT NULL DEFAULT '[]',
                logs       TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL
            )"""
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_trpg_sess_sid ON trpg_sessions (session_id, id) "
        )
        await db.commit()
        # 迁移：老库可能缺 subclass_data 列
        cols = await _table_columns(db, "trpg_characters")
        if "subclass_data" not in cols:
            await db.execute(
                "ALTER TABLE trpg_characters ADD COLUMN subclass_data TEXT NOT NULL DEFAULT '[]'"
            )
            await db.commit()
        # 迁移：老库 trpg_rooms 可能缺 owner 列（房主）
        rcols = await _table_columns(db, "trpg_rooms")
        if "owner" not in rcols:
            await db.execute(
                "ALTER TABLE trpg_rooms ADD COLUMN owner TEXT NOT NULL DEFAULT ''"
            )
            await db.commit()
        # 迁移：老库 trpg_rooms 可能缺 phase 列（招募/进行中）
        if "phase" not in rcols:
            await db.execute(
                "ALTER TABLE trpg_rooms ADD COLUMN phase TEXT NOT NULL DEFAULT 'recruiting'"
            )
            await db.commit()
        # 迁移：剧情记忆结构化 —— 场景时间线 + 未回收伏笔
        if "scene_log" not in rcols:
            await db.execute(
                "ALTER TABLE trpg_rooms ADD COLUMN scene_log TEXT NOT NULL DEFAULT '[]'"
            )
            await db.commit()
        if "vows" not in rcols:
            await db.execute(
                "ALTER TABLE trpg_rooms ADD COLUMN vows TEXT NOT NULL DEFAULT '[]'"
            )
            await db.commit()

_TRPG_ROOM_COLS = [
    "session_id", "owner", "status", "fear", "short_rests", "scene",
    "scene_log", "vows", "environment", "kp_notes", "created_at", "updated_at",
]
_TRPG_CHAR_COLS = [
    "session_id", "user_id", "name", "cls", "subclass", "ancestry", "community",
    "level", "proficiency", "evasion", "hp_max", "hp_marks", "stress_max",
    "stress_marks", "hope", "hope_max", "hope_slots", "armor_name",
    "armor_score", "armor_marks", "major_thresh", "severe_thresh", "attrs",
    "experiences", "domains_conf", "vault", "subclass_cards", "subclass_data", "gear", "states",
    "upgrades", "alive", "created_at", "updated_at",
]


async def trpg_get_room(session_id: str) -> dict | None:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM trpg_rooms WHERE session_id = ?", (session_id,)
        )
        r = await cur.fetchone()
        return dict(r) if r else None


async def trpg_create_room(session_id: str, owner: str = "") -> dict:
    now = _now()
    async with _connect() as db:
        await db.execute(
            "INSERT OR IGNORE INTO trpg_rooms "
            "(session_id, owner, status, fear, short_rests, scene, environment, kp_notes, created_at, updated_at) "
            "VALUES (?, ?, 'active', 0, 0, '', '', '', ?, ?)",
            (session_id, owner or "", now, now),
        )
        await db.commit()
    room = await trpg_get_room(session_id)
    return room or {}


async def trpg_update_room(session_id: str, **fields):
    if not fields:
        return
    fields["updated_at"] = _now()
    cols = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [session_id]
    async with _connect() as db:
        await db.execute(
            f"UPDATE trpg_rooms SET {cols} WHERE session_id = ?", vals
        )
        await db.commit()


async def trpg_end_room(session_id: str):
    await trpg_update_room(session_id, status="ended")


async def trpg_get_character(session_id: str, user_id: str) -> dict | None:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM trpg_characters WHERE session_id = ? AND user_id = ?",
            (session_id, user_id),
        )
        r = await cur.fetchone()
        return dict(r) if r else None


async def trpg_get_characters(session_id: str) -> list[dict]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM trpg_characters WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        )
        return [dict(r) for r in await cur.fetchall()]


async def trpg_save_character(char: dict) -> dict:
    """整行保存角色卡（含 JSON 字段序列化）。返回更新后的角色卡。"""
    import json as _json
    session_id = char.get("session_id")
    user_id = char.get("user_id")
    assert session_id and user_id
    json_cols = ["attrs", "experiences", "domains_conf", "vault",
                 "subclass_cards", "subclass_data", "gear", "states",
                 "upgrades"]
    for c in json_cols:
        v = char.get(c)
        if isinstance(v, str):
            char[c] = v
        elif v is None:
            char[c] = "{}" if c in ("attrs", "upgrades") else "[]"
        else:
            char[c] = _json.dumps(v, ensure_ascii=False)
    now = _now()
    char["updated_at"] = now
    if not char.get("created_at"):
        char["created_at"] = now
    cols = list(_TRPG_CHAR_COLS)
    placeholders = ", ".join("?" for _ in cols)
    update_cols = [c for c in cols if c not in ("session_id", "user_id", "created_at")]
    upsert = (
        f"INSERT INTO trpg_characters ({', '.join(cols)}) VALUES ({placeholders}) "
        "ON CONFLICT(session_id, user_id) DO UPDATE SET " +
        ", ".join(f"{c} = excluded.{c}" for c in update_cols)
    )
    async with _connect() as db:
        await db.execute(upsert, [char.get(c, "") for c in cols])
        await db.commit()
    return await trpg_get_character(session_id, user_id)


async def trpg_delete_character(session_id: str, user_id: str):
    async with _connect() as db:
        await db.execute(
            "DELETE FROM trpg_characters WHERE session_id = ? AND user_id = ?",
            (session_id, user_id),
        )
        await db.commit()


async def trpg_get_battle(session_id: str) -> dict | None:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM trpg_battles WHERE session_id = ?", (session_id,)
        )
        r = await cur.fetchone()
        return dict(r) if r else None


async def trpg_save_battle(session_id: str, enemies: list, focus: str = ""):
    import json as _json
    now = _now()
    async with _connect() as db:
        await db.execute(
            "INSERT INTO trpg_battles (session_id, enemies, focus, turn_log, updated_at) "
            "VALUES (?, ?, ?, '[]', ?) "
            "ON CONFLICT(session_id) DO UPDATE SET enemies = excluded.enemies, "
            "focus = excluded.focus, updated_at = excluded.updated_at",
            (session_id, _json.dumps(enemies, ensure_ascii=False), focus, now),
        )
        await db.commit()


async def trpg_clear_battle(session_id: str):
    async with _connect() as db:
        await db.execute("DELETE FROM trpg_battles WHERE session_id = ?", (session_id,))
        await db.commit()


async def trpg_get_fear(session_id: str) -> int:
    room = await trpg_get_room(session_id)
    return room.get("fear", 0) if room else 0


async def trpg_add_history(session_id: str, role: str, content: str):
    content = (content or "").strip()
    if not content:
        return
    async with _connect() as db:
        await db.execute(
            "INSERT INTO trpg_history (session_id, role, content, created_at) VALUES (?,?,?,?)",
            (session_id, role, content, _now()),
        )
        await db.commit()


async def trpg_get_history(session_id: str, limit: int = 30) -> list[dict]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT role, content FROM trpg_history "
            "WHERE session_id = ? ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in reversed(rows)]


# ── 跑团局记录（trpg_sessions，一局一行，跨局保留）───────────────

async def trpg_session_start(session_id: str, area: str = "") -> dict:
    """开新局：插入一条 active 局记录（每次开房一行，历史局保留）。"""
    now = _now()
    async with _connect() as db:
        await db.execute(
            "INSERT INTO trpg_sessions "
            "(session_id, area, status, started_at, ended_at, ending, summary, players, titles, logs, updated_at) "
            "VALUES (?, ?, 'active', ?, '', '', '', '[]', '[]', '[]', ?)",
            (session_id, area, now, now),
        )
        await db.commit()
    return await trpg_get_session(session_id) or {}


async def trpg_get_session(session_id: str) -> dict | None:
    """最近的一局记录（通常为进行中那局）。"""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM trpg_sessions WHERE session_id = ? ORDER BY id DESC LIMIT 1",
            (session_id,),
        )
        r = await cur.fetchone()
        return dict(r) if r else None


async def trpg_session_finish(session_id: str, *, ending: str = "", summary: str = "",
                              players: list | None = None, titles: list | None = None,
                              logs: list | None = None) -> dict | None:
    """结束当前 active 局：落结局/总结/玩家/称号/日志，置 ended。"""
    import json as _json
    def _ser(v, alt="[]"):
        return _json.dumps(v, ensure_ascii=False) if v is not None else alt
    now = _now()
    async with _connect() as db:
        await db.execute(
            "UPDATE trpg_sessions SET status='ended', ended_at=?, ending=?, summary=?, "
            "players=?, titles=?, logs=?, updated_at=? "
            "WHERE id = (SELECT id FROM trpg_sessions WHERE session_id=? "
            "             AND status='active' ORDER BY id DESC LIMIT 1)",
            (now, ending or "", summary or "",
             _ser(players), _ser(titles), _ser(logs),
             now, session_id),
        )
        await db.commit()
    return await trpg_get_session(session_id)


async def trpg_list_sessions(limit: int = 50, status: str = "") -> list[dict]:
    """历史局列表（新→旧）。status: ''=全部 / active / ended。"""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        if status:
            cur = await db.execute(
                "SELECT * FROM trpg_sessions WHERE status=? ORDER BY id DESC LIMIT ?",
                (status, limit),
            )
        else:
            cur = await db.execute(
                "SELECT * FROM trpg_sessions ORDER BY id DESC LIMIT ?", (limit,)
            )
        return [dict(r) for r in await cur.fetchall()]


async def trpg_session_update(session_id: str, **fields) -> dict | None:
    """后台补录/填表：按最近一局更新 ending/summary/titles 等字段。"""
    if not fields:
        return await trpg_get_session(session_id)
    import json as _json
    allowed = {"area", "ending", "summary", "players", "titles", "logs"}
    updates = {}
    for k, v in fields.items():
        if k not in allowed or v is None:
            continue
        if k in ("players", "titles", "logs") and not isinstance(v, str):
            v = _json.dumps(v, ensure_ascii=False)
        updates[k] = v
    if not updates:
        return await trpg_get_session(session_id)
    updates["updated_at"] = _now()
    cols = ", ".join(f"{c} = ?" for c in updates)
    vals = list(updates.values()) + [session_id]
    async with _connect() as db:
        await db.execute(
            f"UPDATE trpg_sessions SET {cols} "
            "WHERE id = (SELECT id FROM trpg_sessions WHERE session_id=? "
            "             ORDER BY id DESC LIMIT 1)",
            vals + [session_id],
        )
        await db.commit()
    return await trpg_get_session(session_id)


async def trpg_reset_session(session_id: str):
    """白板重置：只清空运行时表（房间/角色/战斗/历史），局记录档案保留。"""
    async with _connect() as db:
        for table in ("trpg_rooms", "trpg_characters", "trpg_battles", "trpg_history"):
            await db.execute(f"DELETE FROM {table} WHERE session_id = ?", (session_id,))
        await db.commit()


async def trpg_abandon_active_session(session_id: str):
    """把该会话所有仍为 active 的局记录标记 ended（未正常收尾就重开房时防遗留）。"""
    async with _connect() as db:
        await db.execute(
            "UPDATE trpg_sessions SET status='ended', ended_at=?, "
            "summary='（未正常收尾，自动归档）' WHERE session_id=? AND status='active'",
            (_now(), session_id),
        )
        await db.commit()


async def trpg_has_legacy_data(session_id: str) -> bool:
    """该会话是否有未归档的旧冒险数据（运行时表任意一项非空）。"""
    async with _connect() as db:
        for table in ("trpg_rooms", "trpg_characters", "trpg_battles", "trpg_history"):
            cur = await db.execute(
                f"SELECT COUNT(*) FROM {table} WHERE session_id = ?", (session_id,)
            )
            row = await cur.fetchone()
            if row and row[0] > 0:
                return True
    return False


async def trpg_finished_count(user_id: str) -> int:
    """统计该用户参与并完成的跑团局数（用于累计称号）。

    逐个解析 players JSON 精确匹配 user_id（避免 LIKE 前缀误判，
    如 "123" 误匹配 "1234"）。
    """
    import json as _json
    uid = str(user_id)
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT players FROM trpg_sessions WHERE status='ended'"
        )
        rows = await cur.fetchall()
    cnt = 0
    for r in rows:
        try:
            players = _json.loads(r["players"] or "[]")
        except Exception:
            continue
        if any(str(p.get("user_id")) == uid for p in players):
            cnt += 1
    return cnt


async def trpg_user_titles(user_id: str) -> list[dict]:
    """汇总该用户所有历史跑团称号（title/icon/char_name/ended_at/area）。"""
    import json as _json
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT session_id, area, ended_at, players FROM trpg_sessions "
            "WHERE status='ended' ORDER BY id DESC LIMIT 100"
        )
        rows = [dict(r) for r in await cur.fetchall()]
    out = []
    for r in rows:
        try:
            players = _json.loads(r.get("players") or "[]")
        except Exception:
            players = []
        me = next((p for p in players if str(p.get("user_id")) == str(user_id)), None)
        if not me or not (me.get("title") or ""):
            continue
        out.append({
            "title": me.get("title", ""),
            "icon": me.get("icon", "🏅"),
            "char_name": me.get("char_name", ""),
            "play": me.get("play", ""),
            "ended_at": r.get("ended_at", ""),
            "area": r.get("area", ""),
        })
    return out

async def get_user_messages_since(user_id: str, since_id: int, limit: int = 80) -> list[dict]:
    """取某用户在某条消息 id 之后的新发言（用于增量记忆分析）。

    since_id: 水位线（已分析到哪条），0 = 从头
    limit:    最多取多少条（防止一次喂太多）

    只返回 user 角色的消息，且排除机器人主动发言的占位。
    按 id 升序返回（时间顺序），便于模型理解对话流。
    """
    async with _connect() as db:
        cur = await db.execute(
            "SELECT id, content, created_at, persona_id, session_id FROM conversations"
            " WHERE user_id=? AND role='user' AND id>?"
            " AND content NOT LIKE '[机器人%'"
            " ORDER BY id ASC LIMIT ?",
            (str(user_id), int(since_id), int(limit)))
        rows = await cur.fetchall()
    out = []
    for r in rows:
        out.append({
            "id": int(r[0]),
            "content": r[1] or "",
            "created_at": r[2] or "",
            "persona_id": int(r[3] or 0),
            "session_id": r[4] or "",
        })
    return out


async def get_user_message_max_id(user_id: str) -> int:
    """取某用户最新一条发言的 id（用于更新水位线）。"""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT MAX(id) FROM conversations WHERE user_id=? AND role='user'",
            (str(user_id),))
        row = await cur.fetchone()
    return int(row[0]) if row and row[0] else 0
