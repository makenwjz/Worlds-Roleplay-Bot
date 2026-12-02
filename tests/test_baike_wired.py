# -*- coding: utf-8 -*-
"""回归测试：本地百科库必须真的进提示词。

踩过的坑：_answer 里本地库命中时把 ak_docs 置成 []，然后
build_evidence(ak_docs, ...) —— 本地库的内容根本没进提示词，
模型只能凭记忆答，出图永远切不到原文。这个测试就是钉死这件事。
"""
import ast
import os
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
os.chdir("/opt/qq-roleplay-bot")
import nonebot

nonebot.init()

ok = bad = 0


def chk(name, cond, extra=""):
    global ok, bad
    if cond:
        ok += 1
        print("  ✓ %s %s" % (name, extra))
    else:
        bad += 1
        print("  ✗ %s %s" % (name, extra))


SRC = open("/opt/qq-roleplay-bot/plugins/roleplay/huimou.py", encoding="utf-8").read()
tree = ast.parse(SRC)

print("══ 1. 静态：_answer 必须把 corpus_docs 交给 build_evidence ══")
fn = None
for node in ast.walk(tree):
    if isinstance(node, ast.AsyncFunctionDef) and node.name == "_answer":
        fn = node
chk("找到 _answer", fn is not None)
calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)
         and getattr(n.func, "id", "") == "build_evidence"]
chk("只有一处 build_evidence 调用", len(calls) == 1, "%d 处" % len(calls))
if calls:
    arg0 = ast.dump(calls[0].args[0])
    chk("第一个实参引用了 corpus_docs", "corpus_docs" in arg0, arg0[:80])

print()
print("══ 2. 静态：本地百科库不许被 planner 判的域挡掉 ══")
i = SRC.find("collect_corpus(keywords, max_docs)")
chk("collect_corpus 仍然存在", i > 0)
if i > 0:
    cond = SRC[i:i + 120]
    chk("调用条件里没有 world 白名单", "world in (" not in cond, cond.replace("\n", " ")[:110])
    chk("只受 use_corpus 开关控制", "if use_corpus else" in cond, cond.replace("\n", " ")[:110])
    # 命中之后必须把 world 纠正成 gi，否则后面还会拿错域去查上游
    tail = SRC[i:i + 700]
    chk("命中后纠正 world 为 gi", 'world = "gi"' in tail)

print()
print("══ 3. 功能：本地库命中 → 证据里真的有正文 ══")
from plugins.roleplay import huimou  # noqa
from core import gi_corpus  # noqa

docs = huimou.collect_corpus(["钟离", "葬火之战"], 3)
chk("本地库检索有命中", bool(docs), "%d 篇" % len(docs))
if docs:
    ev = huimou.build_evidence(docs + [], [], upstream_ok=True)
    probe = docs[0]["content"].strip().split("\n")[0][:24]
    chk("证据含第一篇正文", probe in ev, "探针 %r" % probe)
    chk("证据标记为【资料1】", "【资料1】" in ev)
    chk("证据带出处元信息", "来源：" in ev or "目录：" in ev)
    # 反例：老写法传空 ak_docs，正文就不见了
    ev_old = huimou.build_evidence([], [], upstream_ok=True)
    chk("反例（旧写法）确实丢正文", probe not in ev_old)

print()
print("══ 4. 至冬必须取得到 PDF 定稿的独有内容 ══")
for kw in ("苍星王廷", "白沙皇", "亥珀波瑞亚"):
    h = gi_corpus.search(kw, limit=3)
    chk("搜 %s" % kw, bool(h), h[0]["path"][:70] if h else "无")
    if h:
        # 2026-10-15：补库后官方原文（ingame_zh 向导笔记等）已进库，
        # 它比社区编纂的 PDF 版《日月全事》更高一级 —— 命中官方原文也算通过。
        chk("  命中来自 PDF 版或官方原文",
            ("至冬史略一" in h[0]["path"]) or h[0]["path"].startswith(("ingame_zh/", "日月全事/")),
            h[0]["path"][:60])

print()
print("══ 5. 网页版至冬旧稿不能混进来 ══")
h = gi_corpus.search("霜月之子", limit=10)
old = [d for d in h if "网页版/Snezhnaya" in d["path"]]
chk("没有网页版 Snezhnaya 命中", not old, str([d["path"] for d in old][:3]))

print()
print("══ 6. 出处解析：百科文档名自带全角括号，行号不能丢 ══")
cases = [
    ("（出处：（四）钟离斩魔.md 第26行、第33行）", "（四）钟离斩魔.md", [(26, 26), (33, 33)]),
    ("（出处：（二）重建璃月.md 第11-21行）", "（二）重建璃月.md", [(11, 21)]),
    ("（出处：（三）甘雨 归终 兹白.md 第10-11行）", "兹白.md", [(10, 11)]),
    ("（出处：bwiki/挪德卡莱/哥伦比娅.md 第12行）", "哥伦比娅.md", [(12, 12)]),
    ("（出处：bwiki/x.md 第3行；moegirl/y.md 第9行）", "x.md", [(3, 3)]),
    ("（出处：A.md 行 10-15）", "A.md", [(10, 15)]),
    ("（出处：VI.无神怜爱的雪国.md 第19行；（五）愚人众.md 第4-6行）", "愚人众.md", [(4, 6)]),
]
for txt, want_name, want_rng in cases:
    got = huimou.parse_citations(txt)
    hit = any(n.endswith(want_name) and r == want_rng for n, r, _raw in got)
    chk("解析 %s" % txt[:36], hit, str(got)[:96])
chk("无出处返回空", huimou.parse_citations("这句话里没有出处") == [])
chk("空串返回空", huimou.parse_citations("") == [])

print()
print("══ 7. 出处能对上真实文档并切到原文 ══")
import asyncio  # noqa

docs = huimou.collect_corpus(["钟离"], 3)
if docs:
    d0 = docs[0]
    fake = "（出处：%s 第3行、第6行）" % d0["path"].split("/")[-1]
    got = huimou.parse_citations(fake)
    chk("出处片段可解析", bool(got) and bool(got[0][1]), str(got)[:70])
    q = asyncio.get_event_loop().run_until_complete(
        huimou.build_quotes(fake, docs, [], max_docs=1, max_lines=12))
    chk("切到原文块", bool(q), "%d 块" % len(q))
    if q:
        chk("原文非空", any(x.strip() for x in q[0]["lines"]),
            " | ".join(x.strip() for x in q[0]["lines"][:2])[:60])


print()
print("══ 8. 功能：planner 判错域时，百科库仍必须被用上（白沙皇回归） ══")
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message  # noqa
from nonebot.adapters.onebot.v11.event import Sender  # noqa
from nonebot.exception import FinishedException  # noqa


class FakeMatcher:
    def __init__(self):
        self.sent = []

    async def send(self, m):
        self.sent.append(m)

    async def finish(self, m=None):
        if m:
            self.sent.append(m)
        raise FinishedException


async def _ask(q, fake_world, fake_kws):
    real_plan, real_chat = huimou.plan, huimou.llm.chat
    real_setting = huimou.database.get_setting
    captured = {}

    async def f_plan(question, sender, model):
        return fake_world, fake_kws

    async def f_chat(system_prompt, history, user_message, **kw):
        captured["evidence"] = kw.get("extra_context") or ""
        return "（测试桩回答）"

    async def f_setting(key, default=""):
        if key == "huimou_image_mode":
            return "never"
        return await real_setting(key, default)

    huimou.plan, huimou.llm.chat, huimou.database.get_setting = f_plan, f_chat, f_setting
    try:
        fm = FakeMatcher()
        saved = huimou.huimou_cmd
        huimou.huimou_cmd = fm
        ev = GroupMessageEvent(
            time=0, self_id=1, post_type="message", message_type="group", sub_type="normal",
            message_id=1, user_id=999, message=Message("x"), raw_message="", font=0,
            sender=Sender(user_id=999, nickname="麦卡恩", card="麦卡恩", role="member"),
            group_id=1072876404,
        )
        try:
            await huimou._handle(None, ev, Message(q))
        except FinishedException:
            pass
        finally:
            huimou.huimou_cmd = saved
        return captured.get("evidence", ""), fm.sent
    finally:
        huimou.plan, huimou.llm.chat = real_plan, real_chat
        huimou.database.get_setting = real_setting


ev_guji, sent = asyncio.get_event_loop().run_until_complete(
    _ask("白沙皇", "guji", ["白沙皇"]))
chk("证据非空", len(ev_guji) > 500, "%d 字" % len(ev_guji))
chk("含原神百科内容（莫诺马赫）", "莫诺马赫" in ev_guji)
chk("含原神百科内容（苍星王廷）", "苍星王廷" in ev_guji)
chk("没混进明代古籍《白沙语录》", "白沙语录" not in ev_guji)
chk("没混进《陈白沙集》", "陈白沙集" not in ev_guji)

ev_hsr, _ = asyncio.get_event_loop().run_until_complete(
    _ask("希尔岚是什么", "hsr", ["希尔岚"]))
chk("无命中的域不受影响（证据里没有原神文档）",
    "日月全事" not in ev_hsr or "莫诺马赫" not in ev_hsr)

print()
print("══ 9. 上游子串垃圾必须被判为未命中（陈献章回归） ══")
from core import akasha  # noqa


async def _fake_akasha_guji():
    """上游古籍库对「白沙皇」做子串匹配，返回明·陈献章的两本书。"""
    real_search, real_read = akasha.search, akasha.read

    async def f_search(world, kw, max_results=6):
        return [{"file": "白沙语录", "hash": "h1", "lines": 160, "tags": {"文件目录": "[儒藏,语录]"}},
                {"file": "陈白沙集", "hash": "h2", "lines": 160, "tags": {"文件目录": "[集藏,四库别集]"}}]

    async def f_read(world, h, offset=1, limit=160):
        return {"file": "白沙语录", "path": "儒藏/语录/白沙语录.md",
                "content": "title:\n  zh-hans: 白沙语录\nauthor: '[明]陈献章'\n\n白沙语录精选\n",
                "line_range": "1-160", "total_lines": 160, "tags": {"文件目录": "[儒藏,语录]"}}

    akasha.search, akasha.read = f_search, f_read
    try:
        return await huimou.collect_akasha("guji", ["白沙皇"], 3, 160)
    finally:
        akasha.search, akasha.read = real_search, real_read


docs_bad, ok_bad = asyncio.get_event_loop().run_until_complete(_fake_akasha_guji())
chk("无关资料被丢弃", docs_bad == [], str(docs_bad)[:60])
chk("upstream_ok 仍为 True（不是网络故障）", ok_bad is True)
ev_bad = huimou.build_evidence(docs_bad, [], upstream_ok=ok_bad)
chk("证据里没有陈献章", "陈献章" not in ev_bad)
chk("证据明说没查到资料", "没有检索到" in ev_bad)

print()
print("══ 10. 古籍已整体下线 ══")
from core import akasha as _ak  # noqa

chk("WORLDS 里没有 guji", "guji" not in _ak.WORLDS, str(_ak.WORLDS))
chk("WORLD_NAMES 里没有 guji", "guji" not in _ak.WORLD_NAMES, str(list(_ak.WORLD_NAMES)))
chk("plan 提示词不再提供 guji 选项", "- guji" not in huimou.PLAN_SYSTEM)
chk("PLAN_SCHEMA 不再提供 guji", "guji" not in huimou.PLAN_SCHEMA)
chk("命令示例里没有古籍问题", "论语" not in huimou.USAGE)

print()
print("════════════════════════════════════════════════════")
print("结果：%d 通过 / %d 失败" % (ok, bad))
sys.exit(1 if bad else 0)

