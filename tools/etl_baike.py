# -*- coding: utf-8 -*-
"""把《日月全事》原神世界观手册灌进灰眸的本地库。

来源优先级（用户 2026-09-26 定）：
  · 默认吃**网页版**（genshinlore.cn 的内容；仓库 GenshinLore-main/md 就是它的正文源）
  · **至冬章**吃本地 PDF《苍星圣敕·至冬史略一（二次格式优化）Rev.1》
    —— 网页版至冬章自己都标注了「至冬章改动较大，具体参见首页PDF原文」，
       而且用户说网页版至冬后期问题很多，所以这一章以 PDF 定稿为准。
  · 网页版 md/Snezhnaya.md 因此**不入库**，避免和 PDF 版本打架。

产出：先写 gi_corpus.new.db，校验通过再原子替换 gi_corpus.db。
"""
from __future__ import annotations

import glob
import html as _html
import json
import os
import re
import sqlite3
import sys

ROOT = "/root/genshinlore"
SITE = os.path.join(ROOT, "GenshinLore-main")
OUT = "/opt/qq-roleplay-bot/data/gi_corpus/gi_corpus.new.db"

T_WEB = "日月全事·网页版"
T_PDF = "日月全事·至冬史略一(Rev.1)"
T_EXTRA = "日月全事·网页版"

DOCS: list[tuple[str, str, str, str, str]] = []
_PATHS: set[str] = set()

MIN_BODY = 150        # 非空白字符数下限；低于此值的块并入下一篇
MAX_BODY = 6000       # 超过就按段落切开


def _nz(s: str) -> int:
    return len(re.sub(r"\s", "", s or ""))


def add(path: str, name: str, type_: str, category: str, content: str) -> bool:
    content = (content or "").strip()
    if _nz(content) < 60:
        return False
    path = re.sub(r'[\\:*?"<>|\x00-\x1f]+', "-", path).strip("/")
    base, ext = os.path.splitext(path)
    i = 2
    while path in _PATHS:
        path = "%s~%d%s" % (base, i, ext)
        i += 1
    _PATHS.add(path)
    DOCS.append((path, (name or "").strip(), type_, category, content))
    return True


# ── 段落切分（超长文档） ────────────────────────────────────────
def split_long(text: str, limit: int = MAX_BODY) -> list[str]:
    if _nz(text) <= limit:
        return [text]
    paras = re.split(r"\n\s*\n", text)
    out, cur, n = [], [], 0
    for p in paras:
        c = _nz(p)
        if cur and n + c > limit:
            out.append("\n\n".join(cur))
            cur, n = [], 0
        cur.append(p)
        n += c
    if cur:
        out.append("\n\n".join(cur))
    return out


def push(path: str, name: str, type_: str, category: str, content: str) -> None:
    parts = split_long(content)
    for i, p in enumerate(parts):
        suffix = "" if len(parts) == 1 else "（%d／%d）" % (i + 1, len(parts))
        pth = path
        if suffix:
            base, ext = os.path.splitext(path)
            pth = base + suffix + ext
        add(pth, name + suffix, type_, category, p)


# ── Markdown ──────────────────────────────────────────────────
_H = re.compile(r"^(#{1,6})\s+(.*)$", re.M)


def md_clean(t: str) -> str:
    # 「!!!」夹的是站点的视频嵌入块（B站链接 + 标题），对剧情问答纯属噪声，整块丢掉
    t = re.sub(r"(?ms)^!{3,}[ \t]*$.*?^!{3,}[ \t]*$", "", t)
    # 「:::」夹的是编者注 —— 内容很有价值（辨析、读音、出处），只丢标记行
    t = re.sub(r"(?m)^:{3,}.*$", "", t)
    # 代码围栏标记去掉，里面的引文保留
    t = re.sub(r"(?m)^\s*```.*$", "", t)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)
    t = re.sub(r"<img[^>]*>", "", t)
    t = re.sub(r"(?is)<sup[^>]*>(.*?)</sup>", r"^\1", t)
    t = re.sub(r"(?is)<br\s*/?>", "\n", t)
    t = re.sub(r"(?is)</?(span|font|u|em|i|b|strong)[^>]*>", "", t)
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"\*\*(.*?)\*\*", r"\1", t)
    t = re.sub(r"(?m)^>\s?", "", t)
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def slug(s: str) -> str:
    s = re.sub(r"\s+", " ", (s or "").strip())
    s = re.sub(r'[\\/:*?"<>|#]+', "-", s)
    return s[:80] or "未命名"


def walk_md(text: str, prefix: str, type_: str, category: str) -> int:
    """把一份 md 按标题切成文档；小块向上并入下一篇。"""
    text = md_clean(text)
    marks = [(m.start(), len(m.group(1)), m.group(2).strip()) for m in _H.finditer(text)]
    n = 0
    if not marks:
        push(prefix + "/正文.md", os.path.basename(prefix), type_, category, text)
        return 1
    stack: list[tuple[int, str]] = []
    carry = ""
    for i, (pos, lvl, title) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        body = text[pos:end].strip()
        while stack and stack[-1][0] >= lvl:
            stack.pop()
        stack.append((lvl, title))
        crumbs = [t for _, t in stack]
        if _nz(body) < MIN_BODY:
            carry = (carry + "\n\n" + body).strip()
            continue
        content = (carry + "\n\n" + body).strip() if carry else body
        carry = ""
        pth = prefix + "/" + "/".join(slug(c) for c in crumbs) + ".md"
        push(pth, " / ".join(crumbs[-2:]) if len(crumbs) > 1 else title, type_, category, content)
        n += 1
    if carry:
        pth = prefix + "/" + "tail.md"
        push(pth, "（续）", type_, category, carry)
        n += 1
    return n


# ── HTML ──────────────────────────────────────────────────────
_NAV = {"世界观手册", "首页", "前言", "基本设定", "提瓦特历史", "各国历史",
        "时间线", "关于手册", "关于本站", "原图下载↗", "时间线 - 日月全事",
        "加载中...", "投稿协议", "×", "×"}


def html_text(h: str) -> str:
    h = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", "\n", h)
    h = re.sub(r"(?is)<br\s*/?>", "\n", h)
    h = re.sub(r"(?is)</t[dh]>", " | ", h)
    h = re.sub(r"(?is)</tr>", "\n", h)
    h = re.sub(
        r"(?is)</(p|div|li|ul|ol|h[1-6]|section|article|header|footer|nav|main|table|thead|tbody|blockquote|pre)>",
        "\n", h)
    h = re.sub(r"(?is)<[^>]+>", "", h)
    h = _html.unescape(h)
    h = h.replace("\xa0", " ")
    out = []
    for ln in h.split("\n"):
        s = re.sub(r"[ \t]+", " ", ln).strip()
        s = re.sub(r"^(\|\s*)+", "", s).strip()
        s = re.sub(r"(\s*\|)+$", "", s).strip()
        if not s or s in _NAV:
            continue
        if s.startswith(("此页面在平板", "电脑端可以使用", "按Ctrl", "此页面已加入",
                         "每一行前面的复选框", "严格依据游戏内", "整理者：")):
            continue
        out.append(s)
    txt = "\n".join(out)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt.strip()


# ── PDF ───────────────────────────────────────────────────────
def pdf_pages(doc):
    from collections import Counter
    raw = [p.get_text() for p in doc]
    firsts = []
    for t in raw:
        ls = [l.strip() for l in t.split("\n") if l.strip()]
        firsts.append(ls[0] if ls else "")
    runners = {f for f, c in Counter(f for f in firsts if f).items() if c >= 3}
    DROP = {"免费书籍 · 禁止售卖", "Free Books · Not for Sale"}
    pages, chapters = [], []
    for t in raw:
        lines = [l.strip() for l in t.split("\n")]
        keep = []
        for s in lines:
            if not s:
                keep.append("")
                continue
            if s in DROP or re.fullmatch(r"\d{1,4}", s):
                continue
            keep.append(s)
        # 去掉页眉（只去第一处，正文里第二次出现的同名标题要留）
        i = 0
        while i < len(keep) and not keep[i]:
            i += 1
        chapter = ""
        if i < len(keep) and keep[i] in runners:
            chapter = keep[i]
            keep.pop(i)
        while keep and not keep[0]:
            keep.pop(0)
        txt = re.sub(r"\n{3,}", "\n\n", "\n".join(keep)).strip()
        pages.append(txt)
        chapters.append(chapter)
    return pages, chapters


_KEEPCH = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fffA-Za-z0-9]")


def norm_map(s: str):
    out, idx = [], []
    for i, ch in enumerate(s):
        if _KEEPCH.match(ch):
            out.append(ch.lower())
            idx.append(i)
    return "".join(out), idx


def walk_pdf(pdf_path, lo=0, hi=None, prefix="", type_="", category=""):
    import bisect
    import pymupdf
    doc = pymupdf.open(pdf_path)
    pages, chapters = pdf_pages(doc)
    offs, buf, pos = [], [], 0
    for t in pages:
        offs.append(pos)
        buf.append(t)
        pos += len(t) + 1
    full = "\n".join(buf)
    nfull, nmap = norm_map(full)
    toc = doc.get_toc()
    hi = len(toc) if hi is None else hi
    sel = toc[lo:hi]

    entries = []
    cursor = 0
    for lvl, title, pno in sel:
        base = offs[max(0, min(pno - 1, len(offs) - 1))]
        j0 = bisect.bisect_left(nmap, base)
        nt = "".join(ch for ch in title.lower() if _KEEPCH.match(ch))
        posn = base
        if nt:
            j = nfull.find(nt, max(j0, cursor))
            if j < 0:
                j = nfull.find(nt, j0)
            if j >= 0:
                # nmap[j] 是「第一个被保留的字符」的位置，标点（·「（…）不在
                # 保留集里，直接用会把标题开头的「（」吃掉（实测：文档正文
                # 从「五）愚人众」开始）。回退到行首才对。
                posn = full.rfind("\n", 0, nmap[j]) + 1
                cursor = j
        entries.append((lvl, title.strip(), pno, posn))

    count = 0
    stack: list[tuple[int, str]] = []
    carry = ""
    for i, (lvl, title, pno, posn) in enumerate(entries):
        end = entries[i + 1][3] if i + 1 < len(entries) else len(full)
        body = full[posn:end].strip()
        while stack and stack[-1][0] >= lvl:
            stack.pop()
        stack.append((lvl, title))
        crumbs = [t for _, t in stack]
        if _nz(body) < 200:
            carry = (carry + "\n\n" + body).strip()
            continue
        content = (carry + "\n\n" + body).strip() if carry else body
        carry = ""
        p_end = entries[i + 1][2] - 1 if i + 1 < len(entries) else pno
        if p_end < pno:
            p_end = pno
        span = ("p%d" % pno) if p_end == pno else ("p%d-%d" % (pno, p_end))
        # 出处信息挂在**文件名**上，不塞进正文 —— 正文是要原样贴给群友看的「原文」，
        # 第一行顶着一行 [出处] 元信息很难看。
        shown = (" / ".join(crumbs[-2:]) if len(crumbs) > 1 else title) + "（%s）" % span
        pth = prefix + "/" + "/".join(slug(c) for c in crumbs) + ".md"
        push(pth, shown, type_, category, content)
        count += 1
    if carry:
        push(prefix + "/tail.md", "（续）", type_, category, carry)
        count += 1
    doc.close()
    return count


# ══ 组装 ═══════════════════════════════════════════════════════
def build() -> int:
    # 1) 网页版各国历史（至冬除外：那一章吃 PDF）
    skip = {"Snezhnaya.md"}
    for f in sorted(glob.glob(os.path.join(SITE, "md", "*.md"))):
        b = os.path.basename(f)
        if b in skip:
            continue
        t = open(f, encoding="utf-8", errors="ignore").read()
        if b in ("Mondstadt.md", "Liyue.md", "Inazuma.md", "Sumeru.md",
                 "Fontaine.md", "Natlan.md", "Khaenriah.md", "Teyvathis.md"):
            cat = b[:-3]
            walk_md(t, "日月全事/网页版/%s" % cat, T_WEB, cat)
        else:
            walk_md(t, "日月全事/网页版/附录/%s" % b[:-3], T_WEB, "附录")

    # 2) 基本设定（网页版独有页面）
    for f in sorted(glob.glob(os.path.join(SITE, "basiclore", "*", "base.html"))):
        key = os.path.basename(os.path.dirname(f))
        t = html_text(open(f, encoding="utf-8", errors="ignore").read())
        push("日月全事/网页版/基本设定/%s.md" % slug(key), "基本设定 / %s" % key,
             T_EXTRA, "基本设定", t)

    # 3) 时间线 / 剧情顺序 / 彩蛋
    tl = html_text(open(os.path.join(SITE, "genshinbasichis.html"), encoding="utf-8", errors="ignore").read())
    push("日月全事/网页版/时间线/提瓦特历史时间线.md", "提瓦特历史时间线（网页版）",
         T_EXTRA, "时间线", tl)

    lin = html_text(open(os.path.join(SITE, "Linear", "base.html"), encoding="utf-8", errors="ignore").read())
    push("日月全事/网页版/剧情顺序/原神剧情线性观看顺序.md", "原神剧情线性观看顺序（网页版）",
         T_EXTRA, "剧情顺序", lin)

    for f in ("interestfacts.json", "notice.json"):
        p = os.path.join(SITE, f)
        if os.path.exists(p):
            try:
                data = json.load(open(p, encoding="utf-8"))
            except Exception:
                continue
            push("日月全事/网页版/彩蛋/%s.md" % f[:-5], "彩蛋与公告 / %s" % f,
                 T_EXTRA, "彩蛋", json.dumps(data, ensure_ascii=False, indent=1))
    if os.path.exists(os.path.join(SITE, "interestfacts.html")):
        t = html_text(open(os.path.join(SITE, "interestfacts.html"), encoding="utf-8", errors="ignore").read())
        push("日月全事/网页版/彩蛋/interestfacts-page.md", "彩蛋页 / 页面文本", T_EXTRA, "彩蛋", t)

    # 4) 至冬章：本地 PDF 定稿
    pdfs = sorted(glob.glob(os.path.join(ROOT, "1.*.pdf")))
    if pdfs:
        import pymupdf
        d = pymupdf.open(pdfs[0])
        toc = d.get_toc()
        d.close()
        idx = [i for i, (l, t, p) in enumerate(toc) if l == 1 and "至冬" in t]
        kn = [i for i, (l, t, p) in enumerate(toc) if l == 1 and "坎瑞亚" in t]
        lo = idx[0] if idx else 0
        hi = kn[0] if kn else len(toc)
        sys.stderr.write("PDF 至冬章：outline[%d:%d]  p%d-%d\n"
                         % (lo, hi, toc[lo][2], toc[hi - 1][2]))
        walk_pdf(pdfs[0], lo, hi, "日月全事/至冬史略一(Rev.1)", T_PDF, "至冬")
    return len(DOCS)


def write_db(path: str) -> tuple[int, int]:
    if os.path.exists(path):
        os.remove(path)
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE docs (
        path TEXT PRIMARY KEY, path_hash TEXT, name TEXT, type TEXT, category TEXT,
        source TEXT, content TEXT, bytes INTEGER DEFAULT 0, status TEXT DEFAULT 'ok',
        err TEXT, fetched_at TEXT, total_lines INTEGER DEFAULT 0, complete INTEGER DEFAULT 1)""")
    con.execute("CREATE VIRTUAL TABLE docs_fts USING fts5("
                "content, name, path UNINDEXED, path_hash UNINDEXED, tokenize='trigram')")
    n = tot = 0
    for pth, name, typ, cat, content in DOCS:
        con.execute(
            "INSERT INTO docs (path, path_hash, name, type, category, source, content,"
            " bytes, status, fetched_at, total_lines, complete)"
            " VALUES (?,?,?,?,?,?,?,?, 'ok', datetime('now'), ?, 1)",
            (pth, "", name, typ, cat, pth.split("/")[0], content,
             len(content.encode("utf-8")), content.count("\n") + 1))
        con.execute("insert into docs_fts (content,name,path,path_hash) values (?,?,?,?)",
                    (content, name, pth, ""))
        n += 1
        tot += len(content.encode("utf-8"))
    con.commit()
    try:
        con.execute("INSERT INTO docs_fts(docs_fts) VALUES('optimize')")
        con.commit()
    except Exception as e:      # optimize 只是个加速项，失败不影响可用性
        sys.stderr.write("fts optimize 跳过：%s\n" % e)
    con.close()
    return n, tot


if __name__ == "__main__":
    total = build()
    print("收集到 %d 篇" % total)
    n, tot = write_db(OUT)
    print("已写入 %s：%d 篇 / %.1f MB" % (OUT, n, tot / 1048576))
    from collections import Counter
    c = Counter((d[2], d[3]) for d in DOCS)
    for (t, cat), k in sorted(c.items(), key=lambda x: -x[1]):
        print("   %-28s %-10s %4d" % (t, cat, k))
    print()
    c2 = Counter(d[3] for d in DOCS)
    for cat, k in sorted(c2.items(), key=lambda x: -x[1]):
        print("   类别 %-14s %4d 篇" % (cat, k))
    print("总正文 %d 字" % sum(len(d[4]) for d in DOCS))
