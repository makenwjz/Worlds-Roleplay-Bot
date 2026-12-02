# -*- coding: utf-8 -*-
"""build_hsr.py —— 崩铁（德谬歌）剧情 + 世界观数据库构建。

数据源（全部实测可用）：
  A. yatta/Project Amber 崩铁接口  sr.yatta.moe/api/v2/cn
     avatar 98     角色官方介绍 + 角色故事(script.story) + 官方语音(script.voice)
     book 828      游戏内书籍原文(series.*.story)
     message 228   短信/对话剧情(sectionList.*.items.*.textMain/textOption)
     item 780      道具描述与来历(description/story)
     equipment 170 光锥描述
     relic 62      遗器/位面饰品故事(suite.*.story)
  B. 本地 wiki 库（考据层，降权）  data/hsr_corpus/hsr_corpus.db  4187 篇
  C. theBowja/starrail-data 术语/世界观小贴士（可选，小文件）

可断点续跑：doc.path 已存在则跳过；每 25 篇提交一次。
用法：
  python build_hsr.py --types avatar,book,message
  python build_hsr.py --types item,equipment,relic
  python build_hsr.py --types wiki
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import socket
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

# 这台机器 IPv6 路由不通，而 raw.githubusercontent 走 Cloudflare IPv6 会卡死
# 在 SYN-SENT 直到超时。强制所有出站请求走 IPv4。
_orig_gai = socket.getaddrinfo


def _gai_v4(host, port, family=0, type=0, proto=0, flags=0):
    return _orig_gai(host, port, socket.AF_INET, type, proto, flags)


socket.getaddrinfo = _gai_v4

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lore_lib as L  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) lore-builder/2.0"}
API = "https://sr.yatta.moe/api/v2/cn"
VH = "44F1"
WIKI_DB = "/opt/qq-roleplay-bot/data/hsr_corpus/hsr_corpus.db"
# raw.githubusercontent 从这台腾讯云机器完全不通（v4/v6 都超时），走 gh-proxy 镜像
RAW_PATHS = [
    "https://gh-proxy.com/https://raw.githubusercontent.com/theBowja/starrail-data/main/data/CHS",
    "https://ghfast.top/https://raw.githubusercontent.com/theBowja/starrail-data/main/data/CHS",
    "https://raw.githubusercontent.com/theBowja/starrail-data/main/data/CHS",
]
CANON = "yatta-vh" + VH


def http_json(url: str, tries: int = 3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            if i == tries - 1:
                print("     ! 取失败 %s: %s" % (url[-60:], e), flush=True)
                return None
            time.sleep(1.5 * (i + 1))
    return None


def api(path: str):
    d = http_json("%s/%s?vh=%s" % (API, path, VH))
    if isinstance(d, dict) and d.get("response") == 200:
        return d.get("data")
    return None


# ── 各类型的文档构造 ────────────────────────────────────────────
def doc_avatar(con, iid, d) -> int:
    name = d.get("name") or str(iid)
    ft = d.get("fetter") or {}
    types = d.get("types") or {}
    path_t = (types.get("pathType") or {}).get("name") or ""
    elem = (types.get("combatType") or {}).get("name") or ""
    lines = ["# %s" % name, "",
             "- 类别：崩铁角色档案（官方数据）",
             "- 命途：%s　属性：%s　稀有度：%s★" % (path_t, elem, d.get("rank") or "?"),
             "- 阵营/派系：%s" % (ft.get("faction") or "未标注"),
             "- 实装版本：%s" % str(d.get("release") or "")[:60]]
    cv = ft.get("cv") or {}
    if cv:
        lines.append("- 声优：%s" % "，".join("%s %s" % (k, v) for k, v in cv.items() if v))
    lines.append("")
    if ft.get("description"):
        lines += ["## 官方介绍", ft["description"], ""]
    script = d.get("script") or {}
    for s in (script.get("story") or []):
        t = (s.get("title") or "").strip()
        x = (s.get("text") or "").strip()
        if x:
            lines += ["## %s" % (t or "角色故事"), x, ""]
    vs = script.get("voice") or []
    if vs:
        lines.append("## 官方语音")
        for v in vs:
            t = (v.get("title") or "").strip()
            x = (v.get("text") or "").strip()
            if x:
                lines.append("- 【%s】%s" % (t, x))
        lines.append("")
    return L.add_doc(con, world="hsr", kind="character", source="official-yatta",
                     canon_version=CANON, src_id=str(iid),
                     path="hsr/character/%s-%s" % (iid, name),
                     title=name, text="\n".join(lines), entities=[name], min_chars=120)


def doc_book(con, iid, d) -> int:
    name = d.get("name") or str(iid)
    made = 0
    series = d.get("series") or {}
    if not isinstance(series, dict):
        return 0
    for k, s in series.items():
        if not isinstance(s, dict):
            continue
        story = s.get("story") or s.get("textJoinList") or ""
        if isinstance(story, list):
            story = "\n".join(str(x) for x in story if x)
        title = s.get("name") or name
        txt = "# %s\n\n- 类别：崩铁游戏内书籍（官方数据）\n- 书籍：%s\n\n%s" % (
            title, name, story)
        made += 1 if L.add_doc(
            con, world="hsr", kind="book", source="official-yatta", canon_version=CANON,
            src_id="%s-%s" % (iid, k), path="hsr/book/%s-%s" % (iid, k),
            title=title, text=txt, entities=[name, title], min_chars=100) else 0
    return made


def doc_message(con, iid, d) -> int:
    contacts = d.get("contacts") or {}
    who = contacts.get("name") or str(iid)
    lines = ["# 短信对话 · %s" % who, "",
             "- 类别：崩铁短信/对话剧情（官方数据）",
             "- 联系人：%s（%s）" % (who, contacts.get("signature") or ""),
             "- 主线：%s" % ("是" if d.get("isMain") else "否"), ""]
    n = 0
    for sec in (d.get("sectionList") or []):
        items = sec.get("items") or {}
        if not isinstance(items, dict):
            continue
        lines.append("## 对话段")
        for mid in sorted(items.keys(), key=lambda x: (len(str(x)), str(x))):
            it = items[mid] or {}
            t = (it.get("textMain") or "").strip()
            if t:
                sender = it.get("sender") or ""
                lines.append("- **%s**：%s" % (sender or who, t))
                n += 1
            for opt in (it.get("textOption") or []):
                if isinstance(opt, dict) and opt.get("text"):
                    lines.append("  - 选项：%s" % opt["text"])
                elif isinstance(opt, str) and opt:
                    lines.append("  - 选项：%s" % opt)
        lines.append("")
    if n < 2:
        return 0
    return 1 if L.add_doc(
        con, world="hsr", kind="dialogue", source="official-yatta", canon_version=CANON,
        src_id=str(iid), path="hsr/message/%s" % iid,
        title="短信 · %s" % who, text="\n".join(lines), entities=[who], min_chars=80) else 0


def doc_item(con, iid, d) -> int:
    name = d.get("name") or str(iid)
    desc = d.get("description") or ""
    story = d.get("story") or ""
    if isinstance(story, list):
        story = "\n".join(str(x) for x in story if x)
    body = (desc or "") + "\n\n" + (story or "")
    if len(body.strip()) < 80:
        return 0
    txt = "# %s\n\n- 类别：崩铁道具/材料（官方数据）\n- 稀有度：%s\n\n%s" % (
        name, d.get("rank") or "?", body)
    return 1 if L.add_doc(
        con, world="hsr", kind="lore", source="official-yatta", canon_version=CANON,
        src_id=str(iid), path="hsr/item/%s-%s" % (iid, name),
        title=name, text=txt, entities=[name], min_chars=100) else 0


def doc_equipment(con, iid, d) -> int:
    name = d.get("name") or str(iid)
    desc = d.get("description") or ""
    if len(desc.strip()) < 60:
        return 0
    txt = "# %s\n\n- 类别：崩铁光锥（官方数据）\n- 稀有度：%s\n- 命途：%s\n\n%s" % (
        name, d.get("rank") or "?", ((d.get("types") or {}).get("pathType") or {}).get("name") or "", desc)
    return 1 if L.add_doc(
        con, world="hsr", kind="lightcone", source="official-yatta", canon_version=CANON,
        src_id=str(iid), path="hsr/lightcone/%s-%s" % (iid, name),
        title=name, text=txt, entities=[name], min_chars=80) else 0


def doc_relic(con, iid, d) -> int:
    name = d.get("name") or str(iid)
    suite = d.get("suite") or {}
    if not isinstance(suite, dict):
        return 0
    lines = ["# %s" % name, "", "- 类别：崩铁遗器/位面饰品（官方数据）", ""]
    for part, p in suite.items():
        if not isinstance(p, dict):
            continue
        pn = p.get("name") or part
        for key in ("story", "description"):
            v = (p.get(key) or "").strip()
            if v:
                lines += ["## %s · %s" % (pn, "故事" if key == "story" else "描述"), v, ""]
    if len("\n".join(lines)) < 150:
        return 0
    return 1 if L.add_doc(
        con, world="hsr", kind="relic", source="official-yatta", canon_version=CANON,
        src_id=str(iid), path="hsr/relic/%s-%s" % (iid, name),
        title=name, text="\n".join(lines), entities=[name], min_chars=120) else 0


def doc_terms(con) -> int:
    """theBowja 的术语/世界观小贴士 + 命途定义。"""
    made = 0
    for fn, kind, title in (("loadingtips", "loading", "加载提示（世界观术语）"),
                            ("paths", "lore", "命途定义")):
        d = None
        for base in RAW_PATHS:
            d = http_json("%s/%s.json" % (base, fn), tries=1)
            if isinstance(d, dict) and d:
                print("   %s 来自 %s" % (fn, base.split("/")[2]), flush=True)
                break
        if not isinstance(d, dict):
            print("   %s 取不到，跳过" % fn, flush=True)
            continue
        for k, v in d.items():
            if not isinstance(v, dict):
                continue
            nm = v.get("Name") or v.get("name") or k
            de = v.get("Description") or v.get("description") or ""
            if len(de.strip()) < 20:
                continue
            txt = "# %s\n\n- 类别：崩铁%s（官方数据）\n\n%s" % (nm, title, de)
            made += 1 if L.add_doc(
                con, world="hsr", kind=kind, source="official-curated", canon_version="4.6",
                src_id=str(k), path="hsr/terms/%s/%s" % (fn, k),
                title=nm, text=txt, entities=[], min_chars=40) else 0
    return made


HANDLERS = {"avatar": doc_avatar, "book": doc_book, "message": doc_message,
            "item": doc_item, "equipment": doc_equipment, "relic": doc_relic}


def import_wiki(con) -> int:
    """本地 B 站 wiki 库 → 考据层（kind=wiki，检索时降权）。"""
    if not os.path.exists(WIKI_DB):
        print("   wiki 库不存在，跳过")
        return 0
    src = sqlite3.connect("file:%s?mode=ro" % WIKI_DB, uri=True)
    rows = src.execute("SELECT path,name,type,category,content FROM docs").fetchall()
    src.close()
    made = 0
    for i, (path, name, typ, cat, content) in enumerate(rows, 1):
        if not content or len(content) < 80:
            continue
        txt = "# %s\n\n- 类别：崩铁考据（B站WIKI，非官方）\n- 原分类：%s / %s\n\n%s" % (
            name or path, typ or "", cat or "", content)
        made += 1 if L.add_doc(
            con, world="hsr", kind="wiki", source="wiki-bwiki", canon_version="",
            src_id=path, path="hsr/wiki/%s" % path,
            title=name or path, text=txt, entities=[name] if name else [],
            min_chars=60) else 0
        if i % 200 == 0:
            con.commit()
            print("   wiki %d/%d，已入库 %d" % (i, len(rows), made), flush=True)
    con.commit()
    return made


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--types", default="avatar,book,message")
    ap.add_argument("--sleep", type=float, default=0.12)
    args = ap.parse_args()
    types = [t.strip() for t in args.types.split(",") if t.strip()]

    con = L.connect()
    t0 = time.time()

    if "wiki" in types:
        print("== 导入本地 wiki 考据层 ==", flush=True)
        n = import_wiki(con)
        L.log(con, "hsr-wiki", "入库 %d 篇" % n)
        con.commit()
        print("   wiki 入库 %d 篇" % n, flush=True)

    if "terms" in types:
        print("== 导入术语/命途定义 ==", flush=True)
        n = doc_terms(con)
        con.commit()
        print("   术语入库 %d 篇" % n, flush=True)

    todo = [t for t in types if t in HANDLERS]
    if todo:
        d = api("everything")
        items = (d or {}).get("data") if isinstance(d, dict) else d
        if not isinstance(items, list):
            print("取 everything 失败，退出")
            return
        by = {}
        for it in items:
            by.setdefault(it.get("type"), []).append(it)
        for t in todo:
            lst = by.get(t) or []
            print("== %s：%d 条 ==" % (t, len(lst)), flush=True)
            made = skipped = 0
            for i, it in enumerate(lst, 1):
                iid = it.get("id")
                detail = api("%s/%s" % (t, iid))
                if not detail:
                    skipped += 1
                    continue
                try:
                    made += 1 if HANDLERS[t](con, iid, detail) else 0
                except Exception as e:
                    import traceback
                    print("     ! %s %s 处理失败: %s | %s" % (
                        t, iid, e, traceback.format_exc().strip().splitlines()[-2][:160]), flush=True)
                if i % 25 == 0:
                    con.commit()
                    print("   %s %d/%d 入库 %d（%.0fs）" % (t, i, len(lst), made, time.time() - t0),
                          flush=True)
                time.sleep(args.sleep)
            con.commit()
            L.log(con, "hsr-" + t, "%d 条 → 入库 %d，跳过 %d" % (len(lst), made, skipped))
            print("   %s 完成：入库 %d，跳过 %d" % (t, made, skipped), flush=True)

    con.commit()
    s = L.stats(con)
    print("\n=== 累计 ===")
    print("docs=%s chunks=%s chars=%s" % (s["docs"], s["chunks"], s["chars"]))
    for row in s["by_kind"]:
        if row[0] == "hsr":
            print("   %-4s %-12s %6d 篇 %10d 字" % row)
    print("用时 %.0fs" % (time.time() - t0))
    con.close()


if __name__ == "__main__":
    main()
