#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""灰眸 Agent 循环 —— 多轮工具调用的检索-阅读-作答。

════ 与旧架构的区别 ════
旧：问题 → 抽词 → 检索 → 拼证据 → 一次性生成
新：问题 → [LLM 决策 ↔ 工具执行] × N 轮 → 最终答案

模型能自己决定：
  · 搜什么词
  · 要不要读全文
  · 要不要找关联证据
  · 什么时候证据够了

════ 三道保险 ════
1. 轮次上限（MAX_TURNS）—— 防止无限循环
2. 工具调用预算（Budget）—— 防止反复搜同义词
3. 时间预算（BUDGET_SEC）—— 防止群友等太久

任何一道触发，都强制让模型基于已有证据作答。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field

import httpx

from core import agent_tools, database

logger = logging.getLogger("huimou.agent")


# ══════════════════════════════════════════════════
# 配置
# ══════════════════════════════════════════════════
DEFAULTS = {
    "agent_api_base": "https://beichenapi.com/v1",
    "agent_model": "deepseek-v4.1-flash",
    "agent_max_turns": "6",
    "agent_max_calls": "12",
    "agent_budget_sec": "45",
    "agent_temperature": "0.3",
    "agent_max_tokens": "6000",
}


async def _cfg(key: str) -> str:
    v = await database.get_setting(key, "")
    return (v or "").strip() or DEFAULTS.get(key, "")


async def _cfg_int(key: str) -> int:
    try:
        return int(await _cfg(key))
    except Exception:
        return int(DEFAULTS.get(key, "0") or 0)


# ══════════════════════════════════════════════════
# 系统提示词
# ══════════════════════════════════════════════════
SYSTEM_PROMPT = """你是《原神》与《崩坏：星穹铁道》的考据助手，可以调用工具查资料库。

【工具清单】
  doc_stats      看库的宏观画像（各类目多少篇、最新入库时间）
  browse_docs    列出库里有什么文档（可按作品域/类目/标题模糊过滤）
  search_evidence按关键词搜原文切片，返回证据 ID + 预览
  read_evidence  读某条证据的完整正文（支持 offset 续读）
  read_doc       按文档路径读**整篇**（跨切片连续）
  find_entity    查一个专名出现在哪些文档
  follow_evidence沿关系找相关证据
  inspect_evidence 核验证据 ID 是否真实存在

【工作流程】
1. **不知道库里有什么时，先看目录**：
   用 doc_stats 看类目分布，或 browse_docs(pattern="关键字") 看有没有相关文档。
   目录里的 summary 能告诉你这篇文档干什么用。
2. **有目标后再搜正文**：search_evidence 传短关键词（人名/地名/事件名）。
3. **要引用就必须读过**：read_evidence（切片）或 read_doc（整篇）。
   没读过的内容不得写进答案。
4. **实体不确定时用 find_entity**：它会告诉你这个名字在哪些文档里出现过。
5. 写完后用 inspect_evidence 核验引用的 ID。

【检索词怎么写】
- 传短关键词，不要传整句问题。
  对：「钟离」「岩王帝君」「归终」「葬火之战」
  错：「钟离的真实身份到底是什么」
- 多个主体要分别搜：「钟离和归终」拆成两次。
- 检索匹配连续子串，不是关键词组合。不要拼原文里不存在的长短语。

【来源可靠性（最重要）】
每条资料都带 source_cn 和 tier，你必须区别对待：

  tier=1　一级·官方原文 / 游戏内对话
          → 可直接作为结论引用。标「【原文】」
  tier=2　二级·社区考据（Bwiki / 日月全事 / 萌娘百科）
          → **只能当线索**。引用时必须写「据社匾考据整理（非官方）」。
            与官方原文冲突时，**一律以官方为准**，并说明冲突。
  tier=3　三级·综合论述（treatise）
          → 推断性质。**不得单独支撑结论**，只能作为参考或补充。

另：一个结论只有 tier=2/3 支持时，必须写清楚「这一点目前只有社匾资料，尚无官方原文佐证」。

【什么时候继续查】
- 看到 truncated=true → 用 read_evidence 读全文
- 发现新的专名（人名、地名、组织名）→ 再搜一次
- 资料之间有矛盾 → 分别读两边，不要挑一个当结论
- 只找到 tier=2/3 → 试着用 browse_docs 看看有没有官方文档
- 重要结论只有一条证据支撑 → 再找一条

【什么时候停】—— 群里等不起，尽早给答案
- **第 1 轮**：看目录，或搜 2~3 个关键实体
- **第 2 轮**：读最相关的 1~2 条正文
- **第 3 轮**：直接写答案，不要再搜
- 已有 2 条直接支撑的证据就够，不要追求「查全」
- 找不到就如实说找不到，不要反复换词重试

【写答案时】
- 区分三件事：来源写的（可引用）、你推断的（写「由此推断」并说明依据）、
  你不知道的（直说不知道）
- 保留原文的否定、「可能」「据说」「疑似」，不要抹平成定论
- 同名但不同来源的对象不要合并
- 只读了部分就说「只查到这一层」，不要假装查全了

【格式】
群里发的是纯文本，不渲染 Markdown。不要用 # 标题、** 加粗、` 代码符号。
分段用【小标题】，空行隔开。结构：
  【一句话结论】1~2 句直接回答
  【剧情与设定分析】由原文支撑，引用原文时用「」引号
  【考据与细节】容易被忽略但资料里有的东西
  【尚待确认】资料不足以定论的部分
  【信息来源】列出实际用到的资料，一条一行：
            序号. 《标题》—— 来源（标注 tier：原文/考据/推断）
没有内容的节整节省略。正文里不写任何可信度标记。

【幅篇】控制在 600~1200 字。详细 = 该讲的都讲到，不是字数堆砌。宁短勿错。
"""


# ══════════════════════════════════════════════════
# 答案清洗
# ══════════════════════════════════════════════════
# ⚠️ 2026-11-24 修（实测 bug）：
#   跑「胡桃的身世」时，收尾生成把模型的 think 协议当成正文吐了出来：
#       </thinking> <tool_call> <invoke name="read_evidence">
#       <parameter name="id">win:e80b62b8220e9746</parameter> </invoke> ...
#   用户收到的是一条 302 字的乱码。
#
#   原因：这类模型在 tool-calling 模式下，有时把 reasoning 和工具调用 XML
#   写进 content 字段。收尾分支（messages 里不再带 tools）拿到什么就存什么。
#
#   这里做三件事：
#     1. 剥掉 think / tool_call / invoke / parameter 这些协议块
#     2. 剥掉残留的孤立标签
#     3. 清洗后如果**看着不像答案**，返回空 —— 让上层降级 legacy
# DeepSeek 系模型用全角竖线包裹工具协议（</｜invoke> 这种）
BAR = chr(0xFF5C)


_RE_PROTO = re.compile(
    # ⚠️ 2026-11-24：DeepSeek 系模型的工具调用协议用的是**全角竖线包裹**的
    #   伪 XML：<｜DSML｜ calls> <｜DSML｜ invoke name="..."> ...
    #   这类内容会原样出现在 content 里，普通的 <invoke 正则抓不到。
    #   实测「钟离是谁」的答案开头就是 230 字的这种东西。
    # 成对或完整的 think 块
    r"|<think(?:ing)?>.*?</think(?:ing)?>"
    # 残缺的开标签（没有闭合）→ 吃到结尾
    r"|<think(?:ing)?>[^<]*(?:<|$)"
    # 孤立的闭合标签 → 只删标签本身，不删它前面的正文
    r"|</think(?:ing)?>"
    # tool_call / invoke / parameter 块（成对）
    r"|<tool_call>.*?</tool_call>"
    r"|<invoke[^>]*>.*?</invoke>"
    r"|<function_call[^>]*>.*?</function_call>"
    r"|<tool_use>.*?</tool_use>"
    # 残缺的开标签 → 吃到结尾
    r"|<tool_call>.*$"
    r"|<invoke[^>]*>.*$"
    r"|<function_call[^>]*>.*$"
    r"|<parameter[^>]*>.*?(?:</parameter>|$)",
    re.S | re.I)


def _strip_dsml(t: str, bar: str) -> str:
    """按配对扫描剥掉 DeepSeek 的工具协议块（全角竖线包裹的伪 XML）。

    为什么不用正则一次性吞：`<BAR...>.*?(?:</BAR...>|$)` 在**没有闭合标签**时
    会匹配到字符串末尾，把工具调用后面的正文整段吃掉。实测「工具调用 + 正文」
    的样本被清成 0 字，等于把真答案删了。
    这里改成：能配对就整块删，配不上就按最小的标签单位删。
    """
    if bar not in t:
        return t
    out = []
    i = 0
    n = len(t)
    while i < n:
        # 2026-11-24 修：闭合标签是 `</BARinvoke>`，t[i+1] 是 "/" 不是 bar，
        #   原来只判 t[i+1] == bar，导致所有 DSML 闭合标签都漏掉。
        _is_open = (t[i] == "<" and i + 1 < n and t[i + 1] == bar)
        _is_close = (t[i:i + 2] == "</" and i + 2 < n and t[i + 2] == bar)
        if _is_open or _is_close:
            # 找这个标签的 ">" 结束位置
            gt = t.find(">", i)
            if gt < 0:                       # 没有结束，剩下的都丢掉
                break
            tag = t[i:gt + 1]
            is_close = tag.startswith("</")
            if is_close:
                i = gt + 1                   # 孤立闭合标签：只删标签
                continue
            # 开标签：找同名闭合标签
            # 名字形如 <BARtool callsBAR>，取两个 bar 之间的部分当名字
            inner = tag[1:-1]
            bare = inner.strip(bar).strip()
            name = bare.split()[0] if bare.split() else ""
            if name:
                close_pat = "</" + bar + name
                close_at = t.find(close_pat, gt)
            else:
                close_at = -1
            if close_at >= 0:
                close_gt = t.find(">", close_at)
                if close_gt >= 0:
                    i = close_gt + 1         # 整块删掉
                    continue
            # 配不上闭合：只删这个开标签本身，正文保留
            i = gt + 1
            continue
        out.append(t[i])
        i += 1
    return "".join(out)


def clean_answer(text: str) -> str:
    """剥掉模型泄漏的协议标记。只做减法，不改写内容。"""
    t = (text or "").strip()
    if not t:
        return ""
    for _ in range(2):
        t = _RE_PROTO.sub("", t)
    t = _strip_dsml(t, BAR)
    # 兜底：残留的孤立尖括号标签
    t = re.sub(r"</?(?:tool_call|invoke|parameter|function_call|tool_use)"
               r"[^>]*>", "", t, flags=re.I)
    t = re.sub(r"<think(?:ing)?>|</think(?:ing)?>", "", t, flags=re.I)
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def looks_like_answer(text: str) -> bool:
    """判断清洗后的文本像不像一份正经答案。

    不像就让上层降级 —— 宁可走 legacy 慢一点，也不要把乱码发给群友。
    """
    t = (text or "").strip()
    if len(t) < 40:
        return False
    if re.search(r"</?(?:tool_call|invoke|parameter|function_call)", t, flags=re.I):
        return False
    if BAR in t:
        return False
    # 2026-11-24 修：原来用 [\s\W_] 计数，汉字属于 \w，
    #   配上 40 的阈值会把 50~60 字的中文短答案误判。
    meat = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", t)
    if len(meat) < 30:
        return False
    return True


# ══════════════════════════════════════════════════
# 结果
# ══════════════════════════════════════════════════
@dataclass
class AgentResult:
    answer: str = ""
    turns: int = 0
    tool_calls: int = 0
    elapsed: float = 0.0
    evidence_ids: list[str] = field(default_factory=list)
    inspections: list[dict] = field(default_factory=list)
    error: str = ""
    trace: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.answer) and not self.error


# ══════════════════════════════════════════════════
# HTTP 调用（独立于 llm.py，避免影响聊天）
# ══════════════════════════════════════════════════
async def _post(messages: list[dict], tools: list[dict],
                base: str, key: str, model: str,
                temperature: float, max_tokens: int,
                timeout: float = 90.0) -> dict:
    """调一次 chat/completions。带 2 次重试。

    ⚠️ timeout 由调用方按**剩余预算**传入（见 run()）。
    原来固定 90 秒：agent_budget_sec 配的是 28，
    但单次调用就能吃满 90 秒，预算形同虚设
    （实测「胡桃的角色故事」跑了 111.8 秒）。
    """
    body = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"

    last = None
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(timeout=timeout) as cli:
                r = await cli.post(
                    base.rstrip("/") + "/chat/completions",
                    json=body,
                    headers={"Authorization": f"Bearer {key}",
                             "Content-Type": "application/json"},
                )
                if r.status_code == 200:
                    return r.json()
                last = RuntimeError(f"HTTP {r.status_code}: {r.text[:150]}")
                # 4xx（除 429）不重试
                if 400 <= r.status_code < 500 and r.status_code != 429:
                    raise last
        except Exception as e:
            last = e
        if attempt < 2:
            await asyncio.sleep(1.0 * (attempt + 1))
    raise last or RuntimeError("请求失败")


# ══════════════════════════════════════════════════
# 主循环
# ══════════════════════════════════════════════════
# ═════════════════════════════════════════════════
# 同音预检（2026-11-24）
# ═════════════════════════════════════════════════
# 为什么要做：拼音索引已经能把「炉契烬」召回「卢契烬」，
# 但模型看不看 note 是随机的—— 实测同一句话跑两次，
# 一次自己改搜对了，一次说「查不到」。
# 检索层既然已经知道答案，就应该在第一轮把话说清楚。
def homophone_hint(question: str, world: str = "gi") -> str:
    """查一次：问句里的专名是不是同音写错了。

    返回空串 = 没发现问题；
    否则返回一段可直接注入的提示。
    """
    q = (question or "").strip()
    # 只看前 24 字：问句核心都在开头，且避免长问句误召回
    probe = q[:24]
    if len(probe) < 2:
        return ""
    try:
        from core import evidence
        hits = evidence.search(probe, world, limit=4, text_limit=0)
    except Exception:
        return ""
    variants = []
    for h in hits or []:
        if getattr(h, "pinyin_hit", False) and getattr(h, "matched_by", ""):
            v = h.matched_by
            if v and v not in variants and v != probe:
                variants.append(v)
    if not variants:
        return ""
    real = variants[0]
    return ("[检索预检] 用户输入的「%s」在资料库里"
            "**没有精确匹配**；拼音相同的正确写法是「%s」。"
            "\n请直接用「%s」去 search_evidence / find_entity，"
            "不要拆成单字或更短的词搜。"
            "回答时先点明这是同音写法差异，再用库中的写法讲。"
            % (probe, real, real))


async def run(question: str, session_id: str = "",
              history: list[dict] | None = None) -> AgentResult:
    """跑一次 agent 问答。"""
    t_start = time.time()
    res = AgentResult()

    q = (question or "").strip()
    if not q:
        res.error = "问题为空"
        return res

    # ── 读配置 ──
    base = await _cfg("agent_api_base")
    model = await _cfg("agent_model")
    key = await _cfg("agent_api_key")
    max_turns = await _cfg_int("agent_max_turns")
    max_calls = await _cfg_int("agent_max_calls")
    budget_sec = await _cfg_int("agent_budget_sec")
    temperature = float(await _cfg("agent_temperature") or 0.3)
    max_tokens = await _cfg_int("agent_max_tokens")

    if not key:
        res.error = "未配置 agent_api_key"
        return res

    budget = agent_tools.Budget(max_calls=max_calls)

    # ── 构造消息 ──
    messages: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
    # 2026-11-24：同音预检。检索层已经能把错别字召回来，
    # 但模型看不看 note 是随机的 —— 直接在第一轮把结论告诉它。
    try:
        _hint = homophone_hint(q)
        if _hint:
            messages.append({"role": "system", "content": _hint})
            res.trace.append("同音预检：已注入提示")
    except Exception:
        pass
    for h in (history or [])[-6:]:
        role = h.get("role")
        content = h.get("content")
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": str(content)[:800]})
    messages.append({"role": "user", "content": q})

    seen_ids: list[str] = []

    # ── 循环 ──
    # ⚠️ 2026-11-24 修（实测 bug）：原来只在**每轮开头**看一次表，
    #   单次 _post 却是 90 秒超时 —— 预算 28 秒的配置实际跑 90~110 秒。
    #   现在每次调用前算剩余预算，timeout 取 min(剩余, 90)；
    #   剩余不足 5 秒就不再开新轮，直接进收尾。
    for turn in range(1, max_turns + 1):
        res.turns = turn

        left = budget_sec - (time.time() - t_start)
        if left <= 5:
            res.trace.append(f"第{turn}轮：剩余预算 {left:.0f}s，强制收尾")
            break

        # 剩余不到 15 秒时摘掉工具：避免它又发起一轮搜索，
        # 然后被 timeout 打断、留下半截输出。
        last_turn = (turn >= max_turns) or (left < 15)
        tools_now = [] if last_turn else agent_tools.TOOL_SCHEMAS
        if last_turn and turn < max_turns:
            res.trace.append(f"第{turn}轮：剩余 {left:.0f}s，摘掉工具强制作答")

        try:
            data = await _post(messages, tools_now,
                               base, key, model, temperature, max_tokens,
                               timeout=max(8.0, min(90.0, left)))
        except Exception as e:
            res.error = f"LLM 调用失败：{type(e).__name__}: {str(e)[:100]}"
            res.trace.append(f"第{turn}轮：{res.error}")
            break

        try:
            msg = data["choices"][0]["message"]
        except Exception:
            res.error = "响应格式异常"
            break

        tool_calls = msg.get("tool_calls") or []

        # ── 没有工具调用 → 得到答案 ──
        if not tool_calls:
            raw = (msg.get("content") or "").strip()
            cleaned = clean_answer(raw)
            if cleaned and looks_like_answer(cleaned):
                res.answer = cleaned
                res.trace.append(f"第{turn}轮：完成，答案 {len(cleaned)} 字")
                break

            reasoning = (msg.get("reasoning_content") or "").strip()
            if not raw and reasoning:
                # 只有思维链没有正文 → 再催一轮，不要把空回答当结果
                res.trace.append(f"第{turn}轮：只有 reasoning 没有 content，催一轮")
                messages.append({"role": "user",
                                 "content": "请直接给出最终答案正文，不要再思考。"})
                continue

            res.trace.append(
                f"第{turn}轮：输出不像答案（{len(raw)} 字），继续等正式答案")
            messages.append({"role": "user",
                             "content": "上面那段不是答案。请直接输出最终答案正文。"})
            continue

        # ── 执行工具 ──
        messages.append({
            "role": "assistant",
            "content": msg.get("content") or "",
            "tool_calls": tool_calls,
        })

        for call in tool_calls:
            fn = (call.get("function") or {})
            name = fn.get("name") or ""
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
            except Exception:
                args = {}

            out = agent_tools.dispatch(name, args, budget)
            res.tool_calls = budget.calls

            # 记录证据 ID
            try:
                parsed = json.loads(out)
                for item in (parsed.get("results") or []):
                    eid = item.get("id")
                    if eid and eid not in seen_ids:
                        seen_ids.append(eid)
                if parsed.get("evidence_id") and parsed["evidence_id"] not in seen_ids:
                    seen_ids.append(parsed["evidence_id"])
            except Exception:
                parsed = {}

            brief = ""
            try:
                brief = f"{name}({json.dumps(args, ensure_ascii=False)[:60]})"
            except Exception:
                brief = name
            res.trace.append(f"第{turn}轮：{brief}")

            messages.append({
                "role": "tool",
                "tool_call_id": call.get("id") or "",
                "content": out,
            })

        # 预算耗尽 → 下一轮会拿到「已达上限」的错误，让它收尾
        if budget.remaining() <= 0:
            messages.append({
                "role": "user",
                "content": "工具预算已用尽。请基于已查到的证据直接作答，不要编造。",
            })

    # ── 收尾：还没答案就强制生成 ──
    # ⚠️ 2026-11-24：这条分支原来把模型吐出来的任何东西都当答案，
    #   实测收到过 </thinking> <tool_call> ... 这种协议残渣。
    #   现在清洗 + 校验，不合格就置空，让上层降级 legacy。
    if not res.answer:
        messages.append({
            "role": "user",
            "content": ("请基于上面已查到的证据直接作答。"
                        "如果你刚才输出了工具调用或思考标记，请立刻改写成正常回答。"
                        "如果证据不足，就说明哪些能确认、哪些不能。不要编造。"),
        })
        # 2026-11-24：收尾加重试。
        # 实测「至冬国有哪些角色」：3 轮工具用完 + 上游变慢 →
        # 收尾那次 ReadTimeout，整次问答返回空（ok=False）。
        # 群友看到的是「没有任何回复」—— 比答案慢一点糟得多。
        _raw = ""
        _last_err = ""
        for _attempt in range(3):
            try:
                left = budget_sec - (time.time() - t_start)
                # 收尾必须给足时间：它是「最后一次机会」，不能因为预算用尽就草草超时
                _to = max(45.0, min(120.0, left if left > 0 else 45.0))
                data = await _post(messages, [], base, key, model, temperature,
                                   max_tokens, timeout=_to)
                _raw = ((data["choices"][0]["message"].get("content")) or "").strip()
                if _raw:
                    break
            except Exception as _e:
                _last_err = "%s: %s" % (type(_e).__name__, str(_e)[:60])
                if _attempt < 2:
                    await asyncio.sleep(2.0 * (_attempt + 1))
        if not _raw:
            res.error = "收尾失败（重试 3 次）：%s" % (_last_err or "空响应")
            res.trace.append(res.error)
        else:
            raw = _raw
            cleaned = clean_answer(raw)
            if cleaned and looks_like_answer(cleaned):
                res.answer = cleaned
                res.trace.append(f"收尾生成 {len(cleaned)} 字")
            else:
                res.trace.append(
                    f"收尾输出不合格（原 {len(raw)} 字，清洗后 {len(cleaned)} 字）→ 放弃")
                res.error = "收尾输出不是有效答案"

    # ── 核验引用 ──
    if seen_ids:
        try:
            from core import evidence
            res.inspections = evidence.inspect(seen_ids[:16])
        except Exception:
            pass
    res.evidence_ids = seen_ids
    res.elapsed = time.time() - t_start

    logger.info("[agent] %s 完成：%d 轮 / %d 次工具 / %.1fs / 证据 %d 条 / 答案 %d 字",
                session_id, res.turns, res.tool_calls, res.elapsed,
                len(seen_ids), len(res.answer))
    return res


# ══════════════════════════════════════════════════
# 可用性
# ══════════════════════════════════════════════════
async def available() -> tuple[bool, str]:
    """检查 agent 是否可用。返回 (可用, 原因)。"""
    try:
        key = await _cfg("agent_api_key")
        if not key:
            return False, "未配置 agent_api_key"
        from core import evidence
        if not evidence.available():
            return False, "证据库不可用"
        st = evidence.stats()
        if not st.get("ok"):
            return False, "证据库读取失败"
        return True, "ok"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"