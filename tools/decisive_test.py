# -*- coding: utf-8 -*-
"""决定性测试：DialogExcelConfigData（全部对话）的哈希能不能在 TextMap 里查到。
顺便用 grep 反查 TextMap 的键是否被别的表引用。"""
import io
import json
import os
import re
import subprocess

D = "/opt/qq-roleplay-bot/data/gi_assets"
tm = json.load(io.open(os.path.join(D, "TextMapCHS.json"), encoding="utf-8"))
print("TextMap %s 条\n" % format(len(tm), ","))

# ── 1. 只读 Dialog 的前几 MB，解析出前若干条（避免加载 89MB 爆内存）──
p = os.path.join(D, "DialogExcelConfigData.json")
raw = io.open(p, encoding="utf-8").read(6_000_000)
cut = raw.rfind("},")
sample = json.loads(raw[: cut + 1] + "]")
print("从 DialogExcel 取样 %d 条" % len(sample))
found = 0
miss = 0
for e in sample[:2000]:
    h = e.get("talkContentTextMapHash")
    if h is None:
        continue
    if str(h) in tm:
        found += 1
    else:
        miss += 1
print("   talkContentTextMapHash 命中 TextMap：%d，未命中：%d" % (found, miss))
if found:
    for e in sample:
        h = e.get("talkContentTextMapHash")
        if h is not None and str(h) in tm:
            print("   ✅ 例：hash=%s → %r" % (h, tm[str(h)][:60]))
            break
print()

# ── 2. 反查：TextMap 的键有没有被其它资产引用 ──
keys = [k for k, v in tm.items() if isinstance(v, str) and v.strip() == "芙宁娜"]
print("TextMap 中『芙宁娜』的键：%s" % keys[:3])
if keys:
    k = keys[0]
    r = subprocess.run(["grep", "-rl", "--include=*.json", k, D],
                       capture_output=True, text=True)
    files = [os.path.basename(x) for x in r.stdout.split() if x]
    print("   引用键 %s 的文件：%s" % (k, files or "（没有）"))
print()

# ── 3. 采样 Dialog 里出现最多的哈希样式 ──
print("DialogExcel 前 3 条的哈希字段：")
for e in sample[:3]:
    hs = {k: v for k, v in e.items() if isinstance(v, int) and v > 100000000}
    print("   %s" % hs)
