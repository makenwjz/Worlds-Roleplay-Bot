"""Web 管理后台 — 挂载到 NoneBot2 的 FastAPI 实例上。"""
import os

from nonebot import get_app
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

_BASE = os.path.dirname(__file__)
_STATIC = os.path.join(_BASE, "static")
_TEMPLATES = os.path.join(_BASE, "templates")


def setup():
    """在 NoneBot2 初始化后调用，注册所有 Web 路由。"""
    app = get_app()

    # 静态资源
    app.mount("/static", StaticFiles(directory=_STATIC), name="static")

    # 表情包静态目录（NapCat host 网络下可通过 http://127.0.0.1:8080/emojis/ 访问）
    _emoji_dir = os.path.join(os.path.dirname(_BASE), "emojis")
    if os.path.isdir(_emoji_dir):
        app.mount("/emojis", StaticFiles(directory=_emoji_dir), name="emojis")

    # 语音静态目录（发语音消息用，NapCat 通过 http://127.0.0.1:8080/voice/xxx.mp3 拉取）
    _voice_dir = os.path.join(os.path.dirname(_BASE), "data", "voice")
    os.makedirs(_voice_dir, exist_ok=True)
    app.mount("/voice", StaticFiles(directory=_voice_dir), name="voice")

    # 画图状态 gif 静态目录（@机器人 画： 的 1/2/3.gif，供协议端容器 HTTP 拉取）
    _draw_gif_dir = os.path.join(os.path.dirname(_BASE), "data", "draw_gif")
    os.makedirs(_draw_gif_dir, exist_ok=True)
    app.mount("/draw_gif", StaticFiles(directory=_draw_gif_dir), name="draw_gif")

    # 生图打包文件目录（ZIP：图片 + prompt.txt，供协议端容器 HTTP 拉取）
    _draw_out_dir = os.path.join(os.path.dirname(_BASE), "data", "draw_out")
    os.makedirs(_draw_out_dir, exist_ok=True)
    app.mount("/draw_out", StaticFiles(directory=_draw_out_dir), name="draw_out")

    # LOFTER 卡片/PDF 输出目录（2026-11-04）
    _lofter_dir = os.path.join(os.path.dirname(_BASE), "data", "lofter_out")
    os.makedirs(_lofter_dir, exist_ok=True)
    app.mount("/lofter_out", StaticFiles(directory=_lofter_dir), name="lofter_out")

    # 下载的视频静态目录（B 站解析下载的视频，供协议端容器 HTTP 拉取）
    _videos_dir = os.path.join(os.path.dirname(_BASE), "data", "videos")
    os.makedirs(_videos_dir, exist_ok=True)
    app.mount("/videos", StaticFiles(directory=_videos_dir), name="videos")

    # 语音参考包下载目录（原神/崩铁角色参考音频，供本地拉取）
    _pack_dir = "/opt/voice_pack"
    if os.path.isdir(_pack_dir):
        app.mount("/downloads", StaticFiles(directory=_pack_dir), name="downloads")


    # API 路由
    from .api import router

    app.include_router(router, prefix="/api")

    # 管理后台首页
    @app.get("/admin", include_in_schema=False)
    async def _admin_page():
        return FileResponse(os.path.join(_TEMPLATES, "index.html"))
