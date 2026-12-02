#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""不再猜接口，直接抓真实流量。

方法：用 Playwright 打开「游戏图鉴 > 代理人」分类页和一个具体词条页，
记录页面自己发出的**全部**请求（不限 content-type），从中找出
「条目列表」和「条目正文」的真实接口。
"""
from __future__ import annotations

import asyncio
import json
import re
import sys

from playwright.async_api import async_playwright

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
BASE = "https://baike.mihoyo.com/zzz/wiki"

# 从目录树抓到的节点 id：43=游戏图鉴>代理人，65=敌人，89=阵营
TARGETS = [
    ("分类页-代理人", f"{BASE}/content/category?id=43"),
    ("分类页-敌人", f"{BASE}/content/category?id=65"),
    ("词条页-1", f"{BASE}/content/1/detail?lang=zh-cn"),
]


async def probe(pw, label: str, url: str) -> None:
    browser = await pw.chromium.launch(headless=True, args=["--no-sandbox"])
    ctx = await browser.new_context(user_agent=UA, locale="zh-CN")
    page = await ctx.new_page()

    hits: list[tuple[str, str, int, str]] = []

    async def on_response(resp):
        u = resp.url
        if not re.search(r"(mihoyo|hoyoverse)\.com", u):
            return
        try:
            body = await resp.text()
        except Exception:
            return
        ct = (resp.headers or {}).get("content-type", "")
        # 只要不是静态资源就记
        if any(x in u for x in (".js", ".css", ".png", ".jpg", ".webp", ".svg", ".woff")):
            return
        hits.append((u, ct.split(";")[0], len(body), body[:400]))

    page.on("response", on_response)

    print(f"\n{'='*70}\n{label}\n  {url}\n{'='*70}", flush=True)
    try:
        await page.goto(url, wait_until="networkidle", timeout=60000)
    except Exception as e:
        print(f"  导航异常: {type(e).__name__}: {str(e)[:100]}", flush=True)
    await page.wait_for_timeout(4000)

    try:
        text = await page.evaluate("document.body.innerText")
    except Exception:
        text = ""
    print(f"  可见文本 {len(text)} 字", flush=True)
    print(f"  前 300 字: {text[:300]!r}", flush=True)

    print(f"\n  --- 捕获 {len(hits)} 个请求 ---", flush=True)
    seen = set()
    for u, ct, ln, prev in hits:
        key = u.split("?")[0]
        if key in seen:
            continue
        seen.add(key)
        print(f"  [{ct or '?'}] {ln}B  {u[:160]}", flush=True)
        if "json" in ct and ln > 200:
            print(f"       {prev[:250]}", flush=True)

    await browser.close()


async def main() -> int:
    async with async_playwright() as pw:
        for label, url in TARGETS:
            try:
                await probe(pw, label, url)
            except Exception as e:
                print(f"\n{label} 失败: {type(e).__name__}: {e}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))