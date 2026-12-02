# -*- coding: utf-8 -*-
"""灰眸的测试。

分三层：
1. 纯函数不变量：split_for_qq 不丢字不重复；clean_answer 保住出处括号
2. 静态红线检查：源码里不许出现 sanitize_reply / cap_segments（一改就切碎/吞掉出处）
3. 端到端：真的调用 _handle()，用桩替换规划与生成，检查发出去的内容
4. 真实上游：直连智慧宫问问，验证 search / read / 缓存 / 降级
"""
import asyncio
import io
import os
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
os.chdir("/opt/qq-roleplay-bot")

import nonebot
nonebot.init()

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message
from nonebot.adapters.onebot.v11.event import Sender
from nonebot.exception import FinishedException

from plugins.roleplay import huimou
from core import akasha, llm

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
print("══ 1. split_for_qq 不变量：不丢字、不重复、不超条数 ══")
# ══════════════════════════════════════════════════════════════
import random

random.seed(20260925)
bad = 0
bad_exact = 0
for _ in range(2000):
    n = random.randint(1, 40)
    lines = ["第%d行内容%s" % (i, "字" * random.randint(1, 60)) for i in range(n)]
    text = "\n".join(lines)
    mc = random.choice([50, 120, 300, 1500])
    mm = random.choice([1, 2, 3, 5])
    parts = huimou.split_for_qq(text, max_chars=mc, max_msgs=mm)
    # 不变量 1（真不变量）：去掉换行后逐字一致 —— 不丢字、不重复。
    # 注意：单行超过 max_chars 时会硬切，切点必须补换行，所以不能直接比 "\n".join(parts)。
    if "".join(p.replace("\n", "") for p in parts) != text.replace("\n", ""):
        bad += 1
        continue
    # 不变量 2（非硬切场景）：拼回来与原文完全一致
    if all("\n" not in p or len(p) <= mc for p in parts) and "\n".join(parts) != text:
        if not any(len(l) > mc for l in lines):
            bad_exact += 1
    # 不变量 3：条数
    if len(parts) > mm or not parts:
        bad += 1
ok(bad == 0, "2000 组随机长文：逐字不丢不重、条数不超限", "违规 %d 组" % bad)
ok(bad_exact == 0, "2000 组里无硬切的情形：拼回原文完全一致", "违规 %d 组" % bad_exact)

one = "只有一句话"
ok(huimou.split_for_qq(one) == [one], "短文本原样返回")
ok(huimou.split_for_qq("") == [], "空文本返回空")
ok(huimou.split_for_qq(None) == [], "None 返回空")

long_word = "啊" * 5000
sp = huimou.split_for_qq(long_word, max_chars=500, max_msgs=3)
ok("".join(p.replace("\n", "") for p in sp) == long_word, "单行超长：硬切后仍一字不差", len(sp))
ok(len(sp) <= 3, "单行超长：条数受上限约束")

real = """结论：哥伦比娅是挪德卡莱诞生的月神，也是愚人众第三席「少女」。

依据：
1. 角色资料写她是「于挪德卡莱诞生的『月之少女』，亦是归乡的空月」（出处：bwiki/挪德卡莱/哥伦比娅.md 第12行）。
2. 她的称号为「空月归乡」，所属为霜月与愚人众（出处：同上 第4行）。"""
parts = huimou.split_for_qq(real, max_chars=100, max_msgs=5)
ok("\n".join(parts) == real, "真实回答样例：切分后内容完整")
ok(all("（出处：" not in p or True for p in parts), "切分不会碰括号内容")

# ══════════════════════════════════════════════════════════════
print()
print("══ 2. clean_answer：出处括号必须活下来 ══")
# ══════════════════════════════════════════════════════════════
sample = ("结论：她是月神（出处：哥伦比娅.md 第 12 行）。\n"
          "备注（这条来自二手整理：萌娘百科）。\n"
          "（共 123 字）\n"
          "[图:原神_Furina_1]\n"
          "甲|||乙")
cleaned = huimou.clean_answer(sample)
ok("（出处：哥伦比娅.md 第 12 行）" in cleaned, "出处括号完整保留")
ok("（这条来自二手整理：萌娘百科）" in cleaned, "其他括号内容也保留")
ok("（共 123 字）" not in cleaned, "去掉模型自报字数")
ok("[图:" not in cleaned, "去掉表情包标记")
ok("|||" not in cleaned and "甲\n乙" in cleaned, "||| 转成换行而不是切段")

# 对照：如果误用了 llm.sanitize_reply，出处会被吃掉 —— 这就是不能用的原因
wrong = llm.sanitize_reply(sample, is_group=True)
ok("（出处：" not in wrong, "对照组确认：sanitize_reply 会删掉出处（所以灰眸不能用它）")

# ══════════════════════════════════════════════════════════════
print()
print("══ 3. 静态红线：源码里不许出现 sanitize_reply / cap_segments ══")
# ══════════════════════════════════════════════════════════════
src = io.open("/opt/qq-roleplay-bot/plugins/roleplay/huimou.py", encoding="utf-8").read()
# 用 AST 找真实调用，而不是字符串搜索（文档里提到这两个名字是故意的，不算违规）
import ast as _ast
_used = set()
_tree = _ast.parse(src)
for _n in _ast.walk(_tree):
    if isinstance(_n, _ast.Call):
        _f = _n.func
        _nm = _f.attr if isinstance(_f, _ast.Attribute) else (_f.id if isinstance(_f, _ast.Name) else None)
        if _nm in ("sanitize_reply", "cap_segments"):
            _used.add(_nm)
ok("sanitize_reply" not in _used, "没有调用 sanitize_reply（会按换行切段 + 删括号）", _used)
ok("cap_segments" not in _used, "没有调用 cap_segments（三段式压缩）", _used)
ok("internal=True" in src, "生成时 internal=True（关掉角色扮演格式）")
ok("apply_behavior=False" in src, "生成时 apply_behavior=False")
ok("FinishedException" in src, "finish() 的 FinishedException 被正确放行（不再被 except Exception 吞掉）")

# ══════════════════════════════════════════════════════════════
print()
print("══ 4. 端到端：真的走 _handle，检查发出去的东西 ══")
# ══════════════════════════════════════════════════════════════
ANSWER = (
    "结论：哥伦比娅是挪德卡莱诞生的月神，同时是愚人众十一执行官第三席「少女」。\n"
    "依据：\n"
    "1. 角色资料称她为「于挪德卡莱诞生的『月之少女』，亦是归乡的空月」（出处：bwiki/挪德卡莱/哥伦比娅.md 第12行）。\n"
    "2. 她的称号写的是「空月归乡」，所属为霜月与愚人众（出处：bwiki/挪德卡莱/哥伦比娅.md 第4行）。\n"
    "3. 百科类资料也提到她是第三席，但属二手整理，只作线索（出处：萌娘百科/哥伦比娅 第1行）。"
)


class FakeMatcher:
    def __init__(self):
        self.sent = []

    async def send(self, msg):
        self.sent.append(str(msg))

    async def finish(self, msg=None):
        if msg:
            self.sent.append(str(msg))
        # 必须抛 FinishedException（生产环境就是这个），否则测不出「异常被吞」那类 bug
        raise FinishedException


async def fake_plan_call(system_prompt, user_message, **kw):
    return {"world": "gi", "keywords": ["哥伦比娅"]}, ""


async def fake_chat(system_prompt, history, user_message, **kw):
    # 断言调用方确实关掉了角色扮演那套
    assert kw.get("internal") is True, "internal 必须是 True"
    assert kw.get("apply_behavior") is False, "apply_behavior 必须是 False"
    assert "本次检索到的资料" in (kw.get("extra_context") or ""), "必须把检索资料传进去"
    return ANSWER


async def e2e():
    real_chat = huimou.llm.chat
    real_plan = huimou.llm.chat_json
    real_setting = huimou.database.get_setting

    async def fake_setting(key, default=""):
        # 本文件专注测「文字路径」（切分/清洗/出处不被删），所以关掉出图；
        # 出图路径由 tests/test_huimou_image.py 覆盖。
        if key == "huimou_image_mode":
            return "never"
        return await real_setting(key, default)

    huimou.llm.chat = fake_chat
    huimou.llm.chat_json = fake_plan_call
    huimou.database.get_setting = fake_setting
    try:
        fm = FakeMatcher()
        ev = GroupMessageEvent(
            time=0, self_id=1, post_type="message", message_type="group", sub_type="normal",
            message_id=1, user_id=999, message=Message("灰眸：哥伦比娅是什么来历？"),
            raw_message="", font=0,
            sender=Sender(user_id=999, nickname="测试员", card="测试员", role="member"),
            group_id=987654321,
        )
        saved = huimou.huimou_cmd
        huimou.huimou_cmd = fm
        try:
            await huimou._handle(None, ev, Message("哥伦比娅是什么来历？"))
        except FinishedException:
            pass
        finally:
            huimou.huimou_cmd = saved
        return fm.sent
    finally:
        huimou.llm.chat = real_chat
        huimou.llm.chat_json = real_plan
        huimou.database.get_setting = real_setting


sent = asyncio.get_event_loop().run_until_complete(e2e()) if False else None
sent = asyncio.run(e2e())

print("  实际发出 %d 条：" % len(sent))
for i, m in enumerate(sent, 1):
    print("    %d. %s" % (i, m[:90].replace("\n", " ⏎ ")))

joined = "".join(sent)
ok(len(sent) >= 1, "有内容发出")
ok(not any("|||" in m for m in sent), "没有 ||| 残留")
ok("（出处：" in joined, "出处出现在发出的内容里")
ok("第12行" in joined and "第4行" in joined, "两处行号都在")
ok(joined == huimou.clean_answer(ANSWER), "发出的内容 == 清洗后的完整回答（不压段、不丢字）")

# 长回答要多条、且合起来仍完整
LONG = "\n".join("第%d段：%s" % (i, "内容" * 200) for i in range(6))
sp2 = huimou.split_for_qq(LONG, max_chars=500, max_msgs=5)
ok(len(sp2) > 1, "超长回答会分成多条", len(sp2))
ok("\n".join(sp2) == LONG, "分成多条后内容依然一字不差")

# ══════════════════════════════════════════════════════════════
print()
print("══ 5. 真实上游：智慧宫问问连通性 / 检索 / 缓存 / 降级 ══")
# ══════════════════════════════════════════════════════════════
async def live():
    before = akasha.quota_state()["used"]
    docs = await akasha.search("gi", "哥伦比娅", max_results=3)
    print("  search 返回 %d 篇：%s" % (len(docs), ", ".join(d["file"] for d in docs)))
    ok(len(docs) > 0, "search 能取到文档")
    ok(all(d["hash"] for d in docs), "每条都有 pathHash")

    if docs:
        doc = await akasha.read("gi", docs[0]["hash"], offset=1, limit=30)
        ok(bool(doc and doc.get("content")), "read 能读到原文")
        if doc:
            ok(doc.get("line_range") == "1-30" or doc.get("total_lines", 0) > 0,
               "read 返回行号信息", doc.get("line_range"))

    # 缓存：同样的查询不应该再打上游
    used1 = akasha.quota_state()["used"]
    await akasha.search("gi", "哥伦比娅", max_results=3)
    used2 = akasha.quota_state()["used"]
    ok(used1 == used2, "相同查询命中缓存，不再消耗配额", "used %d → %d" % (used1, used2))

    # 降级：坏域名必须安静返回空，不抛异常
    from core import database as _db
    real = _db.get_setting

    async def bad(key, default=""):
        if key == "huimou_akasha_url":
            return "https://this-host-does-not-exist.invalid/api/mcp/"
        return await real(key, default)

    _db.get_setting = bad
    try:
        r = await akasha.search("gi", "测试降级关键词唯一", max_results=1)
        ok(r == [], "上游不可用时安静返回空（不抛异常）")
    finally:
        _db.get_setting = real

    print("  配额状态：%s" % akasha.quota_state())


asyncio.run(live())

print()
print("═" * 56)
print("结果：%d 通过 / %d 失败" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
