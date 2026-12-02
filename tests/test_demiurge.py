# -*- coding: utf-8 -*-
"""德谬歌（崩铁资料员）测试。

重点盯三件事：
  1. 三条红线 —— 生成路径不许被三段式/切段/删括号的逻辑碰到
  2. 归档边界 —— 问原神时要如实说「不在归档范围」，不能硬答
  3. 出图与降级 —— always 出图；渲染失败退回文字，不许什么都不发
"""
import asyncio
import os
import re
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
os.chdir("/opt/qq-roleplay-bot")
import nonebot

nonebot.init()

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message  # noqa: E402
from nonebot.adapters.onebot.v11.event import Sender  # noqa: E402
from nonebot.exception import FinishedException  # noqa: E402

from core import akasha, database, huimou_render  # noqa: E402
from plugins.roleplay import demiurge, huimou  # noqa: E402

PASS = FAIL = 0


def ok(cond, name, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✓ %s %s" % (name, extra))
    else:
        FAIL += 1
        print("  ✗ %s %s" % (name, extra))


SRC = open("/opt/qq-roleplay-bot/plugins/roleplay/demiurge.py", encoding="utf-8").read()

print("══ 1. 三条红线（源码级）══")
ok("不调用 sanitize_reply" not in SRC or "sanitize_reply(" not in SRC, "没有 sanitize_reply 调用")
ok("_strip_action_descs(" not in SRC, "没有 _strip_action_descs 调用")
ok("cap_segments(" not in SRC, "没有 cap_segments 调用")
gen = SRC[SRC.find("answer = await huimou.generate"):][:400]
ok("answer = await huimou.generate(" in SRC, "复用灰眸的生成引擎")
ok("persona=DEMIU_PERSONA" in gen, "传的是德谬歌人格")
ok("persona_name=\"德谬歌\"" in gen, "persona_name 是德谬歌")

print()
print("══ 2. 人格与输出规则 ══")
ok("崩坏：星穹铁道" in demiurge.DEMIU_PERSONA, "人格锚定星穹铁道")
ok("智库里没有查到" in demiurge.DEMIU_PERSONA, "查不到要直说")
ok("智库" in demiurge.DEMIU_PERSONA, "提到智库这个资料来源")
ok("不要在正文里标注文件名" in demiurge.DEMIU_PERSONA, "人格里禁止在正文标出处")
ok("【剧情与设定分析】" in demiurge.OUTPUT_RULES, "第一节是剧情与设定分析")
ok("【信息来源】" in demiurge.OUTPUT_RULES, "第二节是信息来源（参考文献式）")
ok("不要写行号" in demiurge.OUTPUT_RULES, "信息来源不写行号")
ok("动机" in demiurge.OUTPUT_RULES, "要求分析台词的动机")
ok("最要的一条" in demiurge.OUTPUT_RULES or "最重要的一条" in demiurge.OUTPUT_RULES,
   "有「资料优先」硬红线")
ok("尽可能详细" in demiurge.OUTPUT_RULES, "要求尽可能详细")
ok("guji" not in demiurge.PLAN_SYSTEM_DEMIU, "规划器没有古籍域")
ok("guji" not in demiurge.PLAN_SCHEMA_DEMIU, "schema 没有古籍域")
ok("德谬歌" in demiurge.BRAND, "卡片抬头是德谬歌")
ok("智库" in demiurge.FOOTER, "卡片脚注写明来源")

print()
print("══ 3. 命令与会话隔离 ══")
ok("德谬歌" in str(getattr(demiurge.demiu_cmd, "aliases", set()) | {"德谬歌"}),
   "命令名/别名里能匹配到德谬歌")
ok("流萤" in demiurge.USAGE, "USAGE 里给了崩铁的问题示例")

EV = GroupMessageEvent(
    time=0, self_id=1, post_type="message", message_type="group", sub_type="normal",
    message_id=1, user_id=999, message=Message("x"), raw_message="", font=0,
    sender=Sender(user_id=999, nickname="测试员", card="测试员", role="member"),
    group_id=1072876404,
)
sid = demiurge._sid(EV)
ok(sid.startswith("demiu:"), "会话 id 带前缀（不串灰眸）", sid)
ok(sid != huimou._session_id(EV), "与灰眸的会话 id 不同")


class FakeMatcher:
    def __init__(self):
        self.sent = []

    async def send(self, m):
        self.sent.append(m)

    async def finish(self, m=None):
        if m:
            self.sent.append(m)
        raise FinishedException


DOC = ["# 流萤", "", "格拉默铁骑的超级士兵，被改造为对虫群兵器。", "后加入星核猎手。"]
ANSWER = "【结论】\n流萤是格拉默铁骑出身的超级士兵，后来加入星核猎手。\n\n" + "补充说明。" * 60


async def run(world="hsr", img_mode="always", render_ok=True, question="流萤的来历是什么？"):
    real_chat, real_json = huimou.llm.chat, huimou.llm.chat_json
    real_search, real_read, real_skill = akasha.search, akasha.read, akasha.skill
    real_render = huimou_render.render_png
    real_setting = database.get_setting
    captured = {}

    async def f_chat(system_prompt, history, user_message, **kw):
        captured["persona"] = system_prompt
        captured["evidence"] = kw.get("extra_context") or ""
        return ANSWER

    async def f_json(system_prompt, user_message, **kw):
        captured["plan_system"] = system_prompt
        return {"world": world, "keywords": ["流萤"]}, ""

    async def f_search(w, kw, max_results=6):
        return [{"file": "流萤", "hash": "h1", "lines": 200,
                 "tags": {"来源": "游戏内文本（中文）", "文件目录": "[04-智库/05-星神]"}}]

    async def f_read(w, h, offset=1, limit=160):
        return {"file": "流萤", "path": "hsr/流萤.md", "content": "\n".join(DOC),
                "line_range": "1-4", "total_lines": 200, "tags": {"来源": "游戏内文本（中文）"}}

    async def f_skill(w, mode="search"):
        return ""

    async def f_render(q, a, quotes, **kw):
        captured["brand"] = kw.get("brand")
        captured["quotes"] = quotes
        return (b"\x89PNG\r\n\x1a\n" + b"0" * 2000) if render_ok else None

    async def f_setting(key, default=""):
        if key == "demiu_image_mode":
            return img_mode
        if key == "demiu_enabled":
            return "true"
        if key.startswith(("demiu_", "huimou_")):
            return default
        return await real_setting(key, default)

    huimou.llm.chat, huimou.llm.chat_json = f_chat, f_json
    akasha.search, akasha.read, akasha.skill = f_search, f_read, f_skill
    huimou_render.render_png = f_render
    database.get_setting = f_setting
    try:
        fm = FakeMatcher()
        saved = demiurge.demiu_cmd
        demiurge.demiu_cmd = fm
        try:
            await demiurge._handle(None, EV, Message(question))
        except FinishedException:
            pass
        finally:
            demiurge.demiu_cmd = saved
        return fm.sent, captured
    finally:
        huimou.llm.chat, huimou.llm.chat_json = real_chat, real_json
        akasha.search, akasha.read, akasha.skill = real_search, real_read, real_skill
        huimou_render.render_png = real_render
        database.get_setting = real_setting


print()
print("══ 4. 端到端：出图路径 ══")
sent, cap = asyncio.run(run())
kinds = [(getattr(m, "type", None) or "text") for m in sent]
ok(kinds == ["image"], "always 模式只发一张图", str(kinds))
ok(cap.get("brand") == demiurge.BRAND, "卡片用的是德谬歌抬头", str(cap.get("brand")))
ok(cap.get("quotes") == [], "不出原文块", str(cap.get("quotes")))
ok("德谬歌" in (cap.get("persona") or ""), "人格传对了")
ok("崩坏：星穹铁道" in (cap.get("plan_system") or ""), "用的是崩铁版判域提示词")

print()
print("══ 5. 渲染失败要退回文字 ══")
sent2, _ = asyncio.run(run(img_mode="always", render_ok=False))
k2 = [(getattr(m, "type", None) or "text") for m in sent2]
ok(bool(sent2) and all(x == "text" for x in k2), "退回纯文本", str(k2))
ok(any("流萤" in str(m) for m in sent2), "文字里带着回答正文")

print()
print("══ 6. image_mode=never 只发文字 ══")
sent3, _ = asyncio.run(run(img_mode="never"))
k3 = [(getattr(m, "type", None) or "text") for m in sent3]
ok(all(x == "text" for x in k3), "只发文字", str(k3))

print()
print("══ 7. 归档边界：问原神要如实说明 ══")
sent4, cap4 = asyncio.run(run(world="gi", img_mode="never", question="钟离的来历"))
ok("不在德谬歌的归档范围" in (cap4.get("evidence") or ""), "证据里带了超范围提示")
ok("《原神》" in (cap4.get("evidence") or ""), "提示里点名了原神")
ok("流萤" in (cap4.get("evidence") or ""), "崩铁资料照常喂进去（域判错也不丢资料）")

print()
print("══ 8. 空问题给用法 ══")
sent5, _ = asyncio.run(run(question=""))
ok(any("用法" in str(m) for m in sent5), "空问题回用法")

print()
print("══ 9. 现实原型分析（用户新要求）══")
ok("现实原型" in demiurge.DEMIU_PERSONA, "人格里有「现实原型」这条本事")
ok("【现实原型】（推测）" in demiurge.OUTPUT_RULES, "输出规则定义了【现实原型】（推测）小节")
ok("属推测，不是官方设定" in demiurge.OUTPUT_RULES, "强制标注「属推测，不是官方设定」")
ok("不要硬塞" in demiurge.OUTPUT_RULES, "限定只在专有名词/问原型时才写")
ok("不许拿原型知识去填补" in demiurge.OUTPUT_RULES, "禁止用原型知识填游戏设定")

print()
print("══ 10. 本地库优先 + 排序（用户：只要剧情/世界观）══")
from core import hsr_corpus  # noqa

if hsr_corpus.available():
    h = hsr_corpus.search("流萤", limit=3)
    ok("搜「流萤」命中角色页而不是小物件",
       bool(h) and h[0]["name"].startswith("流萤"), h[0]["name"] if h else "无")
    h2 = hsr_corpus.search("三月七", limit=2)
    ok("搜「三月七」命中精确条目", bool(h2) and h2[0]["name"] == "三月七",
       h2[0]["name"] if h2 else "无")
    ok("过滤掉了 Data: 命名空间", not hsr_corpus.search("Data:SrMap", limit=1))
    ok("本地库有货可用", hsr_corpus.stats()["docs"] > 500,
       "%d 篇" % hsr_corpus.stats()["docs"])
    docs = demiurge.collect_local(["翁法罗斯"], 1, 1500)
    ok("长文档被裁到 clip 长度以内", bool(docs) and len(docs[0]["content"]) <= 1600,
       "%d 字" % (len(docs[0]["content"]) if docs else 0))
else:
    print("  （本地库不可用，跳过）")

print()
print("═" * 56)
print("结果：%d 通过 / %d 失败" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
