#!/usr/bin/env python3
"""构建与更新独立的画图视觉档案表 character_visuals（不污染聊天人设）。"""
import asyncio
import json
import re
import sqlite3
import sys
from datetime import datetime

import httpx

sys.path.insert(0, "/opt/qq-roleplay-bot")
from franchise.sources import SOURCES
from core import char_lookup

DB_PATH = "/opt/qq-roleplay-bot/data/bot.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS character_visuals (
    name         TEXT PRIMARY KEY,
    persona_id   INTEGER DEFAULT 0,
    work         TEXT DEFAULT '',
    work_cn      TEXT DEFAULT '',
    danbooru_tag TEXT DEFAULT '',
    gender       TEXT DEFAULT 'unknown',
    ref_url      TEXT DEFAULT '',
    booru_tags   TEXT DEFAULT '',
    visual_desc  TEXT DEFAULT '',
    source       TEXT DEFAULT '',
    updated_at   TEXT DEFAULT ''
);
"""

_VIS_KW = re.compile(
    r"(发色|长发|短发|双马尾|马尾|卷发|白发|黑发|金发|银发|蓝发|红发|粉发|紫发|棕发|"
    r"呆毛|瞳|异色瞳|眼眸|眼睛|身穿|穿着|礼服|礼帽|制服|长裙|短裙|风衣|披风|斗篷|外套|"
    r"盔甲|手套|长靴|短靴|丝袜|发饰|发卡|蝴蝶结|耳饰|狐耳|猫耳|兔耳|兽耳|尾巴|翅膀|角|光环)"
)

WORK_BY_LIB = {
    "原神": "genshin impact",
    "星穹铁道": "honkai: star rail",
    "绝区零": "zenless zone zero",
    "崩坏3": "honkai impact 3rd",
    "Re0": "re:zero",
    "邦多利": "bang dream",
}


def extract_vis(text: str, max_chars: int = 380) -> str:
    if not text:
        return ""
    m = re.search(r"【外貌特征】\s*\n(.*?)(?:\n\s*【|\n\s*##|\n\s*\[角色描述\]|\Z)", text, re.S)
    if m and len(m.group(1).strip()) >= 20:
        return re.sub(r"\s+", " ", m.group(1)).strip()[:max_chars]
    picked, total = [], 0
    for seg in re.split(r"[。\n！？]+", text):
        s = re.sub(r"^[#*\-•\s【】]+", "", seg).strip()
        if 8 <= len(s) <= 160 and _VIS_KW.search(s):
            picked.append(s)
            total += len(s)
            if total >= max_chars:
                break
    return "；".join(picked)[:max_chars]


def norm_key(s: str) -> str:
    return re.sub(r"[★•·「」\s]", "", (s or "").strip()).lower()


async def main():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("PRAGMA busy_timeout=30000")
    conn.executescript(SCHEMA)

    p_rows = conn.execute("SELECT id, name, nickname, library, gender, system_prompt FROM personas").fetchall()
    p_by_norm = {}
    for pid, nm, nick, lib, g, sp in p_rows:
        p_by_norm[norm_key(nm)] = (pid, nm, lib or "", g or "", sp or "")
        for al in re.split(r"[,，/]+", nick or ""):
            if len(al.strip()) >= 2:
                p_by_norm.setdefault(norm_key(al), (pid, nm, lib or "", g or "", sp or ""))

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records: dict[str, dict] = {}

    def get_rec(nm: str, pm=None) -> dict:
        return records.setdefault(nm, {
            "name": nm,
            "persona_id": pm[0] if pm else 0,
            "work": "", "work_cn": "",
            "danbooru_tag": "", "gender": "unknown", "ref_url": "",
            "booru_tags": "", "visual_desc": "", "source": "",
        })

    # 1) Seed from bot.db personas
    for pid, nm, nick, lib, g, sp in p_rows:
        wcn = lib.split("·")[0] if "·" in (lib or "") else (lib or "")
        wen = WORK_BY_LIB.get(wcn, "")
        dtag = ""
        md = re.search(r"danbooru\s*tag\s*[:：]\s*([^\n]+)", sp or "", re.I)
        if md:
            cand = md.group(1).strip()
            if cand and cand.lower() not in ("无", "none", "n/a", "-") and re.search(r"[a-zA-Z]{2,}", cand):
                dtag = cand
        vis = extract_vis(sp or "")
        gg = (g or "").lower() if (g or "").lower() in ("female", "male") else "unknown"
        rec = get_rec(nm)
        rec.update({
            "persona_id": pid, "work": wen, "work_cn": wcn,
            "danbooru_tag": dtag, "gender": gg, "visual_desc": vis,
            "source": f"personas({lib})",
        })

    # 2) Genshin (gi.yatta.moe)
    try:
        async with httpx.AsyncClient(timeout=15, headers={"User-Agent": "Mozilla/5.0"}) as cli:
            items = ((await cli.get("https://gi.yatta.moe/api/v2/chs/avatar")).json().get("data") or {}).get("items") or {}
        gi_n = 0
        for cid, it in items.items():
            nm = (it.get("name") or "").strip()
            if not nm or nm == "旅行者":
                continue
            route = (it.get("route") or "").strip().lower()
            icon = (it.get("icon") or "").strip()
            body = (it.get("bodyType") or "").upper()
            gender = "female" if any(k in body for k in ("GIRL", "LADY", "LOLI")) else (
                "male" if any(k in body for k in ("BOY", "MALE")) else "unknown"
            )
            suffix = icon.replace("UI_AvatarIcon_", "") if icon.startswith("UI_AvatarIcon_") else ""
            ref_url = f"https://gi.yatta.moe/assets/UI/UI_Gacha_AvatarImg_{suffix}.png" if suffix else ""
            dtag = f"{route} (genshin impact)" if route else ""
            pm = p_by_norm.get(norm_key(nm))
            target_nm = pm[1] if pm else nm
            rec = get_rec(target_nm, pm)
            if not rec["work"]:
                rec["work"], rec["work_cn"] = "genshin impact", "原神"
            if dtag and not rec["danbooru_tag"]:
                rec["danbooru_tag"] = dtag
            if gender != "unknown":
                rec["gender"] = gender
            if ref_url:
                rec["ref_url"] = ref_url
            rec["source"] = (rec["source"] + "+yatta_gi").strip("+")
            gi_n += 1
        print(f"Genshin yatta synced: {gi_n} chars")
    except Exception as e:
        print("Genshin yatta warn:", e)

    # 3) Star Rail (sr.yatta.moe)
    try:
        async with httpx.AsyncClient(timeout=15, headers={"User-Agent": "Mozilla/5.0"}) as cli:
            items = ((await cli.get("https://sr.yatta.moe/api/v2/cn/avatar")).json().get("data") or {}).get("items") or {}
        hsr_n = 0
        for cid, it in items.items():
            nm = re.sub(r"</?unbreak>", "", (it.get("name") or "").strip())
            if not nm or nm == "开拓者":
                continue
            route = (it.get("route") or "").strip().lower()
            ref_url = f"https://sr.yatta.moe/hsr/assets/UI/avatar/large/{cid}.png"
            dtag = f"{route} (honkai: star rail)" if route and not route.startswith("player") else ""
            pm = p_by_norm.get(norm_key(nm))
            target_nm = pm[1] if pm else nm
            rec = get_rec(target_nm, pm)
            if not rec["work"]:
                rec["work"], rec["work_cn"] = "honkai: star rail", "星穹铁道"
            is_sp_into_base = pm and norm_key(nm) != norm_key(target_nm)
            if not is_sp_into_base:
                if dtag and not rec["danbooru_tag"]:
                    rec["danbooru_tag"] = dtag
                if ref_url and not rec["ref_url"]:
                    rec["ref_url"] = ref_url
            rec["source"] = (rec["source"] + "+yatta_hsr").strip("+")
            hsr_n += 1
        print(f"HSR yatta synced: {hsr_n} chars")
    except Exception as e:
        print("HSR yatta warn:", e)

    # 4) ZZZ (official Miyoushe API — pick exact full-body splash art keys!)
    try:
        raw_list = await SOURCES["zzz"]._raw_list()
        zzz_n = 0
        for it in raw_list:
            nm = (it.get("sTitle") or "").strip()
            if not nm or "角色介绍" in nm:
                continue
            ref_url = ""
            try:
                ext_obj = json.loads(str(it.get("sExt") or "{}"))
                for pref_k in ("chara-cover-inner", "chara-cover-home", "new-chara-cover-inner", "chara-cover-m"):
                    arr = ext_obj.get(pref_k)
                    if isinstance(arr, list) and arr and isinstance(arr[0], dict):
                        u = str(arr[0].get("url") or "").strip()
                        if u.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                            ref_url = u
                            break
            except Exception:
                pass
            pm = p_by_norm.get(norm_key(nm))
            target_nm = pm[1] if pm else nm
            rec = get_rec(target_nm, pm)
            # Don't overwrite HSR crossover characters (知更鸟 / 卡芙卡)
            if not rec["work"]:
                rec["work"], rec["work_cn"] = "zenless zone zero", "绝区零"
            if ref_url and (rec["work"] == "zenless zone zero" or not rec["ref_url"]):
                rec["ref_url"] = ref_url
            rec["source"] = (rec["source"] + "+zzz_official").strip("+")
            zzz_n += 1
        print(f"ZZZ official synced: {zzz_n} chars")
    except Exception as e:
        print("ZZZ official warn:", e)

    # 5) Fill gender from KNOWN_GENDER + prompt signals + English romaji hints
    for nm, r in records.items():
        if nm in char_lookup.KNOWN_GENDER:
            r["gender"] = char_lookup.KNOWN_GENDER[nm]
        elif r["gender"] == "unknown":
            pm = p_by_norm.get(norm_key(nm))
            txt = (pm[4] if pm else "")[:2000]
            if txt:
                f_n = len(char_lookup._FEMALE_STRONG.findall(txt))
                m_n = len(char_lookup._MALE_STRONG.findall(txt))
                if f_n > m_n:
                    r["gender"] = "female"
                elif m_n > f_n:
                    r["gender"] = "male"
        # Fill missing danbooru_tag from HINTS when work is known
        if not r["danbooru_tag"] and r["work"]:
            hint = char_lookup._to_romaji_hint(nm)
            if hint != nm and re.match(r"^[a-zA-Z0-9 _\-\.]+$", hint):
                r["danbooru_tag"] = f"{hint} ({r['work']})"

    conn.execute("DELETE FROM character_visuals")
    for nm, r in records.items():
        conn.execute(
            """INSERT INTO character_visuals
               (name, persona_id, work, work_cn, danbooru_tag, gender, ref_url, booru_tags, visual_desc, source, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (r["name"], r["persona_id"], r["work"], r["work_cn"], r["danbooru_tag"],
             r["gender"], r["ref_url"], r["booru_tags"], r["visual_desc"], r["source"], now),
        )
    conn.commit()

    tot = conn.execute("SELECT COUNT(*) FROM character_visuals").fetchone()[0]
    with_ref = conn.execute("SELECT COUNT(*) FROM character_visuals WHERE ref_url != ''").fetchone()[0]
    with_tag = conn.execute("SELECT COUNT(*) FROM character_visuals WHERE danbooru_tag != ''").fetchone()[0]
    with_gen = conn.execute("SELECT COUNT(*) FROM character_visuals WHERE gender IN ('female','male')").fetchone()[0]
    print(f"=== character_visuals READY: total={tot} | ref_url={with_ref} | danbooru_tag={with_tag} | gender={with_gen} ===")
    for sample_nm in ("芙宁娜", "茜特菈莉", "哥伦比娅", "流萤", "知更鸟", "芙罗拉", "休琪", "挽昼"):
        row = conn.execute("SELECT name, work_cn, gender, danbooru_tag, ref_url FROM character_visuals WHERE name=?", (sample_nm,)).fetchone()
        print(" ", row)
    conn.close()


if __name__ == "__main__":
    asyncio.run(main())
