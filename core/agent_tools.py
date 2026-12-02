#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 工具层 —— 把 evidence 层包装成 LLM 可调用的工具。

════ 设计 ════
四个工具，对应 evidence.py 的四个接口：
  search_evidence  → evidence.search
  read_evidence    → evidence.read
  follow_evidence  → evidence.follow
  inspect_evidence → evidence.inspect

════ 关键约束 ════
1. **工具返回给 LLM 的内容必须精简** —— 不能把 1500 字正文全塞进去，
   否则几轮就爆 context。搜索返回 preview，要全文得显式 read。
2. **错误不能抛给 LLM 当异常** —— 统一返回 {"ok": false, "error": "..."}，
   让模型知道发生了什么并调整策略。
3. **调用计数** —— 每个 session 记工具调用次数，超限就拒绝，
   防止模型陷入循环。
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

from core import evidence

logger = logging.getLogger("huimou.tools")


# ══════════════════════════════════════════════════
# 工具 schema（给 LLM 看的）
# ══════════════════════════════════════════════════
TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "search_evidence",
            "description": (
                "在《原神》资料库中按关键词搜索原文证据。"
                "返回证据 ID、标题、坐标（行号）和正文预览。"
                "**回答游戏内容前必须先调用这个工具**。"
                "query 传短关键词（如「钟离」「岩王帝君」），不要传整句问题。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "搜索关键词。短词，如角色名、地名、事件名。不要传整句。",
                    },
                    "world": {
                        "type": "string",
                        "description": "作品域：gi=原神（默认），hsr=崩铁",
                        "enum": ["gi", "hsr"],
                    },
                    "limit": {
                        "type": "integer",
                        "description": "返回条数，默认 6，最多 12",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_evidence",
            "description": (
                "读取某条证据的完整正文。"
                "如果 search 返回的 truncated=true，说明正文被截断了，"
                "需要用这个工具读全文。支持 offset 续读长档案。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "evidence_id": {
                        "type": "string",
                        "description": "证据 ID，形如 win:abc123...，从 search 结果里取",
                    },
                    "offset": {
                        "type": "integer",
                        "description": "从第几个字符开始读，默认 0。续读时填上次读到的位置",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "本次读多少字符，默认 1500，最多 6000",
                    },
                },
                "required": ["evidence_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "follow_evidence",
            "description": (
                "从一条证据出发，找到相关的其他证据。"
                "适合：想了解某个角色/事件的更多材料，或核实资料之间的矛盾。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "evidence_id": {
                        "type": "string",
                        "description": "起点证据 ID",
                    },
                    "relation": {
                        "type": "string",
                        "description": "关系类型过滤，如 wiki/lore/book/quest，留空表示不限",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "返回条数，默认 4",
                    },
                },
                "required": ["evidence_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_evidence",
            "description": (
                "核验证据的真实性，返回来源文件、行号、哈希。"
                "**写最终答案前必须调用一次**，确认引用的证据都真实存在。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "evidence_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "要核验的证据 ID 列表",
                    },
                },
                "required": ["evidence_ids"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browse_docs",
            "description": (
                "列出资料库里**有什么文档**。"
                "不确定该检索什么词、或想确认"
                "库里有没有某个主题时，先用它看目录。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "world": {"type": "string", "enum": ["gi", "hsr"],
                              "description": "gi=原神，hsr=崩铁"},
                    "kind": {"type": "string",
                             "description": "类目：character/quest/dialogue/book/"
                                            "wiki/lore/relic/weapon/document/achievement"},
                    "pattern": {"type": "string",
                                "description": "标题包含的字，留空列全部"},
                    "limit": {"type": "integer", "description": "默认 30，最多 80"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_doc",
            "description": (
                "按路径读**整篇**文档（跨切片连续读）。"
                "search_evidence 只给切片，想看全貌用这个。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "文档路径"},
                    "offset": {"type": "integer", "description": "字符偏移，默认 0"},
                    "limit": {"type": "integer", "description": "默认 4000，最多 12000"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_entity",
            "description": (
                "查一个专名在库里**出现在哪些文档**，"
                "用来消歧与发现关联材料。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "要查的专名"},
                    "world": {"type": "string", "enum": ["gi", "hsr"]},
                    "limit": {"type": "integer", "description": "默认 10，最多 30"},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "doc_stats",
            "description": (
                "资料库宏观画像：各类目、各来源多少篇，"
                "最新入库时间、多少切片还没证据窗口。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "world": {"type": "string", "enum": ["gi", "hsr"]},
                },
                "required": [],
            },
        },
    },
]


# ══════════════════════════════════════════════════
# 调用预算
# ══════════════════════════════════════════════════
@dataclass
class Budget:
    """单次问答的工具调用预算。"""
    max_calls: int = 12
    calls: int = 0
    per_tool: dict = field(default_factory=dict)

    def take(self, name: str) -> bool:
        if self.calls >= self.max_calls:
            return False
        self.calls += 1
        self.per_tool[name] = self.per_tool.get(name, 0) + 1
        return True

    def remaining(self) -> int:
        return max(0, self.max_calls - self.calls)


# ══════════════════════════════════════════════════
# 工具实现
# ══════════════════════════════════════════════════
# ═════════════════════════════════════════════════
# 新增工具（2026-11-24）—— 让 AI 自己看库里有什么
# ═════════════════════════════════════════════════
# 为什么要加：原来 AI **不知道库里有什么**。
# 6 万篇文档、12 种类目、2 个作品域，它只能猜关键词，
# 猜不中就反复换词。现在它可以先看目录再决定读哪篇。
def tool_browse_docs(args: dict) -> str:
    world = str(args.get("world") or "gi").strip() or "gi"
    kind = str(args.get("kind") or "").strip()
    pattern = str(args.get("pattern") or "").strip()
    try:
        limit = int(args.get("limit") or 30)
    except Exception:
        limit = 30
    limit = max(1, min(80, limit))

    rows = evidence.browse_docs(world=world, kind=kind, pattern=pattern, limit=limit)
    if not rows:
        return _ok(count=0, results=[],
                   hint="没有命中。可以去掉 pattern 先看目录，或换 world/kind。")
    return _ok(world=world, count=len(rows), results=rows,
               hint="要读哪篇就用 read_doc(path)。")


def tool_read_doc(args: dict) -> str:
    path = str(args.get("path") or "").strip()
    if not path:
        return _err("path 不能为空")
    try:
        offset = int(args.get("offset") or 0)
    except Exception:
        offset = 0
    try:
        limit = int(args.get("limit") or 4000)
    except Exception:
        limit = 4000
    limit = max(200, min(12000, limit))
    offset = max(0, offset)

    r = evidence.read_doc(path, offset=offset, limit=limit)
    if not r:
        return _err("没找到这篇文档：%s" % path[:60])
    return json.dumps(r, ensure_ascii=False)


def tool_find_entity(args: dict) -> str:
    name = str(args.get("name") or "").strip()
    if not name:
        return _err("name 不能为空")
    world = str(args.get("world") or "gi").strip() or "gi"
    try:
        limit = int(args.get("limit") or 10)
    except Exception:
        limit = 10
    limit = max(1, min(30, limit))

    rows = evidence.find_entity(name, world=world, limit=limit)
    if not rows:
        return _ok(name=name, count=0, results=[],
                   hint="实体表里没有这个名字，可能是别名。")
    return _ok(name=name, count=len(rows), results=rows)


def tool_doc_stats(args: dict) -> str:
    world = str(args.get("world") or "gi").strip() or "gi"
    st = evidence.doc_stats(world=world)
    if not st or not st.get("ok"):
        return _err("库统计失败")
    return _ok(**st)


def _ok(**kw) -> str:
    return json.dumps({"ok": True, **kw}, ensure_ascii=False)


def _err(msg: str) -> str:
    return json.dumps({"ok": False, "error": msg}, ensure_ascii=False)


def tool_search(args: dict) -> str:
    q = str(args.get("query") or "").strip()
    if not q:
        return _err("query 不能为空")
    if len(q) > 40:
        return _err(
            f"query 太长（{len(q)} 字）。请传短关键词，"
            "比如「钟离」而不是整句问题。"
        )

    world = str(args.get("world") or "gi").strip() or "gi"
    try:
        limit = int(args.get("limit") or 6)
    except Exception:
        limit = 6
    limit = max(1, min(12, limit))

    hits = evidence.search(q, world=world, limit=limit, text_limit=200)
    if not hits:
        return _ok(query=q, count=0, results=[],
                   hint="没有命中。试试换个说法、用全名、或去掉修饰词。")

    return _ok(
        query=q,
        count=len(hits),
        results=[e.brief(text_limit=200) for e in hits],
        hint="如需完整正文请用 read_evidence；如需更多相关材料用 follow_evidence。",
    )


def tool_read(args: dict) -> str:
    eid = str(args.get("evidence_id") or "").strip()
    if not eid:
        return _err("evidence_id 不能为空")
    try:
        offset = int(args.get("offset") or 0)
    except Exception:
        offset = 0
    try:
        limit = int(args.get("limit") or 1500)
    except Exception:
        limit = 1500

    r = evidence.read(eid, offset=offset, limit=limit)
    if not r:
        return _err(f"证据 {eid} 不存在。请检查 ID，或重新 search。")

    out = {
        "ok": True,
        "evidence_id": r.id,
        "text": r.text,
        "offset": r.offset,
        "returned": r.returned,
        "total": r.total,
        "has_more": r.has_more,
        **r.meta,
    }
    if r.has_more:
        out["hint"] = f"还有 {r.total - r.offset - r.returned} 字未读，用 offset={r.offset + r.returned} 续读。"
    return json.dumps(out, ensure_ascii=False)


def tool_follow(args: dict) -> str:
    eid = str(args.get("evidence_id") or "").strip()
    if not eid:
        return _err("evidence_id 不能为空")
    rel = str(args.get("relation") or "").strip()
    try:
        limit = int(args.get("limit") or 4)
    except Exception:
        limit = 4
    limit = max(1, min(8, limit))

    hits = evidence.follow(eid, relation=rel, limit=limit)
    if not hits:
        return _ok(count=0, results=[],
                   hint="这条证据没有关联材料。可以换个关键词重新 search。")
    return _ok(count=len(hits),
               results=[e.brief(text_limit=180) for e in hits])


def tool_inspect(args: dict) -> str:
    ids = args.get("evidence_ids")
    if isinstance(ids, str):
        ids = [ids]
    if not isinstance(ids, list) or not ids:
        return _err("evidence_ids 必须是非空数组")

    results = evidence.inspect([str(x) for x in ids[:32]])
    ok_n = sum(1 for r in results if r.get("status") == "ok")
    return _ok(
        checked=len(results),
        valid=ok_n,
        invalid=len(results) - ok_n,
        results=results,
        hint=("全部核验通过，可以引用。" if ok_n == len(results)
              else "有证据未通过核验，不要引用它们。"),
    )


# ══════════════════════════════════════════════════
# 分发
# ══════════════════════════════════════════════════
_DISPATCH = {
    "search_evidence": tool_search,
    "read_evidence": tool_read,
    "follow_evidence": tool_follow,
    "inspect_evidence": tool_inspect,
    # 2026-11-24 新增：让 AI 自己看库里有什么
    "browse_docs": tool_browse_docs,
    "read_doc": tool_read_doc,
    "find_entity": tool_find_entity,
    "doc_stats": tool_doc_stats,
}


def dispatch(name: str, args: dict, budget: Budget) -> str:
    """执行一次工具调用。任何异常都转成 JSON 错误返回，不抛给 LLM。"""
    fn = _DISPATCH.get(name)
    if not fn:
        return _err(f"未知工具 {name}。可用：{', '.join(_DISPATCH)}")

    if not budget.take(name):
        return _err(
            f"工具调用已达上限（{budget.max_calls} 次）。"
            "请基于已有证据直接作答，不要继续查询。"
        )

    try:
        return fn(args or {})
    except Exception as e:
        logger.warning("[tools] %s 执行失败：%s: %s", name, type(e).__name__, e)
        return _err(f"{name} 执行失败：{type(e).__name__}")