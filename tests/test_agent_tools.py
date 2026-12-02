#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""证据层 + 工具层单测。

不依赖 LLM，只验证数据通路正确。
"""
import json
import os
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
os.chdir("/opt/qq-roleplay-bot")

from core import evidence, agent_tools


PASS = FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        print(f"  ✗ {name}  {detail}")


print("=" * 60)
print("证据层单测")
print("=" * 60)

# ── stats ──
st = evidence.stats()
check("stats 可用", st.get("ok") is True, str(st))
check("有 gi 世界", "gi" in (st.get("worlds") or []), str(st.get("worlds")))

# ── search ──
h2 = evidence.search("钟离", world="gi", limit=3)
check("2 字词能搜到（trigram 兜底）", len(h2) > 0, f"got {len(h2)}")
h4 = evidence.search("摩拉克斯", world="gi", limit=3)
check("4 字词能搜到（FTS）", len(h4) > 0, f"got {len(h4)}")
check("搜索结果带坐标", bool(h2 and h2[0].line_range[1] > 0),
      str(h2[0].line_range if h2 else None))
check("搜索结果带 sha256", bool(h2 and h2[0].sha256), str(h2[0].sha256 if h2 else None))
check("空查询返回空", evidence.search("", world="gi") == [])
check("不存在的词返回空", evidence.search("zzzz不存在xyz", world="gi") == [])

# ── read ──
if h2:
    eid = h2[0].id
    r = evidence.read(eid, offset=0, limit=100)
    check("read 能读到", r is not None and r.returned > 0)
    check("read 返回 total", r.total > 0 if r else False)
    if r and r.total > 100:
        r2 = evidence.read(eid, offset=100, limit=100)
        check("read 续读 offset 生效", r2.offset == 100 if r2 else False)
    check("read 不存在的 ID 返回 None", evidence.read("win:deadbeef") is None)
    check("read 非法 ID 返回 None", evidence.read("") is None)

# ── follow ──
hf = evidence.search("派蒙", world="gi", limit=1)
if hf:
    rel = evidence.follow(hf[0].id, limit=3)
    check("follow 能返回结果", len(rel) > 0, f"got {len(rel)}")
else:
    check("follow 能返回结果", False, "前置搜索失败")

# ── inspect ──
if h2:
    ins = evidence.inspect([h2[0].id, "win:deadbeefdeadbeef"])
    check("inspect 有效 ID 通过", ins[0].get("status") == "ok")
    check("inspect 无效 ID 报 not_found",
          ins[1].get("status") == "not_found", str(ins[1]))
    check("inspect 返回坐标", ins[0].get("line_range") is not None)

# ── find_entity ──
ents = evidence.find_entity("钟离", "gi")
check("find_entity 能消歧", len(ents) > 0, f"got {len(ents)}")


print()
print("=" * 60)
print("工具层单测")
print("=" * 60)

budget = agent_tools.Budget(max_calls=20)

# ── search 工具 ──
r = json.loads(agent_tools.dispatch("search_evidence", {"query": "钟离"}, budget))
check("search_evidence 成功", r.get("ok") is True)
check("search_evidence 返回结果", r.get("count", 0) > 0)
check("search_evidence 带 preview", bool(r["results"][0].get("text_preview")))

r2 = json.loads(agent_tools.dispatch("search_evidence", {"query": ""}, budget))
check("空 query 返回错误", r2.get("ok") is False)

r3 = json.loads(agent_tools.dispatch("search_evidence", {"query": "x" * 50}, budget))
check("超长 query 被拒", r3.get("ok") is False)

# ── read 工具 ──
if r.get("count", 0) > 0:
    eid = r["results"][0]["id"]
    rr = json.loads(agent_tools.dispatch("read_evidence", {"evidence_id": eid}, budget))
    check("read_evidence 成功", rr.get("ok") is True)
    check("read_evidence 返回正文", bool(rr.get("text")))

    rr2 = json.loads(agent_tools.dispatch(
        "read_evidence", {"evidence_id": "win:nonexistent"}, budget))
    check("read 不存在的 ID 返回错误", rr2.get("ok") is False)

# ── inspect 工具 ──
if r.get("count", 0) > 0:
    ids = [x["id"] for x in r["results"][:2]]
    ri = json.loads(agent_tools.dispatch(
        "inspect_evidence", {"evidence_ids": ids}, budget))
    check("inspect_evidence 成功", ri.get("ok") is True)
    check("inspect_evidence 全部有效", ri.get("invalid") == 0, str(ri.get("invalid")))

# ── 未知工具 ──
ru = json.loads(agent_tools.dispatch("no_such_tool", {}, budget))
check("未知工具返回错误", ru.get("ok") is False)

# ── 预算 ──
b2 = agent_tools.Budget(max_calls=2)
agent_tools.dispatch("search_evidence", {"query": "钟离"}, b2)
agent_tools.dispatch("search_evidence", {"query": "派蒙"}, b2)
r5 = json.loads(agent_tools.dispatch("search_evidence", {"query": "归终"}, b2))
check("超预算被拒", r5.get("ok") is False, str(r5.get("error"))[:50])


print()
print("=" * 60)
print(f"结果：{PASS} 通过 / {FAIL} 失败")
print("=" * 60)
sys.exit(0 if FAIL == 0 else 1)