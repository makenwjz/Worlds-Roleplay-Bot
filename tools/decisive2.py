# -*- coding: utf-8 -*-
"""决定性测试（用 ijson 流式解析 89MB 对话表，避免爆内存）：
   对话表的哈希能不能在 TextMap 里查到？以及 TextMap 的键是否被别的表引用。"""
import io
import json
import os
import subprocess

import ijson

D = "/opt/qq-roleplay-bot/data/gi_assets"
tm = json.load(io.open(os.path.join(D, "TextMapCHS.json"), encoding="utf-8"))
print("TextMap %s 条\n" % format(len(tm), ","))

p = os.path.join(D, "DialogExcelConfigData.json")
found = miss = total = 0
samples = []
print("流式扫 DialogExcel（前 3 万条）…")
with io.open(p, "rb") as f:
    for e in ijson.items(f, "item"):
        total += 1
        if total > 30000:
            break
        h = e.get("talkContentTextMapHash")
        if h is None:
            continue
        if str(h) in tm:
            found += 1
            if len(samples) < 3:
                samples.append((h, tm[str(h)], e.get("talkRole")))
        else:
            miss += 1
print("   共看 %s 条，有 talkContentTextMapHash 的命中 %d / 未命中 %d" % (
    format(total, ","), found, miss))
for h, t, role in samples:
    print("   ✅ hash=%s → %r   role=%s" % (h, t[:60], role))
print()

keys = [k for k, v in tm.items() if isinstance(v, str) and v.strip() == "芙宁娜"]
print("TextMap 中『芙宁娜』的键：%s" % keys[:3])
if keys:
    r = subprocess.run(["grep", "-rl", "--include=*.json", keys[0], D],
                       capture_output=True, text=True)
    files = [os.path.basename(x) for x in r.stdout.split() if x]
    print("   被这些资产引用：%s" % (files or "（没有）"))
