# -*- coding: utf-8 -*-
"""生图内容分级 —— 18 以下直接发图，18+ 走压缩包。

════════ 为什么用提示词判定，不用视觉 API ════════
实测（2026-10-30）：
  · 视觉 API 返回「未提供图片，无法判断」—— 图片传不进去
  · 后续全部 429 `insufficient_quota` —— 额度已耗尽
  · 本地跑 NSFW 模型不可行：无 torch/transformers，内存仅 1.4G 可用

**提示词判定更可靠**：出图时我们已经拿到完整 positive prompt，
用户/LLM 想要什么内容，提示词里写得很明确。看图判断反而是二手信息。

════════ 分级规则 ════════
分三级，但只有两档发送方式：
  safe        → 直接发图（压缩后 ~300KB，聊天窗口可见）
  suggestive  → 直接发图
  nsfw        → 发压缩包（避免在群里直接露骨）

判定依据：danbooru 系的 NSFW 标签体系（NovelAI 训练数据同源）。

════════ 保守原则 ════════
宁可判高不判低 —— 误判成 nsfw 只是多一步解压，
误判成 safe 可能导致群里直接出现露骨内容。
"""
from __future__ import annotations

import re

# ══════════════════════════════════════════════════
# NSFW 关键词（danbooru 风格）
# ══════════════════════════════════════════════════
# 明确露骨：命中任一即 nsfw
_EXPLICIT = re.compile(
    r"\b("
    # 性行为
    r"sex|vaginal|anal|oral|fellatio|paizuri|handjob|masturbat|"
    r"cum|cumshot|ejaculat|semen|creampie|"
    # 性器官（露骨）
    r"penis|erection|cock|dick|pussy|vagina|vulva|clitoris|labia|"
    r"nipples?|areolae?|anus|asshole|"
    # 裸露
    r"nude|naked|nudity|completely\s+nude|fully\s+nude|"
    r"bottomless|topless|no\s+bra|undressed|undressing|"
    r"exposed\s+(?:breasts?|chest|genitals?|pussy|penis)|"
    # 明确尺度
    r"nsfw|explicit|hentai|porn|lewd|r18|r-18|adult\s+content|"
    # 体液/情色
    r"ahegao|orgasm|aroused|in heat|"
    # 极端
    r"bondage|bdsm|tentacle|rape|futanari|futa"
    r")\b",
    re.I)

# ── 中文露骨词（2026-11-01 补）────────────────────
# 之前的词表全是英文，中文描述再露骨也判不出来。
# 覆盖直接说法 + 常见委婉说法。宁可多判，不可漏判。
_EXPLICIT_CN = re.compile(
    r"("
    # 性行为
    r"性交|做爱|性爱|口交|肛交|内射|插入|抽插|自慰|手淫|"
    r"射精|喷精|潮吹|高潮|绝顶|"
    # 体液（明确指向）
    r"精液|白浊|白液|白色液体|淫水|爱液|蜜液|体液|"
    # 性器官
    r"阴茎|肉棒|鸡巴|龟头|阴道|阴部|私处|花穴|乳首|乳头|"
    r"下体|生殖器|尿道|菊穴|后庭|"
    # 裸露
    r"全裸|裸体|赤裸|一丝不挂|脱光|露出乳房|露乳|露点|走光|"
    r"无码|露阴|"
    # 尺度词
    r"色情|淫秽|成人向|十八禁|18禁|r18|r-18|黄图|涩图|色图|"
    # 情色状态
    r"发情|淫荡|骚货|荡妇|媚肉|调教|凌辱|痴汉|触手|捆绑|"
    r"强奸|强暴|轮奸|兽交|扶他|"
    # 动作描述
    r"插入体内|舔舐|吸吮|夹紧|淫叫|娇喘|呻吟"
    r")",
    re.I)

# ── 中文暗示词 ──────────────────────────────────
_SUGGESTIVE_CN = re.compile(
    r"("
    # 暴露服装
    r"内衣|胸罩|内裤|丁字裤|蕾丝|透明衣|薄纱|丝袜|黑丝|白丝|网袜|吊带袜|"
    r"比基尼|泳装|死库水|睡衣|情趣|开胸|深v|低胸|露背|露肩|裸背|"
    # 身体
    r"乳沟|事业线|半球|翘臀|美腿|大腿|玉足|足交|胸口|锁骨|肚脐|腰肢|"
    # 姿态氛围
    r"诱惑|媚态|娇媚|撩人|挑逗|暧昧|情欲|性感|撩拨|"
    r"分开双腿|张开腿|跨坐|骑乘|趴伏|跪姿|"
    # 状态
    r"脸红|娇羞|喘气|湿热|香汗|汗湿|湿润|湿透|水珠|"
    # 部位特写
    r"腿部特写|胸部特写|臀|大腿根|裙底"
    r")",
    re.I)

# 性暗示：命中即 suggestive（仍直接发图，但记录）
_SUGGESTIVE = re.compile(
    r"\b("
    # 暴露服装
    r"bikini|swimsuit|micro\s*bikini|lingerie|underwear|panties|"
    r"bra|thong|garter|lace\s*lingerie|revealing|"
    r"cleavage|underboob|sideboob|downblouse|upskirt|"
    r"see[\s-]?through|transparent\s+clothes?|sheer|"
    r"plunging\s+neckline|deep\s+v|"
    # 姿势/体态
    r"seductive|suggestive|provocative|alluring|"
    r"spread\s+legs|m\s*legs|arched\s+back|"
    r"lying\s+on\s+back|on\s+bed|"
    # 情色氛围
    r"blush|sweat|steamy|sensual|erotic|"
    r"thighhighs?|stockings|pantyhose|"
    # 裸露程度较轻
    r"bare\s+shoulders?|bare\s+midriff|midriff|navel|"
    r"backless|off[\s-]?shoulder"
    r")\b",
    re.I)

# 反向信号：出现这些说明是正常内容
_SAFE_HINT = re.compile(
    r"\b(landscape|scenery|no\s+humans|architecture|building|"
    r"food|animal|cat|dog|flower|sky|mountain|ocean)\b", re.I)


def classify(positive: str, original: str = "") -> tuple[str, list[str]]:
    """判定敏感等级。**同时检查英文提示词和用户原始输入**。

    2026-11-01 修：只查改写后的英文会漏判 ——
    「女孩提起白色丝袜，腿上还留有白色液体」被 LLM 改写成
    `white thighhighs, water droplets`，不含 NSFW 词 → 误判 safe。

    Args:
        positive: LLM 改写后的英文正向提示词
        original: 用户的原始描述（中文），一并检查

    Returns:
        (level, matched_keywords)
    """
    text = positive or ""
    orig = original or ""

    # ① 原文中文命中露骨词 → 直接 nsfw（最高优先级）
    #    LLM 改写后的英文可能"变干净"，但用户的意图在原文里
    mc = _EXPLICIT_CN.findall(orig)
    if mc:
        return "nsfw", sorted({x.strip() for x in mc})[:6]

    # ② 英文提示词命中露骨词
    m = _EXPLICIT.findall(text)
    if m:
        return "nsfw", sorted({x.lower().strip() for x in m})[:6]

    # ③ 原文中文命中暗示词
    ms_cn = _SUGGESTIVE_CN.findall(orig)
    if ms_cn:
        return "suggestive", sorted({x.strip() for x in ms_cn})[:6]

    # ④ 英文暗示
    m2 = _SUGGESTIVE.findall(text)
    if m2:
        return "suggestive", sorted({x.lower().strip() for x in m2})[:6]

    # ⑤ 无信号 → safe
    return "safe", []


def should_send_as_zip(level: str) -> bool:
    """该等级是否走压缩包。"""
    return level == "nsfw"


# ══════════════════════════════════════════════════
# 发送策略说明（供 txt 里写）
# ══════════════════════════════════════════════════
LEVEL_CN = {
    "safe": "全年龄",
    "suggestive": "轻度暗示",
    "nsfw": "成人向",
}
