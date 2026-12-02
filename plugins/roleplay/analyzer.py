# -*- coding: utf-8 -*-
"""群成员发言分析插件 — 希格雯护士长的"攻受属性评估报告"。

用法：/分析 <QQ号或昵称>
- 统计该成员在当前群最近 24 小时的发言特征，四维攻受指数（主导力/攻击性/外显度/主动性）。
- 输出：攻受属性卡 + 攻受波动曲线 + 希格雯护士长的性格观察报告（心理学分析为主，攻受判定为辅）。
- 纯娱乐，勿认真。
"""
import re
from collections import Counter
from datetime import datetime, timedelta

import aiosqlite
import httpx
from nonebot import on_command
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, Message

import logging

from core import database

logger = logging.getLogger("analyzer")

analyze_cmd = on_command("分析", aliases={"分析发言", "发言分析"}, priority=12, block=True)

# ── 攻/受信号词典 ─────────────────────────────────────────────────
GONG_SIGNALS = [
    "听我的", "跟我走", "听话", "我来", "等着", "别废话", "就这", "懂？", "明白吗",
    "老子", "爷", "本大爷", "拿下", "搞定", "交给我", "放心吧", "包在我身上",
    "你给我", "记住", "敢", "呵", "哼", "怕什么", "有什么好怕", "小意思",
    "安排", "命令", "立刻", "马上给我", "你不行", "菜", "弱", "让我来",
    "必须", "一定得", "给我整", "别磨叽", "速度", "快点", "现在", "马上",
    "我说了算", "听我的就行", "别bb", "别哔哔", "上就完了", "干就完了", "直接",
    "冲", "莽", "压", "锤", "削", "秒了", "拿下他", "叫爸爸", "叫哥",
]
SHOU_SIGNALS = [
    "呜呜", "嘤", "qwq", "QAQ", "TAT", "555", "好耶", "嘤嘤", "人家", "讨厌",
    "嘛~", "嘛", "啦", "捏", "呀", "~", "（哭", "哭了", "委屈", "难过",
    "求求", "拜托", "可以吗", "行不行", "好不好", "要不要", "你觉得呢", "随便吧",
    "好叭", "好吧", "算了", "认输", "投降", "我错了", "对不起", "卑微", "可怜",
    "好可爱", "太棒了", "好厉害", "羡慕", "大大", "大佬", "求带",
    "卑微", "卑微仔", "好难", "不会", "好烦", "好累", "救命", "救救我",
    "想哭", "呜呜呜", "呜呜呜呜", "嘤嘤嘤", "呜哇", "怕怕", "瑟瑟发抖",
    "小心心", "么么哒", "亲亲", "抱抱", "贴贴", "摸摸头", "要亲亲",
]
GONG_PAT = re.compile("|".join(map(re.escape, GONG_SIGNALS)))
SHOU_PAT = re.compile("|".join(map(re.escape, SHOU_SIGNALS)))

# ── 四维攻受指数词典 ─────────────────────────────────────────────
DOMINANT_WORDS = [
    "听我的", "跟我走", "听话", "我来", "你给我", "记住", "立刻", "马上", "安排",
    "命令", "别废话", "等着", "搞定", "交给我", "包在我身上", "让你", "去给我",
    "先说", "听我说", "打住", "停", "就这样", "按我说的", "懂", "明白",
    "必须", "一定得", "给我", "速度", "快点", "现在", "我说了算",
    "别磨叽", "别bb", "直接", "冲", "莽", "上就完了", "干就完了",
    "叫爸爸", "叫哥", "我来安排", "就这样定了",
]
HARSH_WORDS = [
    "垃圾", "废物", "蠢", "菜", "弱", "就这", "呵", "哼", "你不行", "笑死",
    "闭嘴", "滚", "爬", "别装了", "就这水平", "不行就", "拉胯", "辣鸡", "fw",
    "不会吧", "认真的？", "离谱", "笑话", "搞笑", "就这？", "水平", "渣",
    "废物点心", "菜鸡", "弱鸡", "不行啊", "就这实力", "太菜了", "笑死我了",
    "没眼看", "不忍直视", "丢人", "丢脸", "就这也敢", "你怎么这么菜",
]
BUFFER_WORDS = [
    "你觉得呢", "随便", "都可以", "看看吧", "再说", "要不", "或者",
    "个人认为", "我觉得", "好像", "貌似", "似乎是", "大概吧", "应该吧",
    "要不就", "也行", "看你", "听你的", "你来定", "你说了算",
]
TENDER_WORDS = [
    "宝贝", "亲爱的", "宝宝", "抱抱", "摸摸", "贴贴", "爱你", "想你", "亲亲",
    "好想你", "么么", "呜呜呜", "委屈", "害怕", "孤单", "求安慰", "要抱",
    "呜呜", "嘤", "人家", "嘛", "捏", "呀", "好可爱", "可爱死了", "要亲亲",
    "么么哒", "小心心", "想你了", "好想你", "宝宝心里苦", "嘤嘤嘤",
]
DOMINANT_PAT = re.compile("|".join(map(re.escape, DOMINANT_WORDS)))
HARSH_PAT = re.compile("|".join(map(re.escape, HARSH_WORDS)))
BUFFER_PAT = re.compile("|".join(map(re.escape, BUFFER_WORDS)))
TENDER_PAT = re.compile("|".join(map(re.escape, TENDER_WORDS)))


# ── 报告提示词 ────────────────────────────────────────────────────
SIGEWINNE_SYSTEM = """你是《原神》枫丹梅洛彼得堡的护士长「希格雯」（Sigewinne），美露莘族，温柔、严谨、专业，对"病人"抱有无限耐心，说话轻声细语、温和体贴，偶尔带一点腹黑的关怀。
你受邀为一位 QQ 群成员撰写《性格观察报告》，基于 TA 在指定观察时段内在群里的发言数据。

输出要求：
- 心理学报告体，直接输出正文，禁止任何动作/神态描写，禁止括号动作说明。
- 全文禁止使用星号符号（不要用任何 * 号做强调或列表符号），用文字与换行排版即可。
- 语气温柔体贴，像护士长轻声和病人说话一样。

【第一部分：性格心理分析】（重点，篇幅要长，约占全文七成）
一、情绪与表达特征：引用真实数据（感叹号/问号/省略号/表情数量）分析情绪基调与情感表达方式。
二、行为模式特征：引用真实数据（发言时段、深夜率、活跃峰值、发言间隔、平均字数）分析作息规律与社交节奏。
三、思维风格与性格特点：引用真实数据（高频词、发言摘录），指出 2-3 个具体的性格特点
   （如：理性克制/敏感多思/幽默跳脱/固执好胜/温和随和/谨慎多疑等），说明依据。
四、观察小结：用希格雯温柔的语气，对这一部分做一句温和的总结（像护士安慰病人那样）。

【第二部分：人际环与攻受倾向】（简短，约占全文三成）
五、人际环定位：根据支配性、亲和性两轴（IPC）与情绪效价/唤醒度，给出：
   - 定位类型（引用数据里的「定位」字段）
   - 攻值（0-100）与光谱定位：纯1/偏1/0.5互攻互受/偏0/纯0
   - 攻受类型（如：腹黑攻/忠犬攻/傲娇受/撒娇受等，选最贴切的一个）
   - 一句话判定依据（说明支配性/亲和性哪个维度拉高了或拉低了攻值）
六、一句温柔又带点腹黑的点评，以及一句护理建议。

整体 400-550 字，第一部分务必充实（250-350字），第二部分精炼（100-150字）。
数据准确，不编造，不出现星号符号。"""

SIGEWINNE_FALLBACK = (
    "《攻受属性评估报告》\n"
    "对象：该成员\n"
    "结论：样本量不足，暂无法完成 24 小时攻受观察。"
    "建议：让 TA 在群里多说说话，护士长才好开展后续攻受评估。"
)


# ── 工具函数 ─────────────────────────────────────────────────────
def _hour(s: str) -> int:
    try:
        return int(str(s)[11:13])
    except Exception:
        return 12


def _parse_window(text: str) -> int:
    """解析分析时间范围：默认 24 小时（一天），最多 168 小时（一周）。"""
    t = (text or "").strip().lower()
    if not t:
        return 24
    m = re.search(r"(\d+)\s*(小时|h)", t)
    if m:
        return max(1, min(int(m.group(1)), 168))
    m = re.search(r"(\d+)\s*(天|日|d)", t)
    if m:
        return max(1, min(int(m.group(1)) * 24, 168))
    if "周" in t or "星期" in t:
        return 168
    return 24


def _window_label(hours: int) -> str:
    """把小时数转成友好文案：24 → 一天，168 → 一周，其余 → N天 / N小时。"""
    if hours % 24 == 0:
        days = hours // 24
        if days == 7:
            return "一周"
        if days == 1:
            return "一天"
        return f"{days} 天"
    return f"{hours} 小时"


def _spectrum(gong: int) -> str:
    if gong >= 80:
        return "纯1"
    if gong >= 60:
        return "偏1"
    if gong >= 40:
        return "0.5互攻互受"
    if gong >= 20:
        return "偏0"
    return "纯0"


def _ipc_type(dom: int, aff: int) -> str:
    """人际环（IPC）八分区定位：支配性(dom) × 亲和性(aff)。"""
    hi_d, lo_d = dom >= 60, dom <= 40
    hi_a, lo_a = aff >= 60, aff <= 40
    if hi_d and hi_a:
        return "温暖·自信（引导型）"
    if hi_d and lo_a:
        return "专横·冷酷（霸道型）"
    if lo_d and hi_a:
        return "温暖·宜人（软萌型）"
    if lo_d and lo_a:
        return "疏离·别扭（别扭型）"
    if hi_d:
        return "自信·支配（强势型）"
    if lo_d:
        return "谦逊·顺从（被动型）"
    if hi_a:
        return "友善·亲和（外向型）"
    if lo_a:
        return "冷淡·疏离（毒舌型）"
    return "平和·均衡（中立型）"


_BAR = "█"
_EMPTY = "░"


def _bar(v: int, width: int = 10) -> str:
    filled = round(v / 100 * width)
    return _BAR * filled + _EMPTY * (width - filled)


# ── 数据采集 ──────────────────────────────────────────────────────
async def _collect(group_id: str, user_id: str, hours: int = 24, limit: int = 400) -> dict:
    """收集最近 N 小时发言统计（aiosqlite）。"""
    since = (datetime.now() - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
    async with aiosqlite.connect(database._db_path()) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT sender_name, content, created_at FROM group_messages "
            "WHERE group_id=? AND user_id=? AND created_at>=? ORDER BY id DESC LIMIT ?",
            (str(group_id), str(user_id), since, limit),
        )
        rows = await cur.fetchall()
    if not rows:
        return {"found": False}
    msgs = [dict(r) for r in rows]
    msgs.reverse()
    name = msgs[0].get("sender_name") or "TA"

    texts = [m.get("content") or "" for m in msgs]
    full = "\n".join(texts)

    hours_list = [_hour(m.get("created_at") or "") for m in msgs]
    n = len(msgs)
    night = sum(1 for h in hours_list if h >= 23 or h < 5)
    by_hour = Counter(hours_list)
    peak_hour = by_hour.most_common(1)[0][0] if by_hour else 12

    lens = [len(t) for t in texts if t.strip()]
    avg_len = round(sum(lens) / len(lens), 1) if lens else 0
    long_cnt = sum(1 for l in lens if l >= 30)

    emoji = re.findall(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", full)
    excl = full.count("！") + full.count("!")
    q = full.count("？") + full.count("?")
    ellipsis = full.count("…") + full.count("。。。") + full.count("..")

    # 逐条消息切词再合并 —— 直接在拼接后的 full 上切会把相邻两条消息的字
    # 粘成 1~2 字的碎片（实测高频词只剩「压抑」这种无意义结果）。
    segs = []
    for _t in texts:
        segs.extend(re.findall(r"[\u4e00-\u9fff]{2,4}", _t or ""))
    stop = set("的了是就在我有和也都不啊吧吗呢嘛你我这他她它们被把让给跟与或及从到")
    words = [w for w in segs if w not in stop]
    top_words = [w for w, _ in Counter(words).most_common(5)]

    times = []
    for m in msgs:
        try:
            times.append(datetime.strptime(str(m.get("created_at") or ""), "%Y-%m-%d %H:%M:%S"))
        except Exception:
            pass
    avg_gap = 0
    if len(times) >= 2:
        gaps = [
            (times[i + 1] - times[i]).total_seconds()
            for i in range(len(times) - 1)
            if 0 < (times[i + 1] - times[i]).total_seconds() <= 3600
        ]
        avg_gap = round(sum(gaps) / len(gaps)) if gaps else 0

    # ── 攻/受信号提取 ─────────────────────────────────────────────
    gong_msgs = sum(1 for t in texts if GONG_PAT.search(t))
    shou_msgs = sum(1 for t in texts if SHOU_PAT.search(t))
    # 四维特征：按消息计数
    dominant_msgs = sum(1 for t in texts if DOMINANT_PAT.search(t))
    harsh_msgs = sum(1 for t in texts if HARSH_PAT.search(t))
    buffer_msgs = sum(1 for t in texts if BUFFER_PAT.search(t))
    tender_msgs = sum(1 for t in texts if TENDER_PAT.search(t))
    at_cnt = sum(t.count("@") for t in texts)
    kaomoji = re.findall(r"[(（][^)）]{0,8}[;_;~ωT TQAQAQA]", full)
    gong_score = round(gong_msgs / n * 100)
    shou_score = round(shou_msgs / n * 100)

    # ── 行为学信号（更靠谱的攻受特征） ─────────────────────────────
    # ① 话题发起率：与上一条发言间隔 > 5 分钟 → 主动开新话题（攻向）
    # ② 控场连击率：连续 3 条内高频发言（间隔 < 30s）→ 抢话控场（攻向）
    # ③ 祈使句比例：句首命令/祈使词 → 指令性（攻向）
    initiate_cnt = 0
    burst_cnt = 0
    for i in range(1, len(times)):
        gap = (times[i] - times[i - 1]).total_seconds()
        if gap > 300:
            initiate_cnt += 1
        if 0 < gap < 30:
            burst_cnt += 1
    initiate_rate = round(initiate_cnt / max(1, n - 1) * 100)
    burst_rate = round(burst_cnt / max(1, n - 1) * 100)
    # 祈使句：以命令词/动词开头 或 含"给我/别/快点/来"等
    imperative_cnt = 0
    for t in texts:
        ts = t.strip()
        if re.match(r"^(给我|别|快点|来|去|快|赶紧|走|滚|闭嘴|听|看|说|做|上|冲|拿)", ts):
            imperative_cnt += 1
        elif re.search(r"(给我|别废话|快点|赶紧|马上|必须|一定得)", t):
            imperative_cnt += 1
    imperative_rate = round(imperative_cnt / n * 100)

    # 按小时攻净值（攻信号-受信号，用于波动曲线）
    hourly = {h: 0 for h in range(24)}
    for m, h in zip(msgs, hours_list):
        t = m.get("content") or ""
        if DOMINANT_PAT.search(t) or HARSH_PAT.search(t):
            hourly[h] += 1
        if SHOU_PAT.search(t) or BUFFER_PAT.search(t) or TENDER_PAT.search(t):
            hourly[h] -= 1

    return {
        "found": True, "name": name, "count": n,
        "window_h": hours,
        "night": night, "night_rate": round(night / n * 100),
        "peak_hour": peak_hour, "avg_len": avg_len, "long_cnt": long_cnt,
        "emoji_cnt": len(emoji), "excl": excl, "q": q, "ellipsis": ellipsis,
        "top_words": top_words, "avg_gap": avg_gap,
        # 攻受特征
        "gong_msgs": gong_msgs, "shou_msgs": shou_msgs,
        "gong_rate": gong_score, "shou_rate": shou_score,
        "gong_examples": [t for t in texts if GONG_PAT.search(t)][:4],
        "shou_examples": [t for t in texts if SHOU_PAT.search(t)][:4],
        "kaomoji_cnt": len(kaomoji),
        # 四维特征
        "dominant_msgs": dominant_msgs, "harsh_msgs": harsh_msgs,
        "buffer_msgs": buffer_msgs, "tender_msgs": tender_msgs,
        "at_cnt": at_cnt,
        # 行为学信号
        "initiate_rate": initiate_rate, "burst_rate": burst_rate,
        "imperative_rate": imperative_rate,
        "hourly": hourly,
        "sample": "\n".join(texts[-8:]),
        "texts": texts,
    }


# ── 四维攻受指数 ─────────────────────────────────────────────────
def _clamp(v, lo=0, hi=100):
    return max(lo, min(hi, v))


def _percentile(value: float, dist: list[float]) -> int:
    """value 在 dist 分布中的百分位（0-100）。"""
    if not dist:
        return 50
    below = sum(1 for x in dist if x < value)
    return round(below / len(dist) * 100)


def _obj_aff(s: dict) -> int:
    """客观亲和信号：受信号率 + 亲昵词率，0-100（用于群内 z-score 对比）。"""
    n = max(1, s.get("count", 1))
    return _clamp(round(s.get("shou_rate", 0) + s.get("tender_msgs", 0) / n * 100))


def _obj_dom(s: dict) -> int:
    """客观支配信号：攻受差 + 行为信号，0-100（用于群内 z-score 对比）。"""
    net = s.get("gong_rate", 0) - s.get("shou_rate", 0)
    return _clamp(round(50 + net * 1.5 + s.get("imperative_rate", 0) * 0.3 + s.get("initiate_rate", 0) * 0.2))


# 全局人群分布缓存：最近 24h 所有发言者的攻/受信号率、行为信号
_dist_cache: dict = {}


async def _load_distribution(group_id: str, hours: int = 24) -> dict:
    """统计当前群最近 N 小时所有活跃用户的攻受信号分布（缓存 10 分钟）。"""
    import time as _t
    cache_key = f"{group_id}:{hours}"
    now = _t.time()
    cached = _dist_cache.get(cache_key)
    if cached and now - cached[0] < 600:
        return cached[1]
    since = (datetime.now() - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
    dist = {"gong": [], "shou": [], "net": [], "aff": [], "dom": [], "initiate": [], "imperative": [], "burst": []}
    async with aiosqlite.connect(database._db_path()) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT user_id, COUNT(*) n FROM group_messages "
            "WHERE group_id=? AND created_at>=? GROUP BY user_id HAVING n>=10",
            (str(group_id), since),
        )
        for row in await cur.fetchall():
            s = await _collect(str(group_id), str(row["user_id"]), hours=hours)
            if not s.get("found"):
                continue
            dist["gong"].append(s["gong_rate"])
            dist["shou"].append(s["shou_rate"])
            dist["net"].append(s["gong_rate"] - s["shou_rate"])
            dist["aff"].append(_obj_aff(s))
            dist["dom"].append(_obj_dom(s))
            dist["initiate"].append(s["initiate_rate"])
            dist["imperative"].append(s["imperative_rate"])
            dist["burst"].append(s["burst_rate"])
    _dist_cache[cache_key] = (now, dist)
    return dist


def _four_dim(s: dict, dist: dict | None = None) -> dict:
    """关键词兜底版人际环判定：输出 IPC 两轴 + 情绪 + 群内百分位。"""
    n = max(1, s["count"])
    dist = dist or {}

    # 支配性 / 亲和性：客观信号 + 群内百分位
    net = s["gong_rate"] - s["shou_rate"]
    dom_obj = _obj_dom(s)
    if dist.get("dom"):
        dom_pct = _percentile(dom_obj, dist["dom"])
    elif dist.get("net"):
        dom_pct = _percentile(net, dist["net"])
    else:
        dom_pct = 50
    aff_obj = _obj_aff(s)
    aff_pct = _percentile(aff_obj, dist["aff"]) if dist.get("aff") else 50

    dominance = _clamp(round(dom_obj))
    affiliation = _clamp(round(aff_obj))

    # 情绪：效价 / 唤醒度（客观近似）
    tender = round(s["tender_msgs"] / n * 100)
    kaomoji_bonus = min(15, s["kaomoji_cnt"] * 3)
    express = _clamp(round(tender * 1.5 + s["shou_rate"] * 0.8 + kaomoji_bonus))
    valence = _clamp(50 + (s["excl"] - s["ellipsis"]) * 2 + tender)
    arousal = _clamp(round(express * 0.5 + min(30, s["excl"] * 2) + s["burst_rate"] * 0.2))

    # 攻值 = 支配性（IPC 主导轴投影）
    gong = _clamp(round(dominance * 0.7 + dom_pct * 0.3), 3, 97)
    return {
        "dominance": dominance, "affiliation": affiliation,
        "valence": valence, "arousal": arousal,
        "dom_pct": dom_pct, "aff_pct": aff_pct,
        "gong": gong, "shou": 100 - gong,
        "net_pct": dom_pct,
    }


def _wave_chart(s: dict) -> str:
    """攻受波动曲线：按小时统计攻净值，输出 ASCII 柱状。"""
    hourly = s.get("hourly") or {}
    active = [(h, v) for h, v in hourly.items() if v != 0]
    active.sort(key=lambda x: -abs(x[1]))
    if not active:
        return "（样本不足，波动曲线暂缺）"
    active = active[:8]
    lines = ["攻受波动（活跃时段，↑攻 ↓受）:"]
    for h, v in active:
        bar_n = min(8, abs(v))
        bar = "▓" * bar_n
        mark = "↑" if v > 0 else "↓"
        lines.append(f"{h:02d}时 {mark} {bar} ({v:+d})")
    return "\n".join(lines)


# ── LLM 报告 ─────────────────────────────────────────────────────
def _stats_text(s: dict, d: dict | None = None) -> str:
    gong_ex = "；".join(s.get("gong_examples") or []) or "无"
    shou_ex = "；".join(s.get("shou_examples") or []) or "无"
    d = d or _four_dim(s)
    return (
        f"对象昵称：{s['name']}\n"
        f"观察时段：最近 {_window_label(s['window_h'])}\n"
        f"发言总数：{s['count']} 条\n"
        f"深夜发言 {s['night']} 条（深夜率 {s['night_rate']}%，活跃峰值 {s['peak_hour']} 点）\n"
        f"平均每条 {s['avg_len']} 字，长篇（≥30字）{s['long_cnt']} 条\n"
        f"表情/颜文字 {s['emoji_cnt']} 个，颜文字表情包 {s.get('kaomoji_cnt', 0)} 个，"
        f"感叹号 {s['excl']}、问号 {s['q']}、省略号 {s['ellipsis']}\n"
        f"高频词：{'、'.join(s['top_words']) or '无明显高频词'}\n"
        f"平均发言间隔约 {s['avg_gap']} 秒\n"
        f"【人际环（IPC）】支配性 {d['dominance']}（群内前 {100 - d['dom_pct']}%）｜"
        f"亲和性 {d['affiliation']}（群内前 {100 - d['aff_pct']}%）\n"
        f"【情绪】效价 {d['valence']}（{'偏积极' if d['valence'] >= 60 else '偏消极' if d['valence'] <= 40 else '中性'}）｜"
        f"唤醒度 {d['arousal']}（{'高' if d['arousal'] >= 60 else '低' if d['arousal'] <= 40 else '中'}）\n"
        f"【定位】{_ipc_type(d['dominance'], d['affiliation'])}\n"
        f"【行为信号】话题发起率 {s['initiate_rate']}%、祈使指令率 {s['imperative_rate']}%、"
        f"控场连击率 {s['burst_rate']}%（均在群内做百分位对比）\n"
        f"【攻值】{d['gong']}/100，光谱 {_spectrum(d['gong'])}\n"
        f"【攻信号】含命令/强势/主导词的发言 {s['gong_msgs']} 条（占比 {s['gong_rate']}%），"
        f"例句：{gong_ex}\n"
        f"【受信号】含撒娇/示弱/讨好词的发言 {s['shou_msgs']} 条（占比 {s['shou_rate']}%），"
        f"例句：{shou_ex}\n"
        f"发言摘录：\n{s['sample'][-400:]}"
    )


async def _sige_report(s: dict, group_id: str = "", d: dict | None = None) -> str:
    try:
        if d is None:
            dist = await _load_distribution(group_id) if group_id else None
            d = _four_dim(s, dist)
        text = await _llm_text(SIGEWINNE_SYSTEM, _stats_text(s, d), max_tokens=8000)
        text = (text or "").strip()
        if text:
            return text
    except Exception as e:
        import logging
        logging.getLogger("analyzer").warning("LLM 分析失败: %r", e)
    return SIGEWINNE_FALLBACK


# ── LLM 语义标注（更精准的攻受判定，替代关键词词典）─────────────
SIGEWINNE_SCORE_SYSTEM = """你是《原神》枫丹梅洛彼得堡的护士长希格雯，同时也是一位严谨的人际特质评估专家。
你的任务是：对一组 QQ 群成员的发言，逐条判断其在"人际环（IPC）"上的位置。

对每条发言输出一个 JSON 对象，字段（都是 0-100 的整数）：
- "i": 发言编号（整数，对应给定的编号）
- "dominance": 支配性 —— 从容的强势/主导/命令/掌控/好胜 = 高分；顺从/被动/示弱/讨好/依赖 = 低分
- "affiliation": 亲和性 —— 友好/温暖/亲近/合作/撒娇亲近 = 高分；敌对/冷漠/攻击/疏离/讥讽 = 低分
- "valence": 情绪效价 —— 积极/高兴/满足/期待 = 高分；消极/难过/愤怒/害怕/失望 = 低分；中性陈述 = 50
- "arousal": 唤醒度 —— 激动/兴奋/紧张/强烈情绪/连发感叹 = 高分；平静/低落/轻声 = 低分

关键区分（务必遵守）：
- 真正的"支配"是「从容的强势」——不慌不忙地下指令、压制、掌控，气势稳定。
- 而「虚张声势」是弱方的表现：像猫哈气、呲牙、炸毛、"色厉内荏"、嘴硬、放狠话却底气不足——这类**表面凶狠、内心害怕/紧张**的发言，应判**低 dominance、高 arousal、低 valence**（它是防御性威胁，不是真的强）。
- 反话、傲娇、调侃要按真实语气判断，不要只看表面用词；撒娇既可能是低支配（示弱）也可能高亲和（亲近），按语境定。
只输出一个 JSON 数组，不要输出任何解释或额外文字。"""


def _build_scoring_prompt(batch: list[str], start_idx: int) -> str:
    lines = "\n".join(f"{start_idx + i + 1}. {t}" for i, t in enumerate(batch))
    return (
        f"请对下面这组发言逐条标注攻受（编号见每行开头）：\n\n{lines}\n\n"
        f"输出 JSON 数组，每条对应一个发言："
    )


def _parse_score_json(raw: str) -> list[dict]:
    """解析 LLM 输出的 JSON 数组，尽量健壮：直接解析 / 提取 [...] / 逐个 {...}。"""
    import json
    text = (raw or "").strip()
    if not text:
        return []
    # 1) 直接整体解析
    try:
        arr = json.loads(text)
        if isinstance(arr, list):
            return [x for x in arr if isinstance(x, dict)]
    except Exception:
        pass
    # 2) 提取第一个 [...] 数组
    m = re.search(r"\[[\s\S]*\]", text)
    if m:
        try:
            arr = json.loads(m.group(0))
            if isinstance(arr, list):
                return [x for x in arr if isinstance(x, dict)]
        except Exception:
            pass
    # 3) 逐个找 {...} 对象
    out = []
    for m in re.finditer(r"\{[^{}]*\}", text):
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                out.append(obj)
        except Exception:
            pass
    return out


async def _llm_score_msgs(texts: list[str]) -> dict | None:
    """LLM 逐条语义标注，聚合为 {dominance, affiliation, valence, arousal}（IPC 两轴 + 情绪）。
    失败返回 None（调用方降级到关键词算法）。"""
    import asyncio
    if not texts:
        return None
    sample = texts[-40:]  # 最多 40 条（提速），保留时间顺序
    batch_size = 20       # 每批 20 条，批次数更少
    batches = [sample[i:i + batch_size] for i in range(0, len(sample), batch_size)]

    async def _score_one(bi: int, batch: list[str]) -> list[dict]:
        prompt = _build_scoring_prompt(batch, bi * batch_size)
        try:
            raw = await _llm_text(SIGEWINNE_SCORE_SYSTEM, prompt, max_tokens=8000)
            return _parse_score_json(raw)
        except Exception:
            return []

    # 多批并发标注（semaphore 已放宽），大幅缩短总耗时
    results = await asyncio.gather(*[_score_one(i, b) for i, b in enumerate(batches)])

    acc = {"dominance": [], "affiliation": [], "valence": [], "arousal": []}
    for items in results:
        for it in items:
            for key in ("dominance", "affiliation", "valence", "arousal"):
                v = it.get(key)
                if isinstance(v, (int, float)):
                    acc[key].append(float(v))
    if not acc["dominance"]:
        return None

    def _avg(lst):
        return round(sum(lst) / len(lst)) if lst else 50  # 无数据 → 50 中性

    return {
        "dominance": _avg(acc["dominance"]),
        "affiliation": _avg(acc["affiliation"]),
        "valence": _avg(acc["valence"]),
        "arousal": _avg(acc["arousal"]),
    }


# ── HTML 卡片渲染（Playwright → PNG，失败返回 None） ─────────────
def _html_escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _html_line(line: str) -> str:
    s = str(line).strip()
    if not s:
        return ""
    if s.startswith("——") or s.startswith("---"):
        return '<div class="hr"></div>'
    if s.startswith("【"):
        return f'<div class="line section">{_html_escape(s)}</div>'
    if s.startswith(("·", "-", "•")):
        return f'<div class="line bullet">{_html_escape(s)}</div>'
    idx = s.find("：")
    if 0 < idx <= 8:
        return (f'<div class="line"><span class="k">{_html_escape(s[: idx + 1])}</span>'
                f'<span class="v">{_html_escape(s[idx + 1:])}</span></div>')
    return f'<div class="line">{_html_escape(s)}</div>'


def _card_html(title: str, lines: list, *, eyebrow: str = "MELLO PETERBURG · 梅洛彼得堡",
               foot: str = "· 希格雯护士长 · 愿你的作息规律健康",
               avatar_path: str = "/opt/qq-roleplay-bot/data/avatars/3333.png") -> str:
    body = "\n".join(_html_line(ln) for ln in lines)
    # 头像：base64 内联（Playwright set_content 禁用 file://，必须内联）
    import base64
    import os
    avatar = ""
    if avatar_path and os.path.isfile(avatar_path):
        with open(avatar_path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        avatar = f'<img class="avatar" src="data:image/png;base64,{b64}" alt="希格雯">'
    return f"""<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8"><style>
* {{ margin:0; padding:0; box-sizing:border-box; }}
body {{ background:#161822; font-family:"Noto Sans CJK SC","WenQuanYi Micro Hei",sans-serif; }}
.card {{ position:relative; width:880px; padding:40px 36px 26px; background:linear-gradient(180deg,#1e202e 0%,#161822 100%);
        border:2px solid #a88e58; border-left:6px solid #d8b45c; border-radius:6px; overflow:hidden; }}
.avatar {{ position:absolute; top:18px; right:20px; width:78px; height:78px; border-radius:50%;
        border:2px solid #d8b45c; box-shadow:0 0 14px rgba(216,180,92,.35); object-fit:cover; }}
.eyebrow {{ color:#96804e; font-size:13px; letter-spacing:3px; margin-bottom:6px; }}
.title {{ color:#d8b45c; font-size:32px; font-weight:700; margin-bottom:10px; padding-right:90px; }}
.title-rule {{ height:1px; background:#a88e58; margin-bottom:14px; }}
.line {{ color:#e6e6ee; font-size:20px; line-height:1.8; margin:3px 0; word-break:break-all; }}
.section {{ color:#debe78; font-weight:700; margin-top:12px; }}
.bullet {{ color:#a0c8e8; padding-left:4px; }}
.k {{ color:#c4a878; }} .v {{ color:#e6e6ee; }}
.hr {{ height:1px; background:#565260; margin:12px 0; }}
.foot {{ color:#787c8c; font-size:13px; margin-top:20px; }}
</style></head><body><div class="card">
{avatar}
<div class="eyebrow">{_html_escape(eyebrow)}</div>
<div class="title">{_html_escape(title)}</div>
<div class="title-rule"></div>
{body}
<div class="foot">{_html_escape(foot)}</div>
</div></body></html>"""


async def _render_png(title: str, lines: list, width: int = 880) -> bytes | None:
    """用 Playwright 渲染 HTML 卡片为 PNG（fullPage 自动完整高度），失败返回 None。"""
    try:
        from playwright.async_api import async_playwright
    except Exception:
        return None
    html = _card_html(title, lines)
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-gpu"])
            try:
                page = await browser.new_page(viewport={"width": width, "height": 900}, device_scale_factor=2)
                await page.set_content(html, wait_until="load")
                try:
                    await page.evaluate("document.fonts.ready.then(() => {})")
                except Exception:
                    pass
                await page.wait_for_timeout(500)
                # fullPage 自动截取完整页面高度，避免手动测高截断
                return await page.screenshot(full_page=True, type="png")
            finally:
                await browser.close()
    except Exception:
        return None


def _card_lines(s: dict, d: dict) -> list:
    """把统计 + IPC 两轴 + 情绪 + 波动组装成卡片行。"""
    wave = _wave_chart(s)
    valence_txt = "偏积极" if d['valence'] >= 60 else "偏消极" if d['valence'] <= 40 else "中性"
    arousal_txt = "高" if d['arousal'] >= 60 else "低" if d['arousal'] <= 40 else "中"
    lines = [
        "【人际环评估】",
        f"观察时段：最近 {_window_label(s['window_h'])}　样本：{s['count']} 条",
        f"支配性：{_bar(d['dominance'])} {d['dominance']}（群内前 {100 - d['dom_pct']}%）",
        f"亲和性：{_bar(d['affiliation'])} {d['affiliation']}（群内前 {100 - d['aff_pct']}%）",
        f"定位：{_ipc_type(d['dominance'], d['affiliation'])}",
        f"情绪：效价 {d['valence']}（{valence_txt}）· 唤醒度 {d['arousal']}（{arousal_txt}）",
        f"攻值：{d['gong']}/100 · 受值 {d['shou']}/100 · 光谱 {_spectrum(d['gong'])}",
        "——",
        f"深夜率 {s['night_rate']}% · 峰值 {s['peak_hour']} 点 · 均长 {s['avg_len']} 字",
        f"攻信号 {s['gong_rate']}% · 受信号 {s['shou_rate']}% · 表情 {s['emoji_cnt']}",
        f"话题发起 {s['initiate_rate']}% · 祈使指令 {s['imperative_rate']}% · 连击 {s['burst_rate']}%",
        "——",
    ]
    lines += wave.split("\n")
    return lines


# ── 轻量 LLM 调用（串行 + 退避，避开 429） ────────────────────────
_llm_sem = None


def _get_sem():
    global _llm_sem
    if _llm_sem is None:
        import asyncio
        _llm_sem = asyncio.Semaphore(3)  # 允许 3 并发，加速批量标注
    return _llm_sem


async def _llm_text(system: str, user: str, max_tokens: int = 800) -> str:
    """调用主 LLM 生成文本。

    2026-10-15 改：不再自己拼 httpx 请求，改为复用 core.llm 的通道 ——
      · 带上 thinking=disabled（原来思考开着，把输出额度吃光导致正文被截断）
      · 带上限流兜底模型（主模型 rpm 被打满时还能出结果）
      · 退避改成短睡重试（原来 10/20/40 秒长睡，rpm 限流往往 1 秒就恢复）
    自己只保留 max_tokens 覆盖：报告体要求「七成篇幅的性格分析」，
    800 根本写不完，调用方传 2500。
    """
    import asyncio
    from core import llm as _llm

    async with aiosqlite.connect(database._db_path()) as db:
        rows = await (await db.execute("SELECT key, value FROM settings")).fetchall()
        cfg = {r[0]: (r[1] or "") for r in rows}

    # 沿用 core.llm 的端点选择与思考控制，只覆盖输出额度
    thinking_mode = (cfg.get("llm_thinking_mode") or "off").strip().lower()
    think = {"thinking": {"type": "disabled"}} if thinking_mode == "off" else {}
    try:
        temperature = float(cfg.get("llm_temperature") or 0.8)
    except (TypeError, ValueError):
        temperature = 0.8

    base = (cfg.get("llm_api_base") or "").rstrip("/")
    key = (cfg.get("llm_api_key") or "").strip()
    model = (cfg.get("llm_model") or "").strip()
    fb = (cfg.get("llm_fallback_model") or "").strip()
    if not base or not key or not model:
        raise RuntimeError("主 LLM 未配置")

    endpoints = [(base, key, model)]
    if fb and fb != model:
        endpoints.append((base, key, fb))     # 限流兜底

    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    last = None
    async with _get_sem():
        for idx, (b, k, m) in enumerate(endpoints):
            for attempt in range(4):
                try:
                    async with httpx.AsyncClient(timeout=120) as client:
                        resp = await client.post(
                            f"{b}/chat/completions",
                            headers={"Authorization": f"Bearer {k}",
                                     "Content-Type": "application/json"},
                            json={"model": m, "messages": messages,
                                  "temperature": temperature,
                                  "max_tokens": max_tokens, **think},
                        )
                    if resp.status_code == 200:
                        ch = resp.json()["choices"][0]
                        text = (ch.get("message") or {}).get("content") or ""
                        if not text:
                            last = "empty content"
                            break

                        # ═══ 截断时自动续写（2026-11-02）═══
                        # 原来只记 warning 就返回半截报告，用户看到断掉的内容。
                        # 现在最多续写 2 轮，把报告补完整。
                        if ch.get("finish_reason") == "length":
                            logger.warning("[analyzer] 报告被截断（max_tokens=%d），"
                                           "尝试续写…", max_tokens)
                            full = text
                            for _cont in range(2):
                                try:
                                    cont_msgs = [
                                        {"role": "system", "content": system},
                                        {"role": "user", "content": user},
                                        {"role": "assistant", "content": full},
                                        {"role": "user", "content":
                                         "上面这份报告被截断了，请**紧接着最后一个字**继续写，"
                                         "不要重复已有内容，不要加任何开头说明，直接续写剩余部分。"},
                                    ]
                                    async with httpx.AsyncClient(timeout=120) as c2:
                                        r2 = await c2.post(
                                            f"{b}/chat/completions",
                                            headers={"Authorization": f"Bearer {k}",
                                                     "Content-Type": "application/json"},
                                            json={"model": m, "messages": cont_msgs,
                                                  "temperature": temperature,
                                                  "max_tokens": max_tokens, **think},
                                        )
                                    if r2.status_code != 200:
                                        break
                                    ch2 = r2.json()["choices"][0]
                                    part = (ch2.get("message") or {}).get("content") or ""
                                    if not part.strip():
                                        break
                                    full += part
                                    logger.warning("[analyzer] 续写第%d轮：+%d 字（总计 %d 字）",
                                                   _cont + 1, len(part), len(full))
                                    if ch2.get("finish_reason") != "length":
                                        break   # 写完
                                except Exception as ce:
                                    logger.warning("[analyzer] 续写失败：%s", ce)
                                    break
                            return full.replace("*", "")

                        return text.replace("*", "")
                    last = f"HTTP {resp.status_code}"
                    last = f"HTTP {resp.status_code}"
                    if resp.status_code == 429:
                        await asyncio.sleep(1.0 + 0.5 * attempt)   # rpm 恢复很快，别长睡
                        continue
                    if resp.status_code in (500, 502, 503, 504):
                        await asyncio.sleep(2 * (attempt + 1))
                        continue
                    break
                except Exception as e:
                    last = repr(e)
                    await asyncio.sleep(2 * (attempt + 1))
            logger.info("[analyzer] 端点 %d/%d 失败（%s），尝试下一个", idx + 1, len(endpoints), last)
    raise RuntimeError(f"LLM 请求失败: {last}")


# ── 命令冷却 ──────────────────────────────────────────────────────
_cooldown: dict = {}


def _check_cooldown(group_id: str, target: str) -> int:
    import time
    key = f"{group_id}:{target}"
    last = _cooldown.get(key, 0)
    remain = int(60 - (time.time() - last))
    if remain > 0:
        return remain
    _cooldown[key] = time.time()
    return 0


# ── 命令处理 ──────────────────────────────────────────────────────
@analyze_cmd.handle()
async def _handle(bot: Bot, event: GroupMessageEvent):
    args = str(event.message).strip().split()
    if len(args) < 2:
        await analyze_cmd.finish(
            "《使用说明》\n用法：/分析 <QQ号或昵称> [时间范围]\n"
            "示例：/分析 123456789 或 /分析 群狐狸 一周\n"
            "时间范围：默认一天（24小时），可写 一周 / 7天 / 3天 / 12小时。"
        )
    target = args[1].strip()
    window_arg = " ".join(args[2:]) if len(args) > 2 else ""
    hours = _parse_window(window_arg)
    limit = 2000 if hours > 24 else 400
    group_id = str(event.group_id)

    if target.isdigit():
        user_id = target
        s = await _collect(group_id, user_id, hours=hours, limit=limit)
    else:
        async with aiosqlite.connect(database._db_path()) as db:
            db.row_factory = aiosqlite.Row
            # 先精确匹配昵称，命中唯一再采信；否则退到模糊匹配。
            cur = await db.execute(
                "SELECT user_id, sender_name FROM group_messages "
                "WHERE group_id=? AND sender_name = ? ORDER BY id DESC LIMIT 1",
                (group_id, target),
            )
            row = await cur.fetchone()
            if not row:
                # 模糊匹配：先看命中几个不同的人（按 QQ 去重），
                # 命中多个就必须让用户改用 QQ 号，不能猜。
                cur = await db.execute(
                    "SELECT user_id, MAX(sender_name) AS sender_name FROM group_messages "
                    "WHERE group_id=? AND sender_name LIKE ? GROUP BY user_id "
                    "ORDER BY MAX(id) DESC LIMIT 10",
                    (group_id, f"%{target}%"),
                )
                rows = await cur.fetchall()
                if len(rows) > 1:
                    cand = "\n".join(
                        f"· {r['sender_name']}（QQ {r['user_id']}）" for r in rows
                    )
                    await analyze_cmd.finish(
                        f"《心理评估报告》\n对象：{target}\n"
                        f"结论：昵称匹配到 {len(rows)} 个人，无法确定评估谁。\n"
                        f"请改用 QQ 号重新指定：\n{cand}"
                    )
                row = rows[0] if rows else None
        if not row:
            await analyze_cmd.finish(
                "《心理评估报告》\n对象：未找到\n结论：群内无此人发言记录，无法采样。"
            )
        user_id = str(row["user_id"])
        s = await _collect(group_id, user_id, hours=hours, limit=limit)

    if not s.get("found"):
        await analyze_cmd.finish(
            f"《心理评估报告》\n对象：{target}\n"
            f"结论：最近 {_window_label(hours)} 无发言记录，暂无法评估。"
        )

    remain = _check_cooldown(group_id, user_id)   # 冷却按 QQ 计，避免昵称变更或同昵称互相影响
    if remain > 0:
        await analyze_cmd.finish(
            f"《攻受属性评估报告》\n对象：{s['name']}\n"
            f"备注：护士长 60 秒内已采样过，请 {remain} 秒后再试，避免打扰其他病人。"
        )

    # 加载全群分布（相对判定基准），先算关键词兜底四维
    dist = await _load_distribution(group_id, hours=hours)
    d = _four_dim(s, dist)

    # 优先用 LLM 逐条语义标注（IPC 两轴 + 情绪），失败则回退关键词四维 d
    llm_scores = await _llm_score_msgs(s.get("texts") or [])
    if llm_scores and llm_scores.get("dominance") is not None:
        # 支配性：语义分 + 客观行为信号（话题发起/祈使/连击）融合校准
        obj_dom = _obj_dom(s)
        dom = _clamp(round((llm_scores["dominance"] or 50) * 0.7 + obj_dom * 0.3))
        # 亲和性：语义分 + 客观亲和信号融合
        obj_aff = _obj_aff(s)
        aff = _clamp(round((llm_scores["affiliation"] or 50) * 0.7 + obj_aff * 0.3))
        # 百分位用客观信号在群里的相对位置（全群做 LLM 标注成本太高，客观信号可近似）
        dom_pct = _percentile(obj_dom, dist["dom"]) if dist.get("dom") else d["dom_pct"]
        aff_pct = _percentile(obj_aff, dist["aff"]) if dist.get("aff") else d["aff_pct"]
        gong = _clamp(round(dom * 0.8 + dom_pct * 0.2), 3, 97)
        d = {
            "dominance": dom,
            "affiliation": aff,
            "valence": _clamp(round(llm_scores["valence"] or 50)),
            "arousal": _clamp(round(llm_scores["arousal"] or 50)),
            "dom_pct": dom_pct,
            "aff_pct": aff_pct,
            "gong": gong,
            "shou": 100 - gong,
            "net_pct": dom_pct,
        }

    # 0) 先取希格雯报告（并入卡片，使用已确定的 d）
    report = await _sige_report(s, group_id, d)
    # 1) 组装卡片内容：属性卡 + 报告正文
    card_lines = _card_lines(s, d) + ["——", "【希格雯观察报告】"] + [
        ln for ln in (report or "").splitlines() if ln.strip()
    ]
    png = await _render_png(f"{s['name']} · 攻受属性卡", card_lines)
    # 2) 只发图片，不发文字
    if png:
        from nonebot.adapters.onebot.v11 import MessageSegment
        await analyze_cmd.finish(MessageSegment.image(png))
    else:
        await analyze_cmd.finish(Message("（希格雯正在整理报告，图片生成失败，请稍后再试）"))
