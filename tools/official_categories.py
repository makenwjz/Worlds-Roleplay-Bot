# -*- coding: utf-8 -*-
"""官方数据里到底有没有 书籍/武器/圣遗物/材料 的文本？
三条线一起测：
  A. 官方 Excel 表（Weapon/Reliquary/Material/Document）↔ TextMap_MediumCHS 是否能配上
  B. 官方 Readable/ 目录里的 Book*.txt 是不是书籍原文
  C. 预制库里的 manualTextMap 是什么
"""
import io
import json
import os
import sqlite3

import httpx

D = "/opt/qq-roleplay-bot/data/gi_assets_670"
DB = "/opt/qq-roleplay-bot/data/gts_data/data.db"

# ── A. 用 Medium 版 TextMap 再测一次官方 Excel 表 ──
p_medium = os.path.join(D, "TextMap_MediumCHS.json")
p_main = os.path.join(D, "TextMapCHS.json")
tm_medium = json.load(io.open(p_medium, encoding="utf-8")) if os.path.exists(p_medium) else {}
tm_main = json.load(io.open(p_main, encoding="utf-8")) if os.path.exists(p_main) else {}
M, K = set(tm_medium.keys()), set(tm_main.keys())
print("TextMapCHS %s 条；TextMap_MediumCHS %s 条；交集 %s 条"
      % (format(len(K), ","), format(len(M), ","), format(len(K & M), ",")))
print()

TABLES = [
    ("WeaponExcelConfigData.json", ["nameTextMapHash", "descTextMapHash"]),
    ("ReliquaryExcelConfigData.json", ["nameTextMapHash", "descTextMapHash"]),
    ("MaterialExcelConfigData.json", ["nameTextMapHash", "descTextMapHash", "effectDescTextMapHash"]),
    ("DocumentExcelConfigData.json", ["titleTextMapHash"]),
]
print("══ A. 官方 Excel 表 vs 两个 TextMap ══")
print("%-36s %-28s %8s %8s" % ("表", "字段", "普通版", "Medium版"))
print("-" * 88)
for fn, fields in TABLES:
    p = os.path.join(D, fn)
    if not os.path.exists(p):
        continue
    for f in fields:
        rows = []
        with io.open(p, "rb") as fh:
            import ijson
            for i, e in enumerate(ijson.items(fh, "item")):
                if i > 600:
                    break
                h = e.get(f)
                if h in (None, 0, ""):
                    continue
                rows.append(h)
        if not rows:
            continue
        a = sum(1 for h in rows if str(h) in K)
        b = sum(1 for h in rows if str(h) in M)
        print("%-36s %-28s %7.1f%% %7.1f%%" % (fn, f, 100.0 * a / len(rows), 100.0 * b / len(rows)))
print()

# ── B. 官方 Readable/ 是不是书籍原文 ──
print("══ B. 官方 Readable/CHS 的 Book*.txt ══")
API = "https://api.github.com"
H = {"User-Agent": "gi-corpus-research/1.0", "Accept": "application/vnd.github+json"}
r = httpx.get("%s/repos/DimbreathBot/AnimeGameData/contents/Readable/CHS" % API,
              params={"ref": "82e74382e778"}, headers=H, timeout=60)
if r.status_code == 200:
    items = r.json()
    print("   共 %d 个文件" % len(items))
    # 取一个下载看内容
    for it in items[:1]:
        url = "https://gh-proxy.com/https://raw.githubusercontent.com/DimbreathBot/AnimeGameData/82e74382e778/Readable/CHS/%s" % it["name"]
        try:
            rr = httpx.get(url, timeout=60, headers={"User-Agent": "x"}, follow_redirects=True)
            print("   %s（%d 字节）HTTP %s：" % (it["name"], it.get("size", 0), rr.status_code))
            print("      %s" % rr.text[:300].replace("\n", "\n      "))
        except Exception as e:
            print("   下载失败 %s" % e)
else:
    print("   列表失败 HTTP %s" % r.status_code)
print()

# ── C. 预制库的 manualTextMap ──
print("══ C. 预制库 manualTextMap（15,990 行）══")
con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
for row in con.execute("select * from manualTextMap limit 3"):
    print("   %s" % (tuple(row),))
hit = 0
tot = 0
for tid, th in con.execute("select textMapId, textHash from manualTextMap limit 3000"):
    tot += 1
    if str(th) in K:
        hit += 1
print("   textHash 对上 TextMap：%d / %d（%.1f%%）" % (hit, tot, 100.0 * hit / max(1, tot)))
con.close()
