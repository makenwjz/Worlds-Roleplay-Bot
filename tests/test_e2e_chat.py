# -*- coding: utf-8 -*-
"""端到端测试：真的调用 _chat()，看「发出去的内容」和「写进历史的内容」。

为什么必须做这个：cap_segments 的重复 bug 是我自己引入的，
之前的单元测试只断言了段数和关键词存在，所以放过了它。
这里直接跑真实代码路径（sanitize_reply → 去[画:] → 压段 → 分段 → 发送 → 入库），
用一条和线上出事那条结构完全一样的模型输出来断言：
    · 发出去的文字，和模型写的一字不差（不多、不少、不重）
    · 任何一条消息里都没有「同一段出现两遍」
    · 写进历史的 assistant 内容 == 实际发出去的内容

跑两遍：表情包「保留」与「按概率跳过」两种情况都要文字一字不差
（第一版只跑了保留的情况，结果 keep_prob=0.6 随机跳过图片时测试会假失败）。
"""
import asyncio
import os
import sqlite3
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
os.chdir("/opt/qq-roleplay-bot")

import nonebot
nonebot.init()

from nonebot.adapters.onebot.v11 import Message
from nonebot.adapters.onebot.v11.event import Sender
from nonebot.adapters.onebot.v11 import GroupMessageEvent

from plugins.roleplay import handlers
from core import llm, database

PASS = FAIL = 0


def ok(cond, msg, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✓ %s" % msg)
    else:
        FAIL += 1
        print("  ✗ %s   → %s" % (msg, extra))


def dup_of(s):
    """找出同一段文字在一个气泡里出现两遍的最长片段。"""
    n = len(s)
    for L in range(n // 2, 7, -1):
        seen = {}
        for i in range(n - L + 1):
            sub = s[i:i + L]
            j = seen.get(sub)
            if j is not None and i >= j + L:
                return sub
            seen.setdefault(sub, i)
    return ""


files = sorted(f for f in os.listdir("/opt/qq-roleplay-bot/emojis") if f.lower().endswith(".png"))
KW = os.path.splitext(files[0])[0]
print("使用真实表情包关键词：%r（目录共 %d 个 png）" % (KW, len(files)))

TEXT_PARTS = [
    "你好呀，麦卡恩！(≧▽≦)",
    "那个……名字后面括号里的字……",
    "是某种很厉害的头衔吗？",
    "我是爱蜜莉雅，请多指教呀！",
]
MODEL_REPLY = "|||".join(TEXT_PARTS + ["[图:%s]" % KW])
MODEL_TEXT = "".join(TEXT_PARTS)

con = sqlite3.connect("/opt/qq-roleplay-bot/data/bot.db")
con.row_factory = sqlite3.Row
PERSONA = dict(con.execute("select * from personas order by id limit 1").fetchone())
con.close()
print("使用真实角色：id=%s name=%s" % (PERSONA.get("id"), PERSONA.get("name")))


class FakeChat:
    def __init__(self):
        self.sent = []

    async def send(self, msg):
        self.sent.append(msg)

    async def finish(self, msg=None):
        raise RuntimeError("FINISH_STOP")


class FakeBot:
    async def get_msg(self, **kw):
        raise RuntimeError("no msg")


class FakeVoice:
    async def has_trigger_word(self, *a, **k):
        return False

    async def should_voice(self, *a, **k):
        return False

    async def is_forced(self):
        return False

    async def resolve_voice_char(self, *a, **k):
        return "x"

    async def synthesize(self, *a, **k):
        return None

    async def mark_voice_sent(self):
        return None

    async def save_voice(self, *a, **k):
        return "x.wav"

    async def voice_url(self, *a, **k):
        return "http://x/x.wav"


async def fake_get_setting(key, default=""):
    return default


async def fake_none(*a, **k):
    return None


def install_stubs(keep_emoji):
    handlers.chat = FakeChat()
    handlers.voice = FakeVoice()
    handlers.random.uniform = lambda a, b: 0.0
    handlers._check_achievements_after_chat = lambda *a, **k: asyncio.sleep(0)

    async def fake_chat(**kw):
        return MODEL_REPLY

    handlers.llm.chat = fake_chat

    async def fake_keep():
        return keep_emoji

    llm.should_keep_emoji = fake_keep

    captured = {"added": []}

    async def fake_add_message(session_id, user_id, sender_name, persona_id, role, content):
        captured["added"].append({"role": role, "content": content})

    database.get_setting = fake_get_setting
    database.get_current_persona = lambda sid: asyncio.sleep(0, result=PERSONA)
    database.list_personas = lambda *a, **k: asyncio.sleep(0, result=[PERSONA])
    database.get_history = lambda *a, **k: asyncio.sleep(0, result=[])
    database.get_persona_user_memory = lambda *a, **k: asyncio.sleep(0, result="")
    database.add_message = fake_add_message
    database.set_persona_user_favorability = fake_none
    database.set_current_persona = fake_none
    database.record_user_interaction = fake_none
    database.get_analyze_groups = lambda: asyncio.sleep(0, result="")
    return captured


async def scenario(keep_emoji):
    print()
    print("══ 场景：表情包%s ══" % ("保留" if keep_emoji else "按概率跳过"))
    captured = install_stubs(keep_emoji)
    ev = GroupMessageEvent(
        time=0, self_id=1, post_type="message", message_type="group", sub_type="normal",
        message_id=1, user_id=999, message=Message("测试一下"), raw_message="测试一下",
        font=0, sender=Sender(user_id=999, nickname="测试员", card="测试员", role="member"),
        group_id=987654321,
    )
    try:
        await handlers._chat(FakeBot(), ev)
    except RuntimeError as e:
        if "FINISH_STOP" not in str(e):
            raise

    sent = captured_sent = handlers.chat.sent
    print("  实际发出 %d 条：" % len(sent))
    for i, m in enumerate(sent, 1):
        print("    %d. %r" % (i, str(m)))

    texts = []
    for m in sent:
        s = str(m)
        if "[CQ:image" in s:
            continue
        texts.append(s.split("] ", 1)[1] if s.startswith("[CQ:at") else s)
    joined = "".join(texts)

    ok(len(sent) <= 3, "发出的条数 ≤ 3（cap=3）", "实际 %d" % len(sent))
    ok(joined == MODEL_TEXT, "发出的文字 == 模型写的文字（不重复、不丢失）",
       "\n        模型=%r\n        发出=%r" % (MODEL_TEXT, joined))
    dups = [(str(m), dup_of(str(m))) for m in sent]
    dups = [(m, d) for m, d in dups if d]
    ok(not dups, "没有任何一条消息里出现重复片段", dups)
    has_img = any("[CQ:image" in str(m) for m in sent)
    ok(has_img == keep_emoji, "表情包行为符合预期（期望%s）" % ("保留" if keep_emoji else "跳过"),
       "实际 %s" % ("有图" if has_img else "无图"))

    added = [a for a in captured["added"] if a["role"] == "assistant"]
    ok(len(added) == 1, "只写了一条 assistant 历史", len(added))
    if added:
        stored = added[0]["content"]
        print("        历史里存的是：%r" % stored)
        stripped = "".join(
            x.strip() for x in stored.split("|||")
            if x.strip() and not x.strip().startswith("[图")
        )
        ok(stripped == MODEL_TEXT, "历史内容 == 实际发出的文字", repr(stripped))
        ok("[画:" not in stored, "历史里没有 [画: 动作描写")
        ok(len([x for x in stored.split("|||") if x.strip()]) <= 3, "历史里也没有超过 3 段")


async def main():
    await scenario(True)
    await scenario(False)


asyncio.run(main())
print()
print("═" * 52)
print("结果：%d 通过 / %d 失败" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
