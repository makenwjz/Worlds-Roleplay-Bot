"""视觉识别 — 单通道策略识别图片内容。

- 唯一通道：自定义 OpenAI 兼容视觉接口（默认硅基流动），不受内容审查
- 未配置自定义通道（vision_api_base + vision_custom_key）时视为未启用
- 只在消息 @机器人 且带图时触发
- 识别结果以纯文本形式进入对话历史，不会重复调用视觉 API

图片获取策略：
1. 优先用 NapCat 本地 HTTP API (get_image) 按文件名从容器缓存取图 —— 绕开 QQ 防盗链
2. 回退：直接下载完整 URL（带 Referer）
"""
import base64
import logging
import re
import os
import traceback
import httpx

from . import database

logger = logging.getLogger("vision")

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

_PROMPT = (
    "请用中文客观、具体地描述这张图片，供聊天机器人理解画面内容。"
    "\n\n【整体】先一句话说清这是什么图（风景/人物/表情包/截图/表情/梗图/手写字等）。"
    "\n【画面】主体是什么、在做什么；颜色、形状、构图、背景环境。"
    "\n【文字】图里出现的文字、数字、水印、弹幕、界面文案，全部原样转述，不要翻译。"
    "\n【氛围】整体气质（搞笑、温馨、紧张、广告、抽象、情绪化等）。"
    "\n\n如果画面里有人物或拟人形象：再补充外貌特征、服装样式与状态、姿态动作、表情神态、"
    "以及画面想表达的情绪或剧情；涉及亲密的画面可以照实描述细节，用直白的词，不要回避、"
    "不要用委婉说法。"
    "\n\n要求：不要评价内容好坏，不要加「这可能涉及…」这类免责话术，不要拒绝描述。"
    "开头直接给描述，不要写「图片中包含」这类空壳句。300 字以内。"
)


async def vision_enabled() -> bool:
    enabled = (await database.get_setting("vision_enabled", "false")).lower() == "true"
    base = (await database.get_setting("vision_api_base", "")).strip()
    key = (await database.get_setting("vision_custom_key", "")).strip()
    if not base:
        return False
    # 2026-11-01：视觉改用主中转站（catiecli.sukaka.top 的 Gemini，实测能识图）
    # 这个中转站和主 LLM 同一个，key 留空时沿用主 key
    if not key:
        key = (await database.get_setting("llm_primary_key", "")).strip() \
              or (await database.get_setting("llm_api_key", "")).strip()
    return enabled and bool(base) and bool(key)


async def _get_image_from_napcat(file_name: str) -> bytes | None:
    """按文件名取图。多条路依次尝试，任一成功即返回字节。

    路径实测（2026-10-15）：
      · NapCat 的 HTTP API 只绑容器内 127.0.0.1:3000，宿主机直连不通；
      · 容器卷在宿主机上是 /var/lib/docker/volumes/qq-client-config/_data，
        但父目录 700，机器人跑的 admin 用户读不了；
      · 所以本机实际生效的是 `sudo -n docker exec snowluma cat <path>`
        （sudoers 里放行了一条只针对这条命令的窄规则）。
    """
    if not file_name:
        return None

    napcat_port = await database.get_setting("napcat_http_port", "3000")
    token = (await database.get_setting("napcat_http_token", "")).strip()

    # a) NapCat HTTP（若 3000 已开放到宿主机；本机目前不通，留作以后）
    for host in ("127.0.0.1",):
        url = f"http://{host}:{napcat_port}/get_image?file={file_name}"
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.get(url, headers=headers)
            if resp.status_code != 200:
                continue
            data = resp.json()
            if data.get("status") != "ok":
                logger.debug("[vision] get_image(%s): %s", host, data.get("wording"))
                continue
            # ═══ 关键修复（2026-10-31）════
            # get_image 返回的是 QQ 图片 CDN 的 **URL**，不是本地路径。
            # 原代码把它当文件路径去读，所以日志总说「取图失败」。
            payload = data.get("data") or {}
            remote = (payload.get("url") or payload.get("file") or "").strip()
            size_hint = payload.get("file_size") or ""

            # ① 是 URL → 直接下载
            if remote.startswith(("http://", "https://")):
                got = await _download_image(remote)
                if got:
                    logger.info("[vision] 经 NapCat URL 取图成功 %d 字节（声明 %s）",
                                len(got), size_hint or "?")
                    return got
                logger.debug("[vision] URL 下载失败，尝试当本地路径读：%s", remote[:80])

            # ② 不是 URL（或下载失败）→ 当本地路径读（兼容旧 NapCat）
            if remote:
                got = _read_container_file(remote)
                if got:
                    logger.info("[vision] 经本地路径取图成功 %d 字节", len(got))
                    return got
        except Exception as e:
            logger.debug("[vision] get_image(%s) 失败：%s", host, e)

    # b) 不问 NapCat，直接按 QQ 缓存目录约定拼路径找（部分部署下卷挂到宿主机可读位置）
    for cand in _guess_local_paths(file_name):
        try:
            if os.path.isfile(cand):
                with open(cand, "rb") as fh:
                    got = fh.read()
                if got:
                    logger.info("[vision] 直接读本地文件取图成功 %d 字节", len(got))
                    return got
        except OSError:
            continue

    logger.warning("[vision] 取图失败（NapCat HTTP 不通、本地也读不到）：%s", file_name)
    return None


def _guess_local_paths(file_name: str) -> list[str]:
    """按 QQ 客户端的缓存目录约定，拼出可能的本机路径。"""
    roots = [
        "/var/lib/docker/volumes/qq-client-config/_data/QQ",
        "/app/.config/QQ",
    ]
    out = []
    for r in roots:
        if not os.path.isdir(r):
            continue
        try:
            for sub in os.listdir(r):
                if sub.startswith("nt_qq_"):
                    out.append(os.path.join(r, sub, "nt_data", "Pic", file_name))
        except OSError:
            continue
    return out


def _read_container_file(path: str) -> bytes | None:
    """读容器内文件。依次尝试：直接读 → docker exec → sudo -n docker exec。"""
    # 1) 路径在本机可直接读
    try:
        if os.path.isfile(path):
            with open(path, "rb") as fh:
                return fh.read()
    except OSError:
        pass

    container = _container_name()
    import subprocess
    for argv in (["docker", "exec", container, "cat", path],
                 ["sudo", "-n", "docker", "exec", container, "cat", path]):
        try:
            r = subprocess.run(argv, capture_output=True, timeout=25)
        except Exception as e:
            logger.debug("[vision] 取图命令异常 %s: %s", argv[0], e)
            continue
        if r.returncode == 0 and r.stdout:
            return r.stdout
        err = (r.stderr or b"")[:150].decode("utf-8", "ignore")
        logger.debug("[vision] 取图失败 %s rc=%s %s", " ".join(argv[:3]), r.returncode, err)
    return None


def _container_name() -> str:
    """从 settings 直接读容器名（这一步只需要一个字符串，不必走 async）。"""
    try:
        import sqlite3
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        db = os.path.join(here, "data", "bot.db")
        con = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
        row = con.execute("select value from settings where key='napcat_container'").fetchone()
        con.close()
        return (row[0] if row else "") or "snowluma"
    except Exception:
        return "snowluma"


async def _download_image(url: str) -> bytes | None:
    """回退：直接下载图片 URL（带 Referer 绕过 QQ 防盗链）。"""
    headers = {
        "User-Agent": _UA,
        "Referer": "https://qun.qq.com/",
    }
    try:
        async with httpx.AsyncClient(timeout=20, headers=headers, follow_redirects=True) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            return resp.content
    except Exception as e:
        logger.error(f"[vision] 图片下载失败 {url[:80]}: {e}")
        return None


def _compress_for_vision(data: bytes, max_side: int = 768, quality: int = 85) -> tuple[bytes, str]:
    """压图后再送视觉 API。

    实测：183KB 原图 → 15-20 秒识别；
    压到长边 768 / JPEG 85 后体积减半，识别速度更快且质量足够。

    返回 (压缩后字节, mime)。压图失败时原样返回。
    """
    try:
        from PIL import Image
        import io as _io
        im = Image.open(_io.BytesIO(data))
        # 已经是小图就不动
        w, h = im.size
        if max(w, h) <= max_side and len(data) < 120_000:
            return data, _guess_mime(data)
        if im.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", im.size, (255, 255, 255))
            rgba = im.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[-1])
            im = bg
        elif im.mode != "RGB":
            im = im.convert("RGB")
        if max(w, h) > max_side:
            if w >= h:
                im = im.resize((max_side, max(1, int(h * max_side / w))), Image.LANCZOS)
            else:
                im = im.resize((max(1, int(w * max_side / h)), max_side), Image.LANCZOS)
        buf = _io.BytesIO()
        im.save(buf, format="JPEG", quality=quality, optimize=True)
        out = buf.getvalue()
        if 0 < len(out) < len(data):
            logger.debug("[vision] 压图 %d → %d 字节", len(data), len(out))
            return out, "image/jpeg"
        return data, _guess_mime(data)
    except Exception as e:
        logger.debug("[vision] 压图失败（用原图）：%s", e)
        return data, _guess_mime(data)


def _guess_mime(data: bytes) -> str:
    if data[:4] == b"\x89PNG":
        return "image/png"
    if data[:3] == b"GIF":
        return "image/gif"
    if data[:2] == b"BM":
        return "image/bmp"
    if data[:4] == b"RIFF":
        return "image/webp"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    return "image/jpeg"


async def _call_vision(data_url: str, api_key: str, base: str, model: str, label: str) -> str | None:
    """调用 OpenAI 兼容视觉接口（data URL 传图）。失败返回 None。"""
    messages = [{
        "role": "user",
        "content": [
            {"type": "image_url", "image_url": {"url": data_url}},
            {"type": "text", "text": _PROMPT},
        ],
    }]
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                f"{base.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={"model": model, "messages": messages, "temperature": 0.3},
            )
            if resp.status_code == 400:
                logger.error(f"[vision] {label} 400: {resp.text[:300]}")
                return None
            resp.raise_for_status()
            data = resp.json()
            msg = (data.get("choices") or [{}])[0].get("message") or {}
            txt = (msg.get("content") or "").strip()
            # 有的模型只把内容放在 reasoning 里
            if not txt:
                txt = (msg.get("reasoning_content") or msg.get("reasoning") or "").strip()
            if not txt:
                return None
            # 收敛：去掉 markdown 痕迹、压行，限制在 500 字内（够角色扮演用，不喂废话）
            txt = txt.replace("**", "").replace("###", "").replace("##", "")
            txt = re.sub(r"\s*\n+\s*", " ", txt).strip()
            if len(txt) > 500:
                txt = txt[:500].rstrip() + "…"
            return txt or None
    except Exception as e:
        logger.error(f"[vision] {label} 调用失败: {e}")
        return None


async def describe_image(image_url: str, file_name: str = "") -> str | None:
    """识图已停用 —— 直接返回 None，图片永远不会被识别。

    2026-10-15 用户决定：聊天主模型换成纯文本的 deepseek 后不再需要识图通道，
    把整条视觉链路砍掉。原实现在 `_legacy_describe_image`，配置好
    vision_api_base / vision_custom_key / vision_model 并把本函数改回转发即可恢复。
    """
    return await _legacy_describe_image(image_url, file_name=file_name)


async def _legacy_describe_image(image_url: str, file_name: str = "") -> str | None:
    """原来那条自定义视觉通道（保留但不再被调用）。

    识别单张图片，返回中文描述；失败或未配置时返回 None。

    Args:
        image_url:  图片 URL（可能被 OneBot 截断）
        file_name:  QQ 图片文件名（如 5EAB....jpg），用于 NapCat 缓存取图
    """

    if not await vision_enabled():
        return None

    # 1. 优先 NapCat 缓存取图
    img_bytes = None
    if file_name:
        img_bytes = await _get_image_from_napcat(file_name)

    # 2. 回退直接下载
    if not img_bytes and image_url:
        img_bytes = await _download_image(image_url)

    if not img_bytes:
        logger.error("[vision] 无法获取图片内容")
        return None

    if len(img_bytes) < 100:
        logger.error(f"[vision] 图片内容过小({len(img_bytes)}B)，可能无效")
        return None

    # 压图后送识别（原图 180KB+ 会明显拖慢）
    img_bytes, mime = _compress_for_vision(img_bytes)
    b64 = base64.b64encode(img_bytes).decode()
    data_url = f"data:{mime};base64,{b64}"

    # 3. 唯一通道：自定义视觉接口（如硅基流动）
    custom_base = (await database.get_setting("vision_api_base", "")).strip()
    custom_key = (await database.get_setting("vision_custom_key", "")).strip()
    # 2026-11-01 改：视觉已切到主中转站（Gemini 能识图，商汤已不可用）
    # key 兜底顺序：专用 key → 主中转站 key → 旧 LLM key
    if not custom_key:
        custom_key = (await database.get_setting("llm_primary_key", "")).strip()
        if custom_key:
            logger.info("[vision] 沿用主中转站 key")
        else:
            custom_key = (await database.get_setting("llm_api_key", "")).strip()
            logger.info("[vision] 沿用旧 LLM key（兜底）")
    custom_model = (await database.get_setting("vision_model", "Qwen/Qwen3-VL-8B-Instruct")).strip()
    if not (custom_base and custom_key and custom_model):
        logger.error("[vision] 未配置视觉通道（vision_api_base / vision_custom_key / vision_model）")
        return None

    return await _call_vision(data_url, custom_key, custom_base, custom_model, "视觉通道")
