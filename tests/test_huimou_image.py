# -*- coding: utf-8 -*-
"""灰眸的「出图」部分：出处解析 → 原文切取 → 渲染成 PNG → 发送。

为什么要单独测这一层：出图的输入是**模型自己写的出处**，格式不受控；
解析错了就会切错行、切不到行，甚至编造原文。所以这里对多写法的解析、
边界（引用行不在已取窗口里）、以及"切不到就跳过"都有断言。
"""
import asyncio
import io
import os
import re
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
os.chdir("/opt/qq-roleplay-bot")

import nonebot
nonebot.init()

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message
from nonebot.adapters.onebot.v11.event import Sender
from nonebot.exception import FinishedException

from plugins.roleplay import huimou
from core import akasha, huimou_render

PASS = FAIL = 0


def ok(cond, msg, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✓ %s" % msg)
    else:
        FAIL += 1
        print("  ✗ %s   → %s" % (msg, extra))


# ══════════════════════════════════════════════════════════════
print("══ 1. 行号说明解析（模型写法不受控，都要认）══")
# ══════════════════════════════════════════════════════════════
cases = [
    ("第12行", [(12, 12)]),
    ("行 10-15", [(10, 15)]),
    ("第 10-15 行", [(10, 15)]),
    ("第7, 11, 14行", [(7, 7), (11, 11), (14, 14)]),
    ("第4-5行", [(4, 5)]),
    ("第 4、5、9 行", [(4, 4), (5, 5), (9, 9)]),
    ("第15-10行", [(10, 15)]),
    ("", []),
]
allok = True
for text, want in cases:
    got = huimou.parse_line_spec(text)
    if got != want:
        allok = False
        print("     %r → %s  期望 %s" % (text, got, want))
ok(allok, "8 种行号写法都解析正确")

# ══════════════════════════════════════════════════════════════
print()
print("══ 2. 出处解析（含分号分隔的多条、路径带数字）══")
# ══════════════════════════════════════════════════════════════
c1 = huimou.parse_citations("……（出处：bwiki/挪德卡莱/哥伦比娅.md 第12行）")
ok(len(c1) == 1 and c1[0][0].endswith("哥伦比娅.md") and c1[0][1] == [(12, 12)],
   "基本写法", c1)

c2 = huimou.parse_citations("（出处：bwiki/x.md 第3行；moegirl/y.md 第9行）")
ok(len(c2) == 2, "分号分隔的两条都解析出来", c2)
ok(c2[1][0].endswith("y.md") and c2[1][1] == [(9, 9)], "第二条内容正确", c2)

c3 = huimou.parse_citations("（出处：ingame_zh/03-向导笔记/01-人物初见/125-哥伦比娅.md 第4-5行）")
ok(len(c3) == 1 and c3[0][0].endswith("125-哥伦比娅.md"), "路径里的数字不被当成行号", c3)
ok(c3[0][1] == [(4, 5)], "行号仍正确", c3[0][1])

c4 = huimou.parse_citations("（出处：bwiki/x.md 第7, 11, 14行）")
ok(c4[0][1] == [(7, 7), (11, 11), (14, 14)], "逗号多行号", c4)

ok(huimou.parse_citations("这句话里没有出处") == [], "没出处时返回空")
ok(huimou.parse_citations("") == [], "空串返回空")

# ══════════════════════════════════════════════════════════════
print()
print("══ 3. 原文切取：切错行比不切更糟 ══")
# ══════════════════════════════════════════════════════════════
# 中文素材（贴近真实文档）
DOC_LINES = ["第%d行的原文内容，写得比较长以便有足够的密度。" % i for i in range(1, 21)]
# 英文素材：站点有英文版文档，只数汉字的实现会把这种判成空
DOC_LINES_EN = ["Line %d of the original English document, long enough to count." % i
                for i in range(1, 21)]
AK = [{
    "file": "哥伦比娅.md", "path": "bwiki/挪德卡莱/哥伦比娅.md", "hash": "h1",
    "world": "gi", "line_range": "1-20", "total_lines": 20,
    "content": "\n".join(DOC_LINES), "source_tags": {"来源": "B站Wiki"},
}]
AK_EN = [{
    "file": "Columbina.md", "path": "ingame_en/Columbina.md", "hash": "h9",
    "world": "gi", "line_range": "1-20", "total_lines": 20,
    "content": "\n".join(DOC_LINES_EN), "source_tags": {"来源": "游戏内文本（英文）"},
}]
LOCAL = [{
    "library": "绝区零", "category": "story", "title": "微光引灯时",
    "content": "本地第一行内容\n本地第二行内容\n本地第三行内容",
}]


async def quote_tests():
    q = await huimou.build_quotes("（出处：bwiki/挪德卡莱/哥伦比娅.md 第5-7行）", AK, [])
    ok(len(q) == 1, "能对上文档并切出一个引用块", q)
    if q:
        ok(any("第5行" in x for x in q[0]["lines"]), "切出的窗口覆盖被引用的行", q[0]["lines"][:2])
        ok("B站Wiki" in q[0]["source"], "带上了来源标签", q[0]["source"])
        ok("挪德卡莱" in q[0]["file"], "带上了完整路径", q[0]["file"])
        ok(q[0]["start"] >= 1, "起始行号合法", q[0]["start"])

    # 英文文档也要能切（语言无关的密度判据）
    q_en = await huimou.build_quotes("（出处：ingame_en/Columbina.md 第8行）", AK_EN, [])
    ok(bool(q_en), "英文原文也能切出来（不是只认汉字）",
       q_en[0]["lines"][:1] if q_en else None)

    # 多行号：能切到内容
    q2 = await huimou.build_quotes("（出处：bwiki/挪德卡莱/哥伦比娅.md 第7, 11, 14行）", AK, [])
    ok(bool(q2) and any("第7行" in x or "第11行" in x or "第14行" in x for x in q2[0]["lines"]),
       "逗号多行号能切到内容", q2[0]["lines"][:1] if q2 else None)

    # 行数上限
    q3 = await huimou.build_quotes("（出处：bwiki/挪德卡莱/哥伦比娅.md 第1-20行）", AK, [],
                                   max_lines=5)
    ok(q3 and len(q3[0]["lines"]) <= 5, "受 max_lines 限制", len(q3[0]["lines"]) if q3 else None)

    # 对不上文档 → 跳过（绝不编造原文）
    q4 = await huimou.build_quotes("（出处：不存在的书.md 第3行）", AK, [])
    ok(q4 == [], "对不上文档就跳过，不编造", q4)

    # 本地资料
    q5 = await huimou.build_quotes("（出处：微光引灯时 第2行）", [], LOCAL)
    ok(q5 and any("本地第二行" in x for x in q5[0]["lines"]), "本地资料也能切", q5)
    ok(q5 and "本地资料" in q5[0]["source"], "本地资料标注来源", q5[0]["source"] if q5 else None)

    # 条数上限 + 同一篇只出一块
    ans = "（出处：bwiki/挪德卡莱/哥伦比娅.md 第1行）" * 6
    q6 = await huimou.build_quotes(ans, AK, [], max_docs=3)
    ok(len(q6) <= 3, "引用块数量受 max_docs 限制", len(q6))
    ok(len(q6) == 1, "同一篇文档只出一块（不重复贴同一份文件）", len(q6))


asyncio.run(quote_tests())

# ══════════════════════════════════════════════════════════════
print()
print("══ 3b. 引用落到空行/字段行上时不能贴出空框 ══")
# ══════════════════════════════════════════════════════════════
SPARSE = [{
    "file": "哥伦比娅.md", "path": "bwiki/挪德卡莱/哥伦比娅.md", "hash": "h2", "world": "gi",
    "line_range": "1-40", "total_lines": 40,
    "content": "\n".join([
        "# 哥伦比娅", "", "- **性别**: 女", "", "- **元素**: 水", "", "", "", "", "",
        "她是挪德卡莱诞生的月神，也是归乡的空月，被称为「库塔尔」。", "", "", "", "", "", "", "",
    ] + ["填充行，用来拉开距离。"] * 22),
    "source_tags": {"来源": "B站Wiki"},
}]


async def sparse_tests():
    # 模型标到第 3 行（字段行）→ 窗口要锚定在引用处，但把上下文放大到能看见正文
    q = await huimou.build_quotes("（出处：bwiki/挪德卡莱/哥伦比娅.md 第3行）", SPARSE, [])
    ok(len(q) == 1, "字段行也能切出引用块")
    if q:
        joined = "\n".join(q[0]["lines"])
        ok(q[0]["start"] <= 3, "窗口锚定在被引用的行（不含更早的行）", q[0]["start"])
        ok("月神" in joined, "上下文放大到看得见正文，不是只贴一行字段", joined[:60])

    # 关键：绝不能跑到别处去挑"更密"的段落当证据 —— 那等于伪造证据
    q2 = await huimou.build_quotes("（出处：bwiki/挪德卡莱/哥伦比娅.md 第3行）", SPARSE, [],
                                   max_lines=6)
    ok(bool(q2) and "月神" not in "\n".join(q2[0]["lines"]),
       "上下文受限时不会跑去贴远处的无关段落", q2[0]["lines"] if q2 else None)

    # 全部是空行/无实质内容 → 宁可不贴
    EMPTY = [{"file": "x.md", "path": "bwiki/x.md", "hash": "h3", "world": "gi",
              "line_range": "1-10", "total_lines": 10,
              "content": "\n".join(["", "", "123", "", "- ", "", "", "", "", ""]),
              "source_tags": {}}]
    q3 = await huimou.build_quotes("（出处：bwiki/x.md 第2行）", EMPTY, [])
    ok(q3 == [], "切出来没有实质内容时不贴空框", q3)


asyncio.run(sparse_tests())

# ══════════════════════════════════════════════════════════════
print()
print("══ 4. 引用行不在已取窗口里 → 按需再读（有缓存）══")
# ══════════════════════════════════════════════════════════════
async def out_of_window():
    calls = []
    real_read = akasha.read

    async def fake_read(world, h, offset=1, limit=160):
        calls.append((offset, limit))
        return {"content": "\n".join("远%d" % i for i in range(offset, offset + limit))}

    akasha.read = fake_read
    try:
        doc = dict(AK[0])
        doc["line_range"] = "1-20"      # 只取了 1-20 行
        q = await huimou.build_quotes("（出处：bwiki/挪德卡莱/哥伦比娅.md 第300-302行）",
                                      [doc], [])
        ok(bool(calls), "窗口外会触发补读", calls)
        ok(q and q[0]["lines"][0] == "远300", "补读后拿到的起始行正确", q[0]["lines"][0] if q else None)
        ok(q and q[0]["start"] == 300, "起始行号标注正确", q[0]["start"] if q else None)
    finally:
        akasha.read = real_read


asyncio.run(out_of_window())

# ══════════════════════════════════════════════════════════════
print()
print("══ 5. HTML 转义：原文里出现尖括号不能破坏页面 ══")
# ══════════════════════════════════════════════════════════════
evil = "<script>alert(1)</script> & <b>加粗</b>"
h = huimou_render.build_html("问题<>&", "正文 " + evil,
                             [{"file": "a<b>.md", "start": 1, "lines": [evil],
                               "range_text": "第 1 行", "source": "来源：B站Wiki"}])
ok("<script>" not in h, "script 标签被转义")
ok("&lt;script&gt;" in h, "确实转成了实体")
ok("&amp;" in h, "& 被转义")
ok("alert(1)" in h, "内容本身保留（只是不可执行）")

# ══════════════════════════════════════════════════════════════
print()
print("══ 6. 真实渲染：真的用 Chromium 出图 ══")
# ══════════════════════════════════════════════════════════════
async def render_test():
    quotes = await huimou.build_quotes("（出处：bwiki/挪德卡莱/哥伦比娅.md 第3-6行）", AK, [])
    png = await huimou_render.render_png(
        "哥伦比娅是什么来历？",
        "【结论】\n她是挪德卡莱诞生的月神。\n【依据】\n1. 资料如此记载（出处：bwiki/挪德卡莱/哥伦比娅.md 第3行）。",
        quotes, meta="原神 · 资料 1 篇")
    ok(bool(png), "渲染返回了 PNG", "None" if not png else "")
    if png:
        ok(png[:8] == b"\x89PNG\r\n\x1a\n", "是合法 PNG 头")
        w = int.from_bytes(png[16:20], "big")
        hh = int.from_bytes(png[20:24], "big")
        ok(w == huimou_render.WIDTH * 2, "宽度 = WIDTH*2（scale=2）", w)
        ok(hh > 300, "高度随内容增长", hh)
        ok(len(png) > 10000, "文件大小合理", len(png))
        print("     实际尺寸 %dx%d，%.0f KB" % (w, hh, len(png) / 1024))

    # 长内容不会把图截断：高度应显著大于短内容
    long_a = "\n".join("【第%d段】%s" % (i, "内容" * 40) for i in range(12))
    png2 = await huimou_render.render_png("长内容", long_a, quotes)
    if png2 and png:
        h1 = int.from_bytes(png[20:24], "big")
        h2 = int.from_bytes(png2[20:24], "big")
        ok(h2 > h1, "长回答的图更高（说明没有按视口截断）", "%d → %d" % (h1, h2))


asyncio.run(render_test())

# ══════════════════════════════════════════════════════════════
print()
print("══ 7. 端到端：出图模式下发出的应该是图片 ══")
# ══════════════════════════════════════════════════════════════
ANSWER = ("【结论】\n哥伦比娅是挪德卡莱诞生的月神，也是愚人众第三席「少女」。\n"
          "【依据】\n1. 角色资料如此记载（出处：bwiki/挪德卡莱/哥伦比娅.md 第5-7行）。")


class FakeMatcher:
    def __init__(self):
        self.sent = []

    async def send(self, msg):
        self.sent.append(msg)

    async def finish(self, msg=None):
        if msg:
            self.sent.append(msg)
        raise FinishedException


def kinds(sent):
    out = []
    for m in sent:
        t = getattr(m, "type", None)
        out.append(t if t else "text")
    return out


async def e2e(img_mode="always", render_ok=True):
    real_chat, real_plan, real_search, real_read = (huimou.llm.chat, huimou.llm.chat_json,
                                                    akasha.search, akasha.read)
    real_render = huimou_render.render_png
    real_setting = huimou.database.get_setting

    async def fake_setting(key, default=""):
        if key == "huimou_image_mode":
            return img_mode
        return await real_setting(key, default)

    async def fake_chat(system_prompt, history, user_message, **kw):
        return ANSWER

    async def fake_plan(system_prompt, user_message, **kw):
        return {"world": "gi", "keywords": ["哥伦比娅"]}, ""

    async def fake_search(world, kw, max_results=6):
        return [{"file": "哥伦比娅.md", "hash": "h1", "lines": 20,
                 "tags": {"来源": "B站Wiki"}, "score": 1}]

    async def fake_read(world, h, offset=1, limit=160):
        return {"file": "哥伦比娅.md", "path": "bwiki/挪德卡莱/哥伦比娅.md",
                "content": "\n".join(DOC_LINES), "line_range": "1-20",
                "total_lines": 20, "tags": {"来源": "B站Wiki"}}

    async def fake_render(*a, **kw):
        if not render_ok:
            return None
        return b"\x89PNG\r\n\x1a\n" + b"0" * 2000

    huimou.llm.chat, huimou.llm.chat_json = fake_chat, fake_plan
    akasha.search, akasha.read = fake_search, fake_read
    huimou_render.render_png = fake_render
    huimou.database.get_setting = fake_setting
    try:
        fm = FakeMatcher()
        saved = huimou.huimou_cmd
        huimou.huimou_cmd = fm
        ev = GroupMessageEvent(
            time=0, self_id=1, post_type="message", message_type="group", sub_type="normal",
            message_id=1, user_id=999, message=Message("x"), raw_message="", font=0,
            sender=Sender(user_id=999, nickname="测试员", card="测试员", role="member"),
            group_id=987654321,
        )
        try:
            await huimou._handle(None, ev, Message("哥伦比娅是什么来历？"))
        except FinishedException:
            pass
        finally:
            huimou.huimou_cmd = saved
        return fm.sent
    finally:
        huimou.llm.chat, huimou.llm.chat_json = real_chat, real_plan
        akasha.search, akasha.read = real_search, real_read
        huimou_render.render_png = real_render
        huimou.database.get_setting = real_setting


s1 = asyncio.run(e2e("always", True))
ok(len(s1) == 1, "always 模式只发 1 条", len(s1))
ok(kinds(s1) == ["image"], "发的是图片而不是文字", kinds(s1))

s2 = asyncio.run(e2e("always", False))
ok(len(s2) >= 1 and all(k == "text" for k in kinds(s2)),
   "渲染失败时退回纯文本（不会什么都不发）", kinds(s2))
ok(any("出处" in str(m) for m in s2), "退回的文字里仍带出处")

s3 = asyncio.run(e2e("never", True))
ok(all(k == "text" for k in kinds(s3)), "never 模式只发文字", kinds(s3))

print()
print("═" * 56)
print("结果：%d 通过 / %d 失败" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
