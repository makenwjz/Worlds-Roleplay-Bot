"""角色语音合成 — 调用本地 TTS 桥接服务（经 frp 隧道）。

本地 tts_bridge.py 提供统一接口：POST /tts {"text", "character", "emotion"} → 音频字节。
角色语音映射（character → 参考音频/音色）在本地配置，服务器只按角色名调用。

配置项（settings 表）：
    voice_enabled      总开关（true/false）
    voice_base         本地 TTS 服务地址（frp 隧道，默认 http://127.0.0.1:17872）
    voice_mode         reply=对方发语音才语音回（推荐）；always=每次回复都发语音；off=关闭
    voice_prob         触发概率 0-1（默认 0.25）
    voice_cooldown_min 冷却分钟（默认 5）：全局两次语音回复的最小间隔
    voice_min_len      最短字数（默认 8）：回复短于该字数不发语音，用文字
    voice_guarantee    保底对话数（默认 6）：连续 N 次有效对话（≥min_len 字）内必定触发一次语音
    voice_force        强制语音模式（true/false，默认 false）：开启后每次回复必发语音，
                       忽略概率/最短长度/冷却/保底；不走"歪"机制，始终用角色本体音色。
                       可用 QQ 指令"开启语音模式/关闭语音模式"实时切换。
"""
import os
import json
import time
import random
import logging
import httpx

from . import database

logger = logging.getLogger("voice")

# 未绑定专属音色时的性别默认音色：女性→胡桃，男性→「博士」
DEFAULT_FEMALE_CHAR = "胡桃"
DEFAULT_MALE_CHAR = "「博士」"

# 音色表缓存（data/voice_chars.json：characters.json 的键集合）
_voice_chars_cache: set | None = None

# 全局最近一次语音发送时间（秒级时间戳），用于冷却控制
_last_voice_at: float = 0.0
# 连续未触发语音的"有效对话"计数（保底机制）
_voice_streak: int = 0

# 特殊梗音色（"歪"机制）：语音判定成功后有一定概率歪到这些角色
WARP_CHARS = ["「博士」", "「闭嘴」", "「蕉授」", "「财富蕉师」"]


def _voice_dir() -> str:
    d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "voice")
    os.makedirs(d, exist_ok=True)
    return d


async def get_voice_config() -> dict:
    return {
        "enabled": (await database.get_setting("voice_enabled", "false")).lower() in ("1", "true", "yes", "on"),
        "base": (await database.get_setting("voice_base", "http://127.0.0.1:17872")).strip().rstrip("/"),
        "mode": (await database.get_setting("voice_mode", "reply")).strip().lower() or "reply",
        "prob": max(0.0, min(1.0, float(await database.get_setting("voice_prob", "0.25")))),
        "cooldown_min": max(0, int(float(await database.get_setting("voice_cooldown_min", "5")))),
        "min_len": max(1, int(float(await database.get_setting("voice_min_len", "8")))),
        "guarantee": max(1, int(float(await database.get_setting("voice_guarantee", "6")))),
        "warp_prob": max(0.0, min(1.0, float(await database.get_setting("voice_warp_prob", "0.5")))),
        "force": (await database.get_setting("voice_force", "false")).lower() in ("1", "true", "yes", "on"),
    }


async def is_forced() -> bool:
    """是否处于强制语音模式（供调用方决定是否走歪机制）。"""
    return (await get_voice_config())["force"]


async def has_trigger_word(*texts: str) -> bool:
    """对话文本（用户消息/机器人回复）含任一触发词 → 该回复必发语音。

    触发词在 voice_trigger_words 设置里配置（逗号分隔）。命中即强制，
    不走概率/最短长度/冷却/保底。返回是否命中任一触发词。
    """
    raw = (await database.get_setting("voice_trigger_words", "")).strip()
    words = [w.strip() for w in raw.replace("，", ",").split(",") if w.strip()]
    if not words:
        return False
    for t in texts:
        if not t:
            continue
        for w in words:
            if w in t:
                return True
    return False


async def _voice_chars_set() -> set:
    """音色表（characters.json 键集合），首次加载后缓存。"""
    global _voice_chars_cache
    if _voice_chars_cache is None:
        try:
            p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "voice_chars.json")
            _voice_chars_cache = set(json.load(open(p, encoding="utf-8")))
            logger.info(f"[voice] 加载音色表 {len(_voice_chars_cache)} 个")
        except Exception as e:
            logger.warning(f"[voice] 加载音色表失败: {e}")
            _voice_chars_cache = set()
    return _voice_chars_cache


async def resolve_voice_char(persona: dict) -> str:
    """决定合成用的音色名，按优先级：
    1. voice_character 已绑定 → 直接用
    2. 否则人设名本身在音色表（有专属音色）→ 用名字
    3. 否则按性别默认：女性→胡桃，男性→「博士」，未知→胡桃（女声兜底）
    """
    vc = (persona.get("voice_character") or "").strip()
    if vc:
        return vc
    name = (persona.get("name") or "").strip()
    if name and name in await _voice_chars_set():
        return name
    gender = (persona.get("gender") or "").strip().lower()
    if gender == "male":
        logger.info(f"[voice] {name} 无专属音色，男性默认 {DEFAULT_MALE_CHAR}")
        return DEFAULT_MALE_CHAR
    logger.info(f"[voice] {name} 无专属音色，女性/未知默认 {DEFAULT_FEMALE_CHAR}")
    return DEFAULT_FEMALE_CHAR


async def maybe_warp(base_char: str) -> str:
    """语音判定成功后调用：有一定概率（默认 50%）歪到特殊梗音色。

    返回实际合成用的角色名。歪的概率为 0 或失败时返回原音色。
    """
    try:
        cfg = await get_voice_config()
        if cfg.get("warp_prob", 0.5) > 0 and random.random() < cfg["warp_prob"]:
            w = random.choice(WARP_CHARS)
            logger.info(f"[voice] 歪到特殊音色: {w} (原 {base_char})")
            return w
    except Exception as e:
        logger.warning(f"[voice] 歪机制异常: {e}")
    return base_char


async def should_voice(voice_triggered: bool, text_len: int) -> bool:
    """是否该发语音：开关 + 模式 + 概率 + 冷却 + 最短长度 + 保底。

    保底：连续 voice_guarantee（默认 6）次有效对话（文本≥min_len 字）内
    必定触发至少一次语音；触发后计数清零。
    """
    global _last_voice_at, _voice_streak
    cfg = await get_voice_config()
    if not cfg["enabled"]:
        return False
    if cfg["mode"] == "off":
        return False
    # 非有效对话（太短）不计入保底计数
    if text_len < cfg["min_len"]:
        logger.info(f"[voice] 本次不发语音：文本太短({text_len}<{cfg['min_len']})，不参与保底计数")
        return False

    now = time.time()
    in_cooldown = (now - _last_voice_at) < cfg["cooldown_min"] * 60

    # 保底：连续 N 次有效对话必定触发一次
    if _voice_streak >= cfg["guarantee"] - 1:
        if not in_cooldown:
            _voice_streak = 0
            logger.info(f"[voice] 保底触发：已连续{cfg['guarantee']}次有效对话未语音")
            return True
        # 冷却中：保留计数，冷却过后继续累计
        logger.info(f"[voice] 保底待触发但冷却中，继续累计 streak={_voice_streak}")
        _voice_streak += 1
        return False

    # 常规判定
    if cfg["mode"] == "reply" and not voice_triggered:
        _voice_streak += 1
        logger.info(f"[voice] 本次不发语音：mode=reply 且对方没发语音 (streak={_voice_streak})")
        return False
    if in_cooldown:
        _voice_streak += 1
        logger.info(f"[voice] 本次不发语音：冷却中 (streak={_voice_streak})")
        return False
    if random.random() <= cfg["prob"]:
        _voice_streak = 0
        logger.info(f"[voice] 本次发语音：len={text_len} prob={cfg['prob']} (streak 清零)")
        return True
    _voice_streak += 1
    logger.info(f"[voice] 本次不发语音：概率未中 (streak={_voice_streak}/{cfg['guarantee']})")
    return False


async def mark_voice_sent():
    """记录一次语音已发送（更新冷却时间戳）。"""
    global _last_voice_at
    _last_voice_at = time.time()


async def synthesize(character: str, text: str, emotion: str = "") -> bytes | None:
    """调本地 TTS，返回音频字节；失败返回 None（调用方降级为纯文字）。"""
    cfg = await get_voice_config()
    if not cfg["enabled"] or not text:
        return None
    try:
        async with httpx.AsyncClient(timeout=90) as client:
            r = await client.post(
                f"{cfg['base']}/tts",
                json={"text": text[:500], "character": character or "", "emotion": emotion},
            )
            if r.status_code == 200 and r.content:
                return r.content
            logger.warning(f"[voice] TTS 返回非 200: {r.status_code}")
    except Exception as e:
        logger.warning(f"[voice] TTS 调用失败: {e}")
    return None


async def save_voice(audio: bytes) -> str:
    """把音频字节存到 data/voice/，返回文件名。"""
    fname = f"voice_{int(time.time()*1000)}.mp3"
    with open(os.path.join(_voice_dir(), fname), "wb") as f:
        f.write(audio)
    return fname


async def voice_url(fname: str) -> str:
    """生成语音的 HTTP URL（NapCat 通过它拉取并发语音）。"""
    base = (await database.get_setting("voice_static_base", "http://host.docker.internal:8080")).strip().rstrip("/")
    return f"{base}/voice/{fname}"
