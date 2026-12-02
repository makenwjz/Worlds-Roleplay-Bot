# -*- coding: utf-8 -*-
"""用导入后的站点人格真跑一次，量 prompt 体积与延迟。

关注点：站点人设 1~2.7 万字，比本地原来的 ~1000 字大一个数量级，
可能带来成本与延迟上升，必须实测而不是估。
"""
import asyncio
import os
import sqlite3
import sys
import time

sys.path.insert(0, "/opt/qq-roleplay-bot")
os.chdir("/opt/qq-roleplay-bot")
import nonebot
nonebot.init()

from core import database, llm

con = sqlite3.connect("/opt/qq-roleplay-bot/data/bot.db")
con.row_factory = sqlite3.Row

NAME = sys.argv[1] if len(sys.argv) > 1 else "芙宁娜"
row = con.execute("select * from personas where name=? and source='zhiyegongwen'", (NAME,)).fetchone()
if not row:
    print("没找到 %s" % NAME)
    sys.exit(1)
PERSONA = dict(row)
con.close()

# 另一组对照：同域里没被替换的本地角色
con2 = sqlite3.connect("/opt/qq-roleplay-bot/data/bot.db")
con2.row_factory = sqlite3.Row
ctrl = con2.execute("""select * from personas where source='genshin' and name<>?
                       order by length(system_prompt) desc limit 1""", (NAME,)).fetchone()
CTRL = dict(ctrl) if ctrl else None
con2.close()


async def ask(p, label):
    t0 = time.time()
    try:
        r = await llm.chat(
            p["system_prompt"], [],
            "群友说：今天好累啊，你有什么想说的？",
            temperature=0.8, is_group=True, persona_name=p["name"],
            user_name="测试员", user_id="999", persona=p,
        )
    except Exception as e:
        print("[%s] 失败：%s: %s" % (label, type(e).__name__, str(e)[:120]))
        return None
    dt = time.time() - t0
    print("[%s] 人设 %d 字  用时 %.1fs" % (label, len(p["system_prompt"] or ""), dt))
    print("   → %s" % (r or "")[:160].replace("\n", " "))
    return dt


async def main():
    print("=== 站点人格 vs 本地未替换角色 ===")
    a = await ask(PERSONA, "站点人格 " + PERSONA["name"])
    if CTRL:
        b = await ask(CTRL, "本地对照 " + CTRL["name"])
        if a and b:
            print("\n  延迟对比：%.1fs vs %.1fs（差 %.1fs）" % (a, b, a - b))

    # 估算整条 system prompt 的体积
    base = 0
    try:
        base = len(await database.get_setting("jailbreak_prompt", "")) + \
               len(await database.get_setting("living_prompt", ""))
    except Exception:
        pass
    tot = len(PERSONA["system_prompt"] or "") + base + 2600   # BEHAVIOR_PROMPT 约 2.6K
    print("\n=== 体积估算（%s）===" % PERSONA["name"])
    print("   人设          %7d 字" % len(PERSONA["system_prompt"] or ""))
    print("   其它固定块     %7d 字" % (base + 2600))
    print("   合计 system   %7d 字  ≈ %d tokens（按 0.75 token/字）" % (tot, int(tot * 0.75)))
    if CTRL:
        ct = len(CTRL["system_prompt"] or "") + base + 2600
        print("   本地对照合计   %7d 字  ≈ %d tokens" % (ct, int(ct * 0.75)))
        print("   → 单次请求人设部分约 %.1f 倍" % (tot / max(1, ct)))


asyncio.run(main())
