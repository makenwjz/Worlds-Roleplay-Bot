# -*- coding: utf-8 -*-
"""看各表第一个条目的字段名，确定用哪些 TextMapHash 字段取文本。"""
import io
import json
import os

D = "/opt/qq-roleplay-bot/data/gi_assets"

for name in ("AvatarExcelConfigData.json", "WeaponExcelConfigData.json",
             "ReliquaryExcelConfigData.json", "MaterialExcelConfigData.json",
             "FettersExcelConfigData.json", "FetterStoryExcelConfigData.json",
             "DocumentExcelConfigData.json", "NpcExcelConfigData.json"):
    p = os.path.join(D, name)
    if not os.path.exists(p):
        print("== %s 缺失 ==" % name)
        continue
    arr = json.load(io.open(p, encoding="utf-8"))
    print("=" * 74)
    print("%s   条目 %s" % (name, format(len(arr), ",")))
    print("=" * 74)
    e = arr[0]
    for k, v in e.items():
        if isinstance(v, list):
            sv = "[%d 项] %s" % (len(v), str(v[:2])[:70])
        elif isinstance(v, dict):
            sv = "{" + ", ".join(list(v.keys())[:5]) + "}"
        else:
            sv = str(v)[:70]
        print("   %-34s %s" % (k, sv))
    print()
