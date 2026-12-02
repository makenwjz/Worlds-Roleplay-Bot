# -*- coding: utf-8 -*-
"""现实知识的全局注入层 —— 让**任何角色**都能聊文化/历史/宗教/神秘学。

════════ 需求（用户 2026-10-25）════════
「这个数据库一方面挂全局，另一方面可以通过 /钟离 来了解各种神秘学宗教，
稀奇古怪的东西都要有」

拆解：
1. **挂全局**：497 个人设里任何一个，聊到现实世界文化/历史/宗教时都能用上这个库。
2. **钟离这类知识型角色**能自然地和用户聊这些。
3. **内容要广**：神秘学、宗教、稀奇古怪的东西都要收（内容侧另做）。

════════ 设计：信号触发 + 紧凑注入 ════════
不能每条消息都注入，那会把角色扮演的提示词挤爆、角色也会突然掉戏。所以：
· 只在用户消息**出现知识类信号词**时才注入
· 只取 1~2 条、每条截断，总预算 900 字以内
· 注入块明确写「这是现实背景不是游戏设定；无关就不要提」
· 角色扮演的其它规则（语气/格式/活人感）完全不动

════════ 与 agent 的区别 ════════
· `core/huimou_agent.py`：灰眸/德谬歌/Fairy 的**主体检索流程**，深度使用这个库
· 本模块：普通角色聊天的**轻量旁挂**，只做「补充谈资」
两套互不干扰。
"""
from __future__ import annotations

import logging
import re

from core import proto_corpus

logger = logging.getLogger("proto.global")

# ══════════════════════════════════════════════════
# 知识类信号词
# ══════════════════════════════════════════════════
_SIGNAL_RE = re.compile(
    # ① 类别词
    r"(历史|朝代|古代|起源|由来|典故|传说|神话|宗教|信仰|祭祀|仪式|"
    r"神秘学|神秘主义|炼金|魔法|符咒|占卜|预言|星象|塔罗|卡巴拉|"
    r"诺斯替|赫尔墨斯|圣经|佛经|道教|儒家|道家|法家|禅宗|经院|"
    r"文化|风俗|民俗|传统|艺术|绘画|雕塑|建筑|音乐史|哲学|思想家|"
    r"王朝|帝国|文明|世纪|文艺复兴|启蒙运动|工业革命|"
    r"词源|语源|文献|典籍|考据|"
    # ② 问原型/出处
    r"原型|出自哪里|出处|来源|借鉴|致敬|化用|取材|"
    r"原创还是|现实里|现实中|真的有吗|"
    # ③ 稀奇古怪
    r"巫术|女巫|巫毒|萨满|降头|邪教|异教|秘密结社|共济会|光明会|"
    r"恶魔|天使|精灵|妖精|鬼魂|幽灵|诅咒|禁忌|"
    r"预言书|启示录|末日|末世|轮回|转世|长生|永生|不死|"
    r"异象|超自然|都市传说|都市怪谈|灵异|怪谈|"
    # ④ 中国艺术与文化专名（实测缺失，用户高频问）
    r"敦煌|莫高窟|飞天|山水画|水墨|书法|篆刻|瓷器|青花|汝窑|景德镇|唐三彩|"
    r"京剧|昆曲|戏曲|川剧|越剧|古琴|琵琶|编钟|笛|箫|二胡|唢呐|"
    r"园林|拙政园|斗拱|榫卯|故宫|长城|兵马俑|青铜|玉器|漆器|景泰蓝|"
    r"节气|春节|清明|端午|中秋|重阳|元宵|七夕|"
    r"茶|酒|汉服|唐装|旗袍|刺绣|丝绸|宣纸|笔墨|"
    r"唐诗|宋词|元曲|诗经|楚辞|离骚|论语|道德经|庄子|红楼梦|三国|水浒|西游|聊斋|"
    r"科举|进士|状元|书院|"
    # ⑤ 西方艺术与文学专名
    r"文艺复兴|巴洛克|洛可可|新古典|浪漫主义|现实主义|印象派|后印象|"
    r"立体主义|超现实|抽象|表现主义|达达|波普|野兽派|"
    r"包豪斯|哥特|拜占庭|罗马式|希腊柱式|万神殿|"
    r"达芬奇|米开朗基罗|拉斐尔|梵高|莫奈|塞尚|高更|毕加索|达利|蒙克|"
    r"巴赫|莫扎特|贝多芬|肖邦|瓦格纳|柴可夫斯基|交响|奏鸣曲|歌剧|音乐剧|"
    r"莎士比亚|但丁|荷马|歌德|卡夫卡|陀思妥耶夫斯基|托尔斯泰|普鲁斯特|乔伊斯|"
    r"马尔克斯|博尔赫斯|加缪|萨特|堂吉诃德|浮士德|源氏物语|"
    r"科幻|推理|侦探|哥特小说|意识流|魔幻现实|"
    # ⑥ 世界历史与文明专名
    r"古埃及|金字塔|法老|木乃伊|象形文字|苏美尔|巴比伦|楔形文字|汉谟拉比|"
    r"雅典|斯巴达|希腊|罗马|罗马法|凯撒|波斯|亚历山大|"
    r"玛雅|阿兹特克|印加|维京|凯尔特|"
    r"黑死病|瘟疫|鼠疫|大流感|"
    r"十字军|圣殿骑士|骑士团|三十年战争|宗教改革|路德|加尔文|"
    r"一战|二战|冷战|奴隶贸易|殖民|"
    r"巨石阵|复活节岛|纳斯卡|"
    # ⑦ 实测补充
    r"茶道|茶艺|诸子|百家|孔孟|老庄|所罗门|七十二柱|"
    r"秘境|魔法阵|符文|炼金术|占星术|"
    r"帝王|将相|名士|文豪|画家|作曲家|"
    r"建筑|雕塑|工艺|服饰|器皿|器型|纹饰)"
)

# 求知句式（命中则走「宽模式」：先查库，命中才注入）
_WIDE_RE = re.compile(
    r"(讲讲|讲一讲|讲讲看|说说|说说看|聊聊|谈谈|介绍一下|介绍|科普|"
    r"了解一下|了解|想知道|问一下|问个|"
    r"有没有|是不是|能不能|会不会|"
    r"是什么|为什么|怎么|如何|哪些|谁|吗|呢)"
)

# 闲聊信号（出现这些且没有求知语气 → 不注入）
_CHAT_RE = re.compile(
    r"(哈哈|草|笑死|在吗|晚安|早安|吃饭|睡觉|摸鱼|上班|好累|无语|离谱|牛|贴贴|抱抱|么么)")

# 求知语气
_ASK_RE = re.compile(
    r"([？?]|吗\b|呢|是什么|为什么|怎么|如何|哪些|谁|介绍|讲讲|说说|了解|解释|科普|聊聊)")






# 知识型角色：给更宽预算与更强的引用许可
# （用户明确点名「通过 /钟离 来了解各种神秘学宗教」）
KNOWLEDGE_PERSONAS = frozenset((
    "钟离", "温迪", "阿贝多", "丽莎", "纳西妲", "凝光", "行秋", "夜兰",
    "丹恒", "姬子", "瓦尔特", "黑塔", "阮·梅", "真理医生",
    "Fairy", "灰眸", "德谬歌",
))

def should_inject(text: str) -> bool:
    """这条用户消息值不值得注入现实知识。

    两种触发路径：
      · 窄模式：命中信号词表（明确的知识话题）
      · 宽模式：命中求知句式（讲讲/是什么…）且长度足够
        —— 由调用方进一步「查库验证」，命中才真正注入。
    """
    t = (text or "").strip()
    if len(t) < 4:
        return False
    # 纯闲聊且没有求知语气 → 跳过
    if _CHAT_RE.search(t) and not _ASK_RE.search(t):
        return False
    if _SIGNAL_RE.search(t):
        return True
    # 宽模式：有求知句式 + 长度 > 5
    if len(t) > 5 and _WIDE_RE.search(t):
        return True
    return False


def context_for_chat(text: str, persona_name: str = "", budget: int = 900) -> str:
    """为普通角色聊天构造一段现实知识参考。空串表示不注入。"""
    if not proto_corpus.available():
        return ""
    if not should_inject(text):
        return ""

    # ★ 用「命中的信号词」与「问句里的中文片段」去检索，而不是整句话
    #   实测：整句直接传给 FTS 会 0 条（「先生，能讲讲炼金术的历史吗？」）
    # ★ 检索词提取（分三层，按可信度排序）：
    #   实测教训：「聊聊茶道」整句查 0 条；
    #   而单纯按长度降序会让碎片（「讲讲古代的酒文」）排在前面占额度。
    src = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text or "")
    terms: list[str] = []

    def _add(x: str):
        x = (x or "").strip()
        if x and len(x) >= 2 and x not in terms:
            terms.append(x)

    # 第一层：信号词表精确命中（最可信）
    try:
        for m in _SIGNAL_RE.finditer(text or ""):
            _add(m.group(0))
    except Exception:
        pass

    # 第二层：4 字滑动窗口（覆盖「黑死病」「酒文化」「印象派」「诸子百家」等）
    if len(src) >= 4:
        for k in range(0, len(src) - 3):
            _add(src[k:k + 4])

    # 第三层：2~3 字短词（覆盖「茶道」「科举」「昆曲」等）
    if len(src) >= 2:
        for size in (3, 2):
            for k in range(0, len(src) - size + 1):
                _add(src[k:k + size])

    terms = terms[:24]

    docs: list[dict] = []
    seen_path: set = set()
    try:
        tries = 0
        for t in terms:
            if tries >= 10:
                break
            tries += 1
            for d in proto_corpus.search(t, limit=2):
                k = str(d.get("path") or "")
                if k and k not in seen_path:
                    seen_path.add(k)
                    docs.append(d)
            if len(docs) >= 3:
                break
    except Exception as e:
        logger.debug("[proto] 检索失败（忽略）：%s", e)
        return ""
    if not docs:
        return ""

    is_knower = (persona_name or "").strip() in KNOWLEDGE_PERSONAS
    per_doc = 420 if is_knower else 260
    max_docs = 2 if is_knower else 1

    _CERT = {"certain": "学界共识", "debatable": "有争议/流行说法",
             "speculation": "推测"}
    picked: list[str] = []
    used = 0
    for d in docs:
        c = str(d.get("content") or "").strip()
        if not c:
            continue
        seg = c[:per_doc]
        if len(c) > per_doc:
            seg += "…"
        if used + len(seg) > budget and picked:
            break
        used += len(seg)
        picked.append("《%s》（%s · %s）\n%s" % (
            d.get("name") or "", d.get("domain") or "",
            _CERT.get(str(d.get("certainty") or ""), "推测"), seg))
        if len(picked) >= max_docs:
            break

    if not picked:
        return ""

    head = (
        "\n\n[现实知识参考（可选）]\n"
        "以下是**现实世界**的文化/历史/宗教资料，不是游戏设定。"
        "话题正好相关时可以拿来讲得更有料；与当前对话无关就完全不要提，"
        "也不要为了用资料而跑题。\n"
        "措辞要求：「学界共识」可直接陈述；「有争议」要写「一种说法是」；"
        "「推测」必须明说是推测。\n\n"
    )
    return head + "\n\n".join(picked)
