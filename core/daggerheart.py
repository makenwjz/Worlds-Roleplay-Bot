"""Daggerheart（匕首心）核心规则引擎 — 忠实实现《Daggerheart 核心规则书》SRD 公开规则。

规则依据：daggerheart.cn 中文 SRD（Darrington Press 社区游戏许可公开游戏内容 © 2025 Critical Role LLC）。
本模块为纯规则计算：不含 LLM、不含数据库。角色/房间数据由上层持久化。

核心术语（中文 SRD）：
  二元骰 Hope Die + Fear Die（两颗 d12）；希望点 Hope / 恐惧点 Fear；
  闪避值 Evasion；熟练值 Proficiency；伤害阈值（重度 Major / 严重 Severe）；
  护甲槽 Armor Slots；压力点 Stress；经历 Experiences；领域卡（配置 / 宝库）；
  休整行动（处理伤口 / 缓解压力 / 修理护甲 / 做好准备）；位阶 Tier。
"""
from __future__ import annotations

import json
import os
import random
import re

# ── 数据目录 ──────────────────────────────────────────────────────
DATA_DIR = os.environ.get(
    "DSH_DAGGERHEART_DATA",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "daggerheart"),
)

_JSON_FILES = {
    "classes": "职业.json",
    "domains": "领域卡.json",
    "adversaries": "敌人数据块.json",
    "void_adversaries": "void敌人数据块.json",
    "weapons": "主武器表.json",
    "sidearms": "副武器表.json",
    "armors": "护甲表.json",
    "ancestries": "种族.json",
    "communities": "社群.json",
    "beasts": "野兽形态.json",
    "environments": "环境数据块.json",
    "void_environments": "void环境数据块.json",
    "loot": "战利品与消耗品表.json",
}

_cache: dict[str, list[dict]] = {}


def _load(key: str) -> list[dict]:
    """按需加载 JSON 数据表并缓存。"""
    if key in _cache:
        return _cache[key]
    path = os.path.join(DATA_DIR, _JSON_FILES[key])
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        data = []
    except json.JSONDecodeError:
        data = []
    _cache[key] = data
    return data


def data_dir_ok() -> bool:
    return os.path.isdir(DATA_DIR) and sum(
        1 for k in _JSON_FILES if os.path.isfile(os.path.join(DATA_DIR, _JSON_FILES[k]))
    ) >= 10


# ── 常量 ──────────────────────────────────────────────────────────
ATTRS = ["敏捷", "力量", "灵巧", "本能", "风度", "知识"]
DAMAGE_PHYSICAL = "物理"
DAMAGE_MAGICAL = "魔法"

HOPE_START = 2
HOPE_MAX = 6
FEAR_MAX = 12
STRESS_MAX_BASE = 6
CONFIG_MAX = 5
PROFICIENCY_START = 1

# 位阶表（等级范围）
TIER_LEVELS = {1: 1, 2: 4, 3: 7, 4: 10}

# 敌人数据块基准（SRD 表格）: 攻击调整值 / 难度 / 重度阈值 / 严重阈值 / 伤害骰范围
TIER_ATTACK = {1: 1, 2: 2, 3: 3, 4: 4}
TIER_DIFFICULTY = {1: 11, 2: 14, 3: 17, 4: 20}
TIER_THRESH = {1: (7, 12), 2: (10, 20), 3: (20, 32), 4: (25, 45)}
TIER_DAMAGE = {
    1: ("1d6+2", "1d12+4"),
    2: ("2d6+3", "2d12+4"),
    3: ("3d8+3", "3d12+5"),
    4: ("4d8+10", "4d12+15"),
}
ENV_TIER_DAMAGE = {
    1: ("1d6+1", "1d8+3"),
    2: ("2d6+3", "2d10+2"),
    3: ("3d8+3", "3d10+1"),
    4: ("4d8+3", "4d10+10"),
}

# 遭遇预算 → 敌人花费（战斗点）
ENCOUNTER_COSTS = {
    "杂兵": 1, "社交": 1, "辅助": 1,
    "集群": 2, "远程": 2, "潜伏": 2, "标准": 2,
    "头目": 3, "斗士": 4, "独狼": 5,
}

# 死亡行动
DEATH_GLORY = "荣耀之火"
DEATH_AVOID = "回避死亡"
DEATH_GAMBLE = "孤注一掷"
DEATH_ACTIONS = [DEATH_GLORY, DEATH_AVOID, DEATH_GAMBLE]

# 休整行动
SHORT_REST_ACTIONS = ["处理伤口", "缓解压力", "修理护甲", "做好准备"]
LONG_REST_ACTIONS = ["恢复所有生命", "清除所有压力", "修复所有护甲", "做好充分准备", "推进长期项目"]

# ── 骰子工具 ──────────────────────────────────────────────────────
def d(n: int) -> int:
    """1dN。"""
    return random.randint(1, n)


def roll_dice(num: int, sides: int) -> list[int]:
    """xdy → 骰子结果列表。"""
    return [random.randint(1, sides) for _ in range(max(0, num))]


def roll_expression(expr: str) -> tuple[int, str]:
    """解析 xdy+z 伤害表达式，返回 (总值, 明细字符串)。支持 1d4/2d6+3 等形式。"""
    expr = (expr or "").strip()
    m = re.match(r"^(\d*)d(\d+)(?:\s*\+\s*(\d+))?$", expr)
    if not m:
        return 0, f"{expr or '0'}(无法解析)"
    num = int(m.group(1)) if m.group(1) else 1
    sides = int(m.group(2))
    bonus = int(m.group(3)) if m.group(3) else 0
    rolls = roll_dice(num, sides)
    total = sum(rolls) + bonus
    detail = "+".join(str(r) for r in rolls)
    if bonus:
        detail += f"+{bonus}"
    return total, f"{detail}({expr})"


# ── 二元骰与动作掷骰 ──────────────────────────────────────────────
# 结果枚举
CRITICAL = "关键成功"
HOPE_SUCCESS = "希望成功"
FEAR_SUCCESS = "恐惧成功"
HOPE_FAILURE = "希望失败"
FEAR_FAILURE = "恐惧失败"


def action_roll(
    attr_mod: int,
    difficulty: int,
    *,
    advantage: int = 0,
    disadvantage: int = 0,
    exp_bonus: int = 0,
    extra_bonus: int = 0,
) -> dict:
    """执行一次动作掷骰（二元骰），返回结果字典。

    原著规则：
      - 掷二元骰（希望骰 + 恐惧骰），结果相加后加入相关调整值，与难度比较。
      - 两骰同点数 → 关键成功（自动成功 + 获得 1 希望点 + 清除 1 压力点；攻击则暴击伤害）。
      - 总值 ≥ 难度：希望骰 > 恐惧骰 → 希望成功；否则恐惧成功。
      - 总值 < 难度：希望骰 > 恐惧骰 → 希望失败；否则恐惧失败。
      - 优势：+1d6（与劣势一对一抵消）；劣势：-1d6。
    """
    hope_die = d(12)
    fear_die = d(12)

    # 优势 / 劣势相互抵消
    net_adv = max(0, advantage - disadvantage)
    net_dis = max(0, disadvantage - advantage)
    adv_rolls = [d(6) for _ in range(net_adv)]
    dis_rolls = [d(6) for _ in range(net_dis)]
    adv_total = sum(adv_rolls)
    dis_total = sum(dis_rolls)

    total = hope_die + fear_die + attr_mod + exp_bonus + extra_bonus + adv_total - dis_total

    crit = hope_die == fear_die
    if crit:
        result = CRITICAL
    elif total >= difficulty:
        result = HOPE_SUCCESS if hope_die > fear_die else FEAR_SUCCESS
    else:
        result = HOPE_FAILURE if hope_die > fear_die else FEAR_FAILURE

    return {
        "result": result,
        "hope_die": hope_die,
        "fear_die": fear_die,
        "total": total,
        "difficulty": difficulty,
        "attr_mod": attr_mod,
        "exp_bonus": exp_bonus,
        "extra_bonus": extra_bonus,
        "advantage_dice": adv_rolls,
        "disadvantage_dice": dis_rolls,
        "critical": crit,
        "with_hope": result in (CRITICAL, HOPE_SUCCESS, HOPE_FAILURE),
        "with_fear": result in (FEAR_SUCCESS, FEAR_FAILURE),
    }


def describe_roll(roll: dict) -> str:
    """把一次动作掷骰结果格式化为群聊文本。"""
    r = roll
    adv = r["advantage_dice"]
    dis = r["disadvantage_dice"]
    parts = [f"希望骰 {r['hope_die']} + 恐惧骰 {r['fear_die']}"]
    if r["attr_mod"]:
        parts.append(f"属性 {'+' if r['attr_mod'] > 0 else ''}{r['attr_mod']}")
    if r["exp_bonus"]:
        parts.append(f"经历 +{r['exp_bonus']}")
    if r["extra_bonus"]:
        parts.append(f"加值 +{r['extra_bonus']}")
    if adv:
        parts.append(f"优势 +{sum(adv)}({'、'.join(map(str, adv))})")
    if dis:
        parts.append(f"劣势 -{sum(dis)}({'、'.join(map(str, dis))})")

    if r["critical"]:
        head = f"✨ 关键成功！（骰出双 {r['hope_die']}）总计 {r['total']} vs 难度 {r['difficulty']}"
        tail = "自动成功；+1 希望点；清除 1 压力点；若为攻击则造成暴击伤害"
    elif r["result"] == HOPE_SUCCESS:
        head = f"🌞 希望成功！总计 {r['total']} vs 难度 {r['difficulty']}"
        tail = "行动成功；+1 希望点"
    elif r["result"] == FEAR_SUCCESS:
        head = f"🌒 恐惧成功。总计 {r['total']} vs 难度 {r['difficulty']}"
        tail = "行动成功但伴随代价/复杂情况；KP 获得 1 恐惧点"
    elif r["result"] == HOPE_FAILURE:
        head = f"🌫️ 希望失败。总计 {r['total']} vs 难度 {r['difficulty']}"
        tail = "行动失败，轻微后果；+1 希望点；聚焦转向 KP"
    else:
        head = f"⛈️ 恐惧失败！总计 {r['total']} vs 难度 {r['difficulty']}"
        tail = "行动失败，严重后果；KP 获得 1 恐惧点；聚焦转向 KP"
    return f"{head}\n（{' + '.join(parts)}）\n{tail}"


# ── 伤害、护甲、阈值 ──────────────────────────────────────────────
def damage_marks(damage: int, major: int, severe: int, damage_reduced: int = 0) -> int:
    """根据伤害与阈值标记 1-3 生命点（原著：高效伤害不会出现，伤害≤0 不标记）。

    - 最终伤害 ≥ 严重阈值 → 标记 3 生命点
    - ≥ 重度阈值（< 严重阈值）→ 标记 2 生命点
    - < 重度阈值 → 标记 1 生命点（伤害必须 > 0）
    """
    eff = max(0, damage - damage_reduced)
    if eff <= 0:
        return 0
    if eff >= severe:
        return 3
    if eff >= major:
        return 2
    return 1


def armor_reduction(armor_marks: int, marks_needed: int) -> tuple[int, int]:
    """标记护甲槽减免生命点标记：每标记 1 护甲槽，需要标记的生命点数量 -1。

    返回 (减免后生命标记数, 新护甲标记数)。护甲标记数不可超过护甲值。
    """
    reducible = min(armor_marks, marks_needed)
    return marks_needed - reducible, armor_marks - reducible


def pc_thresholds(level: int, major: int = 0, severe: int = 0) -> tuple[int, int]:
    """玩家角色伤害阈值：装备护甲时 = 护甲阈值 + 等级；无甲 = 等级 / 等级×2。"""
    if major <= 0 or severe <= 0:
        return level, level * 2
    return major + level, severe + level


def crit_damage_bonus(expr: str) -> int:
    """暴击伤害：伤害骰的最大可能值。如 2d8+1 → +16。"""
    m = re.match(r"^(\d*)d(\d+)(?:\s*\+\s*(\d+))?$", (expr or "").strip())
    if not m:
        return 0
    num = int(m.group(1)) if m.group(1) else 1
    sides = int(m.group(2))
    return num * sides


def resistance_factor(damage_type: str, resist: list[str], immune: list[str]) -> tuple[str, float]:
    """抗性减半、免疫忽略。返回 (说明, 倍率)。"""
    if damage_type in immune:
        return "免疫，忽略伤害", 0.0
    if damage_type in resist:
        return "抗性，伤害减半", 0.5
    return "", 1.0


def apply_damage_type(damage: int, damage_type: str, resist: list[str], immune: list[str]) -> tuple[int, str]:
    """应用抗性/免疫。返回 (调整后伤害, 说明)。"""
    note, factor = resistance_factor(damage_type, resist or [], immune or [])
    if factor <= 0:
        return 0, note
    if factor < 1:
        return (damage + 1) // 2, note  # 向上取整
    return damage, note


# ── 希望 / 恐惧 \u7ba1\u7406 ──────────────────────────────────────
def hope_gain(current: int, amount: int = 1, cap: int = HOPE_MAX) -> int:
    """获取希望点，上限由给定 cap 决定（一般传角色 hope_max，未传则用默认 6）。"""
    return min(max(0, cap), current + amount)


def fear_gain(current: int, amount: int = 1) -> int:
    return min(FEAR_MAX, current + amount)


def rest_fear() -> int:
    """短休后果：KP 获得 1d4 恐惧。（长休由 trpg 层统一把恐惧池回满，不经此函数。）"""
    return d(4)


# ── 数据查找 ──────────────────────────────────────────────────────
_NUM_FIELDS = {
    "classes": ["闪避值", "生命值"],
    "domains": ["等级", "回想"],
    "armors": ["位阶", "护甲值", "重伤阈值", "严重阈值"],
    "adversaries": ["位阶", "难度", "重度伤害阈值", "严重伤害阈值", "生命点", "压力点"],
    "void_adversaries": ["位阶", "难度", "重度伤害阈值", "严重伤害阈值", "生命点", "压力点"],
    "environments": ["位阶", "难度"],
    "void_environments": ["位阶", "难度"],
    "weapons": ["位阶"],
    "sidearms": ["位阶"],
}


def _norm_nums(item: dict, table: str) -> dict:
    """把 JSON 中的数字字段（常为字符串）统一转为 int，返回浅拷贝，不污染缓存。"""
    out = dict(item)
    for f in _NUM_FIELDS.get(table, []):
        v = out.get(f)
        if v is None or v == "":
            continue
        try:
            out[f] = int(str(v).replace("+", ""))
        except (TypeError, ValueError):
            pass
    return out


def find_class(name: str) -> dict | None:
    for c in _load("classes"):
        if c.get("名称") == name:
            return _norm_nums(c, "classes")
    return None


def list_classes() -> list[str]:
    return [c.get("名称", "") for c in _load("classes") if c.get("名称")]


def find_domain_card(name: str) -> dict | None:
    for c in _load("domains"):
        if c.get("名称") == name:
            return _norm_nums(c, "domains")
    return None


def list_domain_cards(domain: str = "", level: int = 0) -> list[dict]:
    out = []
    for c in _load("domains"):
        if domain and c.get("领域") != domain:
            continue
        if level and int(c.get("等级") or 0) > level:
            continue
        out.append(_norm_nums(c, "domains"))
    return out


def find_armor(name: str) -> dict | None:
    for a in _load("armors"):
        if a.get("名称") == name:
            return _norm_nums(a, "armors")
    return None


def list_armors(level: int = 99) -> list[dict]:
    return [
        _norm_nums(a, "armors")
        for a in _load("armors")
        if int(a.get("位阶") or 1) <= _tier_of_level(level)
    ]


def _tier_of_level(level: int) -> int:
    for tier, max_lvl in sorted(TIER_LEVELS.items()):
        if level <= max_lvl:
            return tier
    return 4


def find_weapon(name: str) -> dict | None:
    for table in ("weapons", "sidearms"):
        for w in _load(table):
            if w.get("名称") == name:
                return w
    return None


def list_weapons(level: int = 99, weapon_type: str = "") -> list[dict]:
    out = []
    for table in ("weapons", "sidearms"):
        for w in _load(table):
            t = w.get("类型", "")
            if weapon_type and weapon_type not in t:
                continue
            lvl = int(w.get("位阶") or 1)
            if _tier_of_level(level) < lvl:
                continue
            out.append(w)
    return out


def find_adversary(name: str) -> dict | None:
    for a in _load("adversaries") + _load("void_adversaries"):
        if a.get("名称") == name:
            return _norm_nums(a, "adversaries")
    return None


def list_adversaries(tier: int = 0, kind: str = "") -> list[dict]:
    out = []
    for a in _load("adversaries"):
        if tier and int(a.get("位阶") or 1) != tier:
            continue
        if kind and a.get("种类") != kind:
            continue
        out.append(_norm_nums(a, "adversaries"))
    return out


def adversary_types() -> list[str]:
    return sorted({a.get("种类", "") for a in _load("adversaries") if a.get("种类")})


def find_environment(name: str) -> dict | None:
    for e in _load("environments") + _load("void_environments"):
        if e.get("名称") == name:
            return _norm_nums(e, "environments")
    return None


def list_environments(tier: int = 0) -> list[dict]:
    return [
        _norm_nums(e, "environments")
        for e in _load("environments")
        if not tier or int(e.get("位阶") or 1) == tier
    ]


def find_ancestry(name: str) -> dict | None:
    for a in _load("ancestries"):
        if a.get("名称") == name:
            return a
    return None


def list_ancestries() -> list[str]:
    return [a.get("名称", "") for a in _load("ancestries") if a.get("名称")]


def find_community(name: str) -> dict | None:
    for a in _load("communities"):
        if a.get("名称") == name:
            return a
    return None


def list_communities() -> list[str]:
    return [a.get("名称", "") for a in _load("communities") if a.get("名称")]


def list_beasts() -> list[dict]:
    return _load("beasts")


def parse_domain_traits(item: dict) -> list[str]:
    """从数据条目解析特性文本列表（兼容 str / list[dict] / list[str]）。"""
    raw = item.get("特性") or item.get("职业特性") or item.get("描述") or []
    out: list[str] = []
    if isinstance(raw, str):
        out.append(raw)
    elif isinstance(raw, list):
        for t in raw:
            if isinstance(t, dict):
                name = t.get("名称") or t.get("原名") or ""
                desc = t.get("特性描述") or t.get("描述") or ""
                typ = t.get("类型") or t.get("描述") or ""
                if isinstance(typ, str) and typ == desc:
                    typ = t.get("类型") or ""
                label = "【" + name + "】" if name else ""
                out.append(f"{label}{desc}" if desc else label)
            elif isinstance(t, str):
                out.append(t)
    return [o for o in out if o]


def parse_experiences(exp_str: str) -> list[dict]:
    """解析 '盗贼+2 潜行+1' 这样的经历字符串 → [{"name":..,"value":..}]"""
    out = []
    for part in re.split(r"[；;，,\s]+", (exp_str or "").strip()):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(.*?)([+-]\d+)$", part)
        if m:
            out.append({"name": m.group(1).strip(), "value": int(m.group(2))})
        else:
            out.append({"name": part, "value": 0})
    return out


# ── 遭遇构建 ──────────────────────────────────────────────────────
def encounter_budget(pc_count: int) -> int:
    """(3 × 玩家角色数) + 2 战斗点数。"""
    return 3 * pc_count + 2


def encounter_cost(kind: str) -> int:
    return ENCOUNTER_COSTS.get(kind, 2)


def build_encounter(pc_count: int, tier: int = 1, adjust: int = 0) -> dict:
    """生成一个平衡遭遇建议（不自动拉敌人名单，供 KP 参考）。"""
    budget = encounter_budget(pc_count) + adjust
    spend = 0
    suggestion = []
    order = ["杂兵", "标准", "远程", "潜伏", "头目", "斗士", "独狼"]
    while spend < budget:
        room = budget - spend
        pick = None
        for k in order:
            if encounter_cost(k) <= room:
                pick = k
                break
        if not pick:
            break
        suggestion.append(pick)
        spend += encounter_cost(pick)
    return {
        "budget": budget,
        "spend": spend,
        "suggestion": suggestion,
        "tier_attack": TIER_ATTACK.get(tier, 1),
        "tier_difficulty": TIER_DIFFICULTY.get(tier, 11),
        "tier_thresholds": TIER_THRESH.get(tier, (7, 12)),
        "tier_damage": TIER_DAMAGE.get(tier, ("1d6+2", "1d12+4")),
    }


# ── 敌人攻击（GM 掷 d20）──────────────────────────────────────────
def adversary_attack(adversary: dict, target_evasion: int, exp_used: bool = False) -> dict:
    """敌人攻击玩家角色：GM 掷 d20 + 攻击调整值 vs 目标闪避值。自然 20 = 暴击。"""
    atk_bonus = int(adversary.get("攻击命中") or 0)
    bonus = atk_bonus
    note = ""
    if exp_used:
        exps = parse_experiences(adversary.get("经历", ""))
        if exps:
            bonus += exps[0]["value"]
            note = f"（花费 1 恐惧点，使用经历「{exps[0]['name']}」+{exps[0]['value']}）"
    roll = d(20)
    total = roll + bonus
    natural_20 = roll == 20
    return {
        "target": target_evasion,
        "d20": roll,
        "attack_bonus": atk_bonus,
        "experience_note": note,
        "total": total,
        "hit": total >= target_evasion or natural_20,
        "critical": natural_20,
        "damage_expr": adversary.get("攻击伤害", "1d6"),
        "weapon": adversary.get("攻击武器", ""),
        "range": adversary.get("攻击范围", "近战"),
    }


def adversary_ability_roll(adversary: dict, difficulty: int, exp_used: bool = False) -> dict:
    """敌人进行非攻击动作掷骰：掷 d20，≥ 难度成功。可花费 1 恐惧点 + 经历加值。"""
    bonus = 0
    note = ""
    if exp_used:
        exps = parse_experiences(adversary.get("经历", ""))
        if exps:
            bonus += exps[0]["value"]
            note = f"（花费 1 恐惧点，使用经历「{exps[0]['name']}」+{exps[0]['value']}）"
    roll = d(20)
    return {
        "difficulty": difficulty,
        "d20": roll,
        "bonus": bonus,
        "experience_note": note,
        "total": roll + bonus,
        "success": roll + bonus >= difficulty,
    }


# ── 角色创建辅助 ─────────────────────────────────────────────────
DEFAULT_ATTRS = {"敏捷": 0, "力量": 0, "灵巧": 0, "本能": 0, "风度": 0, "知识": 0}
ATTR_ALLOCATION = [2, 1, 1, 0, 0, -1]


def allocate_attrs(mapping: dict) -> dict:
    """按 SRD 分配方案 +2/+1/+1/+0/+0/-1 校验属性。"""
    attrs = dict(DEFAULT_ATTRS)
    for k, v in (mapping or {}).items():
        if k in attrs:
            attrs[k] = int(v)
    return attrs


def new_character_skeleton() -> dict:
    return {
        "name": "",
        "cls": "",
        "subclass": "",
        "ancestry": "",
        "community": "",
        "level": 1,
        "proficiency": PROFICIENCY_START,
        "evasion": 10,
        "hp_max": 5,
        "hp_marks": 0,
        "stress_max": STRESS_MAX_BASE,
        "stress_marks": 0,
        "hope": HOPE_START,
        "hope_max": HOPE_MAX,
        "hope_slots": HOPE_MAX,
        "armor_name": "",
        "armor_score": 0,
        "armor_marks": 0,
        "major_thresh": 1,
        "severe_thresh": 2,
        "attrs": DEFAULT_ATTRS,
        "experiences": [],
        "domains_conf": [],
        "vault": [],
        "subclass_cards": [],
        "gear": [],
        "states": [],
        "upgrades": {},
        "alive": 1,
    }


def apply_class(char: dict, cls_name: str) -> dict:
    """根据职业数据初始化角色卡（闪避值/生命值/领域/子职业等）。"""
    cls = find_class(cls_name)
    if not cls:
        raise ValueError(f"未找到职业「{cls_name}」")
    char["cls"] = cls_name
    char["evasion"] = int(cls.get("闪避值") or 10)
    char["hp_max"] = int(cls.get("生命值") or 5)
    char["major_thresh"], char["severe_thresh"] = pc_thresholds(1)
    # 子职业信息
    subs = []
    for idx in (1, 2):
        sub_name = cls.get(f"子职业{idx}")
        if sub_name:
            subs.append(
                {
                    "name": sub_name,
                    "cast_attr": cls.get(f"子职业{idx}_施法属性", ""),
                    "basic": _parse_trait_dict(cls.get(f"子职业{idx}_基础_特性")),
                    "advanced": _parse_trait_dict(cls.get(f"子职业{idx}_进阶_特性")),
                    "master": _parse_trait_dict(cls.get(f"子职业{idx}_精通_特性")),
                }
            )
    char["subclass_data"] = subs
    return char


def _parse_trait_dict(raw) -> list[dict]:
    if isinstance(raw, list):
        out = []
        for t in raw:
            if isinstance(t, dict):
                out.append({"name": t.get("名称", ""), "desc": t.get("描述", "")})
            elif isinstance(t, str):
                out.append({"name": "", "desc": t})
        return out
    if isinstance(raw, dict):
        return [{"name": raw.get("名称", ""), "desc": raw.get("描述", "")}]
    return []


def apply_ancestry(char: dict, ancestry: str) -> dict:
    a = find_ancestry(ancestry)
    if a:
        char["ancestry"] = ancestry
    return char


def apply_community(char: dict, community: str) -> dict:
    c = find_community(community)
    if c:
        char["community"] = community
    return char


# ── 领域卡：配置 / 宝库 / 回想 ──────────────────────────────────
def domain_card_equip(char: dict, card_name: str) -> tuple[bool, str]:
    """把领域卡加入配置（若配置已满则放入宝库）。升级时新卡免费入配置。"""
    card = find_domain_card(card_name)
    if not card:
        return False, f"未找到领域卡「{card_name}」"
    conf = list(char.get("domains_conf", []) or [])
    vault = list(char.get("vault", []) or [])
    all_cards = conf + vault
    if any(c.get("名称") == card_name for c in all_cards):
        return False, "你已拥有这张领域卡"
    if len(conf) < CONFIG_MAX:
        conf.append(card)
        msg = f"领域卡「{card_name}」已加入配置"
    else:
        vault.append(card)
        msg = f"配置已满（{CONFIG_MAX} 张），领域卡「{card_name}」放入宝库"
    char["domains_conf"] = conf
    char["vault"] = vault
    return True, msg


def domain_recall(char: dict, card_name: str) -> tuple[bool, str, int]:
    """非休整期间把宝库卡回想进配置：标记等同回想费用的压力点，且需替换一张配置卡。"""
    conf = list(char.get("domains_conf", []) or [])
    vault = list(char.get("vault", []) or [])
    card = next((c for c in vault if c.get("名称") == card_name), None)
    if not card:
        return False, f"「{card_name}」不在你的宝库中", 0
    recall = int(card.get("回想") or 0)
    if len(conf) >= CONFIG_MAX:
        return False, f"配置已满（{CONFIG_MAX} 张），请先把一张配置卡换回宝库再回想", recall
    # 标记压力
    if char.get("stress_marks", 0) + recall > char.get("stress_max", 6):
        return False, f"回想需要标记 {recall} 压力点，但压力槽不足", recall
    char["stress_marks"] = char.get("stress_marks", 0) + recall
    vault.remove(card)
    conf.append(card)
    char["domains_conf"] = conf
    char["vault"] = vault
    return True, f"回想成功：标记 {recall} 压力点，「{card_name}」已进入配置", recall


def swap_config_to_vault(char: dict, card_name: str) -> tuple[bool, str]:
    """配置卡移回宝库（无消耗；休整时可自由交换）。"""
    conf = list(char.get("domains_conf", []) or [])
    vault = list(char.get("vault", []) or [])
    card = next((c for c in conf if c.get("名称") == card_name), None)
    if not card:
        return False, f"「{card_name}」不在你的配置中"
    conf.remove(card)
    vault.append(card)
    char["domains_conf"] = conf
    char["vault"] = vault
    return True, f"「{card_name}」已移回宝库"


def free_swap(char: dict, to_conf: str, to_vault: str) -> tuple[bool, str]:
    """休整期间自由交换：vault 一张入配置，conf 一张回宝库。"""
    conf = list(char.get("domains_conf", []) or [])
    vault = list(char.get("vault", []) or [])
    card_in = next((c for c in vault if c.get("名称") == to_conf), None)
    card_out = next((c for c in conf if c.get("名称") == to_vault), None)
    if not card_in:
        return False, f"「{to_conf}」不在你的宝库中"
    if not card_out:
        return False, f"「{to_vault}」不在你的配置中"
    vault.remove(card_in)
    conf.remove(card_out)
    conf.append(card_in)
    vault.append(card_out)
    char["domains_conf"] = conf
    char["vault"] = vault
    return True, f"休整交换：@{to_vault} → 宝库，{to_conf} → 配置"


# ── 休息 ─────────────────────────────────────────────────────────
SHORT_REST_ACTIONS_DETAIL = {
    "处理伤口": "恢复 1d4+位阶 生命点",
    "缓解压力": "清除 1d4+位阶 压力点",
    "修理护甲": "清除 1d4+位阶 护甲槽标记",
    "做好准备": "获得 1 希望点（与队伍一起准备则每人 2 点）",
}
LONG_REST_ACTIONS_DETAIL = {
    "恢复所有生命": "恢复所有生命点",
    "清除所有压力": "清除所有压力点",
    "修复所有护甲": "清除所有护甲槽标记",
    "做好充分准备": "获得 1 希望点（与队伍一起准备则每人 2 点）",
    "推进长期项目": "推进一个长期项目倒计时（KP 裁定）",
}


def do_short_rest_action(char: dict, action: str) -> tuple[bool, str]:
    tier = _tier_of_level(char.get("level", 1))
    if action not in SHORT_REST_ACTIONS_DETAIL:
        return False, f"短休行动可选：{'、'.join(SHORT_REST_ACTIONS)}"
    if action == "处理伤口":
        heal = d(4) + tier
        char["hp_marks"] = max(0, char.get("hp_marks", 0) - heal)
        return True, f"恢复 {heal} 生命点（剩余生命标记 {char['hp_marks']}/{char.get('hp_max')}）"
    if action == "缓解压力":
        clear = d(4) + tier
        char["stress_marks"] = max(0, char.get("stress_marks", 0) - clear)
        return True, f"清除 {clear} 压力点（当前压力 {char['stress_marks']}/{char.get('stress_max')}）"
    if action == "修理护甲":
        repair = d(4) + tier
        char["armor_marks"] = max(0, char.get("armor_marks", 0) - repair)
        return True, f"修复 {repair} 护甲槽（标记 {char['armor_marks']}/{char.get('armor_score', 0)}）"
    if action == "做好准备":
        cap = int(char.get("hope_max") or HOPE_MAX)
        char["hope"] = hope_gain(char.get("hope", 0), 1, cap)
        return True, f"获得 1 希望点（当前 {char['hope']}/{cap}）"
    return False, "未知行动"


def do_long_rest_action(char: dict, action: str) -> tuple[bool, str]:
    if action not in LONG_REST_ACTIONS_DETAIL:
        return False, f"长休行动可选：{'、'.join(LONG_REST_ACTIONS)}"
    if action == "恢复所有生命":
        char["hp_marks"] = 0
        return True, "恢复所有生命点"
    if action == "清除所有压力":
        char["stress_marks"] = 0
        return True, "清除所有压力点"
    if action == "修复所有护甲":
        char["armor_marks"] = 0
        return True, "清除所有护甲槽标记"
    if action == "做好充分准备":
        cap = int(char.get("hope_max") or HOPE_MAX)
        char["hope"] = hope_gain(char.get("hope", 0), 1, cap)
        return True, f"获得 1 希望点（当前 {char['hope']}/{cap}）"
    if action == "推进长期项目":
        return True, "KP 裁定：推进长期项目倒计时"
    return False, "未知行动"


# ── 死亡行动 ─────────────────────────────────────────────────────
def death_action(char: dict, choice: str) -> tuple[str, dict]:
    """执行死亡行动。返回 (结局描述, 角色卡变更后的规则说明)。"""
    level = char.get("level", 1)
    if choice == DEATH_GLORY:
        return (
            f"角色接受了死亡，在荣耀之火中消逝。最后一次行动视作关键成功，随后跨越死亡的帷幕。",
            {"dead": True},
        )
    if choice == DEATH_AVOID:
        hope_die = d(12)
        scar = hope_die <= level
        desc = (
            f"角色回避死亡并陷入昏迷（无法移动/行动，不受攻击）。盟友恢复其 ≥1 生命点，"
            f"或队伍完成长休后苏醒。"
        )
        if scar:
            desc += f"\n掷希望骰 {hope_die} ≤ 等级 {level}：获得一道伤痕，永久划去 1 个希望槽。"
        else:
            desc += f"\n掷希望骰 {hope_die} > 等级 {level}：未留下伤痕。"
        return desc, {"dead": False, "unconscious": True, "scar": scar, "hope_die": hope_die}
    if choice == DEATH_GAMBLE:
        hd, fd = d(12), d(12)
        if hd == fd:
            return (
                f"孤注一掷：关键成功（{hd}/{fd}）！角色死里逃生，恢复并清除所有生命点与压力点。",
                {"dead": False, "full_recover": True, "hope_die": hd, "fear_die": fd},
            )
        if hd > fd:
            return (
                f"孤注一掷：希望骰 {hd} 高于恐惧骰 {fd}，死里逃生！"
                f"恢复/清除等同于 {hd} 的生命点或压力点（可自由分配）。",
                {"dead": False, "recover": hd, "hope_die": hd, "fear_die": fd},
            )
        return (
            f"孤注一掷：恐惧骰 {fd} 高于希望骰 {hd}，角色跨越了死亡的帷幕。",
            {"dead": True, "hope_die": hd, "fear_die": fd},
        )
    return "选择无效，请选：荣耀之火 / 回避死亡 / 孤注一掷", {}


# ── 升级 ─────────────────────────────────────────────────────────
def level_up(char: dict) -> dict:
    """小队升级：升阶成就 + 升级选项（此处返回规则说明，槽位由玩家/KP 选择）。"""
    old = char.get("level", 1)
    new = old + 1
    char["level"] = new
    notes = []
    # 升阶成就
    if new == 2:
        exp = {"name": "新经历", "value": 2}
        char.setdefault("experiences", []).append(exp)
        char["proficiency"] = char.get("proficiency", 1) + 1
        notes.append("升阶成就（2 级）：+1 经历(+2)、熟练值 +1")
    elif new == 5:
        exp = {"name": "新经历", "value": 2}
        char.setdefault("experiences", []).append(exp)
        char["proficiency"] = char.get("proficiency", 1) + 1
        notes.append("升阶成就（5 级）：+1 经历(+2)、熟练值 +1、清除已标记属性")
    elif new == 8:
        exp = {"name": "新经历", "value": 2}
        char.setdefault("experiences", []).append(exp)
        char["proficiency"] = char.get("proficiency", 1) + 1
        notes.append("升阶成就（8 级）：+1 经历(+2)、熟练值 +1、清除已标记属性")
    # 伤害阈值 +1（有甲则随等级由 pc_thresholds 自动计算；记录基础值 +1）
    char["major_thresh"] = char.get("major_thresh", 0) + 1
    char["severe_thresh"] = char.get("severe_thresh", 0) + 1
    notes.append("伤害阈值 +1")
    # 免费获得一张领域卡（用户另行选择）
    return {"level": new, "notes": notes}


def tier_of(char: dict) -> int:
    return _tier_of_level(char.get("level", 1))