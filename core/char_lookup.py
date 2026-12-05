# -*- coding: utf-8 -*-
"""角色信息查询 —— 出图前先查真实数据，避免 LLM 瞎猜性别和外观。

════════ 问题（2026-10-31 实测）════════
用户：「画：叶瞬光在厨房里做饭」
实际生成的提示词：
    1boy, solo, ye shunguang, handsome, short hair, apron, ...

**三个错**：
① `1boy` —— 叶瞬光是女性（档案里自称「二师姐」，叶释渊称「我的妹妹」）
② `handsome / short hair` —— 外貌瞎猜（她是深棕长发 + 红色缎带）
③ 缺 `(zenless zone zero)` —— 模型不知道是哪个作品的「叶瞬光」

对照实验证明：加了 `ye shunguang (zenless zone zero)` 就能画对（深棕长发、
红色缎带、中式服饰、黑红配色全中）。**所以问题是提示词，不是模型。**

════════ 修法 ════════
出图前先从三个数据源查这个角色的**真实信息**，作为硬约束喂给 LLM：

① `personas` 表：name / library（所属库 → 推断作品）/ system_prompt（可能有性别线索）
② `zzz_corpus`：绝区零官方描述（能找到「妹妹」「师姐」「她」这类性别线索）
③ `lore_v2`：原神/崩铁的角色档案

然后 LLM 拿到的不是「叶瞬光」三个字，而是：
    角色：叶瞬光
    作品：绝区零（zenless zone zero）
    性别：女性
    已知特征：<从语料抽取的描述>

════════ 性别判定策略（保守）════════
优先级：
  1. personas.gender 字段（223/498 有）
  2. 语料里的强信号：「妹妹/师姐/姐姐/她」→ 女；「弟弟/师兄/哥哥/他」→ 男
  3. 库里同作品女性角色的命名模式（不靠谱，不用）
  4. 都没有 → 标 unknown，让 LLM 自行判断（但会提示"不确定性别时按中性处理"）
"""
from __future__ import annotations

import logging
import re
import sqlite3

logger = logging.getLogger("char_lookup")

BASE = "/opt/qq-roleplay-bot/data"

# ══════════════════════════════════════════════════
# 作品名映射（库名 → 英文作品名，用于 danbooru tag）
# ══════════════════════════════════════════════════
WORK_BY_LIBRARY = {
    "原神": "genshin impact",
    "星穹铁道": "honkai: star rail",
    "绝区零": "zenless zone zero",
    "崩坏3": "honkai impact 3rd",
    "Re0": "re:zero",
    "邦多利": "bang dream",
}

# 性别强信号（汉字的性别指向明确，比英文代词可靠）
_FEMALE_STRONG = re.compile(
    r"(妹妹|姐姐|师姐|师妹|女仆|她(?!人)|女子|少女|姑娘|姑娘家|"
    r"女人|女性|母亲|妈妈|妈|奶奶|外婆|姑娘)")
_MALE_STRONG = re.compile(
    r"(弟弟|哥哥|师兄|师弟|男子|少年郎|他(?!人)|父亲|爸爸|爹|爷爷|外公)")

# 已知角色的性别表（人工确认，用于覆盖错误猜测）
# 只放高频出图角色，避免维护负担
KNOWN_GENDER = {
    # 绝区零（3.3 新角色）
    "菲欧妮·蕾法爱菈": "female", "菲欧妮": "female",
    "赛维里安·洛威尔": "male", "赛维里安": "male", "塞维里安": "male",
    "蕾米埃尔·丹": "female", "克拉蕾": "female", "洛克茜": "female",
    "希格莉德": "female", "维琳娜": "female", "挽昼": "female",
    "诺姆": "female", "琉音": "female", "照": "female", "希希芙": "female",
    # 绝区零
    "叶瞬光": "female", "安比·德玛拉": "female", "雅": "female",
    "朱鸢": "female", "可琳·威克斯": "female", "亚历山德丽娜·莎芭丝缇安": "female",
    "妮可·德玛拉": "female", "猫又": "female", "11号": "female",
    "哲": "male", "比利·奇德": "male", "冯·莱卡恩": "male", "安东·伊万诺夫": "male",
    # 原神
    "芙宁娜": "female", "钟离": "male", "胡桃": "female", "雷电将军": "female",
    "纳西妲": "female", "甘雨": "female", "刻晴": "female", "凝光": "female",
    "夜兰": "female", "申鹤": "female", "八重神子": "female", "神里绫华": "female",
    "优菈": "female", "可莉": "female", "宵宫": "female", "珊瑚宫心海": "female",
    "妮露": "female", "希诺宁": "female", "玛薇卡": "female", "茜特菈莉": "female",
    "温迪": "male", "迪卢克": "male", "凯亚": "male", "达达利亚": "male",
    "阿贝多": "male", "魈": "male", "流浪者": "male", "荒泷一斗": "male",
    # 崩铁
    "流萤": "female", "黄泉": "female", "银狼": "female", "三月七": "female",
    "希儿": "female", "布洛妮娅": "female", "克拉拉": "female", "姬子": "female",
    "阮·梅": "female", "花火": "female", "知更鸟": "female", "飞霄": "female",
    "丹恒": "male", "瓦尔特": "male", "景元": "male", "刃": "male",
    "砂金": "male", "星期日": "male", "真理医生": "male", "杰帕德": "male",
}


def _connect(db_name: str) -> sqlite3.Connection | None:
    import os
    path = os.path.join(BASE, db_name)
    if not os.path.exists(path):
        return None
    try:
        return sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=10)
    except Exception:
        return None


# ══════════════════════════════════════════════════
# 主查询
# ══════════════════════════════════════════════════
_VISUAL_KW = re.compile(
    r"(发色|长发|短发|双马尾|马尾|卷发|白发|黑发|金发|银发|蓝发|红发|粉发|紫发|棕发|"
    r"呆毛|瞳|异色瞳|眼眸|眼睛|身穿|穿着|礼服|礼帽|制服|长裙|短裙|风衣|披风|斗篷|外套|"
    r"盔甲|手套|长靴|短靴|丝袜|发饰|发卡|蝴蝶结|耳饰|狐耳|猫耳|兔耳|兽耳|尾巴|翅膀|角|光环|外貌|外形|形象)"
)


def _extract_visual_traits(text: str, max_chars: int = 320) -> str:
    """从角色 system_prompt 里抽取包含发色/瞳色/服饰/外貌关键词的句子。"""
    if not text:
        return ""
    picked = []
    total = 0
    for seg in re.split(r"[。\n！？]+", text):
        s = re.sub(r"^[#*\-•\s【】]+", "", seg).strip()
        if len(s) < 8 or len(s) > 160:
            continue
        if _VISUAL_KW.search(s):
            picked.append(s)
            total += len(s)
            if total >= max_chars:
                break
    return "；".join(picked)[:max_chars]


def lookup(char_name: str) -> dict:
    """查角色的真实信息。

    返回 {
        "name":       中文名,
        "work":       英文作品名（用于 danbooru tag）,
        "work_cn":    中文作品名,
        "gender":     "female" | "male" | "unknown",
        "traits":     从语料抽的特征描述（可能为空）,
        "source":     数据来源说明,
    }
    """
    name = (char_name or "").strip()
    out = {"name": name, "work": "", "work_cn": "", "gender": "unknown",
           "traits": "", "source": "", "danbooru_tag": "", "ref_url": ""}
    if not name:
        return out

    # ⓪ 优先读独立视觉档案表 character_visuals（含官方立绘 ref_url + 权威 danbooru_tag + 精准性别）
    con_v = _connect("bot.db")
    if con_v:
        try:
            vrow = con_v.execute(
                "SELECT name, work, work_cn, danbooru_tag, gender, ref_url, visual_desc, source "
                "FROM character_visuals WHERE name = ? "
                "OR replace(replace(replace(name,'★',''),'•',''),'·','') = ? LIMIT 1",
                (name, re.sub(r"[★•·「」\s]", "", name)),
            ).fetchone()
            if not vrow:
                # 也尝试通过 personas.nickname 反查主角色名
                prow = con_v.execute(
                    "SELECT name FROM personas WHERE nickname LIKE ? LIMIT 1",
                    ("%" + name + "%",),
                ).fetchone()
                if prow:
                    vrow = con_v.execute(
                        "SELECT name, work, work_cn, danbooru_tag, gender, ref_url, visual_desc, source "
                        "FROM character_visuals WHERE name = ? LIMIT 1",
                        (prow[0],),
                    ).fetchone()
            if vrow:
                out["name"] = vrow[0] or name
                if vrow[1]:
                    out["work"] = vrow[1]
                if vrow[2]:
                    out["work_cn"] = vrow[2]
                if vrow[3]:
                    out["danbooru_tag"] = vrow[3]
                if vrow[4] in ("female", "male"):
                    out["gender"] = vrow[4]
                if vrow[5]:
                    out["ref_url"] = vrow[5]
                if vrow[6]:
                    out["traits"] = vrow[6]
                out["source"] = "visuals(" + (vrow[7] or "") + ")"
        except Exception as e:
            logger.debug("[charlookup] character_visuals 查询失败：%s", e)
        finally:
            con_v.close()

    # ① personas 表补充（当视觉档案未命中或缺少特征时）
    con = _connect("bot.db")
    if con:
        try:
            # 精确匹配 name → 别名 nickname → 模糊匹配
            row = con.execute(
                "select name, library, gender, system_prompt from personas where name=? limit 1",
                (name,)).fetchone()
            if not row:
                row = con.execute(
                    "select name, library, gender, system_prompt from personas where nickname like ? limit 1",
                    ("%" + name + "%",)).fetchone()
            if not row:
                row = con.execute(
                    "select name, library, gender, system_prompt from personas "
                    "where name like ? or replace(replace(replace(name,'★',''),'•',''),'·','') = ? limit 1",
                    ("%" + name + "%", name)).fetchone()
            if row:
                full_name, library, gender, sprompt = row[0], (row[1] or ""), (row[2] or ""), (row[3] or "")
                out["name"] = full_name or name
                lib = library.split("·")[0] if "·" in library else library
                if lib in WORK_BY_LIBRARY:
                    out["work"] = WORK_BY_LIBRARY[lib]
                    out["work_cn"] = lib
                if gender and gender.lower() in ("female", "male"):
                    out["gender"] = gender.lower()
                # ① 读取人设卡里显式标注的 danbooru tag（76+ 角色自带权威标签）
                md = re.search(r"danbooru\s*tag\s*[:：]\s*([^\n]+)", sprompt, re.I)
                if md:
                    dtag = md.group(1).strip()
                    if dtag and dtag.lower() not in ("无", "none", "n/a", "-") and re.search(r"[a-zA-Z]{2,}", dtag):
                        out["danbooru_tag"] = dtag
                # ② 优先抽取【外貌特征】整段或含发色/瞳色/服饰关键词的句子
                vis = _extract_visual_traits(sprompt)
                if vis:
                    out["traits"] = vis
                    out["source"] = "personas(%s)+vis" % library
                else:
                    out["source"] = "personas(%s)" % library
        except Exception as e:
            logger.debug("[charlookup] personas 查询失败：%s", e)
        finally:
            con.close()

    # ② 人工确认表优先（覆盖自动推断）
    if name in KNOWN_GENDER:
        out["gender"] = KNOWN_GENDER[name]
        out["source"] += "+known"

    # ③ 语料补性别与特征
    if out["gender"] == "unknown" or not out["traits"]:
        for db, table, col_title, col_content in (
                ("zzz_corpus/zzz_corpus.db", "docs", "name", "content"),
                ("lore_v2/lore_v2.db", "doc", "title", "''"),
        ):
            con = _connect(db)
            if not con:
                continue
            try:
                if col_content == "''":
                    # lore_v2 要 join chunk
                    row = con.execute(
                        "select substr(c.text, 1, 800) from doc d "
                        "join chunk c on c.doc_id=d.id "
                        "where d.title like ? limit 1",
                        ("%" + name + "%",)).fetchone()
                else:
                    row = con.execute(
                        "select substr(%s, 1, 800) from %s where %s like ? limit 1"
                        % (col_content, table, col_title),
                        ("%" + name + "%",)).fetchone()
                if row and row[0]:
                    text = row[0]
                    if out["gender"] == "unknown":
                        f = len(_FEMALE_STRONG.findall(text))
                        m = len(_MALE_STRONG.findall(text))
                        if f > m:
                            out["gender"] = "female"
                            out["source"] += "+corpus"
                        elif m > f:
                            out["gender"] = "male"
                            out["source"] += "+corpus"
                    if not out["traits"]:
                        # 仅提取包含外貌/服饰关键词的真实视觉描写，避免把纯台词当成外貌特征
                        vis_c = _extract_visual_traits(text, max_chars=280)
                        if vis_c:
                            out["traits"] = vis_c
                            out["source"] += "+traits"
            except Exception as e:
                logger.debug("[charlookup] %s 查询失败：%s", db, e)
            finally:
                con.close()

    # ④ 从系统提示词里找性别线索（personas.system_prompt）
    if out["gender"] == "unknown":
        con = _connect("bot.db")
        if con:
            try:
                row = con.execute(
                    "select substr(system_prompt, 1, 2000) from personas where name=? limit 1",
                    (name,)).fetchone()
                if row and row[0]:
                    text = row[0]
                    if re.search(r"(你是[^。]{0,10}(女|少女|姑娘)|她|女性)", text):
                        out["gender"] = "female"
                    elif re.search(r"(你是[^。]{0,10}(男|少年|男子)|他|男性)", text):
                        out["gender"] = "male"
            except Exception:
                pass
            finally:
                con.close()

    if out["work"]:
        out["source"] += "+work"
    return out


def format_for_llm(info: dict) -> str:
    """把查询结果格式化成给 LLM 的硬约束文本。"""
    if not info or not info.get("name"):
        return ""
    lines = ["【角色已知信息（务必遵守，不要自行猜测）】",
             "角色名：%s" % info["name"]]
    if info.get("danbooru_tag"):
        lines.append("→ 权威 danbooru 角色 tag（必须原样保留）：`%s`" % info["danbooru_tag"])
    elif info.get("work_cn"):
        lines.append("作品：%s（%s）" % (info["work_cn"], info["work"]))
        lines.append("→ danbooru 角色 tag 必须写成：`%s (%s)`"
                     % (_to_romaji_hint(info["name"]), info["work"]))
    if info.get("gender") in ("female", "male"):
        cn = "女性" if info["gender"] == "female" else "男性"
        tag = "1girl" if info["gender"] == "female" else "1boy"
        lines.append("性别：%s → 必须用 `%s`，**绝对不能用 %s**"
                     % (cn, tag, "1boy" if info["gender"] == "female" else "1girl"))
    else:
        lines.append("性别：未知 → 如果无法确定，用 `1girl` 并避免 handsome/manly 这类男性词")
    if info.get("booru_tag"):
        lines.append("Safebooru 实测角色 tag：`%s`" % info["booru_tag"])
    if info.get("booru_tags"):
        lines.append("Safebooru 实测高频外貌/服饰标签（优先采用，准确度极高）：")
        lines.append("  " + ", ".join(info["booru_tags"][:14]))
    if info.get("traits"):
        lines.append("权威外貌/官方描述（务必据此还原发色、瞳色与服饰）：")
        lines.append("  " + info["traits"][:320])
    return "\n".join(lines)


def _to_romaji_hint(cn_name: str) -> str:
    """常见角色中→英/罗马音标准 Danbooru 名映射。"""
    HINTS = {
        # 绝区零
        "菲欧妮·蕾法爱菈": "fione lephaela", "菲欧妮": "fione lephaela",
        "赛维里安·洛威尔": "severian lowell", "赛维里安": "severian lowell",
        "塞维里安": "severian lowell", "蕾米埃尔·丹": "remiel dan",
        "克拉蕾": "clara", "洛克茜": "roxy", "希格莉德": "sigrid",
        "维琳娜": "velina", "挽昼": "wanzhou", "休琪": "xiuqi",
        "佩洛伊斯": "pelois", "「席德」": "seed", "席德": "seed", "芙罗拉": "seed", "11号": "soldier 11",
        "叶瞬光": "ye shunguang", "安比·德玛拉": "anby demara",
        "星见雅": "hoshimi miyabi", "雅": "hoshimi miyabi",
        "朱鸢": "zhu yuan", "可琳·威克斯": "corin wickes",
        "妮可·德玛拉": "nicole demara", "艾莲·乔": "ellen joe",
        "耀嘉音": "astra yao", "伊芙琳·舒瓦利耶": "evelyn chevalier",
        "仪玄": "yixuan", "橘福福": "ju fufu", "浮波柚叶": "ukinami yuzuha",
        "薇薇安": "vivian", "简·杜": "jane doe", "比利·奇德": "billy kid",
        "冯·莱卡恩": "von lycaon", "凯撒·金": "caesar king", "柏妮思·怀特": "burnice white",
        # 原神
        "芙宁娜": "furina", "钟离": "zhongli", "胡桃": "hu tao",
        "雷电将军": "raiden shogun", "纳西妲": "nahida", "茜特菈莉": "citlali",
        "玛薇卡": "mavuika", "希诺宁": "xilonen", "哥伦比娅": "columbina",
        "桑多涅": "sandrone", "丝柯克": "skirk", "爱可菲": "escoffier",
        "伊涅芙": "ineffa", "尼可": "nicole", "甘雨": "ganyu", "刻晴": "keqing",
        "八重神子": "yae miko", "神里绫华": "kamisato ayaka", "申鹤": "shenhe",
        "夜兰": "yelan", "温迪": "venti", "那维莱特": "neuvillette",
        "阿蕾奇诺": "arlecchino", "达达利亚": "tartaglia", "可莉": "klee",
        "派蒙": "paimon", "艾尔海森": "alhaitham", "优菈": "eula", "妮露": "nilou",
        # 崩铁
        "流萤": "firefly", "黄泉": "acheron", "银狼": "silver wolf",
        "三月七": "march 7th", "丹恒": "dan heng", "知更鸟": "robin",
        "星期日": "sunday", "砂金": "aventurine", "花火": "sparkle",
        "黑塔": "herta", "卡芙卡": "kafka", "阮·梅": "ruan mei", "阮梅": "ruan mei",
        "飞霄": "feixiao", "停云": "tingyun", "白厄": "phainon", "昔涟": "cyrene",
        "遐蝶": "castorice", "赛飞儿": "cipher", "刻律德菈": "cerydra",
        "风堇": "hyacine", "布洛妮娅": "bronya", "希儿": "seele",
        # 崩坏3 / 常见番剧游戏
        "爱莉希雅": "elysia", "琪亚娜": "kiana kaslana", "丰川祥子": "togawa sakiko",
        "初音未来": "hatsune miku", "芙莉莲": "frieren", "蕾姆": "rem",
        "雷姆": "rem", "爱蜜莉雅": "emilia", "阿尔托莉雅": "altria pendragon",
    }
    return HINTS.get(cn_name, cn_name)


# ══════════════════════════════════════════════════
# 联网增强：Safebooru 高频外貌 Tag + 必应/B站Wiki 实时外貌查询（带 7 天本地缓存）
# ══════════════════════════════════════════════════
_CACHE_PATH = "/opt/qq-roleplay-bot/data/char_tag_cache.json"
_CACHE_TTL = 7 * 86400

# Safebooru 噪音标签（画质/视角/背景/动作/人数等非固定外貌词，不注入角色外貌约束）
_BOORU_NOISE = {
    "1girl", "1boy", "2girls", "solo", "multiple_girls", "highres", "absurdres",
    "incredibly_absurdres", "commentary", "commentary_request", "english_commentary",
    "translated", "translation_request", "looking_at_viewer", "smile", "open_mouth",
    "blush", "simple_background", "white_background", "transparent_background",
    "upper_body", "portrait", "cowboy_shot", "full_body", "standing", "sitting",
    "outdoors", "indoors", "day", "night", "sky", "cloud", "water", "flower",
    "official_style", "official_art", "bad_id", "bad_pixiv_id", "tagme",
    "artist_name", "signature", "watermark", "comic", "4koma", "monochrome",
    "greyscale", "chibi", "virtual_youtuber", "genshin_impact", "honkai:_star_rail",
    "zenless_zone_zero", "honkai_impact_3rd", "vocaloid", "bang_dream!",
    "closed_eyes", "closed_mouth", "one_eye_closed", "wink", "looking_away",
    "looking_back", "parted_lips", "frown", "happy", "serious", "expressionless",
    "light_smile", "grin", "shadow", "sunlight", "blurry", "depth_of_field",
    "from_below", "from_above", "from_side", "profile", "dutch_angle",
    "english_text", "chinese_text", "japanese_text", "speech_bubble",
}


def _load_cache() -> dict:
    import json, os
    if not os.path.isfile(_CACHE_PATH):
        return {}
    try:
        with open(_CACHE_PATH, "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _save_cache(data: dict) -> None:
    import json
    try:
        with open(_CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


async def _fetch_safebooru_tags(char_tag: str) -> tuple[str, list[str]]:
    """从 Safebooru 查角色前 12 张作品的高频共识外貌 tag（>=40% 作品共现）。"""
    import httpx
    from collections import Counter

    tag = re.sub(r"\s+", "_", (char_tag or "").strip().lower())
    if not tag or not re.match(r"^[a-z0-9_():!\-\.]+$", tag):
        return "", []
    url = f"https://safebooru.org/index.php?page=dapi&s=post&q=index&json=1&tags={tag}&limit=12"
    try:
        async with httpx.AsyncClient(timeout=7, headers={"User-Agent": "Mozilla/5.0"}) as cli:
            r = await cli.get(url)
            if r.status_code != 200 or not r.text.strip():
                return "", []
            posts = r.json()
            if not isinstance(posts, list) or len(posts) < 2:
                return "", []
    except Exception as e:
        logger.debug("[charlookup] safebooru(%s) 失败: %s", tag, e)
        return "", []

    cnt = Counter()
    for p in posts:
        for t in str(p.get("tags") or "").split():
            tl = t.strip().lower()
            if not tl or tl in _BOORU_NOISE or tl == tag:
                continue
            if any(tl.startswith(pre) for pre in ("artist:", "copyright:", "character:", "meta:")):
                continue
            cnt[tl] += 1

    min_hits = max(2, int(len(posts) * 0.42))
    common = [t.replace("_", " ") for t, c in cnt.most_common(40) if c >= min_hits]
    # 过滤过于泛化的姿势/光线词，优先保留发色/瞳色/服饰/饰品特征
    return tag.replace("_", " "), common[:14]


async def lookup_online(char_name: str, base_info: dict | None = None) -> dict:
    """联网增强版角色查询：本地库 + Safebooru 真实高频外貌 tag + 必应/B站Wiki 外貌检索（7天缓存）。"""
    import time as _t
    info = dict(base_info) if base_info else lookup(char_name)
    name = (info.get("name") or char_name or "").strip()
    if not name:
        return info

    cache = _load_cache()
    now = _t.time()
    cached = cache.get(name)
    if isinstance(cached, dict) and (now - float(cached.get("_ts", 0))) < _CACHE_TTL:
        if cached.get("booru_tag") and not info.get("booru_tag"):
            info["booru_tag"] = cached["booru_tag"]
        if cached.get("booru_tags"):
            info["booru_tags"] = cached["booru_tags"]
        if cached.get("web_traits") and len(info.get("traits") or "") < 100:
            info["traits"] = cached["web_traits"]
        if cached.get("gender") in ("female", "male") and info.get("gender") == "unknown":
            info["gender"] = cached["gender"]
        if cached.get("work") and not info.get("work"):
            info["work"] = cached["work"]
            info["work_cn"] = cached.get("work_cn", "")
        return info

    updated_cache = {"_ts": now}

    # 1) 尝试 Safebooru 查标准角色外貌 tag（优先用人设卡自带的 danbooru_tag！）
    candidates = []
    if info.get("danbooru_tag"):
        candidates.append(info["danbooru_tag"])
    en = _to_romaji_hint(name)
    work = info.get("work") or ""
    if en and re.match(r"^[A-Za-z0-9 _\-\.]+$", en):
        if work:
            c1 = f"{en} ({work})"
            if c1 not in candidates:
                candidates.append(c1)
        if en not in candidates:
            candidates.append(en)
    for cand in candidates:
        btag, btags = await _fetch_safebooru_tags(cand)
        if btags:
            info["booru_tag"] = btag
            info["booru_tags"] = btags
            info["source"] = (info.get("source") or "") + "+safebooru"
            updated_cache["booru_tag"] = btag
            updated_cache["booru_tags"] = btags
            break

    # 2) 若缺少视觉外貌特征（无 Safebooru 标签且本地外貌不足 80 字）或性别未知，走联网核实
    has_vis = bool(info.get("booru_tags")) or (len(info.get("traits") or "") >= 80 and bool(_VISUAL_KW.search(info.get("traits") or "")))
    need_web = (not has_vis) or (info.get("gender") == "unknown")
    if need_web:
        try:
            from core import websearch
            q_work = info.get("work_cn") or ""
            hits = []
            if q_work in ("原神", "星穹铁道", "绝区零"):
                wcode = {"原神": "gi", "星穹铁道": "hsr", "绝区零": "zzz"}[q_work]
                hits = await websearch.bwiki_search(wcode, name, limit=3)
            if not hits:
                q = f'"{name}" {q_work} 发型 瞳色 服装'.strip()
                hits = await websearch.search(q, limit=4)
            # 严格过滤：只保留标题或摘要里确实包含目标角色名的结果，杜绝「绝（汉语文字）_百度百科」类噪音
            short_nm = name.split("·")[0].split("•")[0].strip()
            rel_hits = [h for h in (hits or []) if (name in (h.get("title","") + h.get("snippet","")) or (len(short_nm) >= 2 and short_nm in (h.get("title","") + h.get("snippet",""))))]
            if rel_hits:
                joined = " ".join(f"{h.get('title','')} {h.get('snippet','')}" for h in rel_hits)
                if info.get("gender") == "unknown":
                    f_n = len(_FEMALE_STRONG.findall(joined))
                    m_n = len(_MALE_STRONG.findall(joined))
                    if f_n > m_n:
                        info["gender"] = "female"
                        updated_cache["gender"] = "female"
                    elif m_n > f_n:
                        info["gender"] = "male"
                        updated_cache["gender"] = "male"
                vis = _extract_visual_traits(joined, max_chars=280)
                if vis:
                    if info.get("traits"):
                        info["traits"] = (info["traits"] + "；" + vis)[:360]
                    else:
                        info["traits"] = vis
                    info["source"] = (info.get("source") or "") + "+web"
                    updated_cache["web_traits"] = info["traits"]
        except Exception as e:
            logger.debug("[charlookup] 联网查询 %s 失败: %s", name, e)

    if len(updated_cache) > 1:
        cache[name] = updated_cache
        if len(cache) > 500:
            for old_k in list(cache.keys())[:100]:
                cache.pop(old_k, None)
        _save_cache(cache)

    return info


# ══════════════════════════════════════════════════
# 官方参考图下载与本地缓存（供 Gemini 3.1 Flash Image 高保真绘图）
# ══════════════════════════════════════════════════
_REF_DIR = "/opt/qq-roleplay-bot/data/char_refs"


def _normalize_ref_bytes(raw: bytes, max_side: int = 1024) -> bytes | None:
    """将参考图统一转为白底 RGB JPEG（<=1024px，避免透明底被模型误读为黑底，同时加速传输）。"""
    import io
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(raw))
        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[3])
            im = bg
        elif im.mode != "RGB":
            im = im.convert("RGB")
        w, h = im.size
        if max(w, h) > max_side:
            ratio = max_side / float(max(w, h))
            im = im.resize((max(1, int(w * ratio)), max(1, int(h * ratio))), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=88, optimize=True)
        out = buf.getvalue()
        return out if len(out) >= 4000 else None
    except Exception as e:
        logger.debug("[charlookup] 参考图处理失败: %s", e)
        return None


async def _find_safebooru_ref_url(char_tag: str) -> str:
    """库外或无官方立绘的角色，从 Safebooru 取一张单人全年龄清晰立绘/插画作参考。"""
    import httpx
    tag = re.sub(r"\s+", "_", (char_tag or "").strip().lower())
    if not tag or not re.match(r"^[a-z0-9_():!\-\.]+$", tag):
        return ""
    q = f"{tag}+solo+rating:general"
    url = f"https://safebooru.org/index.php?page=dapi&s=post&q=index&json=1&tags={q}&limit=6"
    try:
        async with httpx.AsyncClient(timeout=8, headers={"User-Agent": "Mozilla/5.0"}) as cli:
            r = await cli.get(url)
            if r.status_code != 200 or not r.text.strip():
                return ""
            posts = r.json()
            if not isinstance(posts, list):
                return ""
            for p in posts:
                tags = str(p.get("tags") or "").lower()
                if any(bad in tags for bad in ("comic", "4koma", "monochrome", "greyscale", "chibi", "sketch", "multiple_views")):
                    continue
                u = p.get("sample_url") or p.get("file_url") or ""
                if u.startswith("http"):
                    return u
    except Exception as e:
        logger.debug("[charlookup] safebooru ref 查询失败: %s", e)
    return ""


async def get_ref_image(info: dict) -> tuple[bytes, str] | None:
    """获取角色的参考图字节 (jpeg_bytes, 'image/jpeg')，带本地磁盘缓存。"""
    import hashlib, os, httpx
    if not info:
        return None
    name = (info.get("name") or "").strip()
    if not name:
        return None

    os.makedirs(_REF_DIR, exist_ok=True)
    key_hash = hashlib.sha1(name.encode("utf-8")).hexdigest()[:16]
    cache_file = os.path.join(_REF_DIR, f"{key_hash}.jpg")
    if os.path.isfile(cache_file) and os.path.getsize(cache_file) >= 4000:
        try:
            with open(cache_file, "rb") as f:
                return f.read(), "image/jpeg"
        except Exception:
            pass

    ref_url = (info.get("ref_url") or "").strip()
    if not ref_url:
        cand = info.get("booru_tag") or info.get("danbooru_tag") or ""
        if not cand:
            en = _to_romaji_hint(name)
            if en and re.match(r"^[A-Za-z0-9 _\-\.]+$", en):
                cand = f"{en} ({info['work']})" if info.get("work") else en
        if cand:
            ref_url = await _find_safebooru_ref_url(cand)

    if not ref_url:
        return None

    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as cli:
            r = await cli.get(ref_url)
            if r.status_code != 200 or len(r.content) < 4000:
                return None
            jpg = _normalize_ref_bytes(r.content, max_side=1024)
            if not jpg:
                return None
            with open(cache_file, "wb") as f:
                f.write(jpg)
            logger.info("[charlookup] 已缓存角色参考图: %s (%d KB)", name, len(jpg) // 1024)
            return jpg, "image/jpeg"
    except Exception as e:
        logger.debug("[charlookup] 下载参考图失败 %s: %s", name, e)
        return None
