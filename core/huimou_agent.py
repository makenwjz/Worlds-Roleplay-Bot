# -*- coding: utf-8 -*-
"""灰眸的考据溯源 agent —— 处理「这个设定是游戏原创，还是来自现实原型」这类问题。

════════ 为什么需要它 ════════
2026-10-25 群里连续出现这类提问：
  /灰眸 347是原神原创的，还是诺斯替主义里或欧洲神秘学里本来就有的？
  /灰眸 "三是表象、四是本征、以此相加得到的七，是超越垂直之径的数目"是原神原创的，还是…？
  /灰眸 少女被愚人众通缉
  /灰眸 撤回少女的通缉令

实测三个断层（答案其实就在库里）：
  ① **数字被按字面搜**：「347」→ 关键词 ['347','原神','神秘学']，
     命中「对话 34713」「Book347」等 talkId 噪音（全库 185 片含 347，65 片是 talkId）
     而用户说的「三四七」在库里连写成「三是表象，四是本征…」
  ② **引文被切碎**：带引号的长句没当检索词，lead_terms 抽出的是 '“三' 这种垃圾
  ③ **语序不同就搜不到**：用户引「超越垂直之径」，原文是「垂直超越之径」→ 0 条

而语料里其实有双份答案：
  · Book1178（游戏内原文）：「三是表象，四是本征，将二者交叠得到的七，即是垂直超越之径的数目」
  · 梗.md（社区考据）：「三四七」最早完整出自水仙十字结社任务的雷内文本…大量"三四七"巧合

════════ 这个模块做什么 ════════
A. **检索词智能扩展**（治 ①②③）
   - 引文检测：引号内的内容整段当检索对象，取核心片段
   - 数字歧义展开：347 → 三四七 / 三、四、七 / 三 四 七
   - 语序容错：长词不命中时滑窗切子片段再试
   - 数字噪音过滤：纯数字词命中 talkId 的降权
B. **意图分类**（治「答非所问」）
   - lore：纯剧情设定问题（现有流程）
   - origin：考据溯源问题（优先社区考据层 + 联网找现实原型）
   - both：两者都要
C. **多轨检索与分层证据**
   - 轨 A 游戏内原文（official-* 来源）
   - 轨 B 社区考据（wiki-* 来源）
   - 轨 C 联网（现实原型线索）
   证据按这三档分段标注，让人格能区分"据实"和"推测"。
"""
from __future__ import annotations

import logging
import re

from core import lore_v2, proto_corpus, websearch

logger = logging.getLogger("huimou.agent")

# ══════════════════════════════════════════════════
# A. 检索词智能扩展
# ══════════════════════════════════════════════════

# 引号对：中英文都覆盖
_QUOTE_PAIRS = [
    ('“', '”'), ('「', '」'), ('『', '』'), ('"', '"'), ('‘', '’'), ("'", "'"),
]

# 中文数字映射
_CN_DIGIT = {"0": "零", "1": "一", "2": "二", "3": "三", "4": "四",
             "5": "五", "6": "六", "7": "七", "8": "八", "9": "九"}

# ── 愚人众执行官代号 → 真名 ──
# 实测：「少女被愚人众通缉」里的「少女」指第三席哥伦比娅，
# 但按字面检索会命中「少女薇拉的忧郁」这种书，完全跑偏。
# 只在问句同时出现 愚人众/执行官/第X席 时启用，避免把日常用词也展开。
_HARBINGER_ALIAS = {
    "丑角": "皮耶罗",
    "队长": "卡皮塔诺",
    "博士": "多托雷",
    "少女": "哥伦比娅",
    "仆人": "阿蕾奇诺",
    "公子": "达达利亚",
    "木偶": "桑多涅",
    "女士": "罗莎琳",
    "富人": "潘塔罗涅",
    "公鸡": "普契涅拉",
    "散兵": "斯卡拉姆齐",
    "将军": "席诺拉",
    "达达利亚": "公子",
    "哥伦比娅": "少女",
    "阿蕾奇诺": "仆人",
}

# 触发别名展开的上下文词
_HARBINGER_CTX = ("愚人众", "执行官", "第十一席", "第十二席", "席位", "至冬")


def expand_harbinger_alias(question: str) -> list[str]:
    """问句提到愚人众执行官代号时，返回真名/代号的互相映射。

    例：「少女被愚人众通缉」→ ['哥伦比娅']
    """
    q = question or ""
    if not any(c in q for c in _HARBINGER_CTX):
        return []
    out: list[str] = []
    for alias, real in _HARBINGER_ALIAS.items():
        if alias in q:
            if real not in out:
                out.append(real)
            if alias not in out:
                out.append(alias)
    return out[:3]


# 纯数字词：这些词的检索命中多半是 talkId / Book 编号，需要噪音过滤
_NUM_RE = re.compile(r"^\d{1,6}$")


def detect_quotes(question: str) -> list[str]:
    """抽出问句里所有被引号包起来的内容。

    实测：用户问「"三是表象、四是本征…"是原神原创的」时，
    这段话就是**最主要的检索目标**，比任何关键词都重要。
    """
    out: list[str] = []
    q = question or ""
    for left, right in _QUOTE_PAIRS:
        start = 0
        while True:
            i = q.find(left, start)
            if i < 0:
                break
            j = q.find(right, i + 1)
            if j < 0:
                break
            seg = q[i + 1:j].strip()
            if len(seg) >= 4 and seg not in out:
                out.append(seg)
            start = j + 1
    return out


def number_variants(term: str) -> list[str]:
    """把纯数字串展开成中文读法。

    实测：用户写「347」，指的是「三、四、七」这个数字象征体系，
    而不是数字三百四十七。库里写成「三是表象，四是本征…」，
    只按 "347" 搜只会命中 talkId。
    """
    t = (term or "").strip()
    if not _NUM_RE.match(t):
        return [t]
    out = [t]
    cn = [_CN_DIGIT.get(ch, ch) for ch in t]
    joined = "".join(cn)
    if joined not in out:
        out.append(joined)
    sep_forms = [
        "、".join(cn),
        "，".join(cn),
        " ".join(cn),
    ]
    for s in sep_forms:
        if s not in out:
            out.append(s)
    return out


def _clean_punct(s: str) -> str:
    return re.sub(r"[，。！？、；：（）【】《》…—～\s　\"'“”‘’「」『』,?!.;:()\[\]<>]", "", s or "")


def slide_windows(term: str, size: int = 4) -> list[str]:
    """长词切滑窗，用于语序容错。

    实测：用户引「超越垂直之径」，原文是「垂直超越之径」，
    整词检索 0 条，但「垂直超越」「超越之径」都能命中。
    """
    t = _clean_punct(term)
    if len(t) <= size:
        return []
    out = []
    seen = set()
    for i in range(0, len(t) - size + 1):
        seg = t[i:i + size]
        if seg in seen:
            continue
        seen.add(seg)
        # 跳过全是功能字的窗口
        if all(ch in "的是了在和与也就都还又而但却把被让从对向为以于及" for ch in seg):
            continue
        out.append(seg)
    return out


def quote_terms(quoted: str) -> list[str]:
    """从一段引文里挑出最值得检索的片段。

    策略：
      · 先按标点切成子句（引文常是「三是表象、四是本征…」这种并列结构）
      · 每个子句取开头的 4~8 字（并列结构的信息量通常在前半）
      · 再补滑窗，兜住语序变化
    """
    q = _clean_punct(quoted)
    if not q:
        return []
    out: list[str] = []
    seen: set = set()

    def _add(x: str):
        if x and x not in seen and len(x) >= 3:
            seen.add(x)
            out.append(x)

    # ① 整段（≤ 12 字时整段最准）
    if 3 <= len(q) <= 12:
        _add(q)
    # ② 按标点切子句，取每句前 4~8 字
    chunks = [_clean_punct(x) for x in re.split(r"[，。！？、；：\s　]+", quoted or "") if x]
    for c in chunks:
        if len(c) < 3:
            continue
        _add(c[:8])
        if len(c) > 6:
            _add(c[:6])
    # ③ 滑窗兜底
    for w in slide_windows(q, 4)[:6]:
        _add(w)
    return out


def smart_terms(question: str, world: str = "gi", limit: int = 6,
                base_terms: list[str] | None = None) -> list[str]:
    """给一个问句，产出「值得拿去检索」的词表（按优先级排序）。

    优先级：
      ① 引文片段（用户用引号引起来的原文，是考据题最主要的检索目标）
      ② 数字展开（347 → 三四七 / 三、四、七）
      ③ base_terms（调用方传进来的 expand_keywords 结果 —— 那条链路
         已经处理了实体匹配、长词优先、碎片去重，比这里重新猜更准）
      ④ 实体名（仅当 base_terms 为空时兜底）

    ⚠️ 这里**不做滑窗**：实测把滑窗碎片混进主词表会把
    「少女被愚人众通缉」拆成 ['少女被愚','女被愚人','被愚人众']，
    全是噪音。滑窗只在 search_tracks 里「某个词检索不到」时兜底。
    """
    q = (question or "").strip()
    if not q:
        return []

    out: list[str] = []
    seen: set = set()

    def _add(x: str):
        x = (x or "").strip()
        if x and x not in seen and len(x) >= 2:
            seen.add(x)
            out.append(x)

    # ① 引文
    for quoted in detect_quotes(q):
        for t in quote_terms(quoted):
            _add(t)

    # ② 数字展开
    for m in re.finditer(r"\d{1,6}", q):
        for v in number_variants(m.group(0)):
            _add(v)

    # ③ 愚人众代号展开（少女 → 哥伦比娅）
    for t in expand_harbinger_alias(q):
        _add(t)

    # ④ base_terms（调用方给的、已经过实体匹配的词）
    for t in (base_terms or []):
        _add(str(t))

    # ④ 实体名兜底
    if not out:
        try:
            for t in lore_v2.match_entities(world, q, limit=3):
                _add(t)
        except Exception:
            pass

    return out[:limit]


# ── 追问判定 ──
# 这些词开头的问句多半承接上一句（「撤回少女的通缉令」承接「少女被愚人众通缉」）
_FOLLOW_PAT = re.compile(
    r"^(那|然后|还有|继续|后来|再|接着|所以|但是|不过|另外|"
    r"撤回|改成|换成|补充|补充一下|再问|问问|这个|那个|它|他|她)")

def is_followup(question: str) -> bool:
    """判断是不是承接上一句的追问。"""
    q = (question or "").strip()
    if not q:
        return False
    if len(q) <= 12:
        return True
    return bool(_FOLLOW_PAT.search(q))


def history_terms(history: list[dict], limit: int = 4) -> list[str]:
    """从对话历史里取出上一轮提问的关键词，供追问检索用。

    history 的形态是 [{"role": "user"/"assistant", "content": "..."}]。
    只取**最后一条 user 消息**，并用里面的实体名/专名当补充检索词。
    """
    if not history:
        return []
    last_user = ""
    for h in reversed(history):
        if str(h.get("role") or "") == "user":
            last_user = str(h.get("content") or "").strip()
            break
    if not last_user:
        return []
    out: list[str] = []
    try:
        for t in lore_v2.match_entities("gi", last_user, limit=3):
            if t not in out:
                out.append(t)
    except Exception:
        pass
    # 历史里的愚人众代号也带上
    for t in expand_harbinger_alias(last_user):
        if t not in out:
            out.append(t)
    return out[:limit]


# ══════════════════════════════════════════════════
# B. 意图分类
# ══════════════════════════════════════════════════

# 考据溯源类信号词
_ORIGIN_PAT = re.compile(
    r"(原创|原型|出自|来源|来源自|考据|词源|语源|借鉴|致敬|化用|取材|"
    r"现实中|现实里|是不是来自|本就是|本来就|还是.{0,12}本来|"
    r"神话|宗教|神秘学|诺斯替|卡巴拉|赫尔墨斯|俄耳甫斯|柏拉图|新柏拉图|"
    r"哲学|文献|典籍|典故|梗源|这个设定.{0,6}哪|有没有出处)")
# 剧情设定类信号词
_LORE_PAT = re.compile(
    r"(剧情|任务|第[一二三四五六七八九十\d]+章|第[一二三四五六七八九十\d]+幕|"
    r"发生了什么|怎么回事|是谁|干什么|为什么|怎么|后续|结局|"
    r"在哪|哪里|什么时候|出场|台词|语音)")
# 提问专名/术语的信号（问「是什么」通常要设定解释）
_DEFINE_PAT = re.compile(r"(是什么|什么意思|指什么|定义|介绍|讲讲|说说)")


def classify_intent(question: str) -> str:
    """判断问题类型：lore / origin / both / define。

    · origin：考据溯源（是原创还是来自现实）
    · lore  ：剧情设定（发生了什么、是谁）
    · define：术语解释（XXX 是什么）
    · both  ：两者兼有
    """
    q = question or ""
    origin = bool(_ORIGIN_PAT.search(q))
    lore = bool(_LORE_PAT.search(q))
    define = bool(_DEFINE_PAT.search(q))

    if origin and (lore or define):
        return "both"
    if origin:
        return "origin"
    if define:
        return "define"
    if lore:
        return "lore"
    return "lore"      # 默认按设定查询处理


def origin_concepts(question: str) -> list[str]:
    """从考据问题里抽出「要查现实原型的概念」。

    例：'347是原神原创的，还是诺斯替主义里或欧洲神秘学里本来就有的？'
        → ['三四七', '诺斯替主义', '欧洲神秘学']
    """
    q = question or ""
    out: list[str] = []

    # 数字体系（用户的 347 = 三、四、七）
    for m in re.finditer(r"\d{2,6}", q):
        cn = "".join(_CN_DIGIT.get(ch, ch) for ch in m.group(0))
        if cn and cn not in out:
            out.append(cn)

    # 现实侧概念词：常见的神秘学/宗教/哲学流派后缀
    # 剥掉粘连在前面的连词/介词（实测会抽出「还是诺斯替主义」）
    _LEAD = ("还是", "或者", "或是", "是否", "是不是", "来自", "出自", "属于",
             "和", "与", "及", "以及", "而", "但", "就", "也", "都", "是", "在")
    for m in re.finditer(
            r"[\u4e00-\u9fa5]{2,8}?(主义|神学|神话|宗教|哲学|学派|体系|文献|典籍)", q):
        w = m.group(0)
        changed = True
        while changed:
            changed = False
            for p in _LEAD:
                if w.startswith(p) and len(w) > len(p) + 1:
                    w = w[len(p):]
                    changed = True
                    break
        if w and w not in out:
            out.append(w)

    # 引文 → 概念（用于查原型）
    for quoted in detect_quotes(q):
        core = _clean_punct(quoted)
        if core and len(core) <= 16 and core not in out:
            out.append(core)

    return out[:4]


def web_queries(question: str, keywords: list[str], intent: str) -> list[str]:
    """为联网搜索生成 query。

    实测问题：原来用 " ".join(keywords[:2])，在考据问题上会拼出
      '原神 "三' 这种废查询。
    现在按意图生成：
      · origin：概念名 + 神话/考据，以及概念名本身
      · lore/define：作品名 + 关键词
    """
    out: list[str] = []

    def _add(x: str):
        x = (x or "").strip()
        if x and x not in out:
            out.append(x)

    if intent in ("origin", "both"):
        for c in origin_concepts(question):
            _add(c)
            _add(c + " 神话 原型")
        for k in keywords[:2]:
            _add(k + " 原型 出处")

    if intent in ("lore", "define", "both"):
        for k in keywords[:2]:
            _add("原神 " + k)

    return out[:3]


# ══════════════════════════════════════════════════
# C. 多轨检索
# ══════════════════════════════════════════════════

# 来源分层：这些 source 前缀算「游戏内原文」
_OFFICIAL_PREFIX = ("official-",)
# 这些算「社区考据」
_WIKI_PREFIX = ("wiki-",)


def _tier(doc: dict) -> str:
    src = str(doc.get("source") or "")
    if any(src.startswith(p) for p in _OFFICIAL_PREFIX):
        return "official"
    if any(src.startswith(p) for p in _WIKI_PREFIX):
        return "wiki"
    return "other"


def _is_number_noise(doc: dict, term: str) -> bool:
    """纯数字词命中的 talkId / Book 编号不算有效命中。"""
    if not _NUM_RE.match(term or ""):
        return False
    text = str(doc.get("content") or "")
    head = text[:200]
    return ("talkId" in head) or ("Book" + term in head) or ("对话 " + term in head[:40])


async def search_tracks(question: str, world: str = "gi",
                        max_per_term: int = 3,
                        want_web: bool = True,
                        base_terms: list[str] | None = None,
                        history: list[dict] | None = None) -> dict:
    """多轨检索。返回 {intent, terms, official, wiki, web, web_queries}。

    · official：游戏内原文（official-* 来源）
    · wiki    ：社区考据（wiki-* 来源）
    · web     ：联网得到的现实侧线索
    """
    intent = classify_intent(question)
    terms = smart_terms(question, world, limit=6, base_terms=base_terms)

    # 追问：把上一轮的主体词补进来（「撤回少女的通缉令」要靠上一句知道少女是谁）
    if is_followup(question) and history:
        extra = history_terms(history)
        if extra:
            merged = list(terms)
            for t in extra:
                if t not in merged and not any(t in m for m in merged):
                    merged.append(t)
            terms = merged[:8]
            logger.info("[灰眸/agent] 追问补词：%s", extra)

    official: list[dict] = []
    wiki: list[dict] = []
    seen_ids: set = set()

    def _take(docs, term):
        for d in docs:
            if _is_number_noise(d, term):
                continue
            key = str(d.get("path") or d.get("id") or "")
            if key in seen_ids:
                continue
            seen_ids.add(key)
            t = _tier(d)
            if t == "official":
                official.append(d)
            elif t == "wiki":
                wiki.append(d)
            else:
                # 其它来源按「有官方字段就算原文」处理
                (official if d.get("official") else wiki).append(d)

    for term in terms:
        # 原词
        try:
            docs = lore_v2.search(world, term, limit=max_per_term)
        except Exception:
            docs = []
        _take(docs, term)

        # 数字词没结果时，试中文读法
        if not docs and _NUM_RE.match(term):
            for v in number_variants(term)[1:]:
                try:
                    docs2 = lore_v2.search(world, v, limit=max_per_term)
                except Exception:
                    docs2 = []
                if docs2:
                    _take(docs2, v)
                    break

        # 长词没结果时，滑窗兜底（语序容错）
        if not docs and len(_clean_punct(term)) >= 5:
            for w in slide_windows(term, 4)[:5]:
                try:
                    docs2 = lore_v2.search(world, w, limit=2)
                except Exception:
                    docs2 = []
                if docs2:
                    _take(docs2, w)
                    break

    # ── C 轨：现实原型库（本地）──
    proto_docs: list[dict] = []
    try:
        if proto_corpus.available():
            seen_p: set = set()
            for term in terms[:5]:
                for d in proto_corpus.search(term, limit=2):
                    key = str(d.get("path") or "")
                    if key and key not in seen_p:
                        seen_p.add(key)
                        proto_docs.append(d)
                        if len(proto_docs) >= 4:
                            break
                if len(proto_docs) >= 4:
                    break
    except Exception as e:
        logger.debug("[灰眸/agent] 原型库检索失败（忽略）：%s", e)

    # ── D 轨：联网（只在本地原型库没命中时用，省配额也更稳）──
    web_items: list[dict] = []
    queries = web_queries(question, terms, intent)
    if want_web and queries and not proto_docs:
        for qy in queries[:2]:
            try:
                items = await websearch.search(qy, limit=4)
            except Exception:
                items = []
            if items:
                web_items.extend(items)
                break        # 一次够用，省配额

    # ★ 按「命中词数」重排：命中越多词越相关
    #   实测追问场景下，「通缉令/撤回」这种泛词会带出一堆对话记录，
    #   把真正命中「哥伦比娅+少女+愚人众」的档案挤出 top-N。
    def _rescore(docs: list[dict]) -> list[dict]:
        def _key(d):
            text = str(d.get("content") or "")
            hits = sum(1 for t in terms if t and t in text)
            # 命中了 longest term（通常是主实体）额外加分
            main_hit = 0
            if terms:
                longest = max(terms, key=len)
                main_hit = 1 if longest and longest in text else 0
            is_off = 1 if _tier(d) == "official" else 0
            return (-hits, -main_hit, -is_off, -len(text))
        return sorted(docs, key=_key)

    official = _rescore(official)[:8]
    wiki = _rescore(wiki)[:6]

    logger.info("[灰眸/agent] intent=%s 词=%s → 原文%d 考据%d 原型%d 联网%d",
                intent, terms[:4], len(official), len(wiki),
                len(proto_docs), len(web_items))

    return {
        "intent": intent,
        "terms": terms,
        "official": official,
        "wiki": wiki,
        "proto": proto_docs,
        "web": web_items,
        "web_queries": queries,
    }


def assemble_evidence(bundle: dict, budget_total: int = 9000) -> str:
    """把三轨结果拼成分层证据，明确标出可信度层次。

    为什么分层：人格要求区分〔原文〕〔二手〕〔推测〕，
    但原来的证据是一锅粥，模型只能猜哪条是哪档。
    """
    official = bundle.get("official") or []
    wiki = bundle.get("wiki") or []
    web = bundle.get("web") or []
    intent = bundle.get("intent") or "lore"

    parts: list[str] = []

    def _fmt(docs, title, note):
        if not docs:
            return
        body = []
        used = 0
        for d in docs:
            c = str(d.get("content") or "").strip()
            if not c:
                continue
            if used + len(c) > budget_total // 2 and body:
                break
            used += len(c)
            name = str(d.get("file") or d.get("title") or d.get("path") or "未命名")
            kind = str(d.get("kind") or "")
            body.append("《%s》%s\n%s" % (name, ("（" + kind + "）") if kind else "", c))
        if body:
            parts.append("[%s]\n%s\n%s" % (title, note, "\n\n".join(body)))

    _fmt(official, "一、游戏内原文 / 官方数据",
         "以下来自游戏内文本或官方数据，可直接作为〔原文〕采信。")
    _fmt(wiki, "二、社区考据（二手）",
         "以下来自社区 wiki / 考据整理，只能作为〔二手〕参考，与原文冲突时以原文为准。")

    # C 轨：现实原型（本地库，带确定度）
    proto = bundle.get("proto") or []
    if proto:
        _CERT_CN = {"certain": "学界共识", "debatable": "有争议/流行说法",
                    "speculation": "推测"}
        lines = ["[三、现实原型资料（本地原型库）]",
                 "以下是现实世界的宗教/神话/历史/文化背景，**不是游戏内设定**。",
                 "每条标注了确定度：「学界共识」可作事实陈述；"
                 "「有争议」需写「一种说法是」；「推测」必须明说是推测。", ""]
        used = 0
        for d in proto:
            c = str(d.get("content") or "").strip()
            if not c:
                continue
            if used + len(c) > budget_total // 2 and used > 0:
                break
            used += len(c)
            cert = _CERT_CN.get(str(d.get("certainty") or ""), "推测")
            refs = str(d.get("game_refs") or "").strip()
            lines.append("《%s》（%s · %s）" % (
                d.get("name") or "", d.get("domain") or "", cert))
            if refs:
                lines.append("  与游戏的关系：%s" % refs)
            if d.get("era"):
                lines.append("  时代/地域：%s" % d["era"])
            lines.append(c)
            lines.append("")
        parts.append("\n".join(lines))

    if web:
        web_txt = websearch.format_for_evidence(web, " / ".join(bundle.get("web_queries") or []))
        if web_txt:
            parts.append("[四、现实侧线索（联网，仅作原型对照）]\n" + web_txt)

    if intent in ("origin", "both"):
        parts.append(
            "[提问类型提示]\n"
            "本次是**考据溯源**问题（问的是「游戏原创 / 还是来自现实原型」）。"
            "回答时必须把三件事分开写：\n"
            "  1) 游戏里实际怎么写的 —— 只用上面的〔一〕，标〔原文〕\n"
            "  2) 社区考据怎么认为 —— 只能用〔二〕，标〔二手〕\n"
            "  3) 现实原型里有没有对应概念 —— 优先用〔三〕的本地原型库"
            "（按标注的确定度措辞：学界共识可直述、有争议写「一种说法」、推测必须明说），"
            "〔四〕的联网线索只能当补充；两者都要标〔推测〕并说明「这不是官方设定」\n"
            "如果某一档没有资料，就如实写「这一层没有查到」，不要拿别的档去填。")

    return "\n\n".join(parts)
