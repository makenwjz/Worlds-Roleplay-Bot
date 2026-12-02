# -*- coding: utf-8 -*-
"""core/cardrender.py — 用 Pillow 把角色卡 / 战场等文本渲染为深色卡片 PNG。

设计（匕首心风格）：墨蓝底色 + 鎏金标题 + 圆角细边框。
- 自动发现中文字体：Noto Sans CJK SC → 文泉驿微米黑 → 系统兜底。
- 所有文本按最大宽度自动换行；「【…】」段落行 / 「键：值」行 / 「· 」列表行有轻微层次配色。
- 渲染失败（无字体 / Pillow 异常）时返回 None，由调用方降级为纯文本。
"""

import io
import logging
import os

logger = logging.getLogger("cardrender")

try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # pragma: no cover
    Image = ImageDraw = ImageFont = None

# ── 主题色 ──────────────────────────────────────────────────────
BG_TOP = (30, 32, 46)        # 背景上部（墨蓝）
BG_BOTTOM = (22, 24, 34)     # 背景下部
BORDER = (168, 142, 88)      # 边框（暗金）
TITLE_GOLD = (216, 180, 92)  # 标题鎏金
EYE_GOLD = (150, 128, 78)    # 眉题暗金
BODY = (230, 230, 238)       # 正文亮灰
KEY = (196, 168, 120)        # 键名暖金
SECTION = (222, 190, 120)    # 段落标题金
BULLET = (160, 200, 232)     # 列表点淡蓝
FOOT = (120, 124, 140)       # 页脚灰

# ── 字体发现 ────────────────────────────────────────────────────
_FONT_REGULAR = [
    # 服务器（Alibaba Cloud Linux / RHEL 系）
    "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/wqy-microhei/wqy-microhei.ttc",
    "/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "/usr/share/fonts/truetype/arphic/uming.ttc",
    "/usr/share/fonts/truetype/arphic/ukai.ttc",
    # Windows 本地开发
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
    r"C:\Windows\Fonts\Deng.ttf",
]
_FONT_BOLD = [
    "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/NotoSansCJK-Bold.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
]

# Noto CJK TTC 内的简体中文 face 索引（JP=0, KR=1, SC=2, TC=3 …）
_NOTOSC_INDEX = 2


def _first_existing(paths: list[str]) -> str | None:
    for p in paths:
        try:
            if os.path.exists(p):
                return p
        except Exception:
            continue
    return None


_font_path: str | None = None
_font_bold_path: str | None = None
_font_sc_index: int = 0


def find_font() -> tuple[str | None, str | None]:
    """返回 (中文字体路径, 粗体路径)。失败返回 (None, None)。"""
    global _font_path, _font_bold_path, _font_sc_index
    if _font_path:
        return _font_path, _font_bold_path
    if Image is None:
        return None, None
    regular = _first_existing(_FONT_REGULAR)
    bold = _first_existing(_FONT_BOLD)
    _font_sc_index = _NOTOSC_INDEX if regular and "NotoSansCJK" in regular else 0
    if regular is None:
        # 最后兜底：任意目录下的常见字体文件
        for base in ("/usr/share/fonts", r"C:\Windows\Fonts"):
            if not os.path.isdir(base):
                continue
            for f in sorted(os.listdir(base)):
                if f.lower().endswith((".ttf", ".ttc", ".otf")):
                    regular = os.path.join(base, f)
                    break
            if regular:
                break
    _font_path, _font_bold_path = regular, bold or regular
    if regular:
        logger.info("cardrender 使用字体: %s (bold=%s)", regular, _font_bold_path)
    return _font_path, _font_bold_path


def _f(size: int, bold: bool = False) -> "ImageFont.FreeTypeFont":
    regular, boldp = find_font()
    if regular is None:
        raise RuntimeError("未找到可用中文字体")
    try:
        return ImageFont.truetype(boldp if bold else regular, size, index=_font_sc_index)
    except Exception:
        return ImageFont.truetype(regular, size, index=0)


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    """按像素宽度换行（中英文混排）。"""
    lines = []
    for raw in text.split("\n") or [""]:
        if not raw.strip():
            lines.append("")
            continue
        cur = ""
        for ch in raw:
            if draw.textlength(cur + ch, font=font) <= max_width:
                cur += ch
            else:
                if cur:
                    lines.append(cur)
                cur = ch
        lines.append(cur)
    return lines


def _line_style(line: str):
    """返回 (颜色, 字体粗体)。"""
    s = line.strip()
    if not s:
        return BODY, False
    if s.startswith("【"):
        return SECTION, True
    if s.startswith("·") or s.startswith("-") or s.startswith("•"):
        return BULLET, False
    idx = s.find("：")
    if 0 < idx <= 6:
        return KEY, False
    return BODY, False


async def render_text_card(
    title: str,
    lines: list[str],
    *,
    width: int = 880,
    max_line_height: int = 2200,
) -> bytes | None:
    """把多行文本渲染为深色卡片 PNG，返回 bytes；失败返回 None。

    支持轻量标记：
      - 空行 → 段间距
      - 以「——」开头 → 分隔线
      - 其余按普通文本绘制（【】/键：值/· 自动配色）
    """
    # 优先 HTML/Chromium 渲染（4G4核服务器已装 Playwright），失败自动降级 Pillow
    try:
        from . import htmlrender
        data = await htmlrender.render_card_png(title, lines, width=width)
        if data:
            return data
    except Exception:
        pass
    if Image is None:
        return None
    try:
        regular, _b = find_font()
        if regular is None:
            return None
        margin = 30
        inner_w = width - margin * 2

        # 度量：先按宽度 880、正文 22 号换行，再决定高度
        body_sz, h1_sz, h2_sz = 22, 34, 20
        title_font = _f(h1_sz, bold=True)
        eye_font = _f(13)
        body_font = _f(body_sz)
        bodysm = _f(body_sz - 3)

        height = margin + 46 + 10 + 20 + 6  # 眉题 + 标题 + 分隔
        wrapped_all = []
        for ln in lines:
            is_rule = str(ln).strip().startswith("——")
            if is_rule:
                wrapped_all.append(None)  # 分隔线
                height += 16
                continue
            if not str(ln).strip():
                wrapped_all.append([""])
                height += 20
                continue
            bold = str(ln).strip().startswith("【")
            _font = body_font if not bold else _f(body_sz, bold=True)
            ws = _wrap(ImageDraw.Draw(Image.new("RGB", (8, 8))), str(ln), _font, inner_w)
            wrapped_all.append(ws)
            height += len(ws) * (body_sz + 11)

        height += margin + 22  # 底部 margin + 页脚
        if height > max_line_height + 120:
            height = max_line_height + 120

        img = Image.new("RGB", (width, int(height)), BG_BOTTOM)
        draw = ImageDraw.Draw(img)

        # 纵向渐变
        for y in range(int(height)):
            t = y / max(1, int(height) - 1)
            r = int(BG_TOP[0] + (BG_BOTTOM[0] - BG_TOP[0]) * t)
            g = int(BG_TOP[1] + (BG_BOTTOM[1] - BG_TOP[1]) * t)
            b = int(BG_TOP[2] + (BG_BOTTOM[2] - BG_TOP[2]) * t)
            draw.line([(0, y), (width, y)], fill=(r, g, b))

        # 边框
        draw.rectangle([2, 2, width - 3, int(height) - 3], outline=BORDER, width=2)
        # 左侧金色饰条
        draw.rectangle([10, 8, 13, int(height) - 8], fill=TITLE_GOLD)

        y = margin + 4
        # 眉题
        draw.text((margin + 16, y), "DAGGERHEART · 匕首心", font=eye_font, fill=EYE_GOLD)
        y += 24
        # 标题
        draw.text((margin + 14, y), str(title), font=title_font, fill=TITLE_GOLD)
        y += h1_sz + 12
        # 标题分隔线
        draw.line([(margin + 14, y), (width - margin - 4, y)], fill=BORDER, width=1)
        y += 10

        for ws in wrapped_all:
            if ws is None:  # 分隔线
                draw.line([(margin + 14, y + 8), (width - margin - 4, y + 8)],
                          fill=(86, 82, 96), width=1)
                y += 16
                continue
            if ws == [""]:
                y += 20
                continue
            s = ws[0]
            color, bold = _line_style(s)
            if bold:
                _fnt = _f(body_sz, bold=True)
            elif color == KEY:
                _fnt = body_font
                # 「键：」金色，值浅灰
                idx = s.find("：")
                draw.text((margin + 14, y), s[: idx + 1], font=_fnt, fill=KEY)
                draw.text((margin + 14 + draw.textlength(s[: idx + 1], font=_fnt), y),
                          s[idx + 1:], font=_fnt, fill=BODY)
                y += body_sz + 11
                for extra in ws[1:]:
                    draw.text((margin + 14, y), extra, font=_fnt, fill=BODY)
                    y += body_sz + 11
                continue
            else:
                _fnt = body_font
            for ln2 in ws:
                draw.text((margin + 14, y), ln2, font=_fnt, fill=color)
                y += body_sz + 11

        # 页脚
        foot = "· 匕首心 Daggerheart · 愿希望与你同在"
        draw.text((margin + 14, int(height) - 18), foot, font=eye_font, fill=FOOT)

        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    except Exception as e:  # pragma: no cover
        logger.warning("cardrender 渲染失败: %s", e)
        return None


if __name__ == "__main__":
    import sys
    import asyncio

    if hasattr(sys.stdout, "buffer"):
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
    sample = [
        "【测试者甲 · 游荡者 Lv1】",
        "闪避值 12　生命 5/5　压力 0/6",
        "属性：敏捷+2 力量+0 灵巧+1 本能+1 风度+0 知识-1",
        "护甲：填充布甲（值 3）",
        "配置：符文护符、棘影刃、微风之靴",
        "宝库：猎人之眼",
        "装备：徒手（1d4 灵巧）",
        "经历：盗贼+2",
        "状态：无",
        "",
        "· 这是列表行示例",
        "· 这是另一条列表行",
        "——",
        "下一段正文。",
    ]
    data = asyncio.run(render_text_card("角色卡", sample))
    if not data:
        print("渲染失败")
        sys.exit(1)
    out = "card_preview.png"
    if not os.path.isabs(out):
        out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", out)
    with open(out, "wb") as f:
        f.write(data)
    print(f"OK -> {out} ({len(data)} bytes, {data[:8].hex()})")