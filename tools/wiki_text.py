# -*- coding: utf-8 -*-
"""MediaWiki wikitext → 可读文本。

从 tools/fetch_hsr_wiki.py 里抽出来的公共件（原神/崩铁共用）。
思路：模板参数本来就是「键=值」，去掉花括号换成「键：值」就很好读；
链接、表格、标题各自降级成纯文本；站点自己的视频嵌入块整块丢掉。
"""
from __future__ import annotations

import re

_FILE_RE = re.compile(
    r"\[\[(?:File|文件|Image|图像|分类|Category):[^\[\]]*(?:\[\[[^\]]*\]\][^\[\]]*)*\]\]", re.I)

# 整块丢掉的模板（视频嵌入、导航、维护提示）
_TPL_DROP = ("面包屑", "多义词", "消歧义", "施工中", "欢迎", "提示", "需要帮助",
             "角色导航", "导航", "Navbox", "目录", "welcome", "stub", "wiki",
             "施工", "待补充", "不完整", "缺少")


def _tpl(m: re.Match) -> str:
    """{{角色图鉴|名称=流萤|命途=毁灭}} → 名称：流萤 / 命途：毁灭"""
    body = m.group(0)[2:-2]
    parts = body.split("|")
    name = parts[0].strip()
    lines = []
    for p in parts[1:]:
        if "=" not in p:
            v = p.strip()
            if v:
                lines.append(v)
            continue
        k, v = p.split("=", 1)
        k, v = k.strip(), v.strip()
        if v:
            lines.append("%s：%s" % (k, v))
    if not lines:
        return ""
    return "\n" + "\n".join(lines) + "\n"


def clean_wikitext(t: str) -> str:
    t = re.sub(r"(?s)<!--.*?-->", "", t)
    t = re.sub(r"(?is)<ref[^>/]*/>", "", t)
    t = re.sub(r"(?is)<ref[^>]*>.*?</ref>", lambda m: m.group(0)[m.group(0).find(">") + 1:-6], t)
    t = re.sub(r"(?is)</?(br|div|span|p|small|big|center|font|sup|sub|b|i|u|li|ul|ol|table|tr|td|th|"
               r"poem|blockquote|ruby|rt|rp|nowiki|noinclude|includeonly|onlyinclude|gallery|"
               r"references|section|dt|dd|dl|h1|h2|h3|h4|h5|h6)(\s[^>]*)?/?>", "\n", t)
    t = re.sub(r"(?is)<[^>]+>", "", t)
    t = _FILE_RE.sub("", t)
    t = re.sub(r"\[\[[^\[\]|]*\|([^\[\]]*)\]\]", r"\1", t)      # [[A|B]] → B
    t = re.sub(r"\[\[([^\[\]]*)\]\]", r"\1", t)                 # [[A]] → A
    t = re.sub(r"\[https?://\S+\s+([^\]]*)\]", r"\1", t)        # 外链留标题
    t = re.sub(r"\[https?://\S+\]", "", t)
    for _ in range(8):                                          # 模板可能嵌套
        new = re.sub(r"\{\{[^{}]*\}\}", _tpl, t)
        if new == t:
            break
        t = new
    t = t.replace("{{", "").replace("}}", "")
    for bad in _TPL_DROP:
        t = t.replace(bad, "")
    t = re.sub(r"(?m)^\s*[|!]\s*[-+]?\s*", "", t)
    t = re.sub(r"(?m)^\s*\{\|\s*$", "", t)
    t = re.sub(r"(?m)^\s*\|\}\s*$", "", t)
    t = re.sub(r"(?m)^\s*={2,6}\s*(.*?)\s*={2,6}\s*$", r"【\1】", t)
    t = re.sub(r"'''''|'''|''", "", t)
    t = re.sub(r"__[A-Z]+__", "", t)
    t = re.sub(r"(?m)^[:;*#]+\s*", "", t)
    t = re.sub(r"[ \t]+", " ", t)
    t = "\n".join(ln.strip() for ln in t.split("\n"))
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()
