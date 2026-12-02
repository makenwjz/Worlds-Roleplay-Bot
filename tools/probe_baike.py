#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探测 baike.mihoyo.com 绝区零站的结构（Playwright 渲染）。

目的：确认 SPA 渲染后能否拿到正文，以及导航结构（目录 → 条目）。
只探测不写库。
"""
from __future__ import annotations

import asyncio
import json
import re
import sys

from playwright.async_api import async_playwright

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
HOME = "https://baike.mihoyo.com/zzz/wiki/"


async def main() -> int:
    captured: list[dict] = []

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, args=["--no-sandbox"])
        ctx = await browser.new_context(user_agent=UA, locale="zh-CN")
        page = await ctx.new_page()

        # 记录所有 XHR/fetch 请求，找真实 API
        async def on_response(resp):
            url = resp.url
            ct = (resp.headers or {}).get("content-type", "")
            if "json" not in ct.lower():
                return
            if not re.search(r"(mihoyo|hoyoverse)\.com", url):
                return
            try:
                body = await resp.text()
            except Exception:
                return
            if len(body) > 60:
                captured.append({"url": url, "len": len(body), "preview": body[:300]})

        page.on("response", on_response)

        print("=== 1) 打开首页 ===", flush=True)
        try:
            await page.goto(HOME, wait_until="networkidle", timeout=60000)
        except Exception as e:
            print(f"  导航异常: {type(e).__name__}: {str(e)[:120]}", flush=True)
        await page.wait_for_timeout(3000)

        title = await page.title()
        print(f"  title={title!r}", flush=True)
        html = await page.content()
        print(f"  渲染后 HTML 长度: {len(html)}", flush=True)

        # 可见文本
        text = await page.evaluate("document.body.innerText")
        print(f"  可见文本长度: {len(text)}", flush=True)
        print(f"  前 400 字:\n{text[:400]!r}", flush=True)

        print("\n=== 2) 捕获到的 JSON 接口 ===", flush=True)
        seen = set()
        for c in captured:
            key = c["url"].split("?")[0]
            if key in seen:
                continue
            seen.add(key)
            print(f"  [{c['len']:6d}] {c['url'][:150]}", flush=True)
            print(f"         {c['preview'][:150]!r}", flush=True)

        print(f"\n  共 {len(seen)} 个唯一接口 / {len(captured)} 次响应", flush=True)

        print("\n=== 3) 尝试一个条目详情页 ===", flush=True)
        captured.clear()
        detail = "https://baike.mihoyo.com/zzz/wiki/content/1/detail?lang=zh-cn"
        try:
            await page.goto(detail, wait_until="networkidle", timeout=60000)
        except Exception as e:
            print(f"  导航异常: {type(e).__name__}", flush=True)
        await page.wait_for_timeout(3000)
        dtext = await page.evaluate("document.body.innerText")
        print(f"  详情页文本长度: {len(dtext)}", flush=True)
        print(f"  前 500 字:\n{dtext[:500]!r}", flush=True)

        for c in captured[:6]:
            print(f"  [{c['len']:6d}] {c['url'][:140]}", flush=True)

        await browser.close()

    out = "/opt/qq-roleplay-bot/data/_probe_baike.json"
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(captured, fh, ensure_ascii=False, indent=1)
    print(f"\n接口记录已存 {out}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))