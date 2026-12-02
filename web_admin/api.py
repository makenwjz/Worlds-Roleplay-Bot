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
    llm_api_base: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_primary_base: str | None = None
    llm_primary_key: str | None = None
    llm_primary_model: str | None = None
    trpg_api_base: str | None = None
    trpg_api_key: str | None = None
    trpg_model: str | None = None
    trpg_temperature: float | None = None
    llm_temperature: float | None = None
    llm_max_history: int | None = None
    jailbreak_prompt: str | None = None
    private_action_mode: bool | None = None
    vision_enabled: bool | None = None
    vision_api_base: str | None = None
    vision_model: str | None = None
    vision_custom_key: str | None = None
    napcat_container: str | None = None
    obey_keyword: str | None = None
    submit_audit_group: str | None = None
    video_blacklist_groups: str | None = None
    video_whitelist_groups: str | None = None
    video_dl_mode: str | None = None
    active_chat_enabled: bool | None = None
    active_chat_min_cooldown_min: int | None = None
    active_chat_max_cooldown_min: int | None = None
    active_chat_prob: float | None = None
    active_chat_join_threshold: int | None = None
    active_chat_check_min: int | None = None
    active_chat_check_max: int | None = None
    active_chat_group_mode: str | None = None
    active_chat_groups: str | None = None
    analyze_groups: str | None = None
    known_user_facts: str | None = None
    voice_enabled: bool | None = None
    voice_base: str | None = None
    voice_mode: str | None = None
    voice_prob: float | None = None
    voice_cooldown_min: int | None = None
    voice_min_len: int | None = None
    voice_guarantee: int | None = None
    voice_warp_prob: float | None = None

    # ── 生图设置 ──
    draw_daily_limit: str | None = None
    draw_engine: str | None = None
    latent_draw_key: str | None = None
    latent_draw_base: str | None = None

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
        return json.loads(text)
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


# ── 设置 ──────────────────────────────────────────────────



@router.get("/settings", dependencies=[Depends(_check_auth)])
async def get_settings():
    s = await database.get_all_settings()
    # 地址与模型不回显（防止后台页面泄露配置）
    if s.get("llm_api_base"):
        s["llm_api_base"] = "********"
    if s.get("llm_model"):
        s["llm_model"] = "********"
    if s.get("llm_primary_base"):
        s["llm_primary_base"] = "********"
    if s.get("llm_primary_model"):
        s["llm_primary_model"] = "********"
    if s.get("llm_primary_key"):
        s["llm_primary_key"] = "********"
    if s.get("llm_api_key"):
        s["llm_api_key"] = "********"
    if s.get("trpg_api_base"):
        s["trpg_api_base"] = "********"
    if s.get("trpg_model"):
        s["trpg_model"] = "********"
    if s.get("trpg_api_key"):
        s["trpg_api_key"] = "********"
    # 生图：只隐藏密钥，其余（上限/引擎/地址）正常回显
    if s.get("latent_draw_key"):
        s["latent_draw_key"] = "********"
    return s


# 打码/空值不回写，避免隐藏字段被误清空
_HIDDEN_FIELDS = {"llm_api_base", "llm_model", "llm_primary_base", "llm_primary_model", "llm_primary_key", "llm_api_key",
                  "trpg_api_base", "trpg_api_key", "trpg_model",
    "latent_draw_key",
}


@router.put("/settings", dependencies=[Depends(_check_auth)])
async def update_settings(body: SettingsIn):
    data = _dump(body, exclude_none=True)
    for k, v in data.items():
        if k in _HIDDEN_FIELDS and (v in ("", "********")):
            continue
        if isinstance(v, bool):
            v = str(v).lower()  # 布尔值统一存 "true"/"false"（小写）
        await database.set_setting(k, str(v))
    return await database.get_all_settings()


# ── 对话记录 ──────────────────────────────────────────────

@router.get("/conversations", dependencies=[Depends(_check_auth)])
async def list_conversations(session_id: str | None = None, limit: int = 100):
    return await database.list_conversations(session_id, limit)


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


# ── 跑团（匕首心 TPRG）独立调试与局记录 ──────────────────────────

def _mask_base_url(base: str) -> str:
    """API 地址脱敏展示：保留协议+主机+路径，去掉 query/fragment。"""
    if not base:
        return ""
    base = str(base).strip()
    try:
        from urllib.parse import urlsplit, urlunsplit
        p = urlsplit(base)
        if p.scheme:
            return urlunsplit((p.scheme, p.netloc, p.path, "", ""))
    except Exception:
        pass
    return base[:120]


class TrpgTestIn(BaseModel):
    message: str = "我检查了一下四周，想搞清楚这个房间发生过什么。"
    system_prompt: str = ""
    temperature: float | None = None


class TrpgSessionUpdateIn(BaseModel):
    session_id: str
    ending: str | None = None
    summary: str | None = None
    titles: str | None = None   # JSON 字符串或文本
    players: str | None = None  # JSON 字符串


@router.get("/trpg/config", dependencies=[Depends(_check_auth)])
async def trpg_llm_config():
    """跑团 KP 专用 LLM 配置（打码展示，判断是否走独立接口）。"""
    from core import llm as _llm
    c = await _llm.trpg_effective_config()
    return {
        "ok": True,
        "mode": c["mode"],
        "mode_text": "跑团独立接口" if c["mode"] == "dedicated" else "跟随主 LLM 配置",
        "base": _mask_base_url(c["base"]),
        "model": c["model"] or "",
        "temperature": c["temperature"],
        "fallback_base": _mask_base_url(c.get("primary_base") or ""),
        "fallback_model": c.get("primary_model") or "",
    }


@router.post("/trpg/test", dependencies=[Depends(_check_auth)])
async def trpg_llm_test(body: TrpgTestIn):
    """调试：向跑团 API 发一条探测消息，返回原始回复与耗时。"""
    from core import llm as _llm
    start = time.time()
    prompt = body.system_prompt.strip() if (body.system_prompt or "").strip() else ""
    if not prompt:
        try:
            from plugins.roleplay import trpg as _trpg_mod
            prompt = getattr(_trpg_mod, "_KP_SYSTEM", "")
        except Exception:
            prompt = "你是克洛琳德，匕首心跑团的守密人。请用中文简要回应。"
    try:
        reply = await _llm.trpg_chat(prompt, body.message or "（空消息）",
                                     temperature=body.temperature)
    except Exception as e:
        return {
            "ok": False,
            "error": f"{type(e).__name__}: {e}",
            "latency_ms": int((time.time() - start) * 1000),
        }
    c = await _llm.trpg_effective_config()
    return {
        "ok": True,
        "reply": reply,
        "latency_ms": int((time.time() - start) * 1000),
        "mode": c["mode"],
        "model": c["model"] or "",
        "base": _mask_base_url(c["base"]),
    }


@router.get("/trpg/sessions", dependencies=[Depends(_check_auth)])
async def trpg_sessions_list(status: str = "", limit: int = 50):
    """跑团历史局列表（独立列表，含参与人数/结局/总结摘要）。"""
    import json as _json
    rows = await database.trpg_list_sessions(limit=min(limit, 200), status=status)
    out = []
    for r in rows:
        try:
            players = _json.loads(r.get("players") or "[]")
        except Exception:
            players = []
        summary = (r.get("summary") or "")
        out.append({
            "id": r["id"],
            "session_id": r.get("session_id", ""),
            "area": r.get("area", ""),
            "status": r.get("status", ""),
            "started_at": r.get("started_at", ""),
            "ended_at": r.get("ended_at", ""),
            "ending": r.get("ending", ""),
            "summary_preview": summary[:120] if summary else "",
            "summary": summary,
            "player_count": len(players),
            "players": players,
        })
    return {"ok": True, "sessions": out}


@router.get("/trpg/sessions/detail", dependencies=[Depends(_check_auth)])
async def trpg_session_detail(session_id: str):
    """单局详情：局记录 + 完整日志（对话流水）。"""
    import json as _json
    sess = await database.trpg_get_session(session_id)
    if not sess:
        raise HTTPException(404, f"没有找到 {session_id} 的跑团局记录")
    try:
        players = _json.loads(sess.get("players") or "[]")
    except Exception:
        players = []
    try:
        titles = _json.loads(sess.get("titles") or "[]")
    except Exception:
        titles = []
    try:
        logs = _json.loads(sess.get("logs") or "[]")
    except Exception:
        logs = []
    sess = dict(sess)
    sess["players"] = players
    sess["titles"] = titles
    sess["logs"] = logs
    return {"ok": True, "session": sess}


@router.put("/trpg/sessions", dependencies=[Depends(_check_auth)])
async def trpg_session_backfill(body: TrpgSessionUpdateIn):
    """填表：补录/修正某局结局、总结、称号、玩家。"""
    sess = await database.trpg_get_session(body.session_id)
    if not sess:
        raise HTTPException(404, f"没有找到 {body.session_id} 的跑团局记录")
    fields = {}
    if body.ending is not None:
        fields["ending"] = body.ending
    if body.summary is not None:
        fields["summary"] = body.summary
    if body.titles is not None:
        fields["titles"] = body.titles
    if body.players is not None:
        fields["players"] = body.players
    updated = await database.trpg_session_update(body.session_id, **fields)
    return {"ok": True, "session": updated}
