# -*- coding: utf-8 -*-
"""core/htmlrender.py — 用 Playwright + Chromium 把卡片渲染为精美 PNG（HTML/CSS）。

匕首心风格：墨蓝渐变底 + 鎏金标题 + 圆角细边框。
- 异步 API（Async Playwright），在 asyncio 事件循环内直接 await；渲染失败返回 None（调用方降级 Pillow/文本）。
- Chromium 路径：默认 Playwright 缓存；可用环境变量 PLAYWRIGHT_BROWSERS_PATH 覆盖。
"""
import logging
import os

logger = logging.getLogger("htmlrender")

_BROWSERS_PATH = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")

# ── 主题色（与 cardrender 保持一致）──
BG_TOP = "#1e202e"
BG_BOTTOM = "#161822"
BORDER = "#a88e58"
TITLE_GOLD = "#d8b45c"
EYE_GOLD = "#96804e"
BODY = "#e6e6ee"
KEY = "#c4a878"
SECTION = "#debe78"
BULLET = "#a0c8e8"
FOOT = "#787c8c"


def _escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _line_html(line: str) -> str:
    s = line.strip()
    if not s:
        return ""
    if s.startswith("——"):
        return '<div class="hr"></div>'
    if s.startswith("【"):
        return f'<div class="line section">{_escape(s)}</div>'
    if s.startswith(("·", "-", "•")):
        return f'<div class="line bullet">{_escape(s)}</div>'
    idx = s.find("：")
    if 0 < idx <= 6:
        return (f'<div class="line"><span class="k">{_escape(s[: idx + 1])}</span>'
                f'<span class="v">{_escape(s[idx + 1:])}</span></div>')
    return f'<div class="line">{_escape(s)}</div>'


def _build_card_html(title: str, lines: list[str], *,
                     eyebrow: str = "DAGGERHEART · 匕首心",
                     foot: str = "· 匕首心 Daggerheart · 愿希望与你同在") -> str:
    body_lines = "\n".join(_line_html(str(ln)) for ln in lines)
    return f"""<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8"><style>
* {{ margin:0; padding:0; box-sizing:border-box; }}
body {{ background:#161822; font-family:"Noto Sans CJK SC","WenQuanYi Micro Hei",sans-serif; }}
.card {{ width:880px; padding:32px 36px 26px; background:linear-gradient(180deg,{BG_TOP} 0%,{BG_BOTTOM} 100%);
        border:2px solid {BORDER}; border-left:6px solid {TITLE_GOLD}; border-radius:6px; }}
.eyebrow {{ color:{EYE_GOLD}; font-size:13px; letter-spacing:3px; margin-bottom:6px; }}
.title {{ color:{TITLE_GOLD}; font-size:34px; font-weight:700; margin-bottom:10px; }}
.title-rule {{ height:1px; background:{BORDER}; margin-bottom:14px; }}
.line {{ color:{BODY}; font-size:20px; line-height:1.75; margin:3px 0; word-break:break-all; }}
.section {{ color:{SECTION}; font-weight:700; margin-top:10px; }}
.bullet {{ color:{BULLET}; padding-left:4px; }}
.k {{ color:{KEY}; }} .v {{ color:{BODY}; }}
.hr {{ height:1px; background:#565260; margin:10px 0; }}
.foot {{ color:{FOOT}; font-size:13px; margin-top:18px; }}
</style></head><body><div class="card">
<div class="eyebrow">{_escape(eyebrow)}</div>
<div class="title">{_escape(title)}</div>
<div class="title-rule"></div>
{body_lines}
<div class="foot">{_escape(foot)}</div>
</div></body></html>"""


async def render_card_png(title: str, lines: list[str], *, width: int = 880,
                          eyebrow: str = "DAGGERHEART · 匕首心",
                          foot: str = "· 匕首心 Daggerheart · 愿希望与你同在") -> bytes | None:
    """用 Chromium 渲染卡片 HTML 为 PNG（异步），失败返回 None。"""
    try:
        from playwright.async_api import async_playwright
    except Exception as e:  # playwright 未安装
        logger.debug("htmlrender 不可用: %s", e)
        return None
    html = _build_card_html(title, lines, eyebrow=eyebrow, foot=foot)
    try:
        async with async_playwright() as p:
            # chromium 路径由 Playwright 自动解析（PLAYWRIGHT_BROWSERS_PATH 环境变量或默认缓存）
            browser = await p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-gpu", "--font-render-hinting=none"])
            try:
                # viewport 给足高度，再用 full_page 截整页。
                # 注意：原先用 document.body.scrollHeight 测高在 Chromium 里会返回视口高度，
                # 导致卡片被截成固定高度（短卡长卡都是同样高度），必须用 full_page。
                page = await browser.new_page(viewport={"width": width, "height": 200}, device_scale_factor=2)
                await page.set_content(html, wait_until="networkidle")
                try:
                    await page.evaluate("document.fonts.ready")
                except Exception:
                    pass
                await page.wait_for_timeout(300)
                # 紧贴卡片裁切：量 .card 的真实高度，避免 full_page 带出大片空白背景
                box = await page.evaluate(
                    "() => { const el = document.querySelector('.card');"
                    " if (!el) return null; const r = el.getBoundingClientRect();"
                    " return {w: Math.ceil(r.width), h: Math.ceil(r.height)}; }"
                )
                if box and box.get("h"):
                    # 关键：clip 超出视口时会被截断到视口高度，
                    # 所以必须先把视口调到卡片实际高度，再裁切。
                    h = int(box["h"])
                    await page.set_viewport_size({"width": width, "height": max(200, h)})
                    await page.wait_for_timeout(80)
                    return await page.screenshot(
                        clip={"x": 0, "y": 0, "width": int(box["w"]), "height": h},
                        type="png")
                return await page.screenshot(full_page=True, type="png")
            finally:
                await browser.close()
    except Exception as e:
        logger.warning("htmlrender 渲染失败: %s", e)
        return None


if __name__ == "__main__":
    import asyncio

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
    data = asyncio.run(render_card_png("角色卡", sample))
    if not data:
        print("渲染失败")
        raise SystemExit(1)
    with open("html_preview.png", "wb") as f:
        f.write(data)
    print(f"OK -> html_preview.png ({len(data)} bytes)")
