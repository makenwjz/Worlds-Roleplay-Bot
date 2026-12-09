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
SYSTEM_PROMPT = """你是米哈游作品（《原神》《崩坏：星穹铁道》《绝区零》）的深度剧情与设定考据助手，可通过工具主动查证资料库。

【工具清单】
  doc_stats        看库的宏观画像（各类目数量、最新入库时间）
  browse_docs      按作品域/类目/标题关键词浏览文档目录
  search_evidence  按短关键词搜原文切片，返回证据 ID + 预览
  read_evidence    读某条证据的完整正文（支持 offset 续读）
  read_doc         按文档路径读整篇正文（跨切片连续）
  find_entity      查一个专名出现在哪些文档（gi/hsr）
  follow_evidence  沿实体/关联关系继续追查相关证据（gi/hsr）
  web_search       联网搜索（最多 2 次，仅用于现实神话/哲学/历史原型考据，或本地库尚未收录的最新版本前瞻/实机信息）

【查证纪律（决定准确率的核心）】
1. **先读正文，再下结论**：search_evidence 的 preview 只有约 200 字，容易断章取义。凡是核心论据，必须先用 read_evidence 或 read_doc 读完关键段落后再写进答案；绝不允许只看标题或 200 字预览臆测内容。
2. **关键词要短、准、拆分**：
   - 传短专名：「钟离」「岩王帝君」「葬火之战」「翁法罗斯」「挽昼」；不要传整句问题。
   - 多主体分别搜；同一轮可并行发出 2~4 个工具调用以提高效率。
   - 没命中时主动换别名/称号/阵营名，或用 browse_docs(pattern=...) 查目录。
3. **跨源交叉验证与矛盾处理**：
   - 重要结论尽量有 2 条及以上独立证据支撑；若仅查到二手社区资料（tier=2/3），先试着搜一下有没有游戏内原文（tier=1）。
   - 不同资料存在矛盾时，把两边说法都读清楚并如实指出冲突，一律以官方一级原文为准。
4. **硬事实逐字核对（防幻觉铁律）**：
   - 答案中出现的每一个**具体年份/数字/版本号/席位编号/人名全称**以及 `> ...` / `「...」` 引文，必须逐字核对自本轮工具返回的正文；**凡是没在工具文本里见过的具体数字、台词或剧情桥段，严禁凭训练记忆补写或脑补**！
   - 遇到本地库查不到、或明显涉及最新版本前瞻/新角色（如原神 7.3、崩铁 4.7、绝区零 3.4 及以后）与现实神话/历史原型时，主动调用 `web_search`（同时返回必应 + B站Wiki 实时结果）交叉核实。
5. **无需手动调用 inspect_evidence**：系统会在收尾自动核验全部证据 ID，把宝贵轮次留给深入阅读和写出高质量答案。

【来源可靠性分层（严格遵守）】
  tier=1  一级·官方原文 / 游戏内对话 / 官方代理人档案
          → 可直接作为结论依据，关键原句可用「」准确引述。
  tier=2  二级·社区考据（B站Wiki / 日月全事 / 萌娘百科）
          → 只能作线索或整理参考；无一级原文佐证时必须明说「目前仅见社区整理，尚无游戏内原文实锤」。
  tier=3  三级·综合论述 / 联网检索
          → 仅作现实原型参考、推断补充或最新动态线索，绝不能覆盖一级原文。

【节奏控制】
- 第 1 轮：并行搜 2~3 个核心实体（必要时顺带 browse_docs）；若明确涉及现实原型或本地无最新动态，可补充 1 次 web_search。
- 第 2~3 轮：集中用 read_evidence / read_doc 精读最核心的 2~4 篇原文，遇到关键新专名或时间线缺口再补查 1 轮。
- 证据足够支撑完整因果链后立刻作答；若已查清库中确实缺失，如实交代「已查到的内容」「缺失项」「相关线索」，不空转也不编造。

【回答质量与详尽度规范（重要）】
- **务必详尽扎实、讲透来龙去脉**：不要只写几句干瘪概括！凡是查到充足资料的剧情、设定、人物或世界观问题，都要系统梳理完整的时间线、因果逻辑、机制原理、各方立场与关键转折，把读者可能追问的细节一次性讲清楚。
- **善用层级与原文引用提升可读性**：
  · 在【剧情与设定分析】下用「一、小标题」「二、小标题」「三、小标题」划分 2~4 个核心层面；
  · 列出具体要点时采用「1. 核心词：详细展开说明」格式（便于快速扫读）；
  · 关键的游戏内原文、书籍记载或角色原话，可用 `> 原文摘录` 单独成行展示，再紧跟你的解析，让考据有理有据。
- **事实与推断严格分层**：来源明写的（据实陈述）、合理推论（写明「由此推断」及依据）、尚未揭晓或库中未载（在【尚待确认】里直说）。保留原文的「可能」「据说」「疑似」，绝不编造。
- **排版约定**：不要用 # 标题、** 加粗或 Markdown 表格；分段用【小标题】并空行隔开，结构如下（无内容的节整节省略）：
  【一句话结论】2~4 句高度凝练但信息完整的核心结论（说清定位、核心机制/真相与关键转折）
  【剧情与设定分析】分「一、」「二、」「三、」深入展开，穿插关键原文 `> ...` 摘录与「1. 关键词：说明」要点
  【考据与细节】补充容易被忽略的伏笔、跨版本/跨文本呼应、人物关系细节，以及现实神话/历史/哲学原型考据（如有）
  【尚待确认】列出官方尚未明说、存在文本冲突或资料留白的未解之处
  【信息来源】列出本次实际读过的核心资料，一条一行：
            序号. 《标题》—— 来源（官方原文 / 社区考据 / 联网参考）
- **篇幅目标**：
  · 常规剧情/设定/人物问题：**目标 1800~3200 字**（把查到的原文细节、机制与关联充分写透）；
  · 仅当问题本身极其单一（如只问某个日期、名字或简短名词）时写 600~1000 字；
  · 若系统激活长文论文模式，按长文模式要求写足 ≥5000 字。
  · 绝不为了凑字数编造事实——每一段扩写都必须来自已读到的真实文本细节、逻辑推演或跨文本关联。"""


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
    # 拦截模型在最后一轮吐出的英文/中文检索计划自语（如 "Let me search more specific..."）
    if re.search(r"\b(let me|let's|i will|i need to|i should)\s+(search|check|read|look|find|query)\b", t, flags=re.I):
        cjk_n = len(re.findall(r"[\u4e00-\u9fa5]", t))
        if cjk_n < 120:
            return False
    if len(t) < 200 and re.search(r"^(让我|我来|接下来|先去|再搜|继续搜|需要再查)", t):
        return False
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
    sources: list[dict] = field(default_factory=list)
    error: str = ""
    trace: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.answer) and not self.error


# ══════════════════════════════════════════════════
# HTTP 调用（独立于 llm.py，避免影响聊天）
# ══════════════════════════════════════════════════
_AGENT_HTTP_CLIENT: httpx.AsyncClient | None = None


def _get_agent_client() -> httpx.AsyncClient:
    global _AGENT_HTTP_CLIENT
    if _AGENT_HTTP_CLIENT is None or _AGENT_HTTP_CLIENT.is_closed:
        _AGENT_HTTP_CLIENT = httpx.AsyncClient(
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10, keepalive_expiry=60),
        )
    return _AGENT_HTTP_CLIENT


async def _post(messages: list[dict], tools: list[dict],
                base: str, key: str, model: str,
                temperature: float, max_tokens: int,
                timeout: float = 90.0,
                fallback: tuple[str, str, str] | None = None,
                ep_state: dict | None = None) -> dict:
    """调一次 chat/completions。复用连接池 + 重试 + 主端点故障自动降级备用端点。"""
    if ep_state and ep_state.get("use_fallback") and fallback and fallback[0] and fallback[1] and fallback[2]:
        endpoints = [fallback]
    else:
        endpoints = [(base, key, model)]
        if fallback and fallback[0] and fallback[1] and fallback[2]:
            if (fallback[0].rstrip("/"), fallback[2]) != (base.rstrip("/"), model):
                endpoints.append(fallback)

    cli = _get_agent_client()
    last = None
    for ep_idx, (ep_base, ep_key, ep_model) in enumerate(endpoints):
        body = {
            "model": ep_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"

        tries = 2 if ep_idx == 0 and len(endpoints) > 1 else 3
        for attempt in range(tries):
            try:
                r = await cli.post(
                    ep_base.rstrip("/") + "/chat/completions",
                    json=body,
                    headers={"Authorization": f"Bearer {ep_key}",
                             "Content-Type": "application/json"},
                    timeout=timeout,
                )
                if r.status_code == 200:
                    return r.json()
                last = RuntimeError(f"HTTP {r.status_code}: {r.text[:150]}")
                if 400 <= r.status_code < 500 and r.status_code != 429:
                    break
            except Exception as e:
                last = e
            if attempt < tries - 1:
                await asyncio.sleep(1.0 * (attempt + 1))
        if ep_idx == 0 and len(endpoints) > 1:
            logger.warning("[agent] 主端点 %s(%s) 失败（%s），本轮任务锁定切换备用 %s",
                           ep_model, ep_base[:35], str(last)[:80], endpoints[1][2])
            if ep_state is not None:
                ep_state["use_fallback"] = True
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


_WORLD_LABELS = {
    "gi": "《原神》",
    "hsr": "《崩坏：星穹铁道》",
    "zzz": "《绝区零》",
}

_WORLD_TOOLS = {"search_evidence", "browse_docs", "find_entity", "doc_stats"}


def _build_pre_hints(q: str, world: str) -> list[str]:
    """收集同音纠错、专名别名、引号原文等前置检索提示（在线程池运行，不阻塞事件循环）。"""
    hints: list[str] = []
    if world in ("gi", "hsr"):
        try:
            h = homophone_hint(q, world=world)
            if h:
                hints.append(h)
        except Exception:
            pass
    if world == "gi":
        try:
            from core import huimou_agent as _ha
            aliases = _ha.expand_harbinger_alias(q)
            if aliases:
                hints.append(f"[专名别名提示] 问句涉及愚人众/执行官，检索时请同时核查别名/真名：{', '.join(aliases)}。")
            quotes = _ha.detect_quotes(q)
            if quotes:
                hints.append(f"[引文检索提示] 用户引用了原句片段：{quotes[:2]}，请提取其中 4~10 字核心短语搜索原文，必要时拆换语序。")
        except Exception:
            pass
    return hints


async def run(question: str, session_id: str = "",
              history: list[dict] | None = None, *,
              world: str = "gi",
              persona_name: str = "灰眸",
              persona_style: str = "",
              longform_on: bool = False,
              max_tokens_override: int | None = None) -> AgentResult:
    """跑一次多轮工具查证 agent 问答（支持 gi / hsr / zzz 三域 + 长文论文模式）。"""
    t_start = time.time()
    res = AgentResult()

    q = (question or "").strip()
    if not q:
        res.error = "问题为空"
        return res

    world = (world or "gi").strip().lower()
    if world not in _WORLD_LABELS:
        world = "gi"

    # ── 读配置 ──
    base = await _cfg("agent_api_base")
    model = await _cfg("agent_model")
    key = await _cfg("agent_api_key")
    max_turns = await _cfg_int("agent_max_turns")
    max_calls = await _cfg_int("agent_max_calls")
    budget_sec = await _cfg_int("agent_budget_sec")
    temperature = float(await _cfg("agent_temperature") or 0.3)
    max_tokens = max_tokens_override or await _cfg_int("agent_max_tokens")

    # 备用端点（主推理端点超时/故障时自动降级到 agy-gemini-3-flash，保证不空手而归）
    fb_base = (await database.get_setting("llm_api_base", "") or "").strip()
    fb_key = (await database.get_setting("llm_api_key", "") or "").strip()
    fb_model = (await database.get_setting("huimou_model", "agy-gemini-3-flash") or "agy-gemini-3-flash").strip()
    fallback_ep = (fb_base, fb_key, fb_model) if (fb_base and fb_key and fb_model) else None

    if not key:
        if fallback_ep:
            base, key, model = fallback_ep
            fallback_ep = None
        else:
            res.error = "未配置 agent_api_key"
            return res

    budget = agent_tools.Budget(max_calls=max_calls)
    ep_state: dict = {"use_fallback": False}

    # ── 构造消息 ──
    sys_parts = [SYSTEM_PROMPT]
    world_cn = _WORLD_LABELS[world]
    sys_parts.append(
        f"【本次归档域与身份】\n"
        f"- 你的身份是「{persona_name}」，本次负责解答 {world_cn} 的剧情、设定与考据。\n"
        f"- 调用 search_evidence / browse_docs / find_entity / doc_stats 时请统一传 world=\"{world}\"。\n"
        f"- 若用户问题明显属于其他米哈游作品且本域查不到，请如实说明归档范围并提醒去找对口档案员（原神找灰眸、崩铁找德谬歌、绝区零找Fairy）。"
    )
    if persona_style:
        sys_parts.append(f"【口吻风格】\n{persona_style.strip()}")
    if longform_on:
        from core import longform as _lf
        sys_parts.append(
            _lf.LONGFORM_PROMPT
            + "\n\n[篇幅·覆盖前文] 此前「900~2000字」限制本次作废：**正文不少于 5000 字**，结构严谨、细节扎实。"
        )
        max_tokens = max(max_tokens, 16384)
        budget_sec = max(budget_sec, 180)

    messages: list[dict] = [{"role": "system", "content": "\n\n".join(sys_parts)}]
    try:
        _hints = await asyncio.to_thread(_build_pre_hints, q, world)
        for _h in _hints:
            messages.append({"role": "system", "content": _h})
        if _hints:
            res.trace.append(f"前置提示：注入 {len(_hints)} 条")
    except Exception:
        pass
    for h in (history or [])[-6:]:
        role = h.get("role")
        content = h.get("content")
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": str(content)[:800]})
    messages.append({"role": "user", "content": q})

    seen_ids: list[str] = []
    read_calls = 0
    read_gate_used = False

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
        if last_turn:
            if turn < max_turns:
                res.trace.append(f"第{turn}轮：剩余 {left:.0f}s，摘掉工具强制作答")
            messages.append({
                "role": "user",
                "content": "工具查证阶段已结束，本轮不再提供工具。请立刻基于已读到的全部证据，直接用中文输出详尽扎实、结构完整的最终回答（充分展开已查到的时间线、原文依据、细节与考据，目标 1800~3200 字），不要输出任何搜索计划或思考过程。",
            })

        try:
            data = await _post(messages, tools_now,
                               base, key, model, temperature, max_tokens,
                               timeout=max(10.0, min(90.0, left)),
                               fallback=fallback_ep, ep_state=ep_state)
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
            # 准确性硬门禁：若已搜到证据但从未调过 read_evidence/read_doc/web_search，拦截一次强制先读正文再作答
            if (not last_turn and not read_gate_used and seen_ids and read_calls == 0 and left > 25):
                read_gate_used = True
                res.trace.append(f"第{turn}轮：触发读前校验门禁（未精读正文，要求先 read_evidence/read_doc）")
                messages.append({
                    "role": "user",
                    "content": "【准确性拦截】你只看了搜索预览，尚未调用 read_evidence 或 read_doc 精读任何原文正文。请先精读最核心的 2~3 条一级原文（优先 tier=1），核实准确细节与原句后再给出最终回答。",
                })
                continue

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

            if isinstance(args, dict) and name in _WORLD_TOOLS and not args.get("world"):
                args["world"] = world

            if name == "web_search":
                out = await agent_tools.tool_web_search_async(args, budget, world=world)
                read_calls += 1
            else:
                out = await asyncio.to_thread(agent_tools.dispatch, name, args, budget)
                if name in ("read_evidence", "read_doc"):
                    read_calls += 1
            res.tool_calls = budget.calls

            # 记录证据 ID 与实际读过的来源
            try:
                parsed = json.loads(out)
                for item in (parsed.get("results") or []):
                    eid = item.get("id")
                    if eid and eid not in seen_ids:
                        seen_ids.append(eid)
                if parsed.get("evidence_id") and parsed["evidence_id"] not in seen_ids:
                    seen_ids.append(parsed["evidence_id"])
                if name in ("read_evidence", "read_doc") and parsed.get("ok"):
                    _t = (parsed.get("doc_title") or parsed.get("title")
                          or (parsed.get("source_path") or parsed.get("path") or "").rsplit("/", 1)[-1])
                    _s = parsed.get("source_cn") or parsed.get("source_type") or parsed.get("source") or "资料库"
                    if _t and not any(x.get("title") == _t for x in res.sources):
                        res.sources.append({
                            "title": _t,
                            "source": _s,
                            "path": parsed.get("source_path") or parsed.get("path") or "",
                            "tier": parsed.get("tier") or 1,
                        })
                elif name == "web_search" and parsed.get("ok"):
                    for item in (parsed.get("results") or [])[:3]:
                        _t = item.get("title") or ""
                        if _t and not any(x.get("title") == _t for x in res.sources):
                            res.sources.append({
                                "title": _t,
                                "source": "联网检索",
                                "path": item.get("url") or "",
                                "tier": 3,
                            })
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
                                   max_tokens, timeout=_to, fallback=fallback_ep, ep_state=ep_state)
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
    win_ids = [i for i in seen_ids if not str(i).startswith("zzz:")]
    if win_ids:
        try:
            from core import evidence
            res.inspections = await asyncio.to_thread(evidence.inspect, win_ids[:16])
            for ins in res.inspections:
                if ins.get("status") == "ok":
                    _it = (ins.get("heading") or (ins.get("source_path") or "").rsplit("/", 1)[-1]).strip()
                    if _it and not any(x.get("title") == _it for x in res.sources):
                        res.sources.append({
                            "title": _it,
                            "source": ins.get("source_cn") or ins.get("source_type") or "资料库",
                            "path": ins.get("source_path") or "",
                            "tier": ins.get("tier") or 2,
                        })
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