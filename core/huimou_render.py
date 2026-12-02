# -*- coding: utf-8 -*-
"""灰眸 / 德谬歌 / Fairy 档案卡渲染器：把整篇考据回答渲染成高可读性 PNG。

════ 2026-12-02 视觉与排版升级 ════
1. 三界专属视觉主题（按 brand 自动识别）：
   · 灰眸（原神）     → 暖纸墨金（典雅书卷宣纸 + 墨金点缀）
   · 德谬歌（崩铁）   → 星轨靛金（星夜微冷纸面 + 列车靛蓝/星金）
   · Fairy（绝区零）  → 终端青珀（新艾利都情报终端 + 碧青/琥珀）
2. 信息层级全面升级：
   · 【一句话结论】/【摘要】 → 带标题徽章的高亮引导卡
   · 【关键词】              → 精致关键词胶囊标签组
   · 一、/二、/1.1           → 独立二级小标题（告别平铺纯正文）
   · 1. 关键词：正文         → 自动加粗「关键词：」引导，3 秒速览重点
   · 【尚待确认】            → 独立琥珀提示卡，一眼区分“未实锤”边界
   · 【信息来源】/〔参考来源〕→ 底部紧凑元信息区 + 来源可信度彩色徽章（官方原文/社区考据/联网参考）
   · Markdown 兜底           → 自动吸收偶发漏网的 ## / ### / > 引用 / --- / `词条`
3. 清晰度与体积平衡：
   · 支持浮点 device_scale_factor（1.5x 兼顾手机端高清锐利与单次直出不超限）。
"""
from __future__ import annotations

import html as _html
import logging
import re

logger = logging.getLogger("huimou.render")

WIDTH = 1080
SCALE = 2.0
MAX_BYTES = 1_800_000

# ── 三界专属主题色板 ─────────────────────────────────────────────
THEMES = {
    "gi": {
        "bg_top": "#FCF9F2",
        "bg_bottom": "#F4EFE2",
        "card_border": "#E3DAC7",
        "accent": "#A87E3E",
        "accent_soft": "#EFE5CF",
        "title": "#26201B",
        "body": "#363029",
        "dim": "#837A6C",
        "sect": "#755422",
        "subsect": "#3F3222",
        "lead_bg": "#F7F0DF",
        "lead_border": "#C9A155",
        "warn_bg": "#FBF3E4",
        "warn_border": "#D49B4B",
        "warn_title": "#94621D",
        "quote_bg": "#F2EBDC",
        "quote_border": "#DDD1B8",
        "quote_text": "#463E35",
        "gutter": "#AFA48E",
        "hilite": "#876128",
        "chip_bg": "#EFE8D8",
        "badge_bg": "#EFE5CF",
        "badge_fg": "#755422",
    },
    "hsr": {
        "bg_top": "#F8FAFE",
        "bg_bottom": "#EEF2FA",
        "card_border": "#D6DFEE",
        "accent": "#3B5B92",
        "accent_soft": "#E4ECF8",
        "title": "#1C2433",
        "body": "#2F384A",
        "dim": "#6E7B91",
        "sect": "#2A4473",
        "subsect": "#243554",
        "lead_bg": "#EDF2FC",
        "lead_border": "#B89042",
        "warn_bg": "#FAF5E8",
        "warn_border": "#C99A45",
        "warn_title": "#8A641E",
        "quote_bg": "#EBF0F9",
        "quote_border": "#CFD9EC",
        "quote_text": "#38455C",
        "gutter": "#97A5BD",
        "hilite": "#2D4F85",
        "chip_bg": "#E5ECF7",
        "badge_bg": "#E4ECF8",
        "badge_fg": "#2A4473",
    },
    "zzz": {
        "bg_top": "#F7FAFA",
        "bg_bottom": "#ECF2F2",
        "card_border": "#CFE0DF",
        "accent": "#0F766E",
        "accent_soft": "#DFF0EE",
        "title": "#182424",
        "body": "#2B3A3A",
        "dim": "#657A79",
        "sect": "#0C5E58",
        "subsect": "#1F3B3A",
        "lead_bg": "#E6F4F2",
        "lead_border": "#D97706",
        "warn_bg": "#FEF5E7",
        "warn_border": "#D97706",
        "warn_title": "#9A5204",
        "quote_bg": "#E8F0F0",
        "quote_border": "#C5D9D8",
        "quote_text": "#334747",
        "gutter": "#8FA6A5",
        "hilite": "#0E6B64",
        "chip_bg": "#E0EEED",
        "badge_bg": "#DFF0EE",
        "badge_fg": "#0C5E58",
    },
}

# 兼容旧引用常量
BG_TOP = THEMES["gi"]["bg_top"]
BG_BOTTOM = THEMES["gi"]["bg_bottom"]
CARD_BORDER = THEMES["gi"]["card_border"]
ACCENT = THEMES["gi"]["accent"]
TITLE = THEMES["gi"]["title"]
BODY = THEMES["gi"]["body"]
DIM = THEMES["gi"]["dim"]
SECT = THEMES["gi"]["sect"]

LEAD_SECTIONS = ("【一句话结论】", "【结论】", "【一句话总结】", "【摘要】")
KEYWORD_SECTIONS = ("【关键词】",)
WARN_SECTIONS = ("【尚待确认】", "【存疑与待确认】", "【待确认】")
META_SECTIONS = ("【信息来源】", "【参考来源】", "〔参考来源〕", "〔信息来源〕")


def _pick_theme(brand: str) -> dict:
    b = (brand or "").lower()
    if "德谬歌" in b or "astral" in b or "星穹" in b or "hsr" in b:
        return THEMES["hsr"]
    if "fairy" in b or "绝区零" in b or "新艾利都" in b or "eridu" in b or "zzz" in b:
        return THEMES["zzz"]
    return THEMES["gi"]


def esc(t) -> str:
    return _html.escape(str(t if t is not None else ""), quote=True)


# ── 文本归一 ────────────────────────────────────────────────────
_ASCII_QUOTE_PAIRS = re.compile(r'"([^"\n]{1,80})"')
_BOLD_RE = re.compile(r"\*\*([^*\n]{1,80})\*\*")
_CODE_RE = re.compile(r"`([^`\n]{1,60})`")


def normalize_quotes(text: str) -> str:
    """把英文直引号与成对中文双引号统一成「」，减少混用杂乱感。"""
    t = text or ""
    t = _ASCII_QUOTE_PAIRS.sub(lambda m: "「" + m.group(1) + "」", t)
    t = re.sub(r"“([^”\n]{1,80})”", lambda m: "「" + m.group(1) + "」", t)
    t = re.sub(r"(?<![\w'])'(?![\w'])([^'\n]{1,40})'(?![\w'])",
               lambda m: "『" + m.group(1) + "』", t)
    return t


def _inline(text: str) -> str:
    """行内处理：esc + **粗体** + `词条` + 短「引文」柔和强调。"""
    t = esc(text)
    t = _BOLD_RE.sub(r"<strong>\1</strong>", t)
    t = _CODE_RE.sub(r'<code class="chip">\1</code>', t)
    # 仅对 <=40 字的短专名/短引文加轻微强调色；长段对话引文保持正常深墨色以防整段泛黄
    t = re.sub(r"「([^」]{1,40})」", r'「<i class="hq">\1</i>」', t)
    return t


def _inline_with_leadin(text: str) -> str:
    """识别「关键词：正文」结构，把冒号前简短引导词自动加粗，提升扫读效率。"""
    m = re.match(r"^([^：:，。！？；\n]{2,18})([：:])\s*(.+)$", text)
    if m and not text.startswith(("http://", "https://", "「", "《")):
        k, sep, rest = m.group(1), m.group(2), m.group(3)
        # 避免把已经带 ** 的重复包裹
        k_html = _inline(k) if "**" in k else f'<strong class="leadin">{_inline(k)}{esc(sep)}</strong>'
        return f"{k_html} {_inline(rest)}" if "**" not in k else f"{k_html}{esc(sep)} {_inline(rest)}"
    return _inline(text)


def _format_source_line(text: str) -> str:
    """给来源行末尾的可信度标注渲染彩色小徽章。"""
    t = text.strip()
    badge_html = ""
    # 匹配末尾 （官方原文） / (原文) / （社区考据） / （联网参考） / （推断）
    m = re.search(r"[（(]([^（）()]{2,18})[）)]$", t)
    if m:
        tag = m.group(1).strip()
        cls = "tag-dim"
        if any(k in tag for k in ("官方", "原文", "游戏内", "一级", "tier=1", "档案")):
            cls = "tag-t1"
        elif any(k in tag for k in ("社区", "考据", "wiki", "Wiki", "二级", "tier=2")):
            cls = "tag-t2"
        elif any(k in tag for k in ("联网", "推断", "参考", "三级", "tier=3")):
            cls = "tag-t3"
        t = t[:m.start()].rstrip(" —-·")
        badge_html = f' <span class="src-tag {cls}">{esc(tag)}</span>'
    return _inline(t) + badge_html


# ── 正文分块 ────────────────────────────────────────────────────
_RE_SECT = re.compile(r"^[【〔][^】〕]{1,24}[】〕]$")
_RE_MD_H2 = re.compile(r"^#{1,2}\s+(.+)$")
_RE_MD_H3 = re.compile(r"^#{3,4}\s+(.+)$")
_RE_SUBSECT_CN = re.compile(r"^([一二三四五六七八九十]{1,3}[、.])\s*(.{2,36})$")
_RE_SUBSECT_NUM = re.compile(r"^(\d{1,2}\.\d{1,2})\s+(.{2,40})$")
_RE_NUM = re.compile(r"^(\d{1,2})[.、)]\s*(.+)$")
_RE_BULLET = re.compile(r"^([·•▪\-–—\*])\s+(.+)$")
_RE_QUOTE = re.compile(r"^>\s*(.+)$")
_RE_HR = re.compile(r"^[-*_—]{3,}$")


def _clean_sect_title(s: str) -> str:
    return s.strip("【】〔〕").strip()


def _para_html(text: str) -> str:
    """答案正文 → 结构化 HTML。"""
    out: list[str] = []
    mode = "body"  # body | lead | keywords | warn | meta
    buf: list[str] = []

    def flush_box():
        nonlocal buf, mode
        if not buf:
            return
        if mode == "lead":
            inner = "".join(f'<div class="lead-p">{_inline(x)}</div>' for x in buf)
            out.append(
                '<div class="lead">'
                '<div class="lead-tag">核心结论</div>'
                f'{inner}</div>'
            )
        elif mode == "keywords":
            kws = []
            for line in buf:
                for kw in re.split(r"[、，,；;|/]+", line):
                    kw = kw.strip()
                    if kw:
                        kws.append(kw)
            if kws:
                pills = "".join(f'<span class="kw-pill">{esc(k)}</span>' for k in kws[:12])
                out.append(f'<div class="kw-bar"><span class="kw-lbl">关键词</span>{pills}</div>')
        elif mode == "warn":
            inner_parts = []
            for x in buf:
                mb = _RE_BULLET.match(x) or _RE_NUM.match(x)
                if mb:
                    inner_parts.append(
                        f'<div class="warn-li"><span class="warn-dot">•</span>'
                        f'<span class="warn-txt">{_inline_with_leadin(mb.group(2))}</span></div>'
                    )
                else:
                    inner_parts.append(f'<div class="warn-p">{_inline_with_leadin(x)}</div>')
            out.append(
                '<div class="warn-box">'
                '<div class="warn-head">尚待确认 · 证据边界</div>'
                f'{"".join(inner_parts)}</div>'
            )
        buf = []

    for raw in (text or "").split("\n"):
        s = raw.strip()

        if not s:
            if mode in ("lead", "keywords", "warn"):
                continue
            out.append('<div class="gap soft"></div>')
            continue

        # 兜底识别 Markdown 分割线
        if _RE_HR.fullmatch(s):
            flush_box()
            mode = "body"
            out.append('<div class="hr"></div>')
            continue

        # 兜底识别 Markdown # / ## 标题 → 转为节标题
        mh2 = _RE_MD_H2.match(s)
        if mh2:
            s = f"【{mh2.group(1).strip('【】 ')}】"

        # 节标题 【xxx】 / 〔xxx〕
        if _RE_SECT.fullmatch(s):
            flush_box()
            if s in LEAD_SECTIONS:
                mode = "lead"
                continue
            if s in KEYWORD_SECTIONS:
                mode = "keywords"
                continue
            if s in WARN_SECTIONS:
                mode = "warn"
                continue
            if s in META_SECTIONS:
                mode = "meta"
                out.append(f'<div class="sect meta-sect">{esc(_clean_sect_title(s))}</div>')
                continue
            mode = "body"
            out.append(f'<div class="sect">{esc(_clean_sect_title(s))}</div>')
            continue

        # 特殊盒子收集
        if mode in ("lead", "keywords", "warn"):
            buf.append(s)
            continue

        # Markdown ### 标题 → 二级小标题
        mh3 = _RE_MD_H3.match(s)
        if mh3 and mode == "body":
            out.append(f'<div class="subsect">{_inline(mh3.group(1).strip())}</div>')
            continue

        # 二级小标题：一、xxx / 1.1 xxx（短标题行，不以句号结尾）
        if mode == "body":
            ms1 = _RE_SUBSECT_CN.match(s)
            if ms1 and not s.endswith(("。", "！", "？")):
                out.append(
                    f'<div class="subsect"><span class="sub-idx">{esc(ms1.group(1))}</span>'
                    f'{_inline(ms1.group(2))}</div>'
                )
                continue
            ms2 = _RE_SUBSECT_NUM.match(s)
            if ms2 and not s.endswith(("。", "！", "？")):
                out.append(
                    f'<div class="subsect"><span class="sub-idx">{esc(ms2.group(1))}</span>'
                    f'{_inline(ms2.group(2))}</div>'
                )
                continue

        # Markdown 引用块 > ...
        mq = _RE_QUOTE.match(s)
        if mq and mode == "body":
            out.append(f'<div class="callout">{_inline(mq.group(1))}</div>')
            continue

        # 数字列表
        m = _RE_NUM.match(s)
        if m:
            if mode == "meta":
                out.append(
                    f'<div class="li li-num meta-li">'
                    f'<span class="num">{esc(m.group(1))}.</span>'
                    f'<span class="lit">{_format_source_line(m.group(2))}</span></div>'
                )
            else:
                out.append(
                    f'<div class="li li-num">'
                    f'<span class="num">{esc(m.group(1))}.</span>'
                    f'<span class="lit">{_inline_with_leadin(m.group(2))}</span></div>'
                )
            continue

        # 项目符号列表
        m2 = _RE_BULLET.match(s)
        if m2:
            if mode == "meta":
                out.append(
                    f'<div class="li meta-li">'
                    f'<span class="num dot">•</span>'
                    f'<span class="lit">{_format_source_line(m2.group(2))}</span></div>'
                )
            else:
                out.append(
                    f'<div class="li">'
                    f'<span class="num dot">•</span>'
                    f'<span class="lit">{_inline_with_leadin(m2.group(2))}</span></div>'
                )
            continue

        # 元信息节普通行
        if mode == "meta":
            out.append(f'<div class="meta-p">{_format_source_line(s)}</div>')
            continue

        out.append(f'<div class="p">{_inline_with_leadin(s)}</div>')

    flush_box()

    html = "\n".join(out)
    # 连续列表项之间去掉空行缝隙
    html = re.sub(r'(</div>)\n<div class="gap soft"></div>\n(<div class="li)', r'\1\n\2', html)
    # 节标题 / 二级标题 / 卡片块前去掉多余空行
    html = re.sub(r'(<div class="gap soft"></div>\n)+(<div class="(?:sect|subsect|lead|warn-box|kw-bar))', r'\2', html)
    # 合并连续多个空行
    html = re.sub(r'(<div class="gap soft"></div>\n){2,}', '<div class="gap soft"></div>\n', html)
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
    th = _pick_theme(brand)
    qblocks = "".join(quote_html(q) for q in (quotes or []))
    qsection = ""
    if qblocks:
        qsection = ('<div class="sect qsec">检索原文节选</div>'
                    '<div class="qhint">以下为检索到的原始文本（左侧数字为原文行号）</div>'
                    + qblocks)

    body_html = _para_html(normalize_quotes(answer))
    meta_chips = ""
    if meta:
        bits = [b.strip() for b in meta.split("·") if b.strip()]
        meta_chips = "".join(f'<span class="meta-item">{esc(b)}</span>' for b in bits)

    return f"""<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8"><style>
* {{ margin:0; padding:0; box-sizing:border-box; }}
body {{ background:{th['bg_bottom']};
       font-family:"Noto Sans CJK SC","Source Han Sans SC","WenQuanYi Micro Hei",sans-serif;
       -webkit-font-smoothing:antialiased; }}
.card {{ width:{WIDTH}px; padding:46px 56px 38px;
        background:linear-gradient(180deg,{th['bg_top']} 0%,{th['bg_bottom']} 100%);
        border:1px solid {th['card_border']}; border-top:6px solid {th['accent']}; border-radius:14px; }}

/* 头部 */
.top-bar {{ display:flex; align-items:center; justify-content:space-between; margin-bottom:16px; }}
.brand-pill {{ display:inline-block; background:{th['badge_bg']}; color:{th['badge_fg']};
              font-size:18px; font-weight:700; letter-spacing:3px; padding:6px 14px;
              border-radius:6px; }}
.q {{ color:{th['title']}; font-size:38px; font-weight:800; line-height:1.34; letter-spacing:.3px; }}
.meta-row {{ display:flex; flex-wrap:wrap; gap:8px 16px; margin-top:14px; align-items:center; }}
.meta-item {{ color:{th['dim']}; font-size:19px; letter-spacing:.3px; }}
.meta-item + .meta-item::before {{ content:"·"; margin-right:16px; opacity:.55; }}
.rule {{ height:1px; background:linear-gradient(90deg,{th['accent']} 0%,{th['card_border']} 35%,transparent 100%);
        margin:22px 0 14px; }}

/* 节标题 */
.sect {{ color:{th['sect']}; font-size:29px; font-weight:800; line-height:1.38;
        margin:30px 0 12px; padding-left:14px; border-left:5px solid {th['accent']};
        letter-spacing:.4px; }}
.meta-sect {{ font-size:22px; margin:30px 0 10px; border-left:4px solid {th['card_border']};
             color:{th['dim']}; font-weight:700; letter-spacing:1px; }}
.qsec {{ margin-top:34px; }}

/* 二级小标题 */
.subsect {{ color:{th['subsect']}; font-size:26px; font-weight:700; line-height:1.45;
           margin:20px 0 8px; padding-bottom:5px; border-bottom:1px dashed {th['card_border']}; }}
.sub-idx {{ color:{th['accent']}; margin-right:6px; }}

/* 正文 */
.p {{ color:{th['body']}; font-size:25px; line-height:1.82; margin:9px 0;
     word-break:break-word; text-align:justify; letter-spacing:.15px; }}
.gap {{ height:10px; }}
.gap.soft {{ height:7px; }}
.hr {{ height:1px; background:{th['card_border']}; margin:20px 0; }}
.p strong, .lit strong, .lead-p strong, .warn-p strong, .warn-txt strong {{
    color:{th['title']}; font-weight:700; }}
.leadin {{ color:{th['title']}; font-weight:700; }}
.hq {{ color:{th['hilite']}; font-style:normal; font-weight:500; }}
.chip {{ background:{th['chip_bg']}; color:{th['title']}; font-family:inherit;
        font-size:22px; padding:1px 7px; border-radius:4px; }}

/* 列表 */
.li {{ display:flex; margin:8px 0; padding-left:4px; }}
.num {{ color:{th['accent']}; font-size:25px; flex:0 0 38px; line-height:1.82; font-weight:700; }}
.num.dot {{ color:{th['accent']}; flex:0 0 28px; }}
.lit {{ color:{th['body']}; font-size:25px; line-height:1.82; flex:1 1 auto;
       word-break:break-word; text-align:justify; letter-spacing:.15px; }}

/* 【一句话结论】引导块 */
.lead {{ background:{th['lead_bg']}; border:1px solid {th['card_border']};
        border-left:6px solid {th['lead_border']}; border-radius:10px;
        padding:18px 24px 18px 22px; margin:14px 0 12px; }}
.lead-tag {{ display:inline-block; color:{th['accent']}; font-size:17px; font-weight:800;
            letter-spacing:3px; margin-bottom:8px; text-transform:uppercase; }}
.lead-p {{ color:{th['title']}; font-size:26px; font-weight:500; line-height:1.78;
          margin:5px 0; word-break:break-word; text-align:justify; }}

/* 【关键词】胶囊栏 */
.kw-bar {{ display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin:12px 0 16px; }}
.kw-lbl {{ color:{th['dim']}; font-size:19px; font-weight:700; margin-right:4px; }}
.kw-pill {{ background:{th['chip_bg']}; color:{th['sect']}; font-size:19px; font-weight:600;
           padding:3px 12px; border-radius:999px; border:1px solid {th['card_border']}; }}

/* 【尚待确认】琥珀提示卡 */
.warn-box {{ background:{th['warn_bg']}; border:1px solid {th['card_border']};
            border-left:5px solid {th['warn_border']}; border-radius:10px;
            padding:16px 22px; margin:24px 0 12px; }}
.warn-head {{ color:{th['warn_title']}; font-size:20px; font-weight:800;
             letter-spacing:1.5px; margin-bottom:8px; }}
.warn-p {{ color:{th['body']}; font-size:23px; line-height:1.76; margin:5px 0;
          word-break:break-word; text-align:justify; }}
.warn-li {{ display:flex; margin:5px 0; }}
.warn-dot {{ color:{th['warn_border']}; flex:0 0 22px; font-size:23px; line-height:1.76; font-weight:700; }}
.warn-txt {{ color:{th['body']}; font-size:23px; line-height:1.76; flex:1 1 auto; text-align:justify; }}

/* 行内引用块 */
.callout {{ background:{th['quote_bg']}; border-left:4px solid {th['accent']};
           border-radius:6px; padding:12px 18px; margin:10px 0;
           color:{th['quote_text']}; font-size:24px; line-height:1.78; }}

/* 元信息列表（信息来源 + 彩色可信度徽章） */
.meta-li {{ margin:5px 0; }}
.meta-li .num {{ color:{th['gutter']}; font-size:21px; flex:0 0 32px; line-height:1.7; }}
.meta-li .lit {{ color:{th['dim']}; font-size:21px; line-height:1.7; text-align:left; }}
.meta-p {{ color:{th['dim']}; font-size:21px; line-height:1.7; margin:5px 0 5px 4px;
          word-break:break-word; }}
.src-tag {{ display:inline-block; font-size:16px; font-weight:700; padding:1px 8px;
           border-radius:4px; margin-left:4px; vertical-align:1px; }}
.tag-t1 {{ background:#E2F3E8; color:#1E6B3B; }}
.tag-t2 {{ background:#E4EEFB; color:#24528A; }}
.tag-t3 {{ background:#F5ECD8; color:#8A5E1B; }}
.tag-dim {{ background:{th['chip_bg']}; color:{th['dim']}; }}

/* 原文引用块 */
.qhint {{ color:{th['dim']}; font-size:19px; margin-bottom:14px; }}
.quote {{ background:{th['quote_bg']}; border:1px solid {th['quote_border']};
         border-left:5px solid {th['accent']}; border-radius:9px;
         padding:16px 20px 16px 0; margin:0 0 18px; }}
.qhead {{ color:{th['sect']}; font-size:20px; font-weight:700; margin:0 0 10px 18px;
         word-break:break-all; }}
.qnote {{ color:{th['dim']}; font-size:18px; margin:0 0 10px 18px; }}
.ql {{ display:flex; }}
.qn {{ color:{th['gutter']}; font-size:18px; flex:0 0 50px; text-align:right;
      padding-right:11px; line-height:1.8; font-variant-numeric:tabular-nums; }}
.qt {{ color:{th['quote_text']}; font-size:22px; line-height:1.8; flex:1 1 auto;
      padding-right:16px; word-break:break-word; white-space:pre-wrap; }}

/* 页脚 */
.foot {{ color:{th['dim']}; font-size:18px; line-height:1.68; margin-top:26px;
        border-top:1px solid {th['card_border']}; padding-top:15px; white-space:pre-wrap; }}
</style></head><body><div class="card">
<div class="top-bar"><span class="brand-pill">{esc(brand)}</span></div>
<div class="q">{esc(question)}</div>
{f'<div class="meta-row">{meta_chips}</div>' if meta_chips else ''}
<div class="rule"></div>
{body_html}
{qsection}
<div class="foot">{esc(footer)}</div>
</div></body></html>"""


DEFAULT_FOOTER = ("资料来自「智慧宫问问」公开档案：游戏内原文 · 官方文案 · 米游社 · B站Wiki · 萌娘百科。\n"
                  "灰眸只做检索与整理，二手来源不作为定论。")


async def _render_once(question: str, answer: str, quotes: list[dict], *,
                       meta: str, footer: str, width: int, scale: float,
                       timeout: float, brand: str) -> bytes | None:
    try:
        from playwright.async_api import async_playwright
    except Exception as e:
        logger.warning("playwright 不可用，档案卡降级为纯文本：%s", e)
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
                sf = max(1.0, float(scale))
                page = await browser.new_page(viewport={"width": width, "height": 400},
                                              device_scale_factor=sf)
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
                     scale: float = SCALE, timeout: float = 60.0,
                     brand: str = "灰眸 · AKASHA ARCHIVE") -> bytes | None:
    """渲染档案卡为 PNG；失败返回 None（调用方降级为纯文本）。"""
    png = await _render_once(question, answer, quotes, meta=meta, footer=footer,
                             width=width, scale=scale, timeout=timeout, brand=brand)
    if png and len(png) > MAX_BYTES and float(scale) > 1.0:
        next_scale = 1.25 if float(scale) >= 1.8 else 1.0
        logger.info("档案卡 %d 字节偏大，降到 %.2f 倍重渲", len(png), next_scale)
        small = await _render_once(question, answer, quotes, meta=meta, footer=footer,
                                   width=width, scale=next_scale, timeout=timeout, brand=brand)
        if small and len(small) <= MAX_BYTES:
            png = small
        elif small and next_scale > 1.0:
            tiny = await _render_once(question, answer, quotes, meta=meta, footer=footer,
                                      width=width, scale=1.0, timeout=timeout, brand=brand)
            if tiny:
                png = tiny
        elif small:
            png = small
    return png
