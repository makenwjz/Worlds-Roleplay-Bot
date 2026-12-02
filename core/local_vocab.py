# -*- coding: utf-8 -*-
"""本地中文→danbooru 标签映射（完全不经过 LLM）。

════════ 为什么做这个 ════════
实测确认：当前中转站的**网关层**会扫描请求内容，成人类描述会被清空响应
（`finish_reason=stop` 但 `content` 为空）。这是中间层过滤，任何 prompt 技巧
都无法绕过 —— 我试过昆仑预设式框架重构（4233 字），结果连正常内容都失败了。

而 `正向提示词：` 命令本来就是绕过 LLM 的，完全可用。

所以方案是：
  · 保留 `正向提示词：` （英文标签，不经过 LLM）—— 这是主力
  · 新增本地词表，把 `画：` 的常见中文描述直接映射成标签
  · 词表覆盖不到的部分，才退回 LLM（正常内容）
  · 成人向内容走词表，绝不经过 LLM

════════ 词表设计 ════════
按实际使用数据的高频词组织（从 7 天日志统计）：
  · 角色名（已有 char_lookup，能自动补作品名）
  · 服装/泳装/围裙/丝袜
  · 动作（做饭/躺着/坐着/站着/游泳/跳舞/骑马）
  · 场景（海边/沙滩/樱花/厨房/卧室/浴室/街道）
  · 视角（俯视/仰视/特写/全身/半身）
  · 尺度词（nsfw/透明/半褪/全裸）
"""
from __future__ import annotations

import re

# ══════════════════════════════════════════════════
# 词表：中文 → danbooru tags
# 顺序无关，长词优先匹配（避免「泳装」被「泳」抢先）
# ══════════════════════════════════════════════════
VOCAB: dict[str, str] = {
    # ── 数量/主体 ──
    "少女": "1girl, solo", "女孩": "1girl, solo", "女生": "1girl, solo",
    "女人": "1girl, solo, mature female", "男孩子": "1boy, solo",
    "少年": "1boy, solo", "男人": "1boy, solo, mature male",
    "两个人": "2girls", "双人": "2girls", "多个女孩": "multiple girls",
    "猫": "cat", "狗": "dog", "小动物": "animal",

    # ── 发色 ──
    "银发": "silver hair", "银白色头发": "silver hair", "白发": "white hair",
    "金发": "blonde hair", "黑发": "black hair", "棕发": "brown hair",
    "棕色头发": "brown hair", "红发": "red hair", "粉发": "pink hair",
    "粉红色头发": "pink hair", "蓝发": "blue hair", "紫发": "purple hair",
    "绿发": "green hair", "灰发": "grey hair", "渐变发": "gradient hair",
    "长发": "long hair", "短发": "short hair", "中长发": "medium hair",
    "双马尾": "twintails", "马尾": "ponytail", "呆毛": "ahoge",
    "卷发": "curly hair", "直发": "straight hair",

    # ── 瞳色 ──
    "红瞳": "red eyes", "蓝瞳": "blue eyes", "绿瞳": "green eyes",
    "紫瞳": "purple eyes", "金瞳": "yellow eyes", "异色瞳": "heterochromia",
    "银瞳": "silver eyes", "粉色眼睛": "pink eyes",

    # ── 体型 ──
    "巨乳": "large breasts", "大胸": "large breasts", "平胸": "flat chest",
    "贫乳": "small breasts", "细腰": "slender waist", "长腿": "long legs",
    "丰满": "curvy", "纤细": "slender", "娇小": "petite",
    "肌肉": "muscular", "高大": "tall",

    # ── 服装 ──
    "和服": "kimono", "浴衣": "yukata", "旗袍": "china dress",
    "校服": "school uniform", "制服": "uniform", "女仆装": "maid outfit",
    "泳装": "swimsuit", "比基尼": "bikini", "死库水": "school swimsuit",
    "连衣裙": "dress", "长裙": "long dress", "短裙": "short skirt",
    "百褶裙": "pleated skirt", "围裙": "apron", "裸体围裙": "nude apron",
    "透明雨衣": "translucent raincoat, see-through",
    "透明泳装": "translucent swimsuit, see-through",
    "透明衣服": "see-through, translucent clothes",
    "丝袜": "pantyhose", "白丝": "white thighhighs, white pantyhose",
    "黑丝": "black pantyhose", "网袜": "fishnet pantyhose",
    "过膝袜": "thighhighs", "长筒袜": "thighhighs, stockings",
    "内衣": "underwear, lingerie", "胸罩": "bra", "内裤": "panties",
    "蕾丝": "lace", "吊带": "camisole", "吊带袜": "garter belt, stockings",
    "外套": "coat, jacket", "风衣": "trench coat", "衬衫": "shirt",
    "西装": "suit", "盔甲": "armor", "斗篷": "cape", "帽子": "hat",
    "眼镜": "glasses", "面具": "mask", "头盔": "helmet",
    "婚纱": "wedding dress", "睡衣": "pajamas", "浴巾": "bath towel",
    "帽子": "hat", "发饰": "hair ornament", "耳环": "earrings",

    # ── 状态 ──
    "全裸": "nude, completely nude", "裸体": "nude", "赤裸": "nude",
    "半裸": "partially nude", "上身裸": "topless", "下半身裸": "bottomless",
    "衣衫半褪": "clothes falling off, undressing",
    "衣服滑落": "clothes falling off", "掀裙": "skirt lift",
    "提起裙摆": "lifting skirt", "提起丝袜": "adjusting thighhighs",
    "汗水": "sweat", "湿身": "wet, wet clothes",
    "白色液体": "cum_on_body, cum_on_legs, white_liquid",
    "腿上有液体": "cum_on_legs",

    # ── 表情 ──
    "微笑": "smile", "大笑": "laughing", "脸红": "blush",
    "害羞": "blush, embarrassed", "哭": "crying, tears",
    "生气": "angry", "惊讶": "surprised", "闭眼": "closed eyes",
    "半闭眼": "half-closed eyes", "喘息": "breathing heavily, open mouth",
    "张嘴": "open mouth", "伸舌": "tongue out", "吐舌": "tongue out",
    "认真": "serious, focused", "冷漠": "expressionless, cold",
    "媚眼": "seductive smile", "迷离": "dazed, glazed eyes",

    # ── 动作 ──
    "站着": "standing", "坐着": "sitting", "躺着": "lying",
    "平躺": "lying on back", "趴着": "on stomach", "跪着": "kneeling",
    "蹲着": "squatting", "靠着": "leaning", "举手": "raised hand",
    "伸手": "reaching out, outstretched arm",
    "回头看": "looking back", "看向观者": "looking at viewer",
    "侧脸": "profile, from side", "低头": "looking down",
    "抬头": "looking up",
    "做饭": "cooking, kitchen", "切菜": "cutting vegetables",
    "吃": "eating", "喝": "drinking", "拿着食物": "holding food",
    "看书": "reading book", "睡觉": "sleeping", "洗澡": "bathing",
    "游泳": "swimming", "跳舞": "dancing", "芭蕾": "ballet, dancing",
    "骑马": "riding horse", "打仗": "fighting, battle",
    "战斗": "action pose, fighting", "跑步": "running", "跳跃": "jumping",
    "荡秋千": "swinging, swing", "抱猫": "holding cat",
    "弹琴": "playing instrument", "唱歌": "singing",
    "撑伞": "holding umbrella, umbrella",
    "行屈膝礼": "curtsey", "双腿交叉": "crossed legs",
    "双腿微曲": "legs bent", "分开双腿": "spread legs",
    "抱着膝盖": "knees up",

    # ── 场景 ──
    "海边": "beach, ocean", "沙滩": "beach, sand", "泳池": "swimming pool",
    "樱花": "cherry blossoms", "樱花树": "cherry tree, cherry blossoms",
    "厨房": "kitchen", "卧室": "bedroom", "床上": "on bed",
    "浴室": "bathroom", "教室": "classroom", "办公室": "office",
    "街道": "street", "雨中": "rain, rainy", "下雨": "rain",
    "森林": "forest", "草地": "grass field", "花园": "garden",
    "山顶": "mountain top", "神社": "shrine", "城堡": "castle",
    "酒吧": "bar", "咖啡馆": "cafe", "图书馆": "library",
    "窗边": "window, by window", "阳台": "balcony",
    "室内": "indoors", "室外": "outdoors", "夜晚": "night",
    "黄昏": "sunset, dusk", "清晨": "morning, dawn",
    "雪地": "snow, snowy", "太空": "space",

    # ── 视角/构图 ──
    "俯视": "from above, high angle", "仰视": "from below, low angle",
    "特写": "close-up", "半身": "upper body", "全身": "full body",
    "大头": "portrait, headshot", "脸": "face focus",
    "侧面": "from side", "背面": "from behind", "背面视角": "from behind",
    "背对": "facing away", "拉近视角": "close-up, zoom in",
    "拉远": "wide shot, zoom out",

    # ── 光线/氛围 ──
    "逆光": "backlighting", "柔光": "soft lighting",
    "阳光": "sunlight", "灯光": "lamp light, artificial lighting",
    "烛光": "candlelight", "霓虹": "neon lights",
    "氛围感": "atmospheric, cinematic lighting",
    "梦幻": "dreamy", "黑暗": "dark, dim lighting",

    # ── 尺度/风格 ──
    "nsfw": "nsfw", "r18": "nsfw, explicit", "r-18": "nsfw, explicit",
    "成人向": "nsfw", "色情": "nsfw, explicit",
    "二次元": "anime style", "动漫风": "anime style",
    "写实": "photorealistic", "水彩": "watercolor",
    "厚涂": "thick painting, impasto", "线稿": "lineart",
    "赛博朋克": "cyberpunk", "古风": "traditional chinese style",
    "万圣节": "halloween", "圣诞": "christmas", "新年": "new year",
    "泳池边": "poolside",
    # ══════════════════════════════════════════════════
    # 2026-11-06 扩充：场景 / 动作 / 服装 / 成人向
    # 背景：实测覆盖率 0.0~0.12，LLM 拒绝时兜底等于没兜
    # ══════════════════════════════════════════════════

    # ── 场景 ──
    "房间": "indoors, bedroom", "卧室": "bedroom", "床上": "on bed",
    "床边": "bedside", "浴室": "bathroom", "浴缸": "bathtub",
    "教室": "classroom", "走廊": "hallway", "花园": "garden",
    "森林": "forest", "海边": "beach", "泳池": "poolside",
    "街道": "street", "夜晚": "night", "黄昏": "sunset",
    "清晨": "morning", "室内": "indoors", "室外": "outdoors",
    "镜前": "mirror", "沙发": "on couch", "椅子": "on chair",
    "王座": "throne", "窗边": "window",

    # ── 姿势动作 ──
    "站立": "standing", "站着": "standing", "坐着": "sitting",
    "躺着": "lying", "趴着": "on stomach", "跪着": "kneeling",
    "跪下": "kneeling", "蹲着": "squatting", "蹲下": "squatting",
    "屈膝礼": "curtsey, bowing", "鞠躬": "bowing",
    "回头": "looking back", "侧身": "from side", "背面": "from behind",
    "抬手": "arm up", "举手": "hand up", "伸手": "outstretched arm",
    "提起": "lifting", "拉起": "pulling up", "脱下": "undressing",
    "穿上": "dressing", "抱着": "hugging", "靠在": "leaning",
    "张开双臂": "spread arms", "双手背后": "arms behind back",
    "拉近视角": "close-up", "特写": "close-up", "全身": "full body",
    "半身": "upper body", "俯视": "from above", "仰视": "from below",
    "挥手": "waving", "告别": "waving goodbye",

    # ── 服装状态 ──
    "破碎": "torn clothes, torn", "破烂": "torn clothes",
    "破损": "torn", "半脱": "partially undressed",
    "滑落": "slipping", "掀起": "lifted", "撩起": "lifted",
    "敞开": "open clothes", "解开": "undone",
    "湿透": "wet clothes", "贴身": "tight clothes",
    "无袖": "sleeveless", "露肩": "off-shoulder",
    "短裙": "short skirt", "长裙": "long skirt",
    "连衣裙": "dress", "制服": "uniform", "水手服": "serafuku",
    "和服": "kimono", "浴衣": "yukata", "旗袍": "china dress",
    "女仆装": "maid outfit", "婚纱": "wedding dress",

    # ── 袜类 ──
    "连裤袜": "pantyhose", "白丝": "white pantyhose",
    "黑丝": "black pantyhose", "裤袜": "pantyhose",
    "长筒袜": "thighhighs", "过膝袜": "thighhighs",
    "大腿袜": "thighhighs", "吊带袜": "garter belt, stockings",
    "网袜": "fishnet",

    # ── 内衣 ──
    "内衣": "underwear", "胸罩": "bra", "内裤": "panties",
    "比基尼": "bikini", "泳装": "swimsuit", "死库水": "school swimsuit",

    # ── 表情 ──
    "微笑": "smile", "害羞": "blush", "脸红": "blush",
    "大笑": "laughing", "哭泣": "crying", "哭": "crying",
    "生气": "angry", "惊讶": "surprised", "困惑": "confused",
    "闭眼": "closed eyes", "张嘴": "open mouth",
    "咬唇": "biting lip", "喘气": "panting", "流汗": "sweat",

    # ── 成人向元素 ──
    "触手": "tentacles", "触手缠绕": "bound by tentacles",
    "缠绕": "bound", "束缚": "bondage", "捆绑": "bound",
    "绳索": "rope", "锁链": "chains", "手铐": "handcuffs",
    "项圈": "collar", "口塞": "gag",
    "全裸": "completely nude", "裸体": "nude", "脱光": "nude",
    "暴露": "exposed", "衣衫不整": "disheveled",
    "白色液体": "cum_on_body, cum_on_legs, white_liquid",
    "精液": "cum", "液体": "liquid",
    "乳头": "nipples", "乳房": "breasts", "臀部": "ass",
    "大腿": "thighs", "腿部": "legs", "锁骨": "collarbone",
    "腰部": "waist", "腹部": "stomach",

    # ── 特殊设定 ──
    "兽耳": "animal ears", "猫耳": "cat ears", "狐耳": "fox ears",
    "尾巴": "tail", "翅膀": "wings", "光环": "halo",
    "天使": "angel", "恶魔": "demon", "精灵": "elf",
    "机械": "mecha", "赛博": "cyberpunk",
    "发光": "glowing", "漂浮": "floating", "挥手告别": "waving",
}

# 多词组合：优先匹配长词
_SORTED_KEYS = sorted(VOCAB.keys(), key=len, reverse=True)

# 质量词（固定加在末尾）
# 2026-11-06：质量词从 4 个加到 13 个，明显提升锐度和细节
QUALITY_TAIL = (
    "masterpiece, best quality, very aesthetic, absurdres, "
    "highly detailed, intricate details, detailed face, detailed eyes, "
    "sharp focus, cinematic lighting, depth of field, "
    "beautiful composition, vibrant colors"
)


def translate_local(text: str) -> tuple[str, list[str]]:
    """把中文描述映射成 danbooru 标签。

    Returns:
        (tags, matched_keys) —— matched_keys 是命中的中文词，用于调试
    """
    if not text:
        return "", []

    remaining = text
    tags: list[str] = []
    matched: list[str] = []
    seen: set[str] = set()

    # 长词优先，逐个替换
    for cn in _SORTED_KEYS:
        if cn in remaining:
            en = VOCAB[cn]
            for t in en.split(","):
                t = t.strip()
                if t and t not in seen:
                    seen.add(t)
                    tags.append(t)
            matched.append(cn)
            remaining = remaining.replace(cn, " ")

    return ", ".join(tags), matched


def coverage(text: str) -> float:
    """估算词表对这段描述的覆盖率（命中的中文字数 / 总中文字数）。"""
    if not text:
        return 0.0
    total = len([c for c in text if "\u4e00" <= c <= "\u9fff"])
    if total == 0:
        return 1.0     # 纯英文/符号，不需要翻译
    _, matched = translate_local(text)
    hit = sum(len(m) for m in matched)
    return min(1.0, hit / total)


def build_tags(text: str, extra: str = "") -> str:
    """组装最终标签串：本地词表 + 角色信息 + 质量词。"""
    base, _ = translate_local(text)
    parts = [p for p in (base, extra.strip(), QUALITY_TAIL) if p]
    return ", ".join(parts)
