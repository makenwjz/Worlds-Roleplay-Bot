# -*- coding: utf-8 -*-
"""语料抓取器的回归测试 —— 重点是「截断续读」那个真 bug。

背景：站点每次读取上限 30000 字符，超了会返回
    truncated=True / nextOffset=872 / truncationNotice='…请从 offset: 872 开始'
第一版无视这个机制、固定读 4×400 行，导致大文档被**静默截断**
（至冬.md 只存了 1600 行 / 56652 字符，实际 2251 行 / 93170 字符，少了 39%）。
这组测试用桩模拟站点的分片响应，把正确行为钉住。
"""
import asyncio
import os
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
sys.path.insert(0, "/opt/qq-roleplay-bot/tools")

import fetch_via_mcp as F  # noqa: E402

PASS = FAIL = 0


def ok(cond, msg, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✓ %s" % msg)
    else:
        FAIL += 1
        print("  ✗ %s   → %s" % (msg, extra))


ITEM = {"path": "bwiki/x/大文档.md", "hash": "doc_x", "type": "Bwiki", "category": "x"}


def make_reader(parts, *, truncate_until_last=True):
    """模拟站点：每次返回一段，并给出 nextOffset；最后一段 truncated=False。"""
    calls = []

    async def _read(client, path_hash, offset, limit):
        calls.append((offset, limit))
        idx = next((i for i, p in enumerate(parts) if p["offset"] == offset), None)
        if idx is None:
            return None
        p = parts[idx]
        last = idx == len(parts) - 1
        return {
            "content": p["text"],
            "totalLines": sum(x["lines"] for x in parts),
            "lineRange": "%d-%d" % (offset, offset + p["lines"] - 1),
            "truncated": (not last) if truncate_until_last else p.get("truncated", False),
            "nextOffset": parts[idx + 1]["offset"] if not last else None,
            "remainingCharacters": 0 if last else 999,
        }

    return _read, calls


async def main():
    print("══ 1. 三段式分片：必须全部读完并正确拼接 ══")
    parts = [
        {"offset": 1, "lines": 800, "text": "第一段" * 100},
        {"offset": 872, "lines": 700, "text": "第二段" * 100},
        {"offset": 1600, "lines": 651, "text": "第三段" * 100},
    ]
    reader, calls = make_reader(parts)
    real = F.mcp_read
    F.mcp_read = reader
    try:
        text, total, complete = await F.fetch_doc(None, ITEM, 8, 3000)
    finally:
        F.mcp_read = real
    ok(complete is True, "读全标记为 True")
    ok(len(calls) == 3, "共读了 3 次（跟着 nextOffset 走）", calls)
    ok([c[0] for c in calls] == [1, 872, 1600], "续读偏移量正是站点给的 nextOffset", [c[0] for c in calls])
    ok("第一段" in text and "第二段" in text and "第三段" in text, "三段内容都在")
    ok(total == 2151, "总行数取到", total)

    print()
    print("══ 2. 第一次就 truncated=False → 只读一次 ══")
    parts1 = [{"offset": 1, "lines": 10, "text": "很短的一篇" * 20}]
    reader1, calls1 = make_reader(parts1)
    F.mcp_read = reader1
    try:
        text1, total1, complete1 = await F.fetch_doc(None, ITEM, 8, 3000)
    finally:
        F.mcp_read = real
    ok(len(calls1) == 1 and complete1, "一次读完", calls1)
    ok(text1.startswith("很短的一篇"), "内容正确")

    print()
    print("══ 3. 超过 max_parts → 标记为「未读全」，不许假装完整 ══")
    many = [{"offset": 1 + i * 500, "lines": 500, "text": "段%d" % i * 50} for i in range(10)]
    reader2, calls2 = make_reader(many)
    F.mcp_read = reader2
    try:
        text2, total2, complete2 = await F.fetch_doc(None, ITEM, 3, 3000)
    finally:
        F.mcp_read = real
    ok(len(calls2) == 3, "最多读 max_parts 次", len(calls2))
    ok(complete2 is False, "没读完时 complete=False（能识别出来，不假装完整）")
    ok(len(text2) > 0, "已读到的部分仍然保留")

    print()
    print("══ 4. nextOffset 不前进 → 必须跳出，不能死循环 ══")
    async def stuck(client, path_hash, offset, limit):
        return {"content": "卡住", "totalLines": 999, "lineRange": "1-1",
                "truncated": True, "nextOffset": offset}   # 原地不动

    F.mcp_read = stuck
    try:
        text3, total3, complete3 = await F.fetch_doc(None, ITEM, 5, 3000)
    finally:
        F.mcp_read = real
    ok(complete3 is False, "识别为未读全")
    ok(text3 == "卡住", "没有死循环，正常返回", text3)

    print()
    print("══ 5. 读取失败 → 返回 None，不写入垃圾 ══")
    async def broken(client, path_hash, offset, limit):
        return None

    F.mcp_read = broken
    try:
        text4, _, complete4 = await F.fetch_doc(None, ITEM, 3, 3000)
    finally:
        F.mcp_read = real
    ok(text4 is None and complete4 is False, "失败时返回 (None, 0, False)")

    print()
    print("══ 6. 限流必须抛出，不能被当成正常响应 ══")
    import httpx

    class FakeResp:
        status_code = 200
        text = '{"content":"你的操作过快，请喝杯茶再继续吧。","banned":true}'

        def json(self):
            raise ValueError("不该走到这里")

    class FakeClient:
        async def post(self, *a, **kw):
            return FakeResp()

    try:
        await F.mcp_read(FakeClient(), "doc_x", 1, 100)
        ok(False, "限流应抛 Blocked", "没有抛")
    except F.Blocked:
        ok(True, "限流正确抛出 Blocked（不会被当正文存下来）")
    except Exception as e:
        ok(False, "抛了别的异常", type(e).__name__)


asyncio.run(main())

print()
print("═" * 52)
print("结果：%d 通过 / %d 失败" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
