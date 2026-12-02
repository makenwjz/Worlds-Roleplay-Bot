#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 SPA 里点导航，抓「分类页加载条目列表」的真实接口。

之前的教训：不要猜路径，要让页面自己走一遍，把 XHR 全记下来。
"""
from __future__ import annotations

import asyncio
import json
import re
import sys

from playwright.async_api import async_playwright

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


async def main() -> int:
    hits: list[dict] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, args=["--no-sandbox"])
        ctx = await browser.new_context(user_agent=UA, locale="zh-CN",
                                        viewport={"width": 1440, "height": 900})
        page = await ctx.new_page()

        async def on_response(resp):
            u = resp.url
            if "mihoyo" not in u and "hoyoverse" not in u:
                return
            if any(x in u for x in (".js", ".css", ".png", ".jpg", ".webp",
                                    ".svg", ".woff", "/upload", "/device-fp",
                                    "h5collector", "passport-api", "/bouleuterion",
                                    "sdk-static", "getFp", "h5log")):
                return
            ct = (resp.headers or {}).get("content-type", "")
            if "json" not in ct:
                return
            try:
                body = await resp.text()
            except Exception:
                return
            hits.append({"url": u, "len": len(body), "body": body})

        page.on("response", on_response)

        print("=== 打开首页 ===", flush=True)
        await page.goto("https://baike.mihoyo.com/zzz/wiki/",
                        wait_until="networkidle", timeout=60000)
        await page.wait_for_timeout(2500)

        # 找可点击的导航
        print("=== 页面上可点的链接 ===", flush=True)
        links = await page.evaluate("""() => {
            const out = [];
            document.querySelectorAll('a[href]').forEach(a => {
                const t = (a.innerText || '').trim();
                if (t && t.length < 20) out.push([t, a.getAttribute('href')]);
            });
            return out.slice(0, 40);
        }""")
        for t, h in links:
            print(f"  {t!r:20s} -> {h}", flush=True)

        # 尝试点击「游戏图鉴」
        print("\n=== 尝试点击「游戏图鉴」===", flush=True)
        hits.clear()
        for sel in ["text=游戏图鉴", "a:has-text('游戏图鉴')"]:
            try:
                el = page.locator(sel).first
                if await el.count() > 0:
                    await el.click(timeout=8000)
                    print(f"  点击成功: {sel}", flush=True)
                    break
            except Exception as e:
                print(f"  点击失败 {sel}: {type(e).__name__}", flush=True)
        await page.wait_for_timeout(4000)
        print(f"  当前 URL: {page.url}", flush=True)

        print(f"\n=== 捕获 {len(hits)} 个 JSON 请求 ===", flush=True)
        seen = set()
        for h in hits:
            k = h["url"].split("?")[0]
            if k in seen:
                continue
            seen.add(k)
            print(f"  [{h['len']:7d}B] {h['url'][:150]}", flush=True)
            if h["len"] > 300:
                print(f"        {h['body'][:260]}", flush=True)

        await page.screenshot(path="/opt/qq-roleplay-bot/data/_baike_shot.png",
                              full_page=False)
        print("\n截图已存", flush=True)
        await browser.close()

    with open("/opt/qq-roleplay-bot/data/_baike_traffic.json", "w", encoding="utf-8") as fh:
        json.dump(hits, fh, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))