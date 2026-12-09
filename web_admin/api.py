"""Web API 路由 — 人设管理、设置管理、对话记录。"""
import json
import os
import re
import time
import logging
import zlib
from collections import defaultdict, deque
from fastapi import APIRouter, Depends, HTTPException, Header, Request, UploadFile, File, Form
from pydantic import BaseModel

from core import config, database

logger = logging.getLogger("web_admin")

router = APIRouter()


def _dump(model, **kw):
    """兼容 pydantic v1 / v2 的序列化。"""
    return model.model_dump(**kw) if hasattr(model, "model_dump") else model.dict(**kw)


# ── 鉴权（含失败限流）──────────────────────────────────────

# {ip: deque[timestamp]} 记录失败尝试
_failed_attempts: dict[str, deque] = defaultdict(deque)
_MAX_FAILS = 20          # 窗口内最多失败次数（10 太容易误伤：页面刷新会自动请求）
_LOCKOUT_SECONDS = 60    # 触发后锁定 60 秒（原 300 秒，用户体验太差）


def _is_locked_out(ip: str) -> bool:
    q = _failed_attempts[ip]
    now = time.time()
    while q and now - q[0] > _LOCKOUT_SECONDS:
        q.popleft()
    return len(q) >= _MAX_FAILS


def _record_failure(ip: str):
    q = _failed_attempts[ip]
    now = time.time()
    while q and now - q[0] > _LOCKOUT_SECONDS:
        q.popleft()
    q.append(now)


def _token_ok(token: str) -> bool:
    if not config.WEB_ADMIN_TOKEN:
        logger.warning("WEB_ADMIN_TOKEN 未配置，后台访问被拒绝")
        return False
    return token == config.WEB_ADMIN_TOKEN


async def _check_auth(request: Request, authorization: str = Header(default="")):
    """鉴权。

    ════ 关键修复（2026-10-29）════
    原实现先查锁定状态再验 token，导致**正确 token 也被 429 锁 5 分钟**。
    实测：用空 token 发 10 次请求后，正确 token 完全进不去后台，
    前端还把它误报成「令牌无效」，用户会以为密码错了，永远进不来。

    现在改为：**先验 token，正确就直接放行**。
    限流只拦截「猜密码」的失败尝试，不惩罚合法用户。
    """
    ip = request.client.host if request.client else "unknown"
    token = authorization.removeprefix("Bearer ").strip()

    # ① 正确 token → 直接放行，并清零失败计数
    if _token_ok(token):
        _failed_attempts.pop(ip, None)
        return

    # ② 错误 token → 才看限流
    if _is_locked_out(ip):
        raise HTTPException(status_code=429, detail="尝试次数过多，请稍后再试")
    # 到这里说明 token 错误且未锁定
    _record_failure(ip)
    raise HTTPException(status_code=401, detail="令牌无效")


# ── 请求模型 ──────────────────────────────────────────────

class PersonaIn(BaseModel):
    name: str
    nickname: str = ""
    avatar: str = ""
    description: str = ""
    system_prompt: str = ""
    world_setting: str = ""
    greeting: str = ""
    temperature: float = 0.8
    model: str = ""
    is_active: bool = True
    library: str = "未分类"
    voice_character: str = ""  # 语音音色角色（410 原神/崩铁角色之一），空则按人设名匹配


class LibraryIn(BaseModel):
    name: str
    parent: str = ""  # 上级总库（二级目录），留空则按「父·子」命名约定自动推断


class LibraryRenameIn(BaseModel):
    old_name: str
    new_name: str


class SettingsIn(BaseModel):
    """支持全量系统配置的更新请求。"""
    model_config = {"extra": "allow"}


class SessionSwitchIn(BaseModel):
    persona_id: int
    clear_history: bool = True


class VisualUpdateIn(BaseModel):
    danbooru_tag: str = ""
    gender: str = "unknown"
    ref_url: str = ""
    visual_desc: str = ""


class ProbeTestIn(BaseModel):
    target: str = "llm"   # llm | agent | gemini_draw | vision
    message: str = "请简短回复OK二字"


class CardImportIn(BaseModel):
    """角色卡导入请求 — 接受 SillyTavern v1/v2/v3 JSON 或纯角色数据。"""
    card: dict  # 完整的角色卡 JSON 对象
    library: str = "未分类"  # 导入到哪个角色库


class LibraryMoveIn(BaseModel):
    """批量/单卡移动库请求。"""
    library: str = "未分类"


# ── 角色库 ─────────────────────────────────────────────────

@router.get("/libraries", dependencies=[Depends(_check_auth)])
async def list_libraries():
    """全部角色库（含角色数量）。"""
    return await database.list_libraries()


@router.post("/libraries", dependencies=[Depends(_check_auth)])
async def create_library(body: LibraryIn):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "库名不能为空")
    await database.create_library(name, (body.parent or "").strip())
    return await database.list_libraries()


@router.put("/libraries", dependencies=[Depends(_check_auth)])
async def rename_library(body: LibraryRenameIn):
    old = body.old_name.strip()
    new = body.new_name.strip()
    if not old or not new:
        raise HTTPException(400, "库名不能为空")
    if old == new:
        return await database.list_libraries()
    await database.rename_library(old, new)
    return await database.list_libraries()


@router.delete("/libraries/{name}", dependencies=[Depends(_check_auth)])
async def delete_library(name: str):
    """删除库：库内角色移回「未分类」，不删除角色。"""
    await database.delete_library(name)
    return {"ok": True}


# ── 人设 CRUD ─────────────────────────────────────────────

# 列表页只需要展示字段。以下大字段只在编辑单个角色时才需要：
#   card_json      ~300 KB/条（原始 SillyTavern 卡）
#   voice_lines / relationship_map / system_prompt / world_setting / lore_keywords
# 实测：不裁剪时 498 个角色返回 46 MB，后台列表要 0.8 秒才出来。
# 注意：前端列表用到 nickname/temperature/model/description/world_setting/
# is_active/avatar/system_prompt/library/greeting，这些**不能裁**。
# 只裁真正的大字段：
#   card_json          ~300 KB/条（原始 SillyTavern 卡，只在编辑时用）
#   voice_lines        语音原文（可能几十 KB）
#   relationship_map   关系表
#   lore_keywords      关键词表
#   voice_fingerprint  语音指纹
_LIST_LIGHT_DROP = ("card_json", "voice_lines", "relationship_map",
                    "lore_keywords", "voice_fingerprint")
_LIST_TEXT_CAP = 200   # 列表里长文本的截断长度（够搜索/预览）


@router.get("/personas", dependencies=[Depends(_check_auth)])
async def list_personas(library: str | None = None, full: int = 0):
    """人设列表。

    full=0（默认）：轻量返回，去掉 card_json 等大字段 → 46MB 降到 ~100KB
    full=1：完整返回（兼容旧调用）
    """
    rows = (await database.list_personas(library=library.strip())
            if library and library.strip()
            else await database.list_personas())
    if full:
        return rows
    out = []
    for r in rows:
        d = dict(r) if not isinstance(r, dict) else dict(r)
        for k in _LIST_LIGHT_DROP:
            d.pop(k, None)
        # 长文本截断：列表只用于展示与搜索，完整内容走 /personas/{id}
        # 不截的话 498 个角色光 system_prompt 就 1.9MB，JSON 转义后 7.8MB。
        for k in ("system_prompt", "world_setting"):
            v = d.get(k)
            if isinstance(v, str) and len(v) > _LIST_TEXT_CAP:
                d[k] = v[:_LIST_TEXT_CAP]
                d["_truncated"] = True
        out.append(d)
    return out


@router.get("/voice-chars", dependencies=[Depends(_check_auth)])
async def list_voice_chars():
    """返回本地 TTS 音色角色列表（原神/崩铁 410 角色），供人设编辑选择。"""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "voice_chars.json")
    try:
        with open(path, encoding="utf-8") as f:
            return {"chars": json.load(f)}
    except Exception as e:
        logger.warning(f"读取 voice_chars.json 失败: {e}")
        return {"chars": []}


@router.get("/personas/{pid}", dependencies=[Depends(_check_auth)])
async def get_persona(pid: int):
    p = await database.get_persona(pid)
    if not p:
        raise HTTPException(404, "角色不存在")
    return p


@router.post("/personas", dependencies=[Depends(_check_auth)])
async def create_persona(body: PersonaIn):
    return await database.create_persona(_dump(body))


@router.put("/personas/{pid}", dependencies=[Depends(_check_auth)])
async def update_persona(pid: int, body: PersonaIn):
    p = await database.update_persona(pid, _dump(body))
    if not p:
        raise HTTPException(404, "角色不存在")
    return p


@router.post("/personas/{pid}/library", dependencies=[Depends(_check_auth)])
async def move_persona_library(pid: int, body: LibraryMoveIn):
    """把角色移动到指定库（配合前端批量移动）。"""
    p = await database.update_persona(pid, {"library": body.library.strip() or "未分类"})
    if not p:
        raise HTTPException(404, "角色不存在")
    return {"ok": True, "library": p["library"]}


@router.delete("/personas/{pid}", dependencies=[Depends(_check_auth)])
async def delete_persona(pid: int):
    ok = await database.delete_persona(pid)
    if not ok:
        raise HTTPException(404, "角色不存在")
    return {"ok": True}


# ── 角色卡导入 ──────────────────────────────────────────────

# 前端渲染 / 输出格式指令 → 导入时自动丢弃
_FORMAT_PATTERNS = [
    # 前端指令块 [XX]（先删，行级模式才能匹配到干净行首）
    r"\[(?:Format|Output|Rendering|Display|Frontend|HTML|Markdown|CSS|Style|Styles|Character Sheet|System Note|API|Tool|Command|Notes?|OOC|Meta)[\s\S]*?\]",
    # 前端指令块 <xx>…</xx>
    r"<(?:format|output|rendering|display|style|html|css|markdown)[^>]*>[\s\S]*?</(?:format|output|rendering|display|style|html|css|markdown)>",
    r"<(?:style|script)[^>]*>[\s\S]*?</(?:style|script)>",
    # 中文段落级
    r"输出格式[\s\S]*?(?=\n\n|\Z)",
    r"回复格式[\s\S]*?(?=\n\n|\Z)",
    r"格式要求[\s\S]*?(?=\n\n|\Z)",
    r"回复规则[\s\S]*?(?=\n\n|\Z)",
    r"对话规则[\s\S]*?(?=\n\n|\Z)",
    r"消息格式[\s\S]*?(?=\n\n|\Z)",
    r"渲染格式[\s\S]*?(?=\n\n|\Z)",
    r"前端格式[\s\S]*?(?=\n\n|\Z)",
    r"输出规则[\s\S]*?(?=\n\n|\Z)",
    r"回复要求[\s\S]*?(?=\n\n|\Z)",
    r"角色扮演格式[\s\S]*?(?=\n\n|\Z)",
    r"格式指令[\s\S]*?(?=\n\n|\Z)",
    r"展示格式[\s\S]*?(?=\n\n|\Z)",
    # 中文行级（整行丢弃，避免残留半行文字）
    r"(?m)^\s*[^\n]*[Mm]arkdown[^\n]*$",
    r"(?m)^\s*[^\n]*粗体[^\n]*$",
    r"(?m)^\s*[^\n]*斜体[^\n]*$",
    r"(?m)^\s*[^\n]*HTML[^\n]*$",
    r"(?m)^\s*[^\n]*CSS[^\n]*$",
    r"禁止以.*\n",
    r"必须以.*\n",
    r"请不要.*\n",
    r"不要.*\n",
    # 英文段落级
    r"Output Format[\s\S]*?(?=\n\n|\Z)",
    r"Reply Format[\s\S]*?(?=\n\n|\Z)",
    r"Formatting[\s\S]*?(?=\n\n|\Z)",
    r"Output Style[\s\S]*?(?=\n\n|\Z)",
    r"Response Style[\s\S]*?(?=\n\n|\Z)",
    r"Reply Style[\s\S]*?(?=\n\n|\Z)",
    r"Formatting Rules[\s\S]*?(?=\n\n|\Z)",
]


def _strip_format(text: str) -> str:
    """丢弃前端渲染 / 输出格式指令，清理多余空行。"""
    for pattern in _FORMAT_PATTERNS:
        text = re.sub(pattern, "", text, flags=re.IGNORECASE)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _parse_card(card: dict) -> dict:
    """解析 SillyTavern v1/v2/v3（含经典 TavernAI）角色卡，返回标准化 persona 数据。

    支持：
    - v1: {name, description, personality, scenario, first_mes, mes_example, ...}
    - v2: {"spec": "chara_card_v2", "data": {...}}，含 system_prompt / post_history_instructions / alternate_greetings / world
    - v3: 同上 + nick / character_book（内嵌世界书，自动导入为世界观）
    - 经典 TavernAI: {char_name, char_persona, world_scenario, char_greeting, example_dialogue}

    自动分离：
    - 角色描述 / 性格 / 场景 / 示例 → system_prompt
    - 世界观（character_book 世界书 → world_scenario → description 内标记段）→ world_setting
    - 前端渲染 / 输出格式指令 → 自动丢弃
    """
    # v2/v3: {"spec": "chara_card_v2", "data": {...}}；v1 / TavernAI: 扁平字段
    if "data" in card and isinstance(card["data"], dict):
        data = card["data"]
    else:
        data = card

    name = (data.get("name") or data.get("char_name") or "").strip()
    if not name:
        raise HTTPException(400, "角色卡缺少 name 字段")

    nickname = (data.get("nick") or name).strip()

    raw_description = data.get("description", "") or data.get("char_persona", "") or ""
    personality = data.get("personality", "") or ""
    scenario = data.get("scenario", "") or ""
    world_scenario = data.get("world_scenario", "") or ""
    mes_example = data.get("mes_example", "") or data.get("example_dialogue", "") or ""
    sys_prompt = data.get("system_prompt", "") or ""
    post_history = data.get("post_history_instructions", "") or ""
    first_mes = data.get("first_mes", "") or data.get("char_greeting", "") or ""
    creator_notes = data.get("creator_notes", "") or ""
    talkativeness = data.get("talkativeness", 0.5)

    # ── 世界观分离 ────────────────────────────────
    world_setting = ""
    character_desc = raw_description

    # 1) v3 内嵌世界书 character_book（SillyTavern Lorebook）—— 最可靠
    char_book = data.get("character_book")
    if not isinstance(char_book, dict):
        char_book = (data.get("extensions") or {}).get("character_book")
    if isinstance(char_book, dict) and char_book.get("entries"):
        entries = []
        for e in char_book["entries"]:
            if not isinstance(e, dict) or not e.get("content"):
                continue
            content = str(e["content"]).strip()
            if not content:
                continue
            keys = [str(k) for k in (e.get("keys") or []) if k]
            header = f"【触发词：{' / '.join(keys)}】" if keys else ""
            entries.append(f"{header}\n{content}" if header else content)
        if entries:
            book_name = (char_book.get("name") or "").strip()
            if book_name:
                entries.insert(0, f"世界书：{book_name}")
            world_setting = "\n\n".join(entries)
            # 有世界书时 description 整体作为角色描述，不再分割
            character_desc = raw_description

    # 2) 经典 TavernAI world_scenario
    if not world_setting and world_scenario:
        world_setting = world_scenario

    # 3) 兜底：description 内嵌世界观标记段（中英文常见写法）
    if not world_setting:
        world_markers = [
            # 中文
            "世界观", "世界设定", "世界背景", "背景设定", "世界介绍",
            "设定集", "世界体系", "世界观设定", "世界线", "世界背景设定",
            "背景世界观", "世界观背景",
            # 英文
            "World Setting", "Worldbuilding", "Lore", "World Info",
            "Setting:", "World:", "Lore:", "Background:",
            # 分隔符风格
            "[World]", "[Lore]", "[Setting]", "[世界观]", "[世界设定]",
        ]
        lines = raw_description.split("\n")
        world_start = -1
        for i, line in enumerate(lines):
            stripped = line.strip().lower()
            for marker in world_markers:
                if stripped.startswith(marker.lower()) or stripped == marker.lower():
                    world_start = i
                    break
            if world_start >= 0:
                break
        if world_start >= 0:
            character_desc = "\n".join(lines[:world_start]).strip()
            world_lines = lines[world_start:]
            if world_lines and any(
                world_lines[0].strip().lower().startswith(m.lower())
                for m in world_markers
            ):
                world_lines = world_lines[1:]
            world_setting = "\n".join(world_lines).strip()
            if world_setting:
                world_setting = world_setting.lstrip("\n-—-=# ")
        elif len(raw_description) > 500:
            # description 本身是长文本，检查常见分隔符
            for sep in ["\n---\n", "\n===\n", "\n***\n", "\n━━"]:
                parts = raw_description.split(sep, 1)
                if len(parts) == 2 and len(parts[0]) > 50 and len(parts[1]) > 50:
                    character_desc = parts[0].strip()
                    world_setting = parts[1].strip()
                    break

    # ── 丢弃前端渲染 / 输出格式指令 ──────────────
    sys_prompt = _strip_format(sys_prompt)
    post_history = _strip_format(post_history)
    world_setting = _strip_format(world_setting)

    # ── 组装 system_prompt ─────────────────────────
    parts = []
    if character_desc:
        parts.append(f"[角色描述]\n{character_desc.strip()}")
    if personality:
        parts.append(f"[性格]\n{personality.strip()}")
    if scenario:
        parts.append(f"[场景]\n{scenario.strip()}")
    if sys_prompt:
        parts.append(f"[角色系统提示]\n{sys_prompt}")
    if post_history:
        parts.append(f"[剧情后指令]\n{post_history}")
    if creator_notes:
        parts.append(f"[创作者备注]\n{creator_notes.strip()}")
    if mes_example:
        cleaned = mes_example.replace("{{char}}", name).replace("{{user}}", "用户")
        cleaned = cleaned.replace("<START>", "\n---\n")
        parts.append(f"[对话示例]\n{cleaned.strip()}")

    system_prompt = "\n\n".join(parts)

    # 备用问候语
    alt_greetings = data.get("alternate_greetings", [])
    if first_mes and alt_greetings:
        greeting = first_mes + "\n\n[备用问候]\n" + "\n".join(alt_greetings)
    else:
        greeting = first_mes

    try:
        temperature = float(talkativeness) if talkativeness else 0.8
        temperature = min(2.0, max(0.0, temperature))
    except (TypeError, ValueError):
        temperature = 0.8

    return {
        "name": name,
        "nickname": nickname,
        "description": (creator_notes or character_desc or nickname)[:100],
        "system_prompt": system_prompt,
        "world_setting": world_setting,
        "greeting": greeting,
        "temperature": temperature,
        "model": "",
        "is_active": 1,
        "card_json": json.dumps(card, ensure_ascii=False),
    }


@router.post("/personas/import", dependencies=[Depends(_check_auth)])
async def import_card(body: CardImportIn):
    """导入 SillyTavern 角色卡 JSON，自动创建角色。"""
    try:
        persona_data = _parse_card(body.card)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"解析角色卡失败: {e}")

    persona_data["library"] = (body.library or "未分类").strip() or "未分类"
    persona = await database.create_persona(persona_data)
    return persona


_PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _parse_png_card(data: bytes) -> dict:
    """解析 SillyTavern PNG 角色卡：从 PNG 的 tEXt/zTXt/iTXt 块中提取 chara JSON。"""
    if not data.startswith(_PNG_SIG):
        raise HTTPException(400, "不是有效的 PNG 文件")
    pos = 8
    while pos + 8 <= len(data):
        length = int.from_bytes(data[pos:pos + 4], "big")
        ctype = data[pos + 4:pos + 8].decode("latin1")
        chunk = data[pos + 8:pos + 8 + length]
        if length > 16 * 1024 * 1024:
            break
        if ctype in ("tEXt", "zTXt", "iTXt"):
            try:
                card = _png_text_value(ctype, chunk)
            except Exception:
                card = None
            if card is not None:
                return card
        pos += 12 + length
    raise HTTPException(400, "PNG 中未找到角色卡数据（缺少 chara 文本块）")


def _png_text_value(ctype: str, chunk: bytes) -> dict | None:
    """从单个 PNG 文本块提取 chara JSON；不是 chara 块或损坏时返回 None。"""
    if ctype == "tEXt":
        key, _, text = chunk.decode("latin1").partition("\x00")
        if key != "chara":
            return None
        try:
            return json.loads(text)
        except Exception:
            import base64 as _b64
            return json.loads(_b64.b64decode(text).decode("utf-8"))
    if ctype == "zTXt":
        key, _, rest = chunk.partition(b"\x00")
        if key != b"chara" or not rest:
            return None
        if rest[:1] != b"\x00":  # 压缩方法：0 = deflate
            return None
        return json.loads(zlib.decompress(rest[1:]).decode("utf-8"))
    # iTXt: keyword\x00 compression_flag(1B) compression_method(1B) lang\x00 translated_keyword\x00 text
    try:
        parts = chunk.split(b"\x00", 3)
        if len(parts) < 4 or parts[0].decode("latin1") != "chara":
            return None
        flag, method = parts[1][:1], parts[1][1:2]
        text = parts[3]
        if flag == b"\x01" and method == b"\x00":
            text = zlib.decompress(text)
        return json.loads(text.decode("utf-8"))
    except Exception:
        return None


@router.post("/personas/import_png", dependencies=[Depends(_check_auth)])
async def import_png_card(file: UploadFile = File(...), library: str = Form("未分类")):
    """导入 SillyTavern PNG 角色卡（chara 块），自动创建角色。"""
    data = await file.read()
    try:
        card = _parse_png_card(data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"解析 PNG 角色卡失败: {e}")

    persona_data = _parse_card(card)
    persona_data["library"] = (library or "未分类").strip() or "未分类"
    persona = await database.create_persona(persona_data)
    return persona


# ── 设置（覆盖全部 120+ 运行项，仅对密钥/密码打码）──────────

_SECRET_FIELDS = {
    "llm_api_key", "llm_primary_key", "agent_api_key",
    "vision_custom_key", "gemini_draw_key", "latent_draw_key",
    "nai_draw_key", "napcat_http_token", "nsfw_site_password",
}

_ALLOWED_SETTINGS = {
    # 主聊天 LLM
    "llm_api_base", "llm_api_key", "llm_model", "llm_fallback_model",
    "llm_primary_base", "llm_primary_key", "llm_primary_model",
    "llm_temperature", "llm_max_history", "llm_max_tokens",
    "llm_thinking_mode", "llm_thinking_budget",
    "llm_web_enabled", "llm_politics_guard",
    "llm_emoji_keep_prob", "llm_max_segments", "llm_max_segments_busy",
    "llm_reply_busy_count", "llm_reply_busy_window_sec",
    "jailbreak_prompt", "living_prompt", "private_action_mode",
    # 视觉识图
    "vision_enabled", "vision_api_base", "vision_model", "vision_custom_key",
    # 双引擎画图 & 图站
    "draw_engine", "draw_daily_limit", "draw_jailbreak_prompt",
    "gemini_draw_model", "gemini_draw_base", "gemini_draw_key",
    "latent_draw_base", "latent_draw_key",
    "nsfw_site_password",
    # 考据 Agent + 三界档案（灰眸 / 德缪歌 / Fairy）
    "agent_api_base", "agent_api_key", "agent_model",
    "agent_max_turns", "agent_max_calls", "agent_budget_sec",
    "agent_max_tokens", "agent_temperature",
    "lore_v2_enabled", "lore_v2_budget",
    "huimou_enabled", "huimou_engine", "huimou_agent_enabled",
    "huimou_model", "huimou_lite_model", "huimou_temperature",
    "huimou_max_docs", "huimou_quote_docs", "huimou_local_corpus",
    "huimou_image_mode", "huimou_image_scale", "huimou_longform_enabled",
    "huimou_groups",
    "demiu_enabled", "demiu_engine", "demiu_model", "demiu_lite_model",
    "demiu_temperature", "demiu_max_docs", "demiu_image_mode",
    "demiu_image_scale", "demiu_longform_enabled", "demiu_groups",
    "fairy_enabled", "fairy_engine", "fairy_model", "fairy_lite_model",
    "fairy_temperature", "fairy_max_docs", "fairy_local_chars",
    "fairy_max_chars", "fairy_max_msgs", "fairy_image_mode",
    "fairy_image_scale", "fairy_web_search", "fairy_longform_enabled",
    "fairy_groups",
    # 群聊主动发言
    "active_chat_enabled", "active_chat_dry_run",
    "active_chat_min_cooldown_min", "active_chat_max_cooldown_min",
    "active_chat_prob", "active_chat_reply_chance",
    "active_chat_join_threshold", "active_chat_daily_cap",
    "active_chat_min_gap_min", "active_chat_check_min", "active_chat_check_max",
    "active_chat_quiet_start", "active_chat_quiet_end",
    "active_chat_group_mode", "active_chat_groups", "active_chat_persona_quiet",
    # 记忆与用户分析
    "memory_analyze_enabled", "memory_analyze_model", "memory_analyze_threshold",
    "memory_max_new_msgs", "memory_min_interval_sec", "memory_analyze_blacklist",
    "analyze_groups", "known_user_facts",
    # 视频解析
    "video_dl_mode", "video_whitelist_groups", "video_blacklist_groups",
    # 群赞互动
    "like_enabled", "like_times", "like_daily_limit",
    "like_cooldown_sec", "like_reply_enabled",
    # 语音 TTS
    "voice_enabled", "voice_base", "voice_mode", "voice_prob",
    "voice_cooldown_min", "voice_min_len", "voice_guarantee",
    "voice_warp_prob", "voice_force", "voice_trigger_words",
    # 协议端与杂项
    "napcat_container", "napcat_http_port", "napcat_http_token",
    "obey_keyword", "submit_audit_group",
}


def _mask_settings(raw: dict) -> dict:
    out = dict(raw)
    for k in _SECRET_FIELDS:
        if out.get(k):
            out[k] = "********"
    return out


@router.get("/settings", dependencies=[Depends(_check_auth)])
async def get_settings():
    s = await database.get_all_settings()
    return _mask_settings(s)


@router.put("/settings", dependencies=[Depends(_check_auth)])
async def update_settings(body: SettingsIn):
    data = _dump(body, exclude_none=True)
    updated = []
    for k, v in data.items():
        if k not in _ALLOWED_SETTINGS:
            continue
        if k in _SECRET_FIELDS:
            if v in ("", "********"):
                continue
            if v == "__CLEAR__":
                v = ""
        if isinstance(v, bool):
            v = str(v).lower()
        await database.set_setting(k, str(v))
        updated.append(k)
    return {"ok": True, "updated": len(updated), "settings": _mask_settings(await database.get_all_settings())}


# ── 对话记录 ──────────────────────────────────────────────

@router.get("/conversations", dependencies=[Depends(_check_auth)])
async def list_conversations(session_id: str | None = None, limit: int = 100):
    return await database.list_conversations(session_id, limit)


@router.delete("/conversations/{session_id}", dependencies=[Depends(_check_auth)])
async def clear_session_conversations(session_id: str):
    await database.clear_history(session_id)
    return {"ok": True, "session_id": session_id}


# ── 健康检查 ──────────────────────────────────────────────

@router.get("/health", include_in_schema=False)
async def health_check():
    return {"status": "ok"}


# ── 重启机器人 ────────────────────────────────────────────

@router.post("/restart", dependencies=[Depends(_check_auth)])
async def restart_bot():
    """重启 bot 服务（仅 Linux systemd 环境，如 systemctl restart qq-roleplay-bot）。"""
    import asyncio
    import subprocess
    import sys

    if sys.platform.startswith("win"):
        raise HTTPException(400, "Windows 环境不支持远程重启，请手动重启 bot")

    async def _do_restart():
        await asyncio.sleep(0.3)  # 先让当前响应返回
        try:
            subprocess.run(
                ["systemctl", "restart", "qq-roleplay-bot"],
                capture_output=True, timeout=30,
            )
        except Exception:
            pass

    asyncio.create_task(_do_restart())
    return {"ok": True, "message": "重启已触发，约 10 秒后恢复"}


# ── 令牌验证 ──────────────────────────────────────────────

@router.post("/auth")
async def verify_token(request: Request, authorization: str = Header(default="")):
    ip = request.client.host if request.client else "unknown"
    if _is_locked_out(ip):
        raise HTTPException(status_code=429, detail="尝试次数过多，请稍后再试")
    token = authorization.removeprefix("Bearer ").strip()
    if not _token_ok(token):
        _record_failure(ip)
        raise HTTPException(401, "令牌无效")
    _failed_attempts[ip].clear()
    return {"ok": True}


# ── 数据源中心（IP 角色还原管线）───────────────────────────

from franchise import db as fdb  # noqa: E402
from franchise import sync  # noqa: E402
from franchise import verify  # noqa: E402
from franchise.sources import SOURCES  # noqa: E402


@router.get("/franchise/status", dependencies=[Depends(_check_auth)])
async def franchise_status():
    fdb.migrate()
    sources = []
    for name, src in SOURCES.items():
        st = fdb.get_franchise_state(name)
        sources.append({
            "name": name,
            "display": getattr(src, "display", name),
            "canon_version": (st or {}).get("canon_version", ""),
            "last_check": (st or {}).get("last_check", ""),
        })
    return {"ok": True, "sources": sources, "logs": fdb.list_sync_logs(30),
            "counts": fdb.count_personas_by_source()}


@router.post("/franchise/import_library", dependencies=[Depends(_check_auth)])
async def franchise_import_library():
    """把既有官方导入人设卡纳入管线管理（打 source 标签）。"""
    from franchise import library_import
    try:
        stat = library_import.import_library()
        return {"ok": True, "stat": stat}
    except Exception as e:
        raise HTTPException(500, f"导入失败: {e}")


@router.get("/franchise/characters", dependencies=[Depends(_check_auth)])
async def franchise_characters(franchise: str = "genshin", q: str = ""):
    try:
        chars = await sync.list_characters(franchise, q)
    except Exception as e:
        raise HTTPException(502, f"数据源访问失败: {e}")
    return {"ok": True, "total": len(chars), "characters": chars}


@router.post("/franchise/sync", dependencies=[Depends(_check_auth)])
async def franchise_sync(payload: dict):
    import asyncio as _asyncio

    franchise = payload.get("franchise", "genshin")
    name = payload.get("name", "").strip()
    dry = bool(payload.get("dry", False))
    if franchise not in SOURCES:
        raise HTTPException(400, f"未知数据源: {franchise}")
    if not name:
        raise HTTPException(400, "需要角色名")

    async def _task():
        try:
            result = await sync.sync_character(franchise, name, apply=not dry)
            if dry:
                fdb.log_sync(franchise, "character", name, "draft", "蒸馏草稿已生成")
            else:
                fdb.log_sync(franchise, "character", name, "ok",
                             f"已入库 persona id={result['persona'].get('id')}")
        except Exception as e:
            fdb.log_sync(franchise, "character", name, "error", str(e))

    _asyncio.create_task(_task())
    return {"ok": True, "message": f"已开始同步「{name}」（{'草稿' if dry else '入库'}）"}


@router.get("/franchise/logs", dependencies=[Depends(_check_auth)])
async def franchise_logs(limit: int = 50):
    return {"ok": True, "logs": fdb.list_sync_logs(limit)}


@router.get("/franchise/verify", dependencies=[Depends(_check_auth)])
async def franchise_verify(franchise: str = "genshin", refresh: bool = False):
    """官网验证：用米哈游官方内容 API 核验已蒸馏角色。"""
    try:
        report = await verify.verify(franchise, refresh=refresh)
        return {"ok": True, "report": report}
    except Exception as e:
        raise HTTPException(502, f"官网验证失败: {e}")

# ── 运行总览（Dashboard）─────────────────────────────────

@router.get("/overview", dependencies=[Depends(_check_auth)])
async def get_overview():
    import asyncio, shutil, sqlite3, httpx

    s = await database.get_all_settings()

    # 1) OneBot 登录态
    bot_info = {"online": False, "user_id": "", "nickname": ""}
    try:
        port = (s.get("napcat_http_port") or "3000").strip()
        tok = (s.get("napcat_http_token") or "").strip()
        hdrs = {"Authorization": f"Bearer {tok}"} if tok else {}
        async with httpx.AsyncClient(timeout=3) as cli:
            r = await cli.get(f"http://127.0.0.1:{port}/get_login_info", headers=hdrs)
            if r.status_code == 200:
                d = (r.json().get("data") or {})
                bot_info = {
                    "online": bool(d.get("user_id")),
                    "user_id": str(d.get("user_id") or ""),
                    "nickname": str(d.get("nickname") or ""),
                }
    except Exception:
        pass

    # 2) 系统资源（内存 / 磁盘 / 运行时长）
    sys_info = {}
    try:
        du = shutil.disk_usage("/")
        sys_info["disk_total_gb"] = round(du.total / (1024**3), 1)
        sys_info["disk_used_gb"] = round(du.used / (1024**3), 1)
        sys_info["disk_free_gb"] = round(du.free / (1024**3), 1)
        sys_info["disk_pct"] = round(du.used * 100.0 / du.total, 1)
    except Exception:
        pass
    try:
        mem = {}
        with open("/proc/meminfo", encoding="utf-8") as f:
            for ln in f:
                parts = ln.split()
                if len(parts) >= 2:
                    mem[parts[0].rstrip(":")] = int(parts[1])
        mt = mem.get("MemTotal", 0)
        ma = mem.get("MemAvailable", 0)
        if mt > 0:
            sys_info["mem_total_mb"] = round(mt / 1024)
            sys_info["mem_avail_mb"] = round(ma / 1024)
            sys_info["mem_used_mb"] = round((mt - ma) / 1024)
            sys_info["mem_pct"] = round((mt - ma) * 100.0 / mt, 1)
        with open("/proc/uptime", encoding="utf-8") as f:
            up_sec = int(float(f.read().split()[0]))
            sys_info["uptime_days"] = up_sec // 86400
            sys_info["uptime_hours"] = (up_sec % 86400) // 3600
    except Exception:
        pass

    # 3) 数据库与三大考据语料库统计
    def _read_db_stats():
        stats = {}
        corpus = {}
        base_data = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
        try:
            c = sqlite3.connect(f"file:{os.path.join(base_data, 'bot.db')}?mode=ro", uri=True, timeout=5)
            stats["personas"] = c.execute("SELECT COUNT(*) FROM personas").fetchone()[0]
            stats["libraries"] = c.execute("SELECT COUNT(*) FROM libraries").fetchone()[0]
            stats["sessions"] = c.execute("SELECT COUNT(*) FROM session_state").fetchone()[0]
            stats["conversations"] = c.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
            stats["group_messages"] = c.execute("SELECT COUNT(*) FROM group_messages").fetchone()[0]
            try:
                stats["visuals_total"] = c.execute("SELECT COUNT(*) FROM character_visuals").fetchone()[0]
                stats["visuals_ref"] = c.execute("SELECT COUNT(*) FROM character_visuals WHERE ref_url != ''").fetchone()[0]
                stats["visuals_tag"] = c.execute("SELECT COUNT(*) FROM character_visuals WHERE danbooru_tag != ''").fetchone()[0]
            except Exception:
                stats["visuals_total"] = stats["visuals_ref"] = stats["visuals_tag"] = 0
            c.close()
        except Exception:
            pass

        for key, rel, sql in [
            ("lore_v2_worlds", "lore_v2/lore_v2.db", "SELECT world, COUNT(*) FROM doc GROUP BY world"),
            ("lore_v2_chunks", "lore_v2/lore_v2.db", "SELECT COUNT(*) FROM chunk"),
            ("gi_corpus", "gi_corpus/gi_corpus.db", "SELECT COUNT(*) FROM docs"),
            ("hsr_corpus", "hsr_corpus/hsr_corpus.db", "SELECT COUNT(*) FROM docs"),
            ("zzz_corpus", "zzz_corpus/zzz_corpus.db", "SELECT COUNT(*) FROM docs"),
        ]:
            fp = os.path.join(base_data, rel)
            if not os.path.isfile(fp):
                continue
            try:
                cc = sqlite3.connect(f"file:{fp}?mode=ro", uri=True, timeout=5)
                rows = cc.execute(sql).fetchall()
                cc.close()
                if key == "lore_v2_worlds":
                    for w, cnt in rows:
                        corpus[f"lore_v2_{w}"] = cnt
                else:
                    corpus[key] = rows[0][0] if rows else 0
            except Exception:
                pass
        return stats, corpus

    stats, corpus = await asyncio.to_thread(_read_db_stats)

    return {
        "ok": True,
        "bot": bot_info,
        "system": sys_info,
        "stats": stats,
        "corpus": corpus,
        "active_models": {
            "llm_model": s.get("llm_model", ""),
            "llm_fallback_model": s.get("llm_fallback_model", ""),
            "agent_model": s.get("agent_model", ""),
            "draw_engine": s.get("draw_engine", "auto"),
            "gemini_draw_model": s.get("gemini_draw_model", "") or "agy-gemini-3.1-flash-image",
            "vision_model": s.get("vision_model", ""),
            "huimou_engine": s.get("huimou_engine", "agent"),
            "demiu_engine": s.get("demiu_engine", "agent"),
            "fairy_engine": s.get("fairy_engine", "agent"),
        },
    }


# ── 活跃群/私聊会话管理 ────────────────────────────────────

@router.get("/sessions", dependencies=[Depends(_check_auth)])
async def list_sessions():
    import asyncio, sqlite3
    base_data = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")

    def _query():
        c = sqlite3.connect(f"file:{os.path.join(base_data, 'bot.db')}?mode=ro", uri=True, timeout=5)
        c.row_factory = sqlite3.Row
        rows = c.execute(
            """SELECT s.session_id, s.current_persona_id,
                      p.name AS persona_name, p.library AS persona_library,
                      (SELECT COUNT(*) FROM conversations cv WHERE cv.session_id = s.session_id) AS conv_count,
                      (SELECT MAX(created_at) FROM conversations cv WHERE cv.session_id = s.session_id) AS last_active
               FROM session_state s
               LEFT JOIN personas p ON s.current_persona_id = p.id
               ORDER BY last_active DESC, s.session_id ASC"""
        ).fetchall()
        c.close()
        return [dict(r) for r in rows]

    return {"ok": True, "sessions": await asyncio.to_thread(_query)}


@router.put("/sessions/{session_id}", dependencies=[Depends(_check_auth)])
async def switch_session_persona(session_id: str, body: SessionSwitchIn):
    p = await database.get_persona(body.persona_id)
    if not p:
        raise HTTPException(404, "目标角色不存在")
    await database.set_current_persona(session_id, body.persona_id)
    if body.clear_history:
        await database.clear_history(session_id)
    return {"ok": True, "session_id": session_id, "persona_id": body.persona_id, "persona_name": p["name"]}


# ── 角色视觉立绘库（character_visuals）─────────────────────

@router.get("/visuals", dependencies=[Depends(_check_auth)])
async def list_visuals(q: str = "", work: str = "", only_missing_ref: int = 0, limit: int = 120, offset: int = 0):
    import asyncio, sqlite3
    base_data = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
    limit = max(1, min(300, limit))
    offset = max(0, offset)

    def _query():
        c = sqlite3.connect(f"file:{os.path.join(base_data, 'bot.db')}?mode=ro", uri=True, timeout=5)
        c.row_factory = sqlite3.Row
        conds, vals = [], []
        if q.strip():
            like = f"%{q.strip()}%"
            conds.append("(name LIKE ? OR danbooru_tag LIKE ? OR work_cn LIKE ? OR visual_desc LIKE ?)")
            vals.extend([like, like, like, like])
        if work.strip():
            conds.append("work_cn = ?")
            vals.append(work.strip())
        if only_missing_ref:
            conds.append("(ref_url IS NULL OR ref_url = '')")
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        total = c.execute(f"SELECT COUNT(*) FROM character_visuals {where}", vals).fetchone()[0]
        rows = c.execute(
            f"SELECT * FROM character_visuals {where} ORDER BY (ref_url != '') DESC, name ASC LIMIT ? OFFSET ?",
            (*vals, limit, offset),
        ).fetchall()
        works = [r[0] for r in c.execute("SELECT DISTINCT work_cn FROM character_visuals WHERE work_cn != '' ORDER BY work_cn").fetchall()]
        c.close()
        return total, works, [dict(r) for r in rows]

    total, works, items = await asyncio.to_thread(_query)
    return {"ok": True, "total": total, "works": works, "items": items}


@router.put("/visuals/{name}", dependencies=[Depends(_check_auth)])
async def update_visual(name: str, body: VisualUpdateIn):
    import asyncio, hashlib, sqlite3
    from datetime import datetime
    base_data = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")

    def _save():
        c = sqlite3.connect(os.path.join(base_data, "bot.db"), timeout=30)
        c.execute("PRAGMA busy_timeout=30000")
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur = c.execute(
            """UPDATE character_visuals
               SET danbooru_tag = ?, gender = ?, ref_url = ?, visual_desc = ?, updated_at = ?
               WHERE name = ?""",
            (body.danbooru_tag.strip(), body.gender.strip() or "unknown",
             body.ref_url.strip(), body.visual_desc.strip(), now, name),
        )
        c.commit()
        n = cur.rowcount
        c.close()
        # 清理该角色的本地参考图缓存，下次出图自动拉新图
        key_hash = hashlib.sha1(name.strip().encode("utf-8")).hexdigest()[:16]
        ref_fp = os.path.join(base_data, "char_refs", f"{key_hash}.jpg")
        if os.path.isfile(ref_fp):
            try:
                os.remove(ref_fp)
            except Exception:
                pass
        return n

    n = await asyncio.to_thread(_save)
    if n == 0:
        raise HTTPException(404, f"视觉档案中未找到角色「{name}」")
    return {"ok": True, "name": name}


@router.post("/visuals/sync", dependencies=[Depends(_check_auth)])
async def sync_visuals():
    """后台异步运行 build_char_visuals.py 刷新原神/崩铁/绝区零官方立绘与标签。"""
    import asyncio, sys
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = os.path.join(root_dir, "tools", "build_char_visuals.py")
    if not os.path.isfile(script):
        raise HTTPException(404, "同步脚本不存在")
    proc = await asyncio.create_subprocess_exec(
        sys.executable, script,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        cwd=root_dir,
    )
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=90)
    txt = (out or b"").decode("utf-8", errors="ignore")
    if proc.returncode != 0:
        raise HTTPException(500, f"同步失败: {txt[-300:]}")
    return {"ok": True, "output": txt[-800:]}


# ── 在线模型探测 & 连通性测试 ──────────────────────────────

@router.get("/models/probe", dependencies=[Depends(_check_auth)])
async def probe_station_models(target: str = "llm"):
    """一键查询主 LLM 站或 Agent 站当前可用模型列表（自动区分图片模型与文本模型）。"""
    import httpx
    s = await database.get_all_settings()
    if target == "agent":
        base = (s.get("agent_api_base") or "").strip().rstrip("/")
        key = (s.get("agent_api_key") or "").strip()
    else:
        base = (s.get("llm_api_base") or "").strip().rstrip("/")
        key = (s.get("llm_api_key") or "").strip()
    if not base or not key:
        raise HTTPException(400, f"未配置 {target} 的 API 地址或密钥")

    try:
        async with httpx.AsyncClient(timeout=12) as cli:
            r = await cli.get(f"{base}/models", headers={"Authorization": f"Bearer {key}"})
            if r.status_code != 200:
                raise HTTPException(502, f"站点返回 HTTP {r.status_code}: {r.text[:160]}")
            data = r.json()
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"查询模型列表失败: {type(e).__name__}: {str(e)[:120]}")

    raw_models = [m.get("id") for m in (data.get("data") or []) if isinstance(m, dict) and m.get("id")]
    # 去重基础模型名（保留原完整列表同时提供清爽分组）
    img_kws = ("image", "imagen", "banana", "flux", "draw", "seedream", "dall", "u1.6")
    image_models = sorted([m for m in raw_models if any(k in m.lower() for k in img_kws)])
    text_models = sorted([m for m in raw_models if m not in set(image_models) and not m.startswith(("假流式-", "抗截断-"))])
    return {
        "ok": True,
        "target": target,
        "base": base,
        "total": len(raw_models),
        "image_models": image_models,
        "text_models": text_models,
    }


@router.post("/probe/test", dependencies=[Depends(_check_auth)])
async def probe_endpoint_test(body: ProbeTestIn):
    """在线测试主聊天 / 考据 Agent / 视觉 / Gemini 生图接口连通性与延迟。"""
    import httpx
    s = await database.get_all_settings()
    t0 = time.monotonic()

    if body.target == "gemini_draw":
        base = (s.get("gemini_draw_base") or s.get("llm_api_base") or "").strip().rstrip("/")
        key = (s.get("gemini_draw_key") or s.get("llm_api_key") or "").strip()
        model = (s.get("gemini_draw_model") or "agy-gemini-3.1-flash-image").strip()
        if not base or not key:
            raise HTTPException(400, "未配置 Gemini API 地址或密钥")
        try:
            async with httpx.AsyncClient(timeout=35) as cli:
                r = await cli.post(
                    f"{base}/v1beta/models/{model}:generateContent",
                    headers={"Authorization": f"Bearer {key}", "x-goog-api-key": key, "Content-Type": "application/json"},
                    json={
                        "contents": [{"role": "user", "parts": [{"text": "draw a tiny minimal blue star icon"}]}],
                        "generationConfig": {"responseModalities": ["IMAGE"]},
                    },
                )
            ms = int((time.monotonic() - t0) * 1000)
            has_img = (r.status_code == 200 and "inlineData" in r.text)
            return {
                "ok": has_img,
                "model": model,
                "status": r.status_code,
                "latency_ms": ms,
                "preview": f"返回图片成功（响应 {len(r.text)//1024} KB）" if has_img else r.text[:220],
            }
        except Exception as e:
            return {"ok": False, "model": model, "status": 0, "latency_ms": int((time.monotonic() - t0) * 1000), "preview": str(e)[:180]}

    if body.target == "agent":
        base = (s.get("agent_api_base") or "").strip().rstrip("/")
        key = (s.get("agent_api_key") or "").strip()
        model = (s.get("agent_model") or "").strip()
    elif body.target == "vision":
        base = (s.get("vision_api_base") or s.get("llm_api_base") or "").strip().rstrip("/")
        key = (s.get("vision_custom_key") or s.get("llm_api_key") or "").strip()
        model = (s.get("vision_model") or "").strip()
    else:
        base = (s.get("llm_api_base") or "").strip().rstrip("/")
        key = (s.get("llm_api_key") or "").strip()
        model = (s.get("llm_model") or "").strip()

    if not base or not key or not model:
        raise HTTPException(400, f"{body.target} 缺少接口地址、密钥或模型名")

    try:
        async with httpx.AsyncClient(timeout=30) as cli:
            r = await cli.post(
                f"{base}/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": model, "messages": [{"role": "user", "content": body.message or "回OK"}], "max_tokens": 32},
            )
        ms = int((time.monotonic() - t0) * 1000)
        if r.status_code == 200:
            txt = (((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
            return {"ok": True, "model": model, "status": 200, "latency_ms": ms, "preview": txt[:200] or "(空内容)"}
        return {"ok": False, "model": model, "status": r.status_code, "latency_ms": ms, "preview": r.text[:220]}
    except Exception as e:
        return {"ok": False, "model": model, "status": 0, "latency_ms": int((time.monotonic() - t0) * 1000), "preview": str(e)[:180]}


# ── 多群人物追踪 & 重做版好感度管理 ──────────────────────────

class FavorabilityUpdateIn(BaseModel):
    persona_id: int
    user_id: str
    favorability: int
    attitude: str | None = None
    mood_note: str | None = None
    reason: str = "后台手动调整"


@router.get("/tracker/users", dependencies=[Depends(_check_auth)])
async def tracker_list_users(q: str = "", min_groups: int = 1, limit: int = 80):
    import asyncio, sqlite3
    from core import user_tracker as _ut
    base_data = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
    limit = max(1, min(200, limit))
    min_groups = max(1, min_groups)

    def _query():
        c = sqlite3.connect(f"file:{os.path.join(base_data, 'bot.db')}?mode=ro", uri=True, timeout=5)
        c.row_factory = sqlite3.Row
        summary = {
            "total_users": c.execute("SELECT COUNT(DISTINCT user_id) FROM user_group_presence").fetchone()[0],
            "multi_group_users": c.execute(
                "SELECT COUNT(*) FROM (SELECT user_id FROM user_group_presence WHERE group_id != 'private' GROUP BY user_id HAVING COUNT(DISTINCT group_id) >= 2)"
            ).fetchone()[0],
            "favor_records": c.execute("SELECT COUNT(*) FROM persona_user_memory").fetchone()[0],
        }
        conds, vals = ["1=1"], []
        if q.strip():
            like = f"%{q.strip()}%"
            conds.append("(p.user_id LIKE ? OR p.nickname LIKE ? OR p.last_msg LIKE ?)")
            vals.extend([like, like, like])
        where = " AND ".join(conds)
        rows = c.execute(
            f"""SELECT p.user_id,
                       COUNT(DISTINCT CASE WHEN p.group_id != 'private' THEN p.group_id END) AS group_count,
                       SUM(p.msg_count) AS total_msgs,
                       MAX(p.last_active_at) AS last_active_at,
                       (SELECT p2.nickname FROM user_group_presence p2 WHERE p2.user_id = p.user_id ORDER BY p2.last_active_at DESC LIMIT 1) AS nickname,
                       (SELECT COALESCE(NULLIF(g.group_name,''), p2.group_name, p2.group_id)
                        FROM user_group_presence p2 LEFT JOIN group_directory g ON g.group_id = p2.group_id
                        WHERE p2.user_id = p.user_id ORDER BY p2.last_active_at DESC LIMIT 1) AS last_group_name,
                       (SELECT p2.last_msg FROM user_group_presence p2 WHERE p2.user_id = p.user_id ORDER BY p2.last_active_at DESC LIMIT 1) AS last_msg,
                       (SELECT COUNT(*) FROM persona_user_memory m WHERE m.user_id = p.user_id) AS favor_count
                FROM user_group_presence p
                WHERE {where}
                GROUP BY p.user_id
                HAVING COUNT(DISTINCT CASE WHEN p.group_id != 'private' THEN p.group_id END) >= ?
                ORDER BY last_active_at DESC
                LIMIT ?""",
            (*vals, min_groups, limit),
        ).fetchall()
        c.close()
        items = []
        active_now = 0
        for r in rows:
            d = dict(r)
            st, mins = _ut._status_from_dt(d.get("last_active_at") or "")
            d["status"] = st
            d["idle_minutes"] = mins
            if mins <= 30:
                active_now += 1
            items.append(d)
        summary["active_recent"] = active_now
        return summary, items

    summary, items = await asyncio.to_thread(_query)
    return {"ok": True, "summary": summary, "users": items}


@router.get("/tracker/user/{user_id}", dependencies=[Depends(_check_auth)])
async def tracker_user_detail(user_id: str):
    import asyncio, sqlite3
    from core import user_tracker as _ut, favorability as _fav
    uid = user_id.strip()
    groups = await _ut.get_user_presence(uid)
    base_data = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")

    def _detail():
        c = sqlite3.connect(f"file:{os.path.join(base_data, 'bot.db')}?mode=ro", uri=True, timeout=5)
        c.row_factory = sqlite3.Row
        msgs = [dict(r) for r in c.execute(
            """SELECT gm.group_id, COALESCE(NULLIF(g.group_name,''), gm.group_id) AS group_name,
                      gm.sender_name, gm.content, gm.created_at
               FROM group_messages gm
               LEFT JOIN group_directory g ON g.group_id = gm.group_id
               WHERE gm.user_id = ?
               ORDER BY gm.id DESC LIMIT 25""",
            (uid,),
        ).fetchall()]

        favs = []
        for r in c.execute(
            """SELECT m.persona_id, COALESCE(p.name, '#' || m.persona_id) AS persona_name,
                      m.favorability, m.relationship_stage, m.attitude, m.mood_note,
                      m.interaction_count, m.streak_days, m.updated_at
               FROM persona_user_memory m
               LEFT JOIN personas p ON p.id = m.persona_id
               WHERE m.user_id = ?
               ORDER BY m.updated_at DESC""",
            (uid,),
        ).fetchall():
            d = dict(r)
            fb = int(d.get("favorability") if d.get("favorability") is not None else 50)
            st, _ = _fav.stage_for(fb)
            if not d.get("relationship_stage"):
                d["relationship_stage"] = st
            favs.append(d)

        logs = [dict(r) for r in c.execute(
            """SELECT l.persona_id, COALESCE(p.name, '#' || l.persona_id) AS persona_name,
                      l.delta, l.before_val, l.after_val, l.reason, l.source, l.created_at
               FROM favorability_logs l
               LEFT JOIN personas p ON p.id = l.persona_id
               WHERE l.user_id = ?
               ORDER BY l.id DESC LIMIT 15""",
            (uid,),
        ).fetchall()]
        c.close()
        return msgs, favs, logs

    msgs, favs, logs = await asyncio.to_thread(_detail)
    return {"ok": True, "user_id": uid, "groups": groups, "recent_messages": msgs, "favorability": favs, "favor_logs": logs}


@router.put("/favorability", dependencies=[Depends(_check_auth)])
async def update_favorability_admin(body: FavorabilityUpdateIn):
    from core import favorability as _fav
    res = await _fav.admin_set_favorability(
        body.persona_id, body.user_id, body.favorability,
        attitude=body.attitude, mood_note=body.mood_note, reason=body.reason,
    )
    return {"ok": True, **res}


# ── 实时日志查看 & 健康巡检报告 ─────────────────────────────

@router.get("/logs", dependencies=[Depends(_check_auth)])
async def get_live_logs(module: str = "all", lines: int = 150):
    import asyncio, subprocess
    lines = max(20, min(500, lines))
    mod = (module or "all").strip().lower()

    def _read():
        raw_n = lines * 4 if mod != "all" else lines
        try:
            out = subprocess.check_output(
                ["journalctl", "-u", "qq-roleplay-bot", "-n", str(raw_n), "--no-pager", "-o", "short-iso"],
                timeout=6, text=True, stderr=subprocess.STDOUT,
            )
        except Exception as e:
            return [f"读取 journalctl 失败: {e}"]
        all_lines = [ln for ln in out.splitlines() if "Matcher(" not in ln]
        pats = {
            "chat": ("chat", "handlers", "llm", "active-chat"),
            "draw": ("draw", "gemini_draw", "latent", "prompt_gen", "charlookup"),
            "video": ("[video]", "video_dl"),
            "lore": ("huimou", "灰眸", "demiurge", "德谬歌", "fairy", "agent"),
            "favor": ("favor", "tracker", "memory", "[mem]"),
            "error": ("error", "warning", "traceback", "exception", "失败", "超时"),
        }
        if mod in pats:
            kws = pats[mod]
            all_lines = [ln for ln in all_lines if any(k in ln.lower() for k in kws)]
        return all_lines[-lines:]

    log_lines = await asyncio.to_thread(_read)
    return {"ok": True, "module": mod, "count": len(log_lines), "lines": log_lines}


@router.get("/watchdog", dependencies=[Depends(_check_auth)])
async def get_watchdog_report():
    fp = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "health_report.json")
    if not os.path.isfile(fp):
        return {"ok": True, "report": None}
    try:
        with open(fp, "r", encoding="utf-8") as f:
            return {"ok": True, "report": json.load(f)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@router.post("/watchdog/run", dependencies=[Depends(_check_auth)])
async def run_watchdog_now():
    import asyncio, sys
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = os.path.join(root_dir, "tools", "health_watchdog.py")
    proc = await asyncio.create_subprocess_exec(
        sys.executable, script,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, cwd=root_dir,
    )
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=60)
    txt = (out or b"").decode("utf-8", errors="ignore")
    try:
        return {"ok": True, "report": json.loads(txt)}
    except Exception:
        return {"ok": proc.returncode == 0, "raw": txt[-500:]}
