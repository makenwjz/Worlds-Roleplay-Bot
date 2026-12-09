#!/usr/bin/env python3
"""为非米游高频角色（崩坏3 / Re0 / 邦多利 / 常见番剧）补充权威 danbooru_tag 与 Safebooru 全年龄单人参考图。"""
import asyncio
import sqlite3
import sys
from datetime import datetime
import httpx

sys.path.insert(0, "/opt/qq-roleplay-bot")
import nonebot; nonebot.init()
from core import char_lookup

DB_PATH = "/opt/qq-roleplay-bot/data/bot.db"

KNOWN_TAGS = {
    # 崩坏3
    "琪亚娜": ("kiana kaslana", "female"),
    "雷电芽衣": ("raiden mei", "female"),
    "布洛妮娅": ("bronya zaychik", "female"),
    "爱莉希雅": ("elysia (honkai impact)", "female"),
    "符华": ("fu hua", "female"),
    "德丽莎": ("theresa apocalypse", "female"),
    "幽兰黛尔": ("durandal (honkai impact)", "female"),
    "丽塔": ("rita rossweisse", "female"),
    "梅比乌斯": ("mobius (honkai impact)", "female"),
    "维尔薇": ("vill-v", "female"),
    "阿波尼亚": ("aponia", "female"),
    "伊甸": ("eden (honkai impact)", "female"),
    "格蕾修": ("griseo", "female"),
    "帕朵菲莉丝": ("pardofelis", "female"),
    # Re0
    "爱蜜莉雅": ("emilia (re:zero)", "female"),
    "蕾姆": ("rem (re:zero)", "female"),
    "雷姆": ("rem (re:zero)", "female"),
    "拉姆": ("ram (re:zero)", "female"),
    "碧翠丝": ("beatrice (re:zero)", "female"),
    "艾姬多娜": ("echidna (re:zero)", "female"),
    "菲鲁特": ("felt (re:zero)", "female"),
    "库珥修": ("crusch karsten", "female"),
    "普莉希拉": ("priscilla barielle", "female"),
    "安娜塔西亚": ("anastasia hoshin", "female"),
    "菜月昴": ("natsuki subaru", "male"),
    "莱茵哈鲁特": ("reinhard van astrea", "male"),
    # 邦多利 MyGO / Ave Mujica
    "丰川祥子": ("togawa sakiko", "female"),
    "高松灯": ("takamatsu tomori", "female"),
    "千早爱音": ("chihaya anon", "female"),
    "长崎爽世": ("nagasaki soyo", "female"),
    "椎名立希": ("shiina taki", "female"),
    "要乐奈": ("kaname rana", "female"),
    "若叶睦": ("wakaba mutsumi", "female"),
    "三角初华": ("misumi uika", "female"),
    "八幡海铃": ("yahata umiri", "female"),
    "祐天寺若麦": ("yuutenji nyamu", "female"),
}


async def main():
    c = sqlite3.connect(DB_PATH, timeout=30)
    rows = c.execute("SELECT name, danbooru_tag, ref_url, gender FROM character_visuals WHERE ref_url = '' OR danbooru_tag = ''").fetchall()
    c.close()

    targets = []
    for nm, dtag, ref_u, gen in rows:
        if nm in KNOWN_TAGS and (not ref_u or not dtag):
            targets.append((nm, KNOWN_TAGS[nm][0], KNOWN_TAGS[nm][1], ref_u))

    print(f"Enriching {len(targets)} non-Hoyo popular characters via Safebooru...")
    sem = asyncio.Semaphore(5)

    async def one(item):
        nm, tag, gen, cur_ref = item
        async with sem:
            ref = cur_ref
            if not ref:
                ref = await char_lookup._find_safebooru_ref_url(tag)
            return nm, tag, gen, ref

    results = await asyncio.gather(*(one(t) for t in targets))
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c = sqlite3.connect(DB_PATH, timeout=30)
    ok_ref = 0
    for nm, tag, gen, ref in results:
        c.execute(
            """UPDATE character_visuals
               SET danbooru_tag = CASE WHEN danbooru_tag='' THEN ? ELSE danbooru_tag END,
                   gender = CASE WHEN gender='unknown' THEN ? ELSE gender END,
                   ref_url = CASE WHEN ref_url='' THEN ? ELSE ref_url END,
                   updated_at = ?
               WHERE name = ?""",
            (tag, gen, ref or "", now_str, nm),
        )
        if ref:
            ok_ref += 1
    c.commit()
    tot_ref = c.execute("SELECT COUNT(*) FROM character_visuals WHERE ref_url != ''").fetchone()[0]
    tot_tag = c.execute("SELECT COUNT(*) FROM character_visuals WHERE danbooru_tag != ''").fetchone()[0]
    c.close()
    print(f"Enriched {len(results)} non-Hoyo chars ({ok_ref} got Safebooru ref_url). Total now: ref_url={tot_ref}, danbooru_tag={tot_tag}")


if __name__ == "__main__":
    asyncio.run(main())
