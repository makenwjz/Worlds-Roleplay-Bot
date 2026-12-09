#!/usr/bin/env python3
"""后台全量构建角色参考立绘库（data/char_refs/）与视觉档案（character_visuals）。

流水线：
  Stage 1: 绝区零全名↔简称模糊对齐米游社官方全身立绘
  Stage 2: 原神/崩铁/绝区零/崩坏3 B站Wiki 官方立绘检索
  Stage 3: 批量生成标准 Danbooru Tag 候选 + Safebooru 验证与高频外貌 tag 采集（覆盖 Re0/邦多利/魔女审判/崩3/米游）
  Stage 4: 全库 ref_url 并发预下载、白底规范化为 <=1024px JPEG 缓存至 data/char_refs/（损坏自动 Safebooru 自愈）
  Stage 5: 对有本地立绘但缺文字外貌描写的角色，用视觉模型补全 visual_desc（兼顾 Anima 2.9B）
"""
import asyncio
import base64
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from collections import Counter
from datetime import datetime

import httpx

os.chdir("/opt/qq-roleplay-bot")
sys.path.insert(0, "/opt/qq-roleplay-bot")
import nonebot
nonebot.init()

from core import char_lookup
from franchise.sources import SOURCES

DB_PATH = "/opt/qq-roleplay-bot/data/bot.db"
REF_DIR = "/opt/qq-roleplay-bot/data/char_refs"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36"

_BAD_TAGS = {"comic", "4koma", "monochrome", "greyscale", "chibi", "sketch", "multiple_views", "meme", "parody", "pixel_art"}


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(msg: str):
    print(f"[{now_str()}] {msg}", flush=True)


def cache_path_for(name: str) -> str:
    h = hashlib.sha1(name.strip().encode("utf-8")).hexdigest()[:16]
    return os.path.join(REF_DIR, f"{h}.jpg")


async def safebooru_lookup(cli: httpx.AsyncClient, raw_tag: str) -> tuple[str, str, list[str]]:
    """查 Safebooru，返回 (matched_tag, ref_url, consensus_appearance_tags)。"""
    tag = re.sub(r"\s+", "_", (raw_tag or "").strip().lower())
    if not tag or not re.match(r"^[a-z0-9_():!\-\.]+$", tag):
        return "", "", []

    for q in (f"{tag}+solo+rating:general", f"{tag}+rating:general"):
        try:
            r = await cli.get(
                f"https://safebooru.org/index.php?page=dapi&s=post&q=index&json=1&tags={q}&limit=10",
                timeout=10,
            )
            if r.status_code != 200 or not r.text.strip():
                continue
            posts = r.json()
            if not isinstance(posts, list) or not posts:
                continue
            ref_url = ""
            cnt = Counter()
            for p in posts:
                tset = set(str(p.get("tags") or "").lower().split())
                if tset & _BAD_TAGS:
                    continue
                if not ref_url:
                    u = p.get("sample_url") or p.get("file_url") or ""
                    if u.startswith("http"):
                        ref_url = u
                for t in tset:
                    if t not in char_lookup._BOORU_NOISE and t != tag and ":" not in t:
                        cnt[t] += 1
            if ref_url:
                min_hits = max(2, int(len(posts) * 0.4)) if len(posts) >= 3 else 1
                common = [t.replace("_", " ") for t, c in cnt.most_common(25) if c >= min_hits][:12]
                return tag.replace("_", " "), ref_url, common
        except Exception:
            continue
    return "", "", []


async def stage1_zzz_fuzzy(cli: httpx.AsyncClient):
    """Stage 1: 用米游社绝区零官方 API 模糊匹配剩余缺立绘的 ZZZ 角色（如 凯撒·金 -> 凯撒, 露西亚娜... -> 露西）。"""
    log("=== Stage 1: ZZZ official fuzzy splash matching ===")
    try:
        raw_list = await SOURCES["zzz"]._raw_list()
    except Exception as e:
        log(f"  ZZZ API warn: {e}")
        return

    zzz_map: dict[str, str] = {}
    for it in raw_list:
        title = (it.get("sTitle") or "").strip()
        if not title or "角色介绍" in title:
            continue
        try:
            ext_obj = json.loads(str(it.get("sExt") or "{}"))
            for pref_k in ("chara-cover-inner", "chara-cover-home", "new-chara-cover-inner", "chara-cover-m"):
                arr = ext_obj.get(pref_k)
                if isinstance(arr, list) and arr and isinstance(arr[0], dict):
                    u = str(arr[0].get("url") or "").strip()
                    if u.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                        zzz_map[title] = u
                        break
        except Exception:
            pass

    # 手工别名映射（长名 -> 官方短名）
    manual_zzz = {
        "露西亚娜·奥克希斯·提奥多·德·蒙特夫": "露西",
        "亚历山德丽娜·莎芭丝缇安": "丽娜",
        "猫宫又奈": "猫又",
        "奥菲丝·马格努森 & 「鬼火」": "奥菲丝&「鬼火」",
    }

    conn = sqlite3.connect(DB_PATH, timeout=30)
    rows = conn.execute("SELECT name FROM character_visuals WHERE work_cn='绝区零' AND ref_url=''").fetchall()
    matched = 0
    ts = now_str()
    for (nm,) in rows:
        hit_url = ""
        if nm in manual_zzz and manual_zzz[nm] in zzz_map:
            hit_url = zzz_map[manual_zzz[nm]]
        else:
            first_part = nm.split("·")[0].strip()
            for zt, zu in zzz_map.items():
                zt_clean = re.sub(r"[「」\s]", "", zt)
                if (len(zt_clean) >= 2 and zt_clean in nm) or (len(first_part) >= 2 and first_part in zt_clean):
                    hit_url = zu
                    break
        if hit_url:
            conn.execute("UPDATE character_visuals SET ref_url=?, updated_at=? WHERE name=?", (hit_url, ts, nm))
            matched += 1
            log(f"  [ZZZ+] {nm} -> {hit_url[:70]}")
    conn.commit()
    conn.close()
    log(f"Stage 1 done: +{matched} ZZZ official splash URLs")


async def stage2_bwiki_missing(cli: httpx.AsyncClient):
    """Stage 2: 对剩余缺立绘的米游角色查 B站Wiki prop=images。"""
    log("=== Stage 2: B站Wiki official portrait lookup ===")
    site_map = {"原神": "ys", "星穹铁道": "sr", "绝区零": "zzz", "崩坏3": "bh3"}
    conn = sqlite3.connect(DB_PATH, timeout=30)
    rows = conn.execute(
        "SELECT name, work_cn FROM character_visuals WHERE ref_url='' AND work_cn IN ('原神','星穹铁道','绝区零','崩坏3')"
    ).fetchall()
    found = 0
    ts = now_str()
    for nm, wcn in rows:
        site = site_map.get(wcn)
        short = nm.split("·")[0].strip()
        for qtitle in list(dict.fromkeys([nm, short])):
            try:
                r = await cli.get(
                    f"https://wiki.biligame.com/{site}/api.php",
                    params={"action": "query", "titles": qtitle, "prop": "images", "imlimit": 30, "format": "json"},
                    timeout=10,
                )
                pages = (r.json().get("query") or {}).get("pages") or {}
                imgs = [im.get("title") for p in pages.values() for im in (p.get("images") or [])]
                cands = [
                    x for x in imgs
                    if x.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))
                    and any(k in x for k in ("立绘", "代理人档案", "全身", "人物", "角色"))
                    and not any(bad in x.lower() for bad in ("icon", "头像", "技能", "命座", "武器", "背景", "横幅"))
                ]
                if not cands:
                    continue
                r2 = await cli.get(
                    f"https://wiki.biligame.com/{site}/api.php",
                    params={"action": "query", "titles": cands[0], "prop": "imageinfo", "iiprop": "url|size", "format": "json"},
                    timeout=10,
                )
                p2 = (r2.json().get("query") or {}).get("pages") or {}
                ii = next(((v.get("imageinfo") or [{}])[0] for v in p2.values()), {})
                u = ii.get("url") or ""
                if u.startswith("http") and int(ii.get("width") or 0) >= 250 and int(ii.get("height") or 0) >= 250:
                    conn.execute("UPDATE character_visuals SET ref_url=?, updated_at=? WHERE name=?", (u, ts, nm))
                    found += 1
                    log(f"  [BWIKI+] {nm} ({wcn}) -> {u[:75]}")
                    break
            except Exception:
                pass
        await asyncio.sleep(0.3)
    conn.commit()
    conn.close()
    log(f"Stage 2 done: +{found} Bwiki portraits")


async def stage3_llm_tags_and_safebooru(cli: httpx.AsyncClient):
    """Stage 3: 批量生成标准 Danbooru Tag 候选 + Safebooru 验证与高频外貌 tag 采集。"""
    log("=== Stage 3: LLM Danbooru tag mapping + Safebooru portrait verification ===")
    conn = sqlite3.connect(DB_PATH, timeout=30)
    s = dict(conn.execute("SELECT key, value FROM settings").fetchall())
    missing = conn.execute(
        "SELECT name, work_cn, danbooru_tag FROM character_visuals WHERE ref_url='' ORDER BY work_cn, name"
    ).fetchall()
    conn.close()
    log(f"  Remaining without ref_url: {len(missing)}")

    # Step 3a: First try characters that ALREADY have a danbooru_tag directly on Safebooru
    need_llm = []
    preset_cands: dict[str, list[str]] = {}
    for nm, wcn, dtag in missing:
        if dtag and re.search(r"[a-zA-Z]{2,}", dtag):
            bare = dtag.split("(")[0].strip()
            preset_cands[nm] = [dtag, bare]
        else:
            need_llm.append((nm, wcn))

    # Step 3b: Batch map remaining Chinese names -> Danbooru candidate tags using LLM
    llm_base = (s.get("llm_api_base") or "").rstrip("/")
    llm_key = s.get("llm_api_key") or ""
    llm_model = "agy-gemini-3-flash"
    BATCH = 25
    for i in range(0, len(need_llm), BATCH):
        chunk = need_llm[i:i + BATCH]
        # Skip pure OC groups unlikely to exist on Safebooru? Actually still ask LLM lightly; Safebooru verifies 100%!
        lines = [f"- {nm}（作品：{wcn or '未知'}）" for nm, wcn in chunk]
        prompt = (
            "请把下面这些二次元/游戏角色映射为最准确的 Danbooru / Safebooru 英文角色 tag（全小写、下划线连接）。\n"
            "每个角色给 1~3 个最可能的候选 tag（例如 Re0 的艾尔莎给 [\"elsa_granhiert\", \"elsa_granhiert_(re:zero)\"]；"
            "魔法少女的魔女审判的艾玛给 [\"sakuraba_ema\"]；绝区零给 [\"xxx_(zenless_zone_zero)\", \"xxx\"]；"
            "如果明显是原创/AI娘/不存在于 Danbooru 的角色，给空数组 []）。\n"
            "严格只输出 JSON 对象 {\"角色名\": [\"tag1\", \"tag2\"]}\n\n"
            + "\n".join(lines)
        )
        for att in range(2):
            try:
                r = await cli.post(
                    f"{llm_base}/chat/completions",
                    headers={"Authorization": f"Bearer {llm_key}", "Content-Type": "application/json"},
                    json={"model": llm_model, "temperature": 0.1, "max_tokens": 2500, "messages": [{"role": "user", "content": prompt}]},
                    timeout=45,
                )
                if r.status_code == 200:
                    raw = (((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
                    m = re.search(r"\{[\s\S]*\}", raw)
                    if m:
                        mp = json.loads(m.group(0))
                        for k, v in mp.items():
                            if isinstance(v, list) and v:
                                preset_cands[k] = [str(x).strip() for x in v if str(x).strip()][:3]
                    break
            except Exception as e:
                log(f"  LLM tag batch {i} retry {att}: {str(e)[:80]}")
                await asyncio.sleep(2)

    log(f"  Querying Safebooru for {len(preset_cands)} characters with candidate tags...")
    sem = asyncio.Semaphore(5)

    async def check_one(nm: str, cands: list[str]):
        async with sem:
            for ctag in cands:
                mtag, ref_u, btags = await safebooru_lookup(cli, ctag)
                if ref_u:
                    return nm, mtag, ref_u, btags
            return nm, "", "", []

    results = await asyncio.gather(*(check_one(nm, cands) for nm, cands in preset_cands.items()))
    conn = sqlite3.connect(DB_PATH, timeout=30)
    ts = now_str()
    hits = 0
    for nm, mtag, ref_u, btags in results:
        if ref_u:
            hits += 1
            bstr = ", ".join(btags)
            conn.execute(
                """UPDATE character_visuals
                   SET ref_url = ?,
                       danbooru_tag = CASE WHEN danbooru_tag='' THEN ? ELSE danbooru_tag END,
                       booru_tags = CASE WHEN ? != '' THEN ? ELSE booru_tags END,
                       updated_at = ?
                   WHERE name = ?""",
                (ref_u, mtag, bstr, bstr, ts, nm),
            )
    conn.commit()
    conn.close()
    log(f"Stage 3 done: +{hits} verified Safebooru portraits & tags")


async def stage4_cache_all_local(cli: httpx.AsyncClient):
    """Stage 4: 将全部有 ref_url 的角色立绘预下载并规范化为 <=1024px 白底 JPEG 存入 data/char_refs/。"""
    log("=== Stage 4: Pre-downloading & caching all portraits locally to data/char_refs/ ===")
    os.makedirs(REF_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    rows = conn.execute("SELECT name, ref_url, danbooru_tag FROM character_visuals WHERE ref_url != '' ORDER BY name").fetchall()
    conn.close()

    sem = asyncio.Semaphore(6)
    ok_n, skip_n, fail_n, healed_n = 0, 0, 0, 0
    broken_names = []

    async def fetch_one(nm: str, ref_u: str, dtag: str):
        nonlocal ok_n, skip_n, fail_n, healed_n
        fp = cache_path_for(nm)
        if os.path.isfile(fp) and os.path.getsize(fp) >= 4000:
            skip_n += 1
            return
        async with sem:
            urls_to_try = [ref_u]
            saved = False
            for idx, u in enumerate(urls_to_try):
                try:
                    r = await cli.get(u, timeout=20)
                    if r.status_code == 200 and len(r.content) >= 4000:
                        jpg = char_lookup._normalize_ref_bytes(r.content, max_side=1024)
                        if jpg:
                            with open(fp, "wb") as f:
                                f.write(jpg)
                            ok_n += 1
                            saved = True
                            break
                except Exception:
                    pass
            # 若原 ref_url 404/失效，自动用 danbooru_tag 去 Safebooru 自愈！
            if not saved and dtag:
                mtag, new_u, btags = await safebooru_lookup(cli, dtag)
                if new_u:
                    try:
                        r = await cli.get(new_u, timeout=20)
                        if r.status_code == 200 and len(r.content) >= 4000:
                            jpg = char_lookup._normalize_ref_bytes(r.content, max_side=1024)
                            if jpg:
                                with open(fp, "wb") as f:
                                    f.write(jpg)
                                healed_n += 1
                                ok_n += 1
                                saved = True
                                broken_names.append((nm, new_u))
                    except Exception:
                        pass
            if not saved:
                fail_n += 1
                broken_names.append((nm, ""))

    await asyncio.gather(*(fetch_one(nm, u, dtag) for nm, u, dtag in rows))

    if broken_names:
        conn = sqlite3.connect(DB_PATH, timeout=30)
        ts = now_str()
        for nm, new_u in broken_names:
            conn.execute("UPDATE character_visuals SET ref_url=?, updated_at=? WHERE name=?", (new_u, ts, nm))
        conn.commit()
        conn.close()

    log(f"Stage 4 done: downloaded={ok_n} (healed={healed_n}), already_cached={skip_n}, failed={fail_n}")


async def stage5_vision_fill_missing_desc(cli: httpx.AsyncClient):
    """Stage 5: 对已有本地高清立绘但 visual_desc 为空（<35字）的角色，用视觉模型补全外貌文字（兼顾 Anima 2.9B）。"""
    log("=== Stage 5: Vision-enriching missing visual_desc from cached portraits ===")
    conn = sqlite3.connect(DB_PATH, timeout=30)
    s = dict(conn.execute("SELECT key, value FROM settings").fetchall())
    rows = conn.execute(
        "SELECT name, work_cn FROM character_visuals WHERE ref_url != '' AND LENGTH(COALESCE(visual_desc,'')) < 35 ORDER BY name"
    ).fetchall()
    conn.close()

    targets = [(nm, wcn, cache_path_for(nm)) for nm, wcn in rows if os.path.isfile(cache_path_for(nm))]
    log(f"  Characters with cached portrait needing visual_desc: {len(targets)}")
    if not targets:
        return

    vbase = (s.get("vision_api_base") or s.get("llm_api_base") or "").rstrip("/")
    vkey = s.get("vision_custom_key") or s.get("llm_api_key") or ""
    vmdl = s.get("vision_model") or "agy-gemini-2.5-flash"
    sem = asyncio.Semaphore(3)
    done_n = 0

    async def one(nm: str, wcn: str, fp: str):
        nonlocal done_n
        async with sem:
            try:
                with open(fp, "rb") as f:
                    b64 = base64.b64encode(f.read()).decode("ascii")
                for att in range(2):
                    r = await cli.post(
                        f"{vbase}/chat/completions",
                        headers={"Authorization": f"Bearer {vkey}", "Content-Type": "application/json"},
                        json={
                            "model": vmdl,
                            "max_tokens": 220,
                            "messages": [{
                                "role": "user",
                                "content": [
                                    {"type": "text", "text": f"用 80~140 字极简中文精准概括图中角色「{nm}」的外观特征（性别、发色发型、瞳色、标志头饰/配饰、主服装款式与配色），供 AI 绘画还原，不要废话。"},
                                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                                ],
                            }],
                        },
                        timeout=30,
                    )
                    if r.status_code == 200:
                        txt = (((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
                        txt = re.sub(r"\s+", " ", txt)[:320]
                        if len(txt) >= 25:
                            c = sqlite3.connect(DB_PATH, timeout=30)
                            c.execute("PRAGMA busy_timeout=30000")
                            c.execute("UPDATE character_visuals SET visual_desc=?, updated_at=? WHERE name=?", (txt, now_str(), nm))
                            c.commit()
                            c.close()
                            done_n += 1
                        break
                    await asyncio.sleep(2 * (att + 1))
            except Exception:
                pass
            await asyncio.sleep(0.4)

    await asyncio.gather(*(one(nm, wcn, fp) for nm, wcn, fp in targets))
    log(f"Stage 5 done: vision-enriched {done_n}/{len(targets)} characters")


async def main():
    t0 = time.monotonic()
    async with httpx.AsyncClient(timeout=20, follow_redirects=True, headers={"User-Agent": UA}) as cli:
        await stage1_zzz_fuzzy(cli)
        await stage2_bwiki_missing(cli)
        await stage3_llm_tags_and_safebooru(cli)
        await stage4_cache_all_local(cli)
        await stage5_vision_fill_missing_desc(cli)

    conn = sqlite3.connect(DB_PATH, timeout=30)
    tot = conn.execute("SELECT COUNT(*) FROM character_visuals").fetchone()[0]
    w_ref = conn.execute("SELECT COUNT(*) FROM character_visuals WHERE ref_url != ''").fetchone()[0]
    w_tag = conn.execute("SELECT COUNT(*) FROM character_visuals WHERE danbooru_tag != ''").fetchone()[0]
    w_vis = conn.execute("SELECT COUNT(*) FROM character_visuals WHERE LENGTH(COALESCE(visual_desc,'')) >= 35").fetchone()[0]
    by_work = conn.execute(
        "SELECT work_cn, COUNT(*), SUM(CASE WHEN ref_url!='' THEN 1 ELSE 0 END) FROM character_visuals GROUP BY work_cn ORDER BY COUNT(*) DESC"
    ).fetchall()
    conn.close()
    local_files = len([f for f in os.listdir(REF_DIR) if f.endswith(".jpg")]) if os.path.isdir(REF_DIR) else 0
    log(f"=== ALL DONE in {time.monotonic()-t0:.1f}s ===")
    log(f"Summary: total={tot} | ref_url={w_ref} | local_cached_jpg={local_files} | danbooru_tag={w_tag} | visual_desc={w_vis}")
    for w, t, h in by_work:
        log(f"  {(w or '未分类'):8s}: {h}/{t}")


if __name__ == "__main__":
    asyncio.run(main())
