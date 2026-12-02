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
           "traits": "", "source": ""}
    if not name:
        return out

    # ① personas 表：拿所属库 → 推断作品
    con = _connect("bot.db")
    if con:
        try:
            # 精确匹配，再退到模糊
            row = con.execute(
                "select name, library, gender from personas where name=? limit 1",
                (name,)).fetchone()
            if not row:
                row = con.execute(
                    "select name, library, gender from personas where name like ? limit 1",
                    ("%" + name + "%",)).fetchone()
            if row:
                full_name, library, gender = row[0], (row[1] or ""), (row[2] or "")
                lib = library.split("·")[0] if "·" in library else library
                if lib in WORK_BY_LIBRARY:
                    out["work"] = WORK_BY_LIBRARY[lib]
                    out["work_cn"] = lib
                if gender and gender.lower() in ("female", "male"):
                    out["gender"] = gender.lower()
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
                        # 抽第一段有实质内容的文字当特征
                        clean = re.sub(r"[「」\n【】]", " ", text)
                        clean = re.sub(r"\s+", " ", clean).strip()
                        if len(clean) > 30:
                            out["traits"] = clean[:300]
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
    if info.get("work_cn"):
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
    if info.get("traits"):
        lines.append("官方描述（可从中提取外貌、服饰、性格特征）：")
        lines.append("  " + info["traits"][:250])
    return "\n".join(lines)


def _to_romaji_hint(cn_name: str) -> str:
    """给 LLM 一个提示：中文名要转成罗马音。实际转换由 LLM 完成。"""
    # 常见角色直接给映射，避免 LLM 转错
    HINTS = {
        "菲欧妮·蕾法爱菈": "fione lephaela", "菲欧妮": "fione lephaela",
    "赛维里安·洛威尔": "severian lowell", "赛维里安": "severian lowell",
    "塞维里安": "severian lowell",
    "蕾米埃尔·丹": "remiel dan", "克拉蕾": "clara", "洛克茜": "roxy",
    "希格莉德": "sigrid", "维琳娜": "velina", "挽昼": "wanzhou",
    "叶瞬光": "ye shunguang", "安比·德玛拉": "anby demara",
        "雅": "miyabi", "朱鸢": "zhu yuan", "可琳·威克斯": "corin wickes",
        "芙宁娜": "furina", "钟离": "zhongli", "胡桃": "hu tao",
        "雷电将军": "raiden shogun", "纳西妲": "nahida",
        "流萤": "firefly", "黄泉": "acheron", "银狼": "silver wolf",
        "三月七": "march 7th", "丹恒": "dan heng",
    }
    return HINTS.get(cn_name, cn_name)
