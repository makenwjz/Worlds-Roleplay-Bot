# -*- coding: utf-8 -*-
"""灰眸 / 德谬歌档案卡：把整篇回答渲染成一张 PNG。

════ 2026-11-24 可读性改版 ════

实测旧版样图（767KB / 2000×3836）发现的五个问题：

  ① 引号混用  —— 正文里出现英文直引号 "炉契烬"，而其他地方是「」，
                 同一张图里两种引号并存，很扎眼。
  ② 列表缩进错位 —— `1. 2. 3.` 的序号列占 46px 但整块没有左内边距，
                 正文和列表项的起点对不齐，看起来像悬空的一块。
  ③ 段间距不均 —— 【小标题】下方 16px、正文段间 11px、空行 14px，
                 三种间距混在一起，读起来没有节奏。
  ④ 图太高   —— 1000px 宽 + 27px 字号 + 1.95 行高，1600 字能到 3836px，
                 群里会被压糊。
  ⑤ 层次不足 —— 【一句话结论】和【信息来源】跟正文一模一样，
                 读者要自己去找重点。

本版改动：
  · 引号归一（"..." → 「...」），`**粗体**` 松绑成 <strong>
  · 列表用左内边距 + 固定序号列，与正文左缘对齐
  · 间距梯级化：节 30/12、段 8、空行 10 —— 由大到小，节奏清楚
  · 宽度 1080、字号 26、行高 1.8 —— 同样文字高度降约 25%
  · 【一句话结论】渲染成带底色的引导块（第一眼就看到结论）
  · 【信息来源】降级成小号灰字列表（元信息，不该跟正文抢视线）
  · 原文引用块换成更轻的样式

实现说明（这些坑都踩过，别改回去）：
- 用 document.body.scrollHeight 测高在 Chromium 里会返回**视口高度**，长卡会被截断；
- clip 超出视口又会被裁到视口高度 —— 所以必须「先量 .card 的高度 → 改视口 → 再裁切」。
- 渲染失败一律返回 None，调用方必须能退回纯文本。
"""
from __future__ import annotations

import html as _html
import logging
import re

logger = logging.getLogger("huimou.render")

WIDTH = 1080
SCALE = 2
MAX_BYTES = 1_800_000

# ── 暖纸墨金 ────────────────────────────────────────────────────
BG_TOP = "#FBF8F1"
BG_BOTTOM = "#F4EFE4"
CARD_BORDER = "#E2D9C6"
ACCENT = "#A8804A"
TITLE = "#2B2622"
BODY = "#3B352E"
DIM = "#8C8375"
SECT = "#7A5C2E"
QUOTE_BG = "#F2ECDF"
QUOTE_BORDER = "#E0D5BF"
QUOTE_TEXT = "#4A433A"
GUTTER = "#B3A994"
LEAD_BG = "#F6F0E2"        # 【一句话结论】的底色
LEAD_BORDER = "#C9A961"
HILITE = "#8A6A34"         # 正文内「引文」的强调色

# 这些节名用「引导块」渲染 —— 是一眼要抓的结论
LEAD_SECTIONS = ("【一句话结论】", "【结论】", "【一句话总结】")
# 这些节名降级成元信息样式
META_SECTIONS = ("【信息来源】", "【参考来源】")


def esc(t) -> str:
    return _html.escape(str(t if t is not None else ""), quote=True)


# ── 文本归一 ────────────────────────────────────────────────────
_ASCII_QUOTE_PAIRS = re.compile(r'"([^"\n]{1,80})"')
_BOLD_RE = re.compile(r"\*\*([^*\n]{1,60})\*\*")


def normalize_quotes(text: str) -> str:
    """把英文直引号换成中文引号，与正文里的「」统一。

    只处理成对的短引号（<= 80 字），避免把跨段的引号误配对。
    """
    t = text or ""
    # "..." → 「...」
    t = _ASCII_QUOTE_PAIRS.sub(lambda m: "「" + m.group(1) + "」", t)
    # 单引号成对 → 『』（嵌套用）
    t = re.sub(r"(?<![\w'])'(?![\w'])([^'\n]{1,40})'(?![\w'])",
               lambda m: "『" + m.group(1) + "』", t)
    return t


def _inline(text: str) -> str:
    """行内处理：先 esc，再把 **粗体** 和「引文」变成标记。"""
    t = esc(text)
    # **粗体** → <strong>
    t = _BOLD_RE.sub(lambda m: "<strong>" + m.group(1) + "</strong>", t)
    # 「引文」加一点强调色（不改字号，避免打断阅读）
    t = re.sub(r"「([^」]{1,60})」", r'「<i class="hq">\1</i>」', t)
    return t


# ── 正文分块 ────────────────────────────────────────────────────
_RE_SECT = re.compile(r"^【.+】$")
_RE_NUM = re.compile(r"^(\d{1,2})[.、)]\s*(.+)$")
_RE_BULLET = re.compile(r"^([·•▪\-–—])\s*(.+)$")
_RE_KV = re.compile(r"^([^：:]{1,10})[：:]\s*(.+)$")


def _para_html(text: str) -> str:
    """答案正文 → HTML。识别 【小标题】/数字列表/项目符号/键值行。"""
    out: list[str] = []
    in_meta_section = False
    in_lead = False
    lead_buf: list[str] = []

    def flush_lead():
        nonlocal lead_buf, in_lead
        if in_lead and lead_buf:
            inner = "".join(f'<div class="lead-p">{_inline(x)}</div>' for x in lead_buf)
            out.append(f'<div class="lead">{inner}</div>')
        lead_buf = []
        in_lead = False

    for raw in (text or "").split("\n"):
        s = raw.strip()

        if not s:
            if in_lead:
                continue                    # 引导块内部不留空
            # 2026-11-24：列表项之间的空行不要变 gap，
            # 否则 1./2./3. 之间会夹出零星的大缝，看起来像分散的段落。
            # 紧挨着列表的空行待下一行出来再判断。
            out.append('<div class="gap soft"></div>')
            continue

        # 小标题
        if _RE_SECT.fullmatch(s):
            flush_lead()
            if s in LEAD_SECTIONS:
                in_lead = True
                in_meta_section = False
                out.append('<div class="lead-head">结论</div>')
                continue
            in_meta_section = s in META_SECTIONS
            cls = "sect meta-sect" if in_meta_section else "sect"
            out.append(f'<div class="{cls}">{esc(s)}</div>')
            continue

        # 引导块内容
        if in_lead:
            lead_buf.append(s)
            continue

        # 数字列表
        m = _RE_NUM.match(s)
        if m:
            cls = "li li-num meta-li" if in_meta_section else "li li-num"
            out.append(f'<div class="{cls}">'
                       f'<span class="num">{esc(m.group(1))}.</span>'
                       f'<span class="lit">{_inline(m.group(2))}</span></div>')
            continue

        # 项目符号
        m2 = _RE_BULLET.match(s)
        if m2:
            cls = "li meta-li" if in_meta_section else "li"
            out.append(f'<div class="{cls}">'
                       f'<span class="num dot">•</span>'
                       f'<span class="lit">{_inline(m2.group(2))}</span></div>')
            continue

        # 元信息节的普通行（来源条目常写成《书名》—— 来源）
        if in_meta_section:
            out.append(f'<div class="meta-p">{_inline(s)}</div>')
            continue

        out.append(f'<div class="p">{_inline(s)}</div>')

    flush_lead()

    # 2026-11-24：紧邻列表的 gap 收窄或去掉，让列表成一个整体
    html = "\n".join(out)
    html = html.replace('<div class="gap soft"></div>\n<div class="li',
                        '<div class="gap soft"></div>\n<div class="li')
    # 列表项之间的 gap 直接删掉（连续 li 之间不该有空行）
    import re as _re
    html = _re.sub(r'(</div>)\n<div class="gap soft"></div>\n(<div class="li)',
                   r'\1\n\2', html)
    # 列表块紧右边的小标题，前面已经有 30px 上边距，gap 再多就松散
    html = _re.sub(r'(<div class="gap soft"></div>)\n(<div class="sect)',
                   r'\2', html)
    return html


def quote_html(q: dict) -> str:
    """单个原文引用块：抬头（文件 + 行号 + 来源）+ 带行号的原文。"""
    head_bits = [esc(q.get("file") or ""), esc(q.get("range_text") or "")]
    src = q.get("source") or ""
    if src:
        head_bits.append(esc(src))
    head = " · ".join(b for b in head_bits if b)
    lines = q.get("lines") or []
    start = int(q.get("start") or 1)
    body = []
    for i, ln in enumerate(lines):
        no = start + i
        body.append(
            f'<div class="ql"><span class="qn">{no}</span>'
            f'<span class="qt">{esc(ln) if ln.strip() else "&nbsp;"}</span></div>'
        )
    note = q.get("note") or ""
    return (
        f'<div class="quote"><div class="qhead">{head}</div>'
        f'{"<div class=qnote>" + esc(note) + "</div>" if note else ""}'
        f'<div class="qbody">{"".join(body)}</div></div>'
    )


def build_html(question: str, answer: str, quotes: list[dict],
               *, meta: str = "", footer: str = "",
               brand: str = "灰眸 · AKASHA ARCHIVE") -> str:
    qblocks = "".join(quote_html(q) for q in (quotes or []))
    qsection = ""
    if qblocks:
        qsection = ('<div class="sect qsec">原文</div>'
                    '<div class="qhint">以下为检索到的原始文本（左侧数字为原文行号）</div>'
                    + qblocks)

    # 引号归一在渲染层兜底：模型偶尔会吐英文引号
    body_html = _para_html(normalize_quotes(answer))

    return f"""<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8"><style>
* {{ margin:0; padding:0; box-sizing:border-box; }}
body {{ background:{BG_BOTTOM};
       font-family:"Noto Sans CJK SC","Source Han Sans SC","WenQuanYi Micro Hei",sans-serif; }}
.card {{ width:{WIDTH}px; padding:44px 52px 36px;
        background:linear-gradient(180deg,{BG_TOP} 0%,{BG_BOTTOM} 100%);
        border:1px solid {CARD_BORDER}; border-top:4px solid {ACCENT}; border-radius:12px; }}

/* 头部 */
.brand {{ color:{DIM}; font-size:19px; letter-spacing:6px; margin-bottom:12px; }}
.q {{ color:{TITLE}; font-size:38px; font-weight:700; line-height:1.34; letter-spacing:.4px; }}
.meta {{ color:{DIM}; font-size:20px; margin-top:12px; letter-spacing:.4px; }}
.rule {{ height:1px; background:{CARD_BORDER}; margin:24px 0 6px; }}

/* 小标题：上边距大、下边距小 —— 让人一眼看出「这一节开始了」 */
.sect {{ color:{SECT}; font-size:30px; font-weight:700; line-height:1.4;
        margin:30px 0 12px; padding-left:14px; border-left:6px solid {ACCENT}; }}
.meta-sect {{ font-size:25px; margin:32px 0 10px; border-left-color:{CARD_BORDER};
             color:{DIM}; font-weight:700; }}
.qsec {{ margin-top:34px; }}

/* 正文 */
.p {{ color:{BODY}; font-size:26px; line-height:1.8; margin:8px 0;
     word-break:break-word; letter-spacing:.1px; }}
.gap {{ height:10px; }}
.gap.soft {{ height:8px; }}
.p strong {{ color:{TITLE}; font-weight:700; }}
.hq {{ color:{HILITE}; font-style:normal; }}

/* 列表：整块左内边距 + 固定序号列，与正文左缘对齐 */
.li {{ display:flex; margin:7px 0; padding-left:2px; }}
.num {{ color:{ACCENT}; font-size:26px; flex:0 0 40px; line-height:1.8; font-weight:700; }}
.num.dot {{ color:{ACCENT}; }}
.lit {{ color:{BODY}; font-size:26px; line-height:1.8; flex:1 1 auto;
       word-break:break-word; letter-spacing:.1px; }}
.lit strong {{ color:{TITLE}; }}

/* 元信息列表（信息来源）：小一号、灰一点 */
.meta-li {{ margin:5px 0; }}
.meta-li .num {{ color:{GUTTER}; font-size:22px; flex:0 0 34px; line-height:1.7; }}
.meta-li .lit {{ color:{DIM}; font-size:22px; line-height:1.7; }}
.meta-p {{ color:{DIM}; font-size:22px; line-height:1.7; margin:5px 0 5px 2px;
          word-break:break-word; }}

/* 【一句话结论】：带底色的引导块 */
.lead-head {{ color:{ACCENT}; font-size:19px; font-weight:700; letter-spacing:5px;
             margin:26px 0 9px; opacity:.9; }}
.lead {{ background:{LEAD_BG}; border-left:5px solid {LEAD_BORDER}; border-radius:8px;
        padding:18px 22px; margin:0 0 6px; }}
.lead-p {{ color:{TITLE}; font-size:27px; line-height:1.75; margin:4px 0;
          word-break:break-word; letter-spacing:.1px; }}
.lead-p strong {{ color:{TITLE}; }}

/* 原文引用块 */
.qhint {{ color:{DIM}; font-size:20px; margin-bottom:14px; }}
.quote {{ background:{QUOTE_BG}; border:1px solid {QUOTE_BORDER}; border-left:5px solid {ACCENT};
         border-radius:9px; padding:16px 20px 16px 0; margin:0 0 18px; }}
.qhead {{ color:{SECT}; font-size:21px; font-weight:700; margin:0 0 10px 18px;
         word-break:break-all; }}
.qnote {{ color:{DIM}; font-size:18px; margin:0 0 10px 18px; }}
.ql {{ display:flex; }}
.qn {{ color:{GUTTER}; font-size:19px; flex:0 0 52px; text-align:right;
      padding-right:11px; line-height:1.8; font-variant-numeric:tabular-nums; }}
.qt {{ color:{QUOTE_TEXT}; font-size:23px; line-height:1.8; flex:1 1 auto;
      padding-right:16px; word-break:break-word; white-space:pre-wrap; }}

/* 页脚 */
.foot {{ color:{DIM}; font-size:18px; line-height:1.7; margin-top:28px;
        border-top:1px solid {CARD_BORDER}; padding-top:16px; white-space:pre-wrap; }}
</style></head><body><div class="card">
<div class="brand">{esc(brand)}</div>
<div class="q">{esc(question)}</div>
{f'<div class="meta">{esc(meta)}</div>' if meta else ''}
<div class="rule"></div>
{body_html}
{qsection}
<div class="foot">{esc(footer)}</div>
</div></body></html>"""


DEFAULT_FOOTER = ("资料来自「智慧宫问问」公开档案：游戏内原文 · 官方文案 · 米游社 · B站Wiki · 萌娘百科。\n"
                  "灰眸只做检索与整理，二手来源不作为定论。")


async def _render_once(question: str, answer: str, quotes: list[dict], *,
                       meta: str, footer: str, width: int, scale: int,
                       timeout: float, brand: str) -> bytes | None:
    try:
        from playwright.async_api import async_playwright
    except Exception as e:
        logger.warning("playwright 不可用，灰眸降级为纯文本：%s", e)
        return None

    html = build_html(question, answer, quotes, meta=meta,
                      footer=footer or DEFAULT_FOOTER, brand=brand)
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-gpu", "--font-render-hinting=none",
                      "--disable-dev-shm-usage"],
            )
            try:
                page = await browser.new_page(viewport={"width": width, "height": 400},
                                              device_scale_factor=max(1, int(scale)))
                await page.set_content(html, wait_until="load", timeout=timeout * 1000)
                try:
                    await page.evaluate("document.fonts.ready")
                except Exception:
                    pass
                await page.wait_for_timeout(300)
                box = await page.evaluate(
                    "() => { const el = document.querySelector('.card');"
                    " if (!el) return null; const r = el.getBoundingClientRect();"
                    " return {w: Math.ceil(r.width), h: Math.ceil(r.height)}; }"
                )
                if box and box.get("h"):
                    h = int(box["h"])
                    # 必须先改视口再裁切：clip 超出视口会被截到视口高度
                    await page.set_viewport_size({"width": width, "height": max(400, h)})
                    await page.wait_for_timeout(100)
                    return await page.screenshot(
                        clip={"x": 0, "y": 0, "width": int(box["w"]), "height": h},
                        type="png", timeout=timeout * 1000)
                return await page.screenshot(full_page=True, type="png", timeout=timeout * 1000)
            finally:
                await browser.close()
    except Exception as e:
        logger.warning("档案卡渲染失败：%s: %s", type(e).__name__, e)
        return None


async def render_png(question: str, answer: str, quotes: list[dict], *,
                     meta: str = "", footer: str = "", width: int = WIDTH,
                     scale: int = SCALE, timeout: float = 60.0,
                     brand: str = "灰眸 · AKASHA ARCHIVE") -> bytes | None:
    """渲染档案卡为 PNG；失败返回 None（调用方降级为纯文本）。"""
    png = await _render_once(question, answer, quotes, meta=meta, footer=footer,
                             width=width, scale=scale, timeout=timeout, brand=brand)
    if png and len(png) > MAX_BYTES and scale > 1:
        logger.info("档案卡 %d 字节偏大，降到 1 倍重渲", len(png))
        small = await _render_once(question, answer, quotes, meta=meta, footer=footer,
                                   width=width, scale=1, timeout=timeout, brand=brand)
        if small:
            png = small
    return png


if __name__ == "__main__":
    import asyncio

    demo_q = "炉契烬是什么"
    demo_a = """【一句话结论】
数据库里没有"炉契烬"这个词，只有拼音相同的「卢契烬」。它是至冬堡炉灰区的一个帮派，与「伊兹梅洛」对立。

【剧情与设定分析】
官方游戏内书籍里，卢契烬是被当作一个会"存续"的组织提及的。一份密报写道：「今日也未寻找到如冬贼阁下所说的『外乡旅者』，回禀后兹梅伊阁下认为此人是『高桌』与『卢契烬』能够存续的关键」。

另一份守备记录里，被抓的潜入者被怀疑是「高桌」、「卢契烬」，还是「能源协会」派来的人。可见在官方文本中，卢契烬与高桌、能源协会并列，都是炉灰区有名号的势力。

1. 炉灰区有三大势力：高桌、卢契烬、能源协会
2. 卢契烬与伊兹梅洛对立
3. 首领是兹梅伊

【考据与细节】
社区考据认为「卢契烬」这个名字本身带有"炉灰"意象，可能对应俄语中的某个词根。

【尚待确认】
资料里没有说明这个帮派的具体起源时间。

【信息来源】
1. 《Book1236》—— 游戏内书籍原文（原文）
2. 《至冬.md》—— 社区考据（考据）"""
    out = asyncio.run(render_png(demo_q, demo_a, [],
                                 meta="原神 · 资料 6 篇 · 2026-11-24 10:30"))
    if out:
        open("/tmp/sample_after.png", "wb").write(out)
        print("OK %d 字节" % len(out))