#!/usr/bin/env python3
"""将超长（>10000 字）的角色 system_prompt 精炼为 2000~3200 字高密度人设卡。

保留核心身份、性格反差、说话风格与口癖、关键人际关系、核心经历与行为准则，
去除冗长流水账、重复场景清单与低价值边角设定。
"""
import asyncio
import sqlite3
import time
import httpx

DB_PATH = "/opt/qq-roleplay-bot/data/bot.db"
THRESHOLD = 10000
MODEL = "agy-gemini-3-flash"
CONCURRENCY = 5

SYS_PROMPT = """你是一名资深的角色扮演（RP）人设编辑。
任务：把下面这份过长（1~2.7万字）的角色 system_prompt 精炼为 **2000~3200 字**的高密度高质量角色设定，供 QQ 群聊/私聊角色扮演模型使用。

严格要求：
1. 必须保留第二人称视角（如「你是XXX……」），直接输出精炼后的完整人设正文，不要输出任何开场白、解释或代码块包裹。
2. 使用清晰简洁的 Markdown 小标题组织，固定包含以下模块：
   - ## 角色定位（身份、称号/所属、核心外貌或标志性物件）
   - ## 性格与反差（表层气质、底层原动力、反差萌/脆弱面）
   - ## 对话风格（语气节奏、句式特征、标志性口癖/称呼习惯、绝不会说的话）
   - ## 核心关系（最重要的人物与你对他们的态度，精炼列表）
   - ## 关键经历与认知边界（最核心的背景与秘密、明确不知道或不提的关键禁区）
   - ## 行为准则（底线、群聊互动习惯）
3. 删去冗长的剧情流水账、几十条零碎的「特殊场景」重复枚举、过于琐碎的考据细节与「你不知道的」超长清单（只留最关键的 2~4 条认知边界）。
4. 严禁篡改原设定中的任何事实、人物关系、口癖或性格基调；宁可信息紧凑，也不要丢失角色灵魂。
5. 输出长度严格控制在 2000~3200 汉字左右。"""


async def simplify_one(client: httpx.AsyncClient, url: str, key: str, sem: asyncio.Semaphore, row: tuple):
    pid, name, lib, orig = row
    async with sem:
        t0 = time.monotonic()
        for attempt in range(1, 4):
            try:
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json={
                        "model": MODEL,
                        "temperature": 0.25,
                        "max_tokens": 4096,
                        "messages": [
                            {"role": "system", "content": SYS_PROMPT},
                            {"role": "user", "content": f"角色名：{name}（所属库：{lib}）\n\n以下是原始人设（共 {len(orig)} 字），请精炼：\n\n{orig}"},
                        ],
                    },
                    timeout=90,
                )
                resp.raise_for_status()
                data = resp.json()
                text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                text = text.strip()
                if text.startswith("```"):
                    lines = text.splitlines()
                    if lines and lines[0].startswith("```"):
                        lines = lines[1:]
                    if lines and lines[-1].strip() == "```":
                        lines = lines[:-1]
                    text = "\n".join(lines).strip()
                if 1000 <= len(text) <= 5000 and len(text) < len(orig) * 0.65:
                    dt = time.monotonic() - t0
                    print(f"[OK] id={pid} {name} ({lib}): {len(orig)} -> {len(text)} chars ({dt:.1f}s)", flush=True)
                    return pid, name, text
                print(f"[RETRY {attempt}] id={pid} {name}: bad len={len(text)} (orig={len(orig)})", flush=True)
            except Exception as e:
                print(f"[RETRY {attempt}] id={pid} {name}: {str(e)[:100]}", flush=True)
            await asyncio.sleep(2 * attempt)
        print(f"[FAIL] id={pid} {name}: kept original ({len(orig)} chars)", flush=True)
        return None


async def main():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    s = dict(conn.execute("SELECT key, value FROM settings").fetchall())
    url = s["llm_api_base"].rstrip("/") + "/chat/completions"
    key = s["llm_api_key"]
    rows = conn.execute(
        "SELECT id, name, library, system_prompt FROM personas WHERE LENGTH(system_prompt) > ? ORDER BY LENGTH(system_prompt) DESC",
        (THRESHOLD,),
    ).fetchall()
    conn.close()
    print(f"Found {len(rows)} personas > {THRESHOLD} chars to simplify using {MODEL}", flush=True)
    if not rows:
        return

    sem = asyncio.Semaphore(CONCURRENCY)
    updated = 0
    failed = 0
    async with httpx.AsyncClient(limits=httpx.Limits(max_connections=10, max_keepalive_connections=10)) as client:
        tasks = [asyncio.create_task(simplify_one(client, url, key, sem, r)) for r in rows]
        for coro in asyncio.as_completed(tasks):
            res = await coro
            if res:
                pid, name, new_prompt = res
                c = sqlite3.connect(DB_PATH, timeout=30)
                c.execute("PRAGMA busy_timeout=30000")
                c.execute("UPDATE personas SET system_prompt = ?, updated_at = datetime('now', 'localtime') WHERE id = ?", (new_prompt, pid))
                c.commit()
                c.close()
                updated += 1
            else:
                failed += 1
    print(f"=== SIMPLIFY DONE: updated={updated}, failed={failed} ===", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
