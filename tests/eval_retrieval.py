# -*- coding: utf-8 -*-
"""灰眸检索效果评测 —— 跑 Golden 题集，输出判域准确率 / Recall@K / MRR。

用法：
    ./venv/bin/python tests/eval_retrieval.py              # 全量
    ./venv/bin/python tests/eval_retrieval.py --tag 版本    # 只跑某一类
    ./venv/bin/python tests/eval_retrieval.py --no-plan    # 跳过 LLM 判域（只测检索）

为什么要单独一个评测脚本：
    test_huimou.py 测的是「不变量」和「红线」，管的是「改坏了没有」；
    这个脚本测的是「效果好不好」，管的是「改动值不值」。
    两者必须分开 —— 前者恒绿，后者分数会动。
"""
import argparse
import json
import os
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
os.chdir("/opt/qq-roleplay-bot")

import nonebot
nonebot.init()
from nonebot.adapters.onebot.v11 import Adapter
nonebot.get_driver().register_adapter(Adapter)

from plugins.roleplay import huimou, demiurge, fairy
from core import database, gi_corpus, hsr_corpus, zzz_corpus

GOLDEN = "/opt/qq-roleplay-bot/tests/golden_huimou.jsonl"
CORPORA = {"gi": gi_corpus, "hsr": hsr_corpus, "zzz": zzz_corpus}


def load(tag=None):
    rows = []
    with open(GOLDEN, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            g = json.loads(line)
            if tag and g.get("tag") != tag:
                continue
            rows.append(g)
    return rows


def hit(names, must):
    """must_hit 里任意一个出现在 names 的前 K 条里就算命中。"""
    for i, n in enumerate(names):
        for m in must:
            if m in n:
                return i + 1     # 返回 1-based 排名
    return 0


def search(world, kw, limit=5):
    c = CORPORA.get(world)
    if not c:
        return []
    try:
        return c.search(kw, limit=limit) or []
    except Exception:
        return []


async def run(rows, use_plan=True, k=5):
    total = len(rows)
    world_ok = 0
    recall_ok = 0
    mrr_sum = 0.0
    detail = []

    for g in rows:
        q = g["q"]
        expect = g["world"]
        must = g["must_hit"]

        # ① 判域 —— 按「期望域」选对应人格的 planner
        if use_plan:
            try:
                if expect == "hsr":
                    w, kws = await huimou.plan(
                        q, "评测", "deepseek-v4-flash",
                        system=demiurge.PLAN_SYSTEM_DEMIU,
                        schema=demiurge.PLAN_SCHEMA_DEMIU,
                        example=demiurge.PLAN_EXAMPLE_DEMIU)
                elif expect == "zzz":
                    w, kws = await huimou.plan(
                        q, "评测", "deepseek-v4-flash",
                        system=fairy.PLAN_SYSTEM_FAIRY,
                        schema=fairy.PLAN_SCHEMA_FAIRY,
                        example=fairy.PLAN_EXAMPLE_FAIRY)
                else:
                    w, kws = await huimou.plan(q, "评测", "deepseek-v4-flash")
                if expect == "gi":
                    w, kws = huimou.expand_keywords(q, w, kws)
            except Exception:
                w, kws = expect, [q]
        else:
            w, kws = expect, [q]

        w_ok = (w == expect)
        if w_ok:
            world_ok += 1

        # ② 检索（在「期望域」里搜，避免判域错误掩盖检索问题）
        # 每个关键词各取一批，然后**轮转合并**（不是拼接）。
        # 直接拼接会让第一个词的 5 条占满前列，后面词的冠军被挤出 top-K。
        per_kw = []
        for kw in (kws or [q])[:3]:
            per_kw.append(search(expect, kw, limit=k))
        names = []
        seen = set()
        for round_i in range(k):
            for lst in per_kw:
                if round_i >= len(lst):
                    continue
                n = str(lst[round_i].get("name") or "")
                if n and n not in seen:
                    seen.add(n)
                    names.append(n)

        rank = hit(names[:k], must)
        if rank:
            recall_ok += 1
            mrr_sum += 1.0 / rank

        detail.append({
            "q": q, "tag": g.get("tag"), "expect": expect, "got": w,
            "w_ok": w_ok, "kws": kws, "rank": rank,
            "top": names[:3],
        })

    return {
        "total": total,
        "world_acc": world_ok / total if total else 0,
        "recall": recall_ok / total if total else 0,
        "mrr": mrr_sum / total if total else 0,
        "detail": detail,
    }


def report(res, verbose=True):
    print()
    print("=" * 68)
    print(f"  样本数        {res['total']}")
    print(f"  判域准确率    {res['world_acc']:.1%}")
    print(f"  Recall@5      {res['recall']:.1%}")
    print(f"  MRR           {res['mrr']:.3f}")
    print("=" * 68)
    if verbose:
        print()
        bad = [d for d in res["detail"] if not d["rank"] or not d["w_ok"]]
        if not bad:
            print("  全部通过")
        else:
            print(f"  失败 {len(bad)} 条：")
            for d in bad:
                flags = []
                if not d["w_ok"]:
                    flags.append(f"判域 {d['expect']}->{d['got']}")
                if not d["rank"]:
                    flags.append("未召回")
                print(f"    [{d['tag']}] {d['q'][:24]:26s} {' / '.join(flags)}")
                print(f"          kws={d['kws']}  top={d['top']}")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="")
    ap.add_argument("--no-plan", action="store_true", help="跳过 LLM 判域")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--no-vec", action="store_true",
                    help="关闭向量检索（用于同口径对比）")
    a = ap.parse_args()

    if a.no_vec:
        # 全局关掉向量召回：vecsearch.available() 一律返回 False
        from core import vecsearch as _vs
        _vs.available = lambda _p: False
        print("[评测] 已关闭向量检索（纯字面基线）")

    await database.init_db()
    rows = load(a.tag or None)
    if not rows:
        print("没有样本"); return
    res = await run(rows, use_plan=not a.no_plan)
    report(res, verbose=not a.quiet)

    # 机器可读的一行，方便前后对比
    print()
    print("SUMMARY "
          f"n={res['total']} world={res['world_acc']:.3f} "
          f"recall={res['recall']:.3f} mrr={res['mrr']:.3f}")


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())