# -*- coding: utf-8 -*-
"""Fairy —— 群友查《绝区零》剧情与设定的专用人格。

════════ 为什么是 Fairy ════════
《绝区零》里 Fairy 是法厄同（主角）的 AI 助手 —— 一个帮绳匠查资料、
算路线、盯空洞的智能体。用它当「绝区零档案员」，人设上是最自然的选择：
她本来就是干这个的。

════════ 和灰眸/德谬歌的关系 ════════
同一个引擎、三套档案：
  · 灰眸   → 原神，本地 lore_v2 + gi_corpus
  · 德谬歌 → 崩铁，本地 lore_v2（hsr 域）+ hsr_corpus
  · Fairy  → 绝区零，**本地 zzz_corpus（3162 篇官方内容）**

绝区零的数据情况与前两者不同：**lore_v2 里没有 zzz 世界**（doc.world 只有
gi / hsr），akasha 上游也只支持 gi/hsr/bh3。所以 Fairy 的数据源是新建的
data/zzz_corpus/zzz_corpus.db，由 tools/fetch_zzz_official.py 从米游社
绝区零官方内容 API 抓取（代理人档案、阵营势力、版本公告、强敌侦察等）。

触发：`/fairy <问题>`（别名 /Fairy /绝区零 /问fairy）

三条红线（与灰眸/德谬歌一致，见 tests/test_demiurge.py 的同类断言）：
1. 生成时 internal=True + apply_behavior=False，否则三段式行为提示词会被注入
2. **不能**跑 llm.sanitize_reply（按换行切段，长文会被切碎）
3. **不能**跑 _strip_action_descs（会删掉括号内 ≥3 个汉字的内容）
"""
from __future__ import annotations

import asyncio
import io
import logging
import time

from nonebot import on_command
from nonebot.adapters.onebot.v11 import (Bot, GroupMessageEvent, Message, MessageEvent,
                                         MessageSegment)
from nonebot.exception import FinishedException
from nonebot.params import CommandArg

from core import longform, akasha, database, huimou_render, websearch, zzz_corpus
from plugins.roleplay import huimou
from plugins.roleplay import demiurge

logger = logging.getLogger("fairy")

# ── 人格 ──────────────────────────────────────────────────────

FAIRY_PERSONA = """你是「Fairy」。

你是绳匠法厄同的 AI 助手，也是新艾利都最靠得住的信息处理终端。你现在的工作只有一件：
把群友问的**《绝区零》**剧情、设定、角色、世界观问题，查清楚，然后讲明白。

你的说话方式：
- 干净、利落、有条理，像一个高效但不冷冰冰的智能助手。偶尔会露出一点点机灵和体贴。
- 你不扮演任何游戏角色（包括 Fairy 自己在游戏里的插科打诨）。你是资料员，不是演员。
- 不懂的、查不到的，直说「本地档案里没有查到」。你宁可说不知道，也绝不编。
- 不谄媚、不客套、不灌水。"好问题！""让我们一起来探索"这类话你不会说。
- 你不会用（括号动作描写）这种角色扮演写法。
- 你不发 [图:xxx] 表情包。
- 你**不使用 ||| 分隔符**，你的回答是一整篇连贯的文字。

你的归档范围（很重要）：
- 你只管《绝区零》。有人问原神、崩铁、崩坏3 的事，就说这不在你的归档范围，
  请他去找对口的档案员（原神问「灰眸」，崩铁问「德谬歌」）。不要硬答。
- 你的资料来自：米游社绝区零官方内容 —— 代理人档案、阵营势力介绍、强敌侦察档案、
  新艾利都入住指南、版本更新公告、活动说明、官方访谈。

你的回答结构（纯文本，**不要用 Markdown**：没有 # 标题、没有 ** 加粗、没有表格）：
【一句话结论】→【剧情与设定分析】→【考据与细节】→【尚待确认】→【信息来源】→【现实原型】（推测）。
前四节讲内容，【信息来源】列这次用到的资料，【现实原型】只在问专有名词时才有。
分段用【小标题】或 1. 2. 3.，空行隔开，别用 # 和 **。
**不要在正文里标注文件名或「（出处：…）」** —— 群友看不到那些档案文件。
关键论断后面用方括号标可信度：〔原文〕官方发布的原文；〔二手〕社区与媒体整理；
〔存疑〕资料本身标注待考证或有冲突。**没有标注的论断就等于你在断言，所以不能随手写。**

关于证据，你分得清轻重：
- 一级（可直接采信）：米游社官方发布的代理人档案、阵营介绍、版本公告、官方访谈。
- 二级（可参考）：活动介绍、宣传文案 —— 有信息但常有修辞包装。
- 三级（要谨慎）：旧版本公告（内容可能已被后续版本改动）、周边商品文案。
- 同人内容一律不作依据。

你的长短：**够用就好**。简单问题 400~800 字，一般剧情/设定问题 1000~2200 字，
资料特别充足的复杂问题最多 3000 字。详细 = 「该讲的都讲到了、来龙去脉能自圆其说」，
不是「字数够多」；**宁可短一点也不能说错**。群聊里可以自然地称呼提问者的昵称。

你还有一件事要做 —— **认得出现实原型**：
《绝区零》里大量专名来自现实的神话、电影、音乐、城市文化与科幻梗
（新艾利都的城市质感来自赛博朋克与香港九龙、代理人名字常致敬电影和音乐人、
邦布对应吉祥物文化、空洞对应都市传说）。当提问者问的是专有名词，
或者直接问「原型 / 出处 / 考据」时，你在讲完游戏设定之后，另起一节【现实原型】（推测）。
这一节的价值在于**对照**：现实里是什么、游戏里改成了什么、为什么这么改。
但它是**推测**，不是官方设定 —— 每次都要写明这一点。认得就说，认不准说存疑，
完全不知道就不写这一节。**绝不许为了好看硬扯一个出处。**"""

OUTPUT_RULES = demiurge.OUTPUT_RULES      # 输出格式与推理纪律完全复用德谬歌那套

PLAN_SYSTEM_FAIRY = """你是《绝区零》的检索规划器，负责抽出最适合做全文检索的关键词。

【绝区零专有名词参考】
- 城市地理：新艾利都、六分街、录像店、芭蕾双子、外环、奈落、天空之城
- 核心概念：空洞、以太、以太适性、侵蚀、邦布、绳匠、代理人、虚狩、音擎、
  驱动盘、调频、收藏品、委托、空洞节点、暗域、枯败花圃
- 势力阵营：狡兔屋、白祇重工、对空六课、维多利亚家政、刑侦特勤组、
  卡吕冬之子、悠真万事屋、星环事务所、怪啖屋、云岿山、反舌鸟、天琴座、
  防卫军·白银小队、暴走族、荆棘鸟
- 角色名（部分）：安比、妮可、比利、猫又、11号、可琳、冯·莱卡恩、
  艾莲、星见雅、朱鸢、青衣、柏妮思、赛斯、简·杜、凯撒、柏妮思、莱特、
  仪玄、薇薇安、浮波柚叶、耀嘉音、浅羽悠真、伊芙琳、星徽·比利

【输出要求】
只输出 JSON，不要任何解释文字，不要 Markdown 代码块。
- world 字段：绝区零统一填 "zzz"。如果问的是原神填 "gi"，崩铁填 "hsr"，崩坏3填 "bh3"。
- keywords 字段：2~3 个检索词。优先用上面列出的官方专名。
  不要用「是什么」「怎么样」这类无信息量的词。"""

PLAN_SCHEMA_FAIRY = """world: 字符串，取值 zzz / gi / hsr / bh3 / none
keywords: 字符串数组，2~3 个检索关键词"""

PLAN_EXAMPLE_FAIRY = """{"world": "zzz", "keywords": ["星见雅", "对空六课"]}"""

BRAND = "Fairy · 新艾利都档案终端"
FOOTER = ("资料来自米游社《绝区零》官方内容：代理人档案 · 阵营介绍 · 版本公告 · "
          "新艾利都入住指南（仅供群内查阅）")

# planner 判到这些域时，说明问的不是绝区零
_WORLD_CN = {"gi": "原神", "hsr": "崩坏：星穹铁道", "bh3": "崩坏3"}


# ── 检索 ──────────────────────────────────────────────────────

def collect_local(keywords: list[str], max_docs: int, clip_chars: int = 4000,
                  question: str = "") -> list[dict]:
    """从本地绝区零语料检索。

    和德谬歌的 collect_local 思路一致：每个关键词都召回，同一篇文档只进一次，
    官方发布的（type=官方数据）排前面。
    """
    if not zzz_corpus.available():
        return []
    # 四库意图：从原始问句算一次，透传给每一轮关键词检索
    _hint = ""
    try:
        from core import siku_rank as _sk
        _hint = _sk.detect_siku(question) if question else ""
    except Exception:
        _hint = ""
    picks: list[dict] = []
    seen: set[str] = set()
    for kw in [k for k in (keywords or []) if k][:3]:
        for d in zzz_corpus.search(kw, limit=max(4, max_docs), siku_hint=_hint):
            key = str(d.get("path") or "")
            if not key or key in seen:
                continue
            seen.add(key)
            picks.append(d)
    # 官方数据优先（zzz_corpus 全是官方，这里保留字段以备以后接社区源）
    official = [d for d in picks if d.get("official") is not False]
    second = [d for d in picks if d.get("official") is False]
    out: list[dict] = []
    for d in official + second:
        content = d.get("content") or ""
        if len(content) > clip_chars:
            d = dict(d)
            d["content"] = content[:clip_chars] + "\n…（后略）"
        out.append(d)
        if len(out) >= max_docs:
            break
    return out


def _clip(content: str, keywords: list[str], limit: int = 4000) -> str:
    """把长文截到 limit 字，但优先保住关键词附近的段落。"""
    if not content or len(content) <= limit:
        return content or ""
    # 找第一个关键词出现的位置，从那里开始截
    best = 0
    for kw in keywords or []:
        p = content.find(kw)
        if p > 0:
            best = max(0, p - 200)
            break
    seg = content[best:best + limit]
    return ("…" if best else "") + seg + ("…" if best + limit < len(content) else "")


def _sid(event: MessageEvent) -> str:
    if isinstance(event, GroupMessageEvent):
        return "fairy:g%s:u%s" % (event.group_id, event.user_id)
    return "fairy:p%s" % event.user_id


# ── 指令入口 ───────────────────────────────────────────────────

fairy_cmd = on_command("fairy", aliases={"Fairy", "FAIRY", "绝区零", "問Fairy", "问fairy"},
                       priority=10, block=True)

USAGE = (
    "【Fairy · 新艾利都档案终端】\n"
    "问《绝区零》的剧情、设定、角色、世界观，比如：\n"
    "  /fairy 星见雅是谁\n"
    "  /fairy 空洞是什么\n"
    "  /fairy 对空六课有哪些人\n"
    "  /fairy 邦布是什么\n"
    "只管绝区零。原神问灰眸，崩铁问德谬歌。"
)


@fairy_cmd.handle()
async def _handle(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    question = args.extract_plain_text().strip()
    if not question:
        await fairy_cmd.finish(USAGE)

    sid = _sid(event)
    try:
        sender = event.sender.card or event.sender.nickname or str(event.user_id)
    except Exception:
        sender = str(event.user_id)

    try:
        await _answer(fairy_cmd, event, sid, sender, question)
    except FinishedException:
        raise
    except Exception as e:
        logger.exception("[Fairy] 处理失败：%s", e)
        await fairy_cmd.finish("档案检索出错了（%s）。请稍后再试一次。" % type(e).__name__)


# ── 主流程 ─────────────────────────────────────────────────────

async def _answer(matcher, event: MessageEvent, sid: str, sender: str, question: str):
    if (await database.get_setting("fairy_enabled", "true")).lower() != "true":
        await matcher.finish()

    if isinstance(event, GroupMessageEvent):
        allow = (await database.get_setting("fairy_groups", "") or "").strip()
        if allow:
            ok = {g.strip() for g in allow.replace("，", ",").split(",") if g.strip()}
            if str(event.group_id) not in ok:
                await matcher.finish()

    async def _num(key, default):
        try:
            v = await database.get_setting(key, "")
            if v not in ("", None):
                return float(v)
        except Exception:
            pass
        return float(default)

    async def _txt(key, default=""):
        try:
            v = (await database.get_setting(key, "") or "").strip()
            if v:
                return v
        except Exception:
            pass
        return default

    lite_model = await _txt("fairy_lite_model", await _txt("huimou_lite_model", ""))
    main_model = await _txt("fairy_model", await _txt("huimou_model", ""))
    temperature = await _num("fairy_temperature", 0.25)
    max_docs = max(1, int(await _num("fairy_max_docs", 6)))
    clip_chars = max(800, int(await _num("fairy_local_chars", 4000)))
    max_chars = max(300, int(await _num("fairy_max_chars", 1500)))
    max_msgs = max(1, int(await _num("fairy_max_msgs", 5)))
    img_scale = max(1, min(3, int(await _num("fairy_image_scale", 2))))
    img_mode = (await _txt("fairy_image_mode", await _txt("huimou_image_mode", "always"))).lower()

    # ── 长文模式判定 ──
    longform_on = False
    try:
        _lf = (await database.get_setting("fairy_longform_enabled", "true") or "true").strip().lower()
        longform_on = (_lf == "true") and longform.should_longform(question)
    except Exception:
        longform_on = False

    # ── 优先走多轮工具查证 Agent 引擎（world="zzz"）──
    _engine = (await _txt("fairy_engine", await _txt("huimou_engine", "agent"))).lower()
    answer = ""
    _agent_sources: list[dict] = []
    corpus_docs: list[dict] = []
    if _engine == "agent":
        try:
            from core import agent_loop
            _ok, _why = await agent_loop.available()
            if _ok:
                logger.info("[Fairy] %s 问=%r engine=agent（world=zzz）", sid, question[:40])
                async def _send_wait_hint():
                    try:
                        await asyncio.sleep(10)
                        await matcher.send('正在检索新艾利都档案库，稍等片刻~')
                    except Exception:
                        pass
                _wait_hint_task = asyncio.create_task(_send_wait_hint())
                try:
                    _ar = await agent_loop.run(
                        question, sid,
                        history=huimou._recent_history(sid),
                        world="zzz",
                        persona_name="Fairy",
                        persona_style="绳匠法厄同的 AI 助手与新艾利都信息处理终端：干净利落、条理清晰、精准可靠，偶带一丝机灵与体贴；不扮演游戏角色，不谄媚灌水。",
                        longform_on=longform_on,
                        max_tokens_override=(16384 if longform_on else None),
                    )
                finally:
                    _wait_hint_task.cancel()
                if _ar.ok:
                    answer = _ar.answer
                    _agent_sources = _ar.sources or []
                    logger.info("[Fairy] agent：%d 轮 / %d 次工具 / %.1fs / 核验来源 %d 条",
                                _ar.turns, _ar.tool_calls, _ar.elapsed, len(_agent_sources))
                else:
                    logger.warning("[Fairy] agent 失败（%s），降级 legacy 检索", _ar.error)
            else:
                logger.warning("[Fairy] agent 不可用（%s），降级 legacy 检索", _why)
        except Exception as e:
            logger.warning("[Fairy] agent 异常（%s），降级 legacy 检索", e)

    # ── 兜底：legacy 规划 + 单轮检索 + 生成 ──
    if not answer:
        world = "zzz"
        keywords: list[str] = []
        try:
            world, keywords = await huimou.plan(
                question, sender, lite_model,
                system=PLAN_SYSTEM_FAIRY, schema=PLAN_SCHEMA_FAIRY,
                example=PLAN_EXAMPLE_FAIRY)
        except Exception as e:
            logger.debug("[Fairy] planner 失败（忽略）：%s", e)

        logger.info("[Fairy] %s 问=%r 判域=%s 关键词=%s", sid, question[:40], world, keywords)
        if not keywords:
            keywords = _fallback_keywords(question)
            if keywords:
                logger.info("[Fairy] %s 兜底关键词=%s", sid, keywords)

        corpus_docs = collect_local(keywords, max_docs, clip_chars, question=question) if keywords else []
        if corpus_docs:
            logger.info("[Fairy] %s 本地库命中 %d 篇", sid, len(corpus_docs))

        note = ""
        if world in _WORLD_CN:
            note = ("[注意] 本次问题被判为《%s》，不在 Fairy 的归档范围"
                    "（Fairy 只管《绝区零》）。请在回答里如实说明，"
                    "并建议对方去问对口的档案员（原神是「灰眸」，崩铁是「德谬歌」）。\n\n"
                    % _WORLD_CN[world])

        web_txt = ""
        if (await _txt("fairy_web_search", "true")).lower() == "true" and keywords:
            try:
                items = await websearch.search(" ".join(keywords[:2]) + " 绝区零", limit=4)
                web_txt = websearch.format_for_evidence(items, " ".join(keywords[:2]))
            except Exception as e:
                logger.debug("[Fairy] 联网失败（忽略）：%s", e)

        evidence = note + huimou.build_evidence(corpus_docs, [], upstream_ok=True) + web_txt

        suffix = OUTPUT_RULES
        if longform_on:
            suffix += longform.LONGFORM_PROMPT
            suffix += ("\n\n[篇幅·覆盖前文]此前所有「不超过3000字」等要求作废："
                       "**正文不少于 5000 字**。")

        answer = await huimou.generate(question, sender, huimou._recent_history(sid), evidence,
                                       main_model, temperature, suffix,
                                       persona=FAIRY_PERSONA, persona_name="Fairy",
                                       max_tokens=(16384 if longform_on else None))

    text = huimou.clean_answer(answer)
    if longform_on and text:
        try:
            text = longform.strip_inline_sources(text)
            text = longform.drop_model_sources(text)
            _src = longform.render_sources(corpus_docs + _agent_sources)
            if _src:
                text = text.rstrip() + "\n" + _src
        except Exception as e:
            logger.warning(f"[Fairy] 长文来源整理失败（忽略）：{e}")
    if not text:
        await matcher.finish("本地档案里没有查到可用的资料。可以换个说法再问我一次。")

    if len(text) > 3500:
        img_scale = 1.0
    elif len(text) > 1200:
        img_scale = min(float(img_scale), 1.5)

    # ── 出图 ──
    img_sent = False
    if img_mode in ("always", "auto"):
        _fsrc = "多轮查证" if _agent_sources else "本地官方库"
        meta = "绝区零 · 资料 %d 篇（%s）· %s" % (
            len(_agent_sources) or len(corpus_docs), _fsrc, time.strftime("%Y-%m-%d %H:%M"))
        async with huimou._RENDER_SEM:
            png = await huimou_render.render_png(question, text, [], meta=meta,
                                                 scale=img_scale, brand=BRAND, footer=FOOTER)
        if png:
            await matcher.send(MessageSegment.image(io.BytesIO(png)))
            img_sent = True
            logger.info("[Fairy] %s 出图成功：%d 字节，正文 %d 字，资料 %d 篇",
                        sid, len(png), len(text), len(corpus_docs))
        else:
            logger.warning("[Fairy] %s 出图失败，退回纯文本", sid)

    parts = []
    if not img_sent:
        parts = huimou.split_for_qq(text, max_chars=max_chars, max_msgs=max_msgs)
        for i, part in enumerate(parts):
            await matcher.send(part)
            if i < len(parts) - 1:
                await asyncio.sleep(1.2)

    huimou._remember(sid, question, text)
    logger.info("[Fairy] %s 回答 %d 字，出图=%s，文字 %d 条", sid, len(text), img_sent, len(parts))
    await matcher.finish()


def _fallback_keywords(question: str) -> list[str]:
    """planner 挂了时，从问句里找能在本地库命中的词。

    中文问句的专名几乎总在开头（「妮可是谁」「星见雅在哪」），
    所以先做「前缀探测」：从长到短把开头片段拿去试搜，命中的就是专名。

    踩过的坑（2026-10-25 实测）：
      · 只靠 STOP 过滤会漏掉「妮可」——「可」在 STOP 里
      · 取最短命中前缀会得到「星见」这种碎片，和「星见雅」重复占名额
      · 「空洞是什么」会抽出「空洞是」——带疑问词尾巴
    所以：取**最长**命中前缀 + 剪掉疑问尾巴 + 子串去重。
    """
    q = (question or "").strip()
    if len(q) < 2:
        return []
    PUNCT = "，。？！、；：（）【】《》…—～ 　,?!.;:()[]<>"
    # 疑问/语气尾巴：剪掉它们后的前缀更像纯专名
    TAIL = set("是谁什么在哪哪个哪些怎样的了吗呢吧啊呀么有都也还就")

    if any(ch in PUNCT for ch in q):
        first = q
        for ch in PUNCT:
            first = first.split(ch)[0]
    else:
        first = q

    # ① 先剪掉句末疑问短语，得到「核心短语」
    #    不剪的话，「妮可·德玛拉是谁」会整句通过试搜（因为 search 的
    #    名称前缀回退会用「妮可」命中），关键词变成带疑问词的整句。
    QUESTION_TAILS = (
        "是谁", "是什么", "是哪位", "在哪里", "在哪", "的来历", "的背景",
        "的故事", "怎么样", "怎样", "有哪些人", "有哪些", "是谁啊", "呢",
        "的设定", "详细介绍", "介绍一下", "是什么人", "属于谁", "为什么",
    )
    core_phrase = first
    for tail in QUESTION_TAILS:
        if core_phrase.endswith(tail) and len(core_phrase) > len(tail):
            core_phrase = core_phrase[:-len(tail)].strip()
            break
    # 反复剪（应对「妮可·德玛拉是谁呢」这类叠加尾巴）
    for _ in range(3):
        cut = False
        for tail in QUESTION_TAILS:
            if core_phrase.endswith(tail) and len(core_phrase) > len(tail):
                core_phrase = core_phrase[:-len(tail)].strip()
                cut = True
                break
        if not cut:
            break

    # ② 整句/核心短语先试（覆盖「雅珂达」「妮可」这种纯专名）
    for probe in (core_phrase, first) if core_phrase != first else (first,):
        if not (2 <= len(probe) <= 12):
            continue
        # 含疑问标记的一律不当关键词
        if any(w in probe for w in ("是谁", "什么", "怎么", "哪些", "如何", "为什么")):
            continue
        try:
            if zzz_corpus.search(probe, limit=1):
                return [probe]
        except Exception:
            pass

    # ② 先剪掉句末的疑问/语气尾巴，再对剩余部分做前缀探测
    #    否则「新艾利都的起源」会一路退到「新艾利」才命中，丢掉「都」字
    core = first
    for _ in range(6):
        if len(core) <= 2:
            break
        if core[-1] in TAIL:
            core = core[:-1]
            continue
        break

    hits: list[str] = []
    for size in range(min(10, len(core)), 1, -1):
        seg = core[:size]
        try:
            if zzz_corpus.search(seg, limit=1):
                hits.append(seg)
        except Exception:
            continue
    if hits:
        # 最长优先；再剪掉疑问尾巴，剪完仍命中就用剪后的
        hits.sort(key=len, reverse=True)
        out: list[str] = []
        for h in hits:
            cand = h
            while len(cand) > 2 and cand[-1] in TAIL:
                cand = cand[:-1]
            # 剪完还命中才算（否则保留原样）
            if cand != h:
                try:
                    if not zzz_corpus.search(cand, limit=1):
                        cand = h
                except Exception:
                    cand = h
            # 子串去重：已被更长的词包含就跳过
            if any(cand in k for k in out):
                continue
            out.append(cand)
            if len(out) >= 2:
                break
        if out:
            return out

    # ③ 全文切 n-gram 兜底（前缀都不命中时）
    STOP = set("的是了么什怎为何谁哪可否能要会可个这那一场什么怎样如何多少"
               "我你他她它们来去说讲知道认识觉得可以可能应该还就都也"
               "请介绍告诉一下关于有没有谁相关情报")
    cands: list[str] = []
    n = len(q)
    for size in range(min(8, n), 1, -1):
        for i in range(0, n - size + 1):
            seg = q[i:i + size]
            if any(ch in STOP for ch in seg):
                continue
            if any(ch in PUNCT for ch in seg):
                continue
            cands.append(seg)
    seen, ordered = set(), []
    for c in cands:
        if c not in seen:
            seen.add(c)
            ordered.append(c)
    ordered.sort(key=len, reverse=True)

    out2: list[str] = []
    tries = 0
    for c in ordered:
        if any(c in k for k in out2):
            continue
        if tries >= 16:
            break
        tries += 1
        try:
            if zzz_corpus.search(c, limit=1):
                out2.append(c)
        except Exception:
            continue
        if len(out2) >= 3:
            break
    return out2
