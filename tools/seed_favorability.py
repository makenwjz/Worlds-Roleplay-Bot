#!/usr/bin/env python3
"""从历史 conversations（>=3 条用户发言的老熟人）一次性冷启动 persona_user_memory 好感度与心里话。"""
import asyncio
import json
import re
import sqlite3
import sys
from datetime import datetime
import httpx

sys.path.insert(0, "/opt/qq-roleplay-bot")
import nonebot; nonebot.init()
from core import favorability

DB_PATH = "/opt/qq-roleplay-bot/data/bot.db"


async def eval_pair(cli: httpx.AsyncClient, sem: asyncio.Semaphore, url: str, key: str, model: str, pair: tuple):
    pid, pname, uid, sname, cnt, lines = pair
    async with sem:
        prompt = f"""请以角色「{pname}」的内心视角，根据你们过往的真实互动记录，给老熟人「{sname}」（累计互动 {cnt} 轮）打一个真实的初始好感度与心里话。
历史聊天节选：
{chr(10).join(lines[-20:])}

严格输出合法 JSON（不要 markdown 代码块）：
{{
  "favorability": 整数（25~88；普通闲聊 52~62；聊得来常互动 63~76；长期特别亲近 77~88；经常惹人不快 25~45）,
  "attitude": "第一人称 1~2 句心里话（35~85字，符合角色性格与真实互动内容）",
  "mood_note": "简短近期印象（<=18字）"
}}"""
        for att in range(1, 3):
            try:
                r = await cli.post(
                    url,
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json={"model": model, "temperature": 0.3, "max_tokens": 350, "messages": [{"role": "user", "content": prompt}]},
                    timeout=35,
                )
                r.raise_for_status()
                raw = (((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
                m = re.search(r"\{[\s\S]*\}", raw)
                if m:
                    d = json.loads(m.group(0))
                    fb = max(20, min(90, int(d.get("favorability") or 55)))
                    att_txt = str(d.get("attitude") or "").strip()[:220]
                    mood = str(d.get("mood_note") or "").strip()[:50]
                    return pid, pname, uid, sname, cnt, fb, att_txt, mood
            except Exception as e:
                if att == 2:
                    print(f"  [WARN] {pname}x{sname}: {str(e)[:70]}")
                await asyncio.sleep(2)
        # Fallback rule-based warm score if LLM fails
        fb = min(74, 52 + min(22, cnt // 3))
        return pid, pname, uid, sname, cnt, fb, f"经常聊天的老面孔，已经搭过 {cnt} 回话了。", "老熟人"


async def main():
    c = sqlite3.connect(DB_PATH, timeout=30)
    s = dict(c.execute("SELECT key, value FROM settings").fetchall())
    url = s["llm_api_base"].rstrip("/") + "/chat/completions"
    key = s["llm_api_key"]
    model = (s.get("memory_analyze_model") or "agy-gemini-2.5-flash-lite").strip()

    # Only seed pairs that don't already have a persona_user_memory row & whose persona still exists
    raw_pairs = c.execute("""
        SELECT cv.persona_id, p.name, cv.user_id, MAX(cv.sender_name), COUNT(*) AS n, MAX(cv.created_at)
        FROM conversations cv
        JOIN personas p ON p.id = cv.persona_id
        WHERE cv.role = 'user' AND cv.user_id != '' AND cv.user_id != 'system'
          AND NOT EXISTS (
            SELECT 1 FROM persona_user_memory m
            WHERE m.persona_id = cv.persona_id AND m.user_id = cv.user_id
          )
        GROUP BY cv.persona_id, cv.user_id
        HAVING n >= 3
        ORDER BY n DESC
    """).fetchall()

    tasks_data = []
    for pid, pname, uid, sname, cnt, last_at in raw_pairs:
        msgs = c.execute(
            "SELECT role, content FROM conversations WHERE persona_id=? AND user_id=? ORDER BY id DESC LIMIT 24",
            (pid, uid),
        ).fetchall()
        lines = [f"{'用户' if r == 'user' else pname}: {str(txt or '').replace('|||', ' / ')[:110]}" for r, txt in reversed(msgs)]
        tasks_data.append((pid, pname, uid, sname or uid, cnt, lines))
    c.close()

    print(f"Seeding {len(tasks_data)} veteran (persona, user) pairs using {model}...")
    if not tasks_data:
        return

    sem = asyncio.Semaphore(5)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    today_str = datetime.now().strftime("%Y-%m-%d")
    async with httpx.AsyncClient(limits=httpx.Limits(max_connections=10)) as cli:
        results = await asyncio.gather(*(eval_pair(cli, sem, url, key, model, p) for p in tasks_data))

    c = sqlite3.connect(DB_PATH, timeout=30)
    c.execute("PRAGMA busy_timeout=30000")
    inserted = 0
    for pid, pname, uid, sname, cnt, fb, att_txt, mood in results:
        stage, _ = favorability.stage_for(fb)
        c.execute(
            """INSERT OR IGNORE INTO user_profiles (user_id, name, msg_count, updated_at)
               VALUES (?, ?, ?, ?)""",
            (uid, sname[:60], cnt, now_str),
        )
        c.execute(
            """INSERT OR REPLACE INTO persona_user_memory
               (persona_id, user_id, favorability, relationship_stage, attitude, mood_note,
                interaction_count, streak_days, last_interact_date, last_eval_at, last_eval_count, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)""",
            (pid, uid, fb, stage, att_txt, mood, cnt, today_str, now_str, cnt, now_str),
        )
        c.execute(
            """INSERT INTO favorability_logs
               (persona_id, user_id, delta, before_val, after_val, reason, source, group_id, created_at)
               VALUES (?, ?, ?, 50, ?, ?, 'seed', '', ?)""",
            (pid, uid, fb - 50, fb, f"从历史 {cnt} 轮对话初始化好感", now_str),
        )
        inserted += 1
    c.commit()
    print(f"=== SEEDED {inserted} VETERAN FAVORABILITY RECORDS ===")
    for r in c.execute("""
        SELECT p.name, u.name, m.favorability, m.relationship_stage, m.interaction_count, SUBSTR(m.attitude,1,45)
        FROM persona_user_memory m
        JOIN personas p ON p.id=m.persona_id
        LEFT JOIN user_profiles u ON u.user_id=m.user_id
        ORDER BY m.interaction_count DESC LIMIT 8
    """).fetchall():
        print(" ", r)
    c.close()


if __name__ == "__main__":
    asyncio.run(main())
