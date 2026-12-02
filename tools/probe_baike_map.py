#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探测 baike zzz 站的目录与条目 API。

首页拿到的接口里有一个 371KB 的 home/map，极可能包含完整目录树。
本脚本抓它并按类别梳理，找出「条目列表 → 详情」的正确接口。
"""
from __future__ import annotations

import json
import sys
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0"
STATIC = "https://act-api-takumi-static.mihoyo.com/common/blackboard/zzz_wiki/v1"


def get(url: str, timeout: int = 40):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> int:
    print("=== 1) home/map（目录树）===", flush=True)
    d = get(f"{STATIC}/home/map?app_sn=zzz_wiki")
    lst = (d.get("data") or {}).get("list") or []
    print(f"  顶层节点 {len(lst)} 个", flush=True)

    def walk(nodes, depth=0, out=None):
        if out is None:
            out = []
        for n in nodes:
            out.append((depth, n.get("id"), n.get("name"), n.get("parent_id")))
            ch = n.get("children") or []
            if ch:
                walk(ch, depth + 1, out)
        return out

    rows = walk(lst)
    print(f"  节点总数（递归）: {len(rows)}", flush=True)
    for depth, nid, name, pid in rows[:40]:
        print(f"    {'  ' * depth}[{nid}] {name}  (parent={pid})", flush=True)

    print("\n=== 2) 节点字段样例 ===", flush=True)
    import itertools

    def first_leaf(nodes):
        for n in nodes:
            ch = n.get("children") or []
            if ch:
                r = first_leaf(ch)
                if r:
                    return r
            else:
                return n
        return None

    leaf = first_leaf(lst)
    if leaf:
        print("  叶节点 keys:", list(leaf.keys()), flush=True)
        for k, v in leaf.items():
            sv = str(v)
            print(f"    {k} = {sv[:160]}", flush=True)

    print("\n=== 3) 探测条目详情接口 ===", flush=True)
    leaf_id = leaf.get("id") if leaf else None
    cands = []
    if leaf_id:
        cands = [
            f"{STATIC}/entry/detail?app_sn=zzz_wiki&entry_id={leaf_id}",
            f"{STATIC}/encyclopedia/detail?app_sn=zzz_wiki&id={leaf_id}",
            f"{STATIC}/content/detail?app_sn=zzz_wiki&id={leaf_id}",
            f"https://act-api-takumi.mihoyo.com/common/blackboard/zzz_wiki/v1/content/detail?app_sn=zzz_wiki&id={leaf_id}",
            f"https://act-api-takumi.mihoyo.com/common/blackboard/zzz_wiki/v1/entry/detail?app_sn=zzz_wiki&entry_id={leaf_id}",
        ]
    for u in cands:
        try:
            r = get(u, timeout=20)
            ok = r.get("retcode") == 0
            print(f"  {'OK ' if ok else 'no '} {u[:110]}", flush=True)
            if ok:
                print(f"      -> {json.dumps(r.get('data'), ensure_ascii=False)[:280]}", flush=True)
        except Exception as e:
            print(f"  ERR {u[:110]} ({type(e).__name__})", flush=True)

    out = "/opt/qq-roleplay-bot/data/_probe_map.json"
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(d, fh, ensure_ascii=False)
    print(f"\n目录树已存 {out}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())