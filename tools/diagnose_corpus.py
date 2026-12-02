# -*- coding: utf-8 -*-
"""查清污染范围：有多少篇存的是限流提示而不是原文；现在是否还在被封。"""
import json
import sqlite3
import time

import httpx

DB = "/opt/qq-roleplay-bot/data/gi_corpus/gi_corpus.db"
con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
con.row_factory = sqlite3.Row

print("══ 1. 内容污染统计 ══")
tot = con.execute("select count(*) from docs where status='ok'").fetchone()[0]
bad = con.execute("""select count(*) from docs where status='ok'
                     and (content like '{"content":%' or content like '%喝杯茶%'
                          or content like '%banned%')""").fetchone()[0]
print("   成功入库 %s 篇，其中疑似限流响应的 %s 篇（%.1f%%）" % (
    format(tot, ","), format(bad, ","), 100.0 * bad / max(1, tot)))

print("\n══ 2. 抽样看看真实内容长什么样 ══")
for r in con.execute("""select path, content from docs where status='ok'
                        and content not like '{"content":%' limit 3"""):
    print("   %s" % r["path"][:60])
    print("      %s" % (r["content"] or "")[:110].replace("\n", " "))
print("   （以上若为空 = 全部都是限流响应）")

print("\n══ 3. 现在还在被封吗（单发一个请求看返回）══")
url = "https://agent.zlb.ink/api/gi/doc/raw"
try:
    with httpx.Client(timeout=30, headers={"User-Agent": "gi-corpus-archive/1.0"}) as c:
        r = c.get(url, params={"path": "bwiki/挪德卡莱/哥伦比娅.md"})
        txt = r.text
        print("   HTTP %s，%d 字节" % (r.status_code, len(txt)))
        print("   前 160 字：%s" % txt[:160].replace("\n", " "))
        try:
            j = json.loads(txt)
            print("   → 是 JSON：%s" % json.dumps(j, ensure_ascii=False)[:200])
        except Exception:
            print("   → 是纯文本（正常原文）")
except Exception as e:
    print("   请求失败：%s: %s" % (type(e).__name__, e))

print("\n══ 4. 索引接口现在是否可用 ══")
try:
    with httpx.Client(timeout=60, headers={"User-Agent": "gi-corpus-archive/1.0"}) as c:
        r = c.get("https://agent.zlb.ink/api/gi/facets")
        print("   /facets HTTP %s  %d 字节" % (r.status_code, len(r.text)))
except Exception as e:
    print("   /facets 失败：%s" % e)
con.close()
