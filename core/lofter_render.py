# -*- coding: utf-8 -*-
"""LOFTER 呈现层：合集卡片 + 单篇 PDF。

════════ 需求（2026-11-04）════════
「图片正常发出来，合集发作者信息和简介，做成卡片格式，
  单篇做成 txt 或者 pdf 格式，有图的把图加里面」

════════ 三种输出 ════════

① **单篇有图** → 图片直接发（合并一条消息）
   这是用户最喜欢的：打开就能看

② **合集** → 渲染成卡片 PNG
   合集信息（名称/作者/篇数/标签/简介）+ 前几篇标题
   一张图看完，不用点链接

③ **单篇有文** → 生成 PDF（含图）
   同人文动辄几千字，PDF 能完整保存且可翻页
   图片嵌入 PDF，图文一起

════════ 为什么单篇用 PDF 不用 txt ════════
· txt 在 QQ 里预览差，还要下载
· PDF 能嵌入图片，图文一体
· PDF 手机 QQ 能直接预览

════════ 依赖 ════════
· reportlab 5.1.0（已装）
· Pillow 12.3.0（已装）
· 字体：Noto Sans CJK（66 个中文字体可用）
"""
from __future__ import annotations

import io
import os
import time

try:
    from nonebot.log import logger
except Exception:
    import logging
    logger = logging.getLogger("lofter_render")

_OUT_DIR = "/opt/qq-roleplay-bot/data/lofter_out"

# 字体候选
# 字体候选
# ⚠️ 2026-11-04 实测：
#   Noto CJK 系列（.ttc / .otf）都是 **PostScript 轮廓**，
#   reportlab 加载会报 "postscript outlines are not supported"。
#   文泉驿微米黑是真 TrueType 轮廓，reportlab 和 PIL 都能用。
_PROJECT_FONTS = "/opt/qq-roleplay-bot/data/fonts"

_FONT_CANDIDATES = [
    os.path.join(_PROJECT_FONTS, "wqy-microhei.ttc"),
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc",   # PIL 可用
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]
_FONT_BOLD = [
    os.path.join(_PROJECT_FONTS, "wqy-microhei.ttc"),
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Bold.ttc",
]


def _font_path(bold: bool = False) -> str:
    for p in (_FONT_BOLD if bold else _FONT_CANDIDATES):
        if os.path.exists(p):
            return p
    for p in _FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    return ""


def _ensure_dir() -> str:
    os.makedirs(_OUT_DIR, exist_ok=True)
    return _OUT_DIR


# ══════════════════════════════════════════════════
# ① 合集卡片（PNG）
# ══════════════════════════════════════════════════
async def render_collection_card(info: dict) -> str | None:
    """把合集信息渲染成一张卡片 PNG。

    参数 info 来自 lofter.fetch_collection()：
        {"name", "author", "tags", "post_count", "view_count", "posts": [...]}

    返回图片路径，失败返回 None。
    """
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        logger.warning("[lofter] PIL 不可用")
        return None

    try:
        W = 900
        PAD = 44
        fp = _font_path()
        fpb = _font_path(True)
        if not fp:
            logger.warning("[lofter] 找不到中文字体")
            return None

        def font(size, bold=False):
            p = fpb if (bold and fpb) else fp
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                return ImageFont.load_default()

        # 先算高度：动态排版
        name = info.get("name") or "（无标题合集）"
        author = info.get("author") or "未知作者"
        tags = info.get("tags") or []
        n_post = info.get("post_count") or 0
        n_view = info.get("view_count") or 0
        posts = info.get("posts") or []

        # 预览画布（足够高，最后裁剪）
        H_MAX = 2400
        img = Image.new("RGB", (W, H_MAX), "#f7f7f9")
        d = ImageDraw.Draw(img)

        y = PAD

        # 顶部色条
        d.rectangle([0, 0, W, 8], fill="#2b6cb0")

        # 标题
        title_font = font(38, True)
        for line in _wrap_text(d, name, title_font, W - PAD * 2)[:3]:
            d.text((PAD, y), line, font=title_font, fill="#1a202c")
            y += 50
        y += 6

        # 作者 + 数据
        meta_font = font(22)
        meta = "作者 %s" % author
        if n_post:
            meta += "   共 %d 篇" % n_post
        if n_view:
            meta += "   %s 浏览" % _fmt_num(n_view)
        d.text((PAD, y), meta, font=meta_font, fill="#4a5568")
        y += 40

        # 分隔线
        d.line([(PAD, y), (W - PAD, y)], fill="#e2e8f0", width=2)
        y += 26

        # 标签
        if tags:
            tag_font = font(19)
            tx, ty = PAD, y
            for tg in tags[:12]:
                tw = d.textlength("#" + tg, font=tag_font)
                if tx + tw + 26 > W - PAD:
                    tx = PAD
                    ty += 38
                d.rounded_rectangle([tx, ty, tx + tw + 22, ty + 32],
                                    radius=16, fill="#e6f0fa")
                d.text((tx + 11, ty + 5), "#" + tg, font=tag_font, fill="#2b6cb0")
                tx += tw + 32
            y = ty + 52

        # 分隔线
        d.line([(PAD, y), (W - PAD, y)], fill="#e2e8f0", width=2)
        y += 26

        # 章节标题
        sect_font = font(26, True)
        d.text((PAD, y), "收录内容", font=sect_font, fill="#1a202c")
        y += 48

        # 帖子列表
        item_font = font(21)
        idx_font = font(20, True)
        for i, p in enumerate(posts[:5], 1):
            if y > H_MAX - 200:
                break
            t = (p.get("title") or "").strip() or "（无标题）"
            # 序号圆点
            d.ellipse([PAD, y + 4, PAD + 30, y + 34], fill="#2b6cb0")
            d.text((PAD + 8, y + 8), str(i), font=idx_font, fill="white")
            # 标题
            tl = _wrap_text(d, t, item_font, W - PAD * 2 - 56)[:2]
            for ln in tl:
                d.text((PAD + 46, y), ln, font=item_font, fill="#2d3748")
                y += 32
            # 摘要
            st = (p.get("text") or "").strip()
            if st:
                snip = st[:80].replace("\n", " ")
                sl = _wrap_text(d, snip, font(17), W - PAD * 2 - 56)[:2]
                for ln in sl:
                    d.text((PAD + 46, y), ln, font=font(17), fill="#718096")
                    y += 26
            y += 20

        # 底部
        y += 10
        d.line([(PAD, y), (W - PAD, y)], fill="#e2e8f0", width=2)
        y += 22
        d.text((PAD, y), "LOFTER · 乐乎", font=font(18), fill="#a0aec0")
        if info.get("url"):
            d.text((PAD, y + 26), info["url"][:70], font=font(15), fill="#cbd5e0")
            y += 26
        y += PAD

        # 裁剪
        img = img.crop((0, 0, W, min(y, H_MAX)))

        _ensure_dir()
        path = os.path.join(_OUT_DIR, "lofter_col_%d.png" % int(time.time()))
        img.save(path, "PNG", optimize=True)
        logger.warning("[lofter] 合集卡片已生成: {} ({}x{})", path, img.width, img.height)
        return path
    except Exception as e:
        logger.warning("[lofter] 卡片渲染失败: {}", str(e)[:120])
        return None


def _fmt_num(n) -> str:
    try:
        n = int(n)
    except Exception:
        return str(n)
    if n >= 10000:
        return "%.1f 万" % (n / 10000.0)
    return str(n)


def _wrap_text(draw, text, font, max_width) -> list:
    """按像素宽度折行（中文按字切）。"""
    text = (text or "").replace("\r", "")
    lines = []
    for para in text.split("\n"):
        if not para:
            lines.append("")
            continue
        cur = ""
        for ch in para:
            test = cur + ch
            try:
                w = draw.textlength(test, font=font)
            except Exception:
                w = len(test) * 20
            if w > max_width and cur:
                lines.append(cur)
                cur = ch
            else:
                cur = test
        if cur:
            lines.append(cur)
    return lines


# ══════════════════════════════════════════════════
# ② 单篇 PDF（含图）
# ══════════════════════════════════════════════════
async def render_post_pdf(info: dict, images_bytes: list | None = None) -> str | None:
    """把单篇文章渲染成 PDF（文字 + 图片）。

    参数 info 来自 lofter.fetch()（kind=post）。
    images_bytes: 已经下载好的图片字节列表（None 则现场下载）。

    返回 PDF 路径，失败返回 None。
    """
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.enums import TA_LEFT, TA_CENTER
        from reportlab.lib import colors
        from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer,
                                        Image as RLImage, PageBreak)
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
    except ImportError:
        logger.warning("[lofter] reportlab 不可用")
        return None

    try:
        fp = _font_path()
        if not fp:
            logger.warning("[lofter] 找不到中文字体")
            return None

        # 注册字体
        # reportlab 不支持 PostScript 轮廓（Noto CJK 都是），
        # 所以优先用文泉驿（TrueType）。逐个候选试，谁能用用谁。
        fname = "CJK"
        _registered = False
        for _cand in (_FONT_CANDIDATES if not _registered else []):
            if not os.path.exists(_cand):
                continue
            for _kw in ({"subfontIndex": 0}, {}):
                try:
                    pdfmetrics.registerFont(TTFont(fname, _cand, **_kw))
                    logger.warning("[lofter] PDF 字体已加载: {}", _cand)
                    _registered = True
                    break
                except Exception as _fe:
                    _msg = str(_fe)
                    if "postscript" in _msg.lower():
                        # 这是字体轮廓问题，换下一个候选
                        break
                    continue
            if _registered:
                break

        if not _registered:
            logger.warning("[lofter] 没有可用于 PDF 的中文字体（都是 PostScript 轮廓）")
            return None

        _ensure_dir()
        path = os.path.join(_OUT_DIR, "lofter_%d.pdf" % int(time.time()))

        title = (info.get("title") or "无标题").strip()
        author = (info.get("author") or "").strip()
        tags = info.get("tags") or []
        text = (info.get("text") or "").strip()
        url = info.get("url") or ""

        # 图片：没传就现下载（并压缩）
        if images_bytes is None:
            images_bytes = []
            for iu in (info.get("images") or [])[:9]:
                try:
                    import httpx
                    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
                        r = await c.get(iu, headers={
                            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                                           "Chrome/126.0.0.0 Safari/537.36"),
                            "Referer": "https://www.lofter.com/",
                        })
                        if r.status_code == 200 and len(r.content) > 1000:
                            _c = _compress_image(r.content)
                            if _c:
                                images_bytes.append(_c)
                except Exception as e:
                    logger.debug("[lofter] 图片下载失败: {}", str(e)[:60])

        # 样式
        st_title = ParagraphStyle("t", fontName=fname, fontSize=22, leading=30,
                                  textColor=colors.HexColor("#1a202c"),
                                  alignment=TA_CENTER, spaceAfter=10)
        st_meta = ParagraphStyle("m", fontName=fname, fontSize=10.5, leading=16,
                                 textColor=colors.HexColor("#718096"),
                                 alignment=TA_CENTER, spaceAfter=20)
        st_text = ParagraphStyle("b", fontName=fname, fontSize=12, leading=22,
                                 textColor=colors.HexColor("#2d3748"),
                                 alignment=TA_LEFT, spaceAfter=10,
                                 firstLineIndent=24)

        story = []
        story.append(Paragraph(_esc(title), st_title))
        meta_parts = []
        if author:
            meta_parts.append("作者 " + _esc(author))
        if tags:
            meta_parts.append(" ".join("#" + _esc(t) for t in tags[:8]))
        if meta_parts:
            story.append(Paragraph("　·　".join(meta_parts), st_meta))
        story.append(Spacer(1, 6))

        doc = SimpleDocTemplate(
            path, pagesize=A4,
            leftMargin=20 * mm, rightMargin=20 * mm,
            topMargin=18 * mm, bottomMargin=18 * mm,
            title=title, author=author or "LOFTER")

        avail_w = A4[0] - 40 * mm
        avail_h = A4[1] - 36 * mm - 40 * mm

        # 正文（先文字，再图，图多时自动分页）
        if text:
            for para in text.split("\n"):
                para = para.strip()
                if not para:
                    story.append(Spacer(1, 8))
                    continue
                story.append(Paragraph(_esc(para), st_text))

        # 图片
        if images_bytes:
            story.append(Spacer(1, 14))
            for bi in images_bytes[:9]:
                try:
                    from PIL import Image as PILImage
                    im = PILImage.open(io.BytesIO(bi))
                    iw, ih = im.size
                    # 等比缩放
                    scale = min(avail_w / float(iw), avail_h / float(ih), 1.0)
                    w, h = iw * scale, ih * scale
                    story.append(RLImage(io.BytesIO(bi), width=w, height=h))
                    story.append(Spacer(1, 12))
                except Exception as e:
                    logger.debug("[lofter] 图片嵌入失败: {}", str(e)[:60])

        # 页脚链接
        if url:
            story.append(Spacer(1, 10))
            st_url = ParagraphStyle("u", fontName=fname, fontSize=9,
                                    leading=13, textColor=colors.HexColor("#a0aec0"),
                                    alignment=TA_CENTER)
            story.append(Paragraph("原文：%s" % _esc(url), st_url))

        doc.build(story)
        sz = os.path.getsize(path)
        logger.warning("[lofter] PDF 已生成: {} ({} KB, {} 图)", path, sz // 1024,
                       len(images_bytes))
        return path
    except Exception as e:
        logger.warning("[lofter] PDF 生成失败: {}", str(e)[:150])
        return None


def _compress_image(data: bytes, max_side: int = 1600, quality: int = 82) -> bytes:
    """压缩图片，供 PDF 嵌入。

    原图动辄 3000+ px，直接嵌入 PDF 会到 10MB+。
    缩到 1600px（PDF 里显示约 500pt，够了）并转 JPEG。
    """
    try:
        from PIL import Image as PILImage
        im = PILImage.open(io.BytesIO(data))
        # 转 RGB（PNG 透明底变白）
        if im.mode in ("RGBA", "LA", "P"):
            bg = PILImage.new("RGB", im.size, (255, 255, 255))
            try:
                bg.paste(im, mask=im.split()[-1] if im.mode in ("RGBA", "LA") else None)
            except Exception:
                bg.paste(im.convert("RGB"))
            im = bg
        elif im.mode != "RGB":
            im = im.convert("RGB")

        w, h = im.size
        if max(w, h) > max_side:
            scale = max_side / float(max(w, h))
            im = im.resize((int(w * scale), int(h * scale)), PILImage.LANCZOS)

        out = io.BytesIO()
        im.save(out, "JPEG", quality=quality, optimize=True)
        result = out.getvalue()
        # 压不动就返回原图
        return result if len(result) < len(data) else data
    except Exception as e:
        logger.debug("[lofter] 图片压缩失败（用原图）: {}", str(e)[:60])
        return data


def _esc(s: str) -> str:
    """转义 XML 特殊字符（reportlab Paragraph 需要）。"""
    return ((s or "").replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def cleanup_old(keep_hours: int = 24) -> int:
    """清理旧文件。"""
    n = 0
    try:
        now = time.time()
        for f in os.listdir(_OUT_DIR):
            p = os.path.join(_OUT_DIR, f)
            if now - os.path.getmtime(p) > keep_hours * 3600:
                os.remove(p)
                n += 1
    except Exception:
        pass
    return n
