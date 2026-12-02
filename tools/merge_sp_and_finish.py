#!/usr/bin/env python3
"""1) 完成剩余 >10000 字人设的精炼
2) 将 SP 形态人设合并入本体角色（整合新经历与形态变化，保留所有 SP 别名便于 /切换）
"""
import asyncio
import sqlite3
import sys
import time
import httpx

sys.path.insert(0, "/opt/qq-roleplay-bot")
from franchise.sources import SOURCES

DB_PATH = "/opt/qq-roleplay-bot/data/bot.db"
MODEL = "agy-gemini-3-flash"

SIMPLIFY_SYS = """你是一名资深的角色扮演（RP）人设编辑。
把下面这份过长的角色 system_prompt 精炼为 **1800~3000 字**的高密度角色设定，保留第二人称视角（你是XXX……），直接输出正文，不要开场白或代码块。
必须保留：## 角色定位、## 性格与反差、## 对话风格（语气、句式、口癖）、## 核心关系、## 关键经历与认知边界、## 行为准则。
严禁篡改原设定事实与角色灵魂。"""

MERGE_SYS = """你是一名资深的角色扮演（RP）人设编辑。
任务：将同一角色的「本体人设」与其「SP 新形态 / 新阶段经历」合并为一份完整、连贯、高密度的角色设定（**2000~3200 字**）。

严格要求：
1. 采用第二人称视角（你是XXX……），直接输出合并后的完整人设正文，不要输出开场白、说明或代码块。
2. 必须将所有 SP 形态的身份、能力演变、最新剧情经历与心态成长**自然融入时间线**（体现“如今的你已经经历了这些”，而非割裂成两个人）。
3. 使用清晰的 Markdown 小标题：
   - ## 角色定位（包含原身份与最新形态/装备/称号）
   - ## 性格与成长反差
   - ## 对话风格（融合本体与新形态的语调、句式、标志性口癖）
   - ## 核心关系
   - ## 关键经历与最新进展（完整涵盖旧经历与 SP 新版本经历）
   - ## 行为准则
4. 保持紧凑精炼（2000~3200 字），不堆砌冗余流水账。"""


async def call_llm(client: httpx.AsyncClient, url: str, key: str, sys_prompt: str, user_prompt: str, label: str, min_len: int = 800, max_len: int = 5000):
    for attempt in range(1, 5):
        try:
            r = await client.post(
                url,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={
                    "model": MODEL,
                    "temperature": 0.25,
                    "max_tokens": 6144,
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
                timeout=90,
            )
            r.raise_for_status()
            text = (((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
            if text.startswith("```"):
                lines = text.splitlines()
                if lines and lines[0].startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].strip() == "```":
                    lines = lines[:-1]
                text = "\n".join(lines).strip()
            if min_len <= len(text) <= max_len:
                return text
            print(f"  [RETRY {attempt}] {label}: bad len={len(text)}", flush=True)
        except Exception as e:
            print(f"  [RETRY {attempt}] {label}: {str(e)[:100]}", flush=True)
        await asyncio.sleep(3 * attempt)
    return None


async def main():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    s = dict(conn.execute("SELECT key, value FROM settings").fetchall())
    url = s["llm_api_base"].rstrip("/") + "/chat/completions"
    key = s["llm_api_key"]
    conn.close()

    # Wait if PID 3402262 (砂金•戏浪) is still running (max 30s)
    # Better: just fetch 砂金•戏浪 official profile directly via franchise source!
    aventurine_sp_text = ""
    try:
        hsr_src = SOURCES["hsr"]
        raw = await hsr_src.fetch_character("1513")
        if raw:
            parts = [f"【新形态名称】{raw.get('name', '砂金•戏浪')}（版本 {raw.get('canon_version', '4.7')}）"]
            if raw.get("description"):
                parts.append("【简介】" + str(raw["description"])[:800])
            stories = raw.get("stories") or []
            if stories:
                parts.append("【新形态故事】\n" + "\n".join(str(x)[:600] for x in stories[:5]))
            voices = raw.get("voice_lines") or raw.get("voices") or []
            if voices:
                vlines = []
                for v in voices[:20]:
                    if isinstance(v, dict):
                        vlines.append(f"- {v.get('title','')}: {v.get('text','')}")
                    else:
                        vlines.append(f"- {str(v)}")
                parts.append("【新形态代表台词】\n" + "\n".join(vlines)[:2000])
            aventurine_sp_text = "\n\n".join(parts)
            print(f"Fetched live HSR 1513 (砂金•戏浪) raw data: {len(aventurine_sp_text)} chars", flush=True)
    except Exception as e:
        print(f"Warn fetching HSR 1513: {e}", flush=True)

    # Also check if 砂金•戏浪 was already inserted as a persona row
    conn = sqlite3.connect(DB_PATH, timeout=30)
    sp_avent_rows = [r[0] for r in conn.execute("SELECT id FROM personas WHERE name LIKE '%砂金%戏浪%'").fetchall()]
    conn.close()

    # Define SP merge groups: (main_id, main_name, sp_ids, aliases_str, extra_text)
    merge_plan = [
        (241, "丹恒", [375, 377], "丹恒,丹恒•饮月,丹恒·饮月,饮月,丹恒•腾荒,丹恒·腾荒,腾荒", ""),
        (278, "银狼", [378], "银狼,银狼LV.999", ""),
        (274, "黑塔", [376], "黑塔女士,大黑塔", ""),
        (293, "知更鸟", [664], "知更鸟,知更鸟•晴歌,知更鸟·晴歌", ""),
        (280, "砂金", sp_avent_rows, "砂金,砂金•戏浪,砂金·戏浪", aventurine_sp_text),
        (244, "停云", [247], "停云,忘归人", ""),
        (296, "花火", [295], "花火,火花", ""),
        (423, "比利·奇德", [660], "比利,星徽·比利,星徽比利,星徽骑士", ""),
    ]

    sem = asyncio.Semaphore(2)
    async with httpx.AsyncClient(limits=httpx.Limits(max_connections=6, max_keepalive_connections=6)) as client:
        # Part A: Execute SP merges
        print("=== PART A: SP MERGES ===", flush=True)
        for main_id, main_name, sp_ids, aliases, extra_txt in merge_plan:
            conn = sqlite3.connect(DB_PATH, timeout=30)
            m_row = conn.execute("SELECT id, name, library, system_prompt FROM personas WHERE id=?", (main_id,)).fetchone()
            sp_rows = []
            for sid in sp_ids:
                sr = conn.execute("SELECT id, name, library, system_prompt FROM personas WHERE id=?", (sid,)).fetchone()
                if sr:
                    sp_rows.append(sr)
            conn.close()
            if not m_row or (not sp_rows and not extra_txt):
                print(f"[SKIP] {main_name}: already merged or no SP data", flush=True)
                continue

            blocks = [f"### 本体人设：{m_row[1]}（{m_row[2]}）\n{m_row[3]}"]
            for sr in sp_rows:
                blocks.append(f"### SP 形态 / 新阶段：{sr[1]}（{sr[2]}）\n{sr[3]}")
            if extra_txt:
                blocks.append(f"### 最新官方 SP 档案资料\n{extra_txt}")

            user_prompt = f"请将以下同一角色「{main_name}」的本体人设与 SP 新形态/新经历合并精炼为一份完整人设：\n\n" + "\n\n---\n\n".join(blocks)
            async with sem:
                t0 = time.monotonic()
                merged = await call_llm(client, url, key, MERGE_SYS, user_prompt, f"MERGE {main_name}")
            if not merged:
                print(f"[FAIL MERGE] {main_name}", flush=True)
                continue

            conn = sqlite3.connect(DB_PATH, timeout=30)
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute(
                "UPDATE personas SET system_prompt = ?, nickname = ?, updated_at = datetime('now', 'localtime') WHERE id = ?",
                (merged, aliases, main_id),
            )
            for sr in sp_rows:
                sid = sr[0]
                conn.execute("UPDATE session_state SET current_persona_id = ? WHERE current_persona_id = ?", (main_id, sid))
                conn.execute("UPDATE conversations SET persona_id = ? WHERE persona_id = ?", (main_id, sid))
                conn.execute("DELETE FROM personas WHERE id = ?", (sid,))
            conn.commit()
            conn.close()
            print(f"[MERGED OK] id={main_id} {main_name} <- {[sr[1] for sr in sp_rows] or ['live-SP']} | len={len(merged)} ({time.monotonic()-t0:.1f}s)", flush=True)

        # Part B: Simplify remaining >10000 chars personas
        print("=== PART B: REMAINING >10000 CHARS PERSONAS ===", flush=True)
        conn = sqlite3.connect(DB_PATH, timeout=30)
        rem = conn.execute(
            "SELECT id, name, library, system_prompt FROM personas WHERE LENGTH(system_prompt) > 10000 ORDER BY LENGTH(system_prompt) DESC"
        ).fetchall()
        conn.close()
        print(f"Remaining >10000 chars: {len(rem)}", flush=True)

        async def do_simp(row):
            pid, name, lib, orig = row
            async with sem:
                t0 = time.monotonic()
                txt = await call_llm(
                    client, url, key, SIMPLIFY_SYS,
                    f"角色名：{name}（所属库：{lib}）\n\n以下是原始人设（共 {len(orig)} 字），请精炼：\n\n{orig}",
                    f"SIMP {name}",
                    min_len=800, max_len=5000,
                )
            if txt and len(txt) < len(orig) * 0.7:
                c = sqlite3.connect(DB_PATH, timeout=30)
                c.execute("PRAGMA busy_timeout=30000")
                c.execute("UPDATE personas SET system_prompt = ?, updated_at = datetime('now', 'localtime') WHERE id = ?", (txt, pid))
                c.commit()
                c.close()
                print(f"[SIMP OK] id={pid} {name}: {len(orig)} -> {len(txt)} chars ({time.monotonic()-t0:.1f}s)", flush=True)
            else:
                print(f"[SIMP FAIL] id={pid} {name}", flush=True)

        await asyncio.gather(*(do_simp(r) for r in rem))

    print("=== ALL MERGE & SIMPLIFY DONE ===", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
