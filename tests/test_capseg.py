"""cap_segments 的不变量测试 —— 这次要真正测住「不丢不重」。

之前只断言了段数和几个关键词存在，所以漏掉了「同一句被拼两遍」。
这里对大量随机输入断言：
    输出里所有文字段拼起来 == 输入里所有文字段拼起来   （一个字都不能多、不能少、不能重）
并把线上真实出事的那条当固定用例。
"""
import asyncio
import os
import random
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
os.chdir("/opt/qq-roleplay-bot")
import nonebot
nonebot.init()
from core import llm

PASS = FAIL = 0


def ok(cond, msg, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✓ %s%s" % (msg, ("  → " + str(extra)) if extra else ""))
    else:
        FAIL += 1
        print("  ✗ %s  → %s" % (msg, extra))


IMG = "[图:原神_Furina_1]"


def texts_of(segs):
    return [s for s in segs if not s.startswith("[图")]


def check(parts, cap, label):
    text = "|||".join(parts)
    out = llm.cap_segments(text, cap)
    out_parts = [p.strip() for p in out.split("|||") if p.strip()]
    # 不变量 1：段数不超上限（纯图时可能等于上限）
    c1 = len(out_parts) <= max(1, cap)
    # 不变量 2：文字一字不多、一字不少、顺序不变
    a = "".join(texts_of(parts))
    b = "".join(texts_of(out_parts))
    c2 = (a == b)
    # 不变量 3：图片数量不增加
    c3 = sum(1 for p in out_parts if p.startswith("[图")) <= sum(1 for p in parts if p.startswith("[图"))
    c4 = len(out_parts) > 0
    ok(c1 and c2 and c3 and c4, label,
       "段 %d→%d  %s" % (len(parts), len(out_parts),
                        "文字一致" if c2 else "文字不一致! 进=%r 出=%r" % (a[:60], b[:60])))


print("══════ 1. 线上真实出事的用例（4 段文字 + 1 图，cap=3）══════")
real = ["你好呀，麦卡恩！(≧▽≦)", "那个……名字后面括号里的字……",
        "是某种很厉害的头衔吗？", "我是爱蜜莉雅，请多指教呀！", "[图:崩铁_Pom-Pom_03]"]
out = llm.cap_segments("|||".join(real), 3)
segs = [s.strip() for s in out.split("|||")]
print("   输出 %d 段:" % len(segs))
for i, s in enumerate(segs, 1):
    print("     %d. %s" % (i, s))
ok(len(segs) == 3, "压成 3 段", len(segs))
joined = "".join(s for s in segs if not s.startswith("[图"))
expect = "".join(s for s in real if not s.startswith("[图"))
ok(joined == expect, "文字一字不差（不重复、不丢失）",
   "一致" if joined == expect else "出=%r" % joined)
ok(segs[-1].startswith("[图"), "表情包仍在最后一条")

print()
print("══════ 2. 之前那条 5 段样例 ══════")
five = ["这剧本的走向越来越奇怪了，8万洗衣粉是什么新型的舞台特效吗？(O_O;)",
        "简直是暴殄天物！有那份财力，难道不该去支持一下枫丹的甜点业吗？",
        "至于那个说我会输给至冬人的，哼，只要我还在舞台上，我就是唯一的焦点！(￣^￣)",
        "不过……我也得先看看钱包里还有没有那维莱特给的津贴……",
        "[图:原神_Furina_1]"]
check(five, 3, "5 段 → 3 段")

print()
print("══════ 3. 随机压力测试（2000 组）══════")
random.seed(20260924)
bad = 0
for n in range(2000):
    k = random.randint(1, 8)
    parts = []
    for i in range(k):
        if random.random() < 0.25:
            parts.append(IMG)
        else:
            parts.append("句子%d" % i + "内容" * random.randint(1, 6))
    cap = random.randint(1, 5)
    text = "|||".join(parts)
    out = llm.cap_segments(text, cap)
    op = [p.strip() for p in out.split("|||") if p.strip()]
    if len(op) > max(1, cap):
        bad += 1; continue
    if "".join(texts_of(parts)) != "".join(texts_of(op)):
        bad += 1; continue
    if not op:
        bad += 1
ok(bad == 0, "2000 组随机输入全部满足不变量", "违规 %d 组" % bad)

print()
print("══════ 4. 边界 ══════")
check([IMG, IMG, IMG, IMG, IMG], 2, "5 张图 + cap=2")
check([IMG, IMG, IMG, IMG, IMG], 1, "5 张图 + cap=1 不为空")
check(["文字", IMG, "文字2", IMG, "文字3"], 3, "图文交替 + cap=3")
check(["一句话"], 3, "单段原样")
check(["a", "b", "c", "d"], 4, "段数正好等于上限")
check(["a", "b", "c", "d"], 9, "上限大于段数")
ok(llm.cap_segments("", 3) == "", "空串")
ok(llm.cap_segments("没有分隔符的一句话", 3) == "没有分隔符的一句话", "无分隔符")

print()
print("═" * 56)
print("结果：%d 通过 / %d 失败" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
