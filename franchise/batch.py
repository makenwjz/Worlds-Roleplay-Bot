"""franchise/batch.py — 批量蒸馏全部角色。

用法：
  ./venv/bin/python franchise/batch.py genshin                  # 全部（跳过已完成的）
  ./venv/bin/python franchise/batch.py genshin --names 温迪,钟离
  ./venv/bin/python franchise/batch.py genshin --force          # 强制全部重蒸馏
  ./venv/bin/python franchise/batch.py genshin --concurrency 2

断点续跑：已入库角色若 sync_status=ok 且 canon_version=当前版本，自动跳过。
"""
import argparse
import asyncio
import json
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from franchise import db  # noqa: E402
from franchise.sources import SOURCES  # noqa: E402
from franchise.sync import NoFetterData, sync_character  # noqa: E402


def _done_set(franchise: str, canon: str) -> set:
    db.migrate()
    conn = db._connect()
    rows = conn.execute(
        "SELECT source_id, canon_version, sync_status FROM personas WHERE source=?",
        (franchise,),
    ).fetchall()
    conn.close()
    return {str(sid) for sid, cv, st in rows if st == "ok" and cv == canon}


async def main_async(args) -> None:
    franchise = args.franchise
    src = SOURCES[franchise]
    print(f"[batch] 拉取数据源 {franchise} 角色目录…", flush=True)
    chars = await src.list_characters()
    canon = ""
    try:
        canon = str((await src.get_version()).get("version", ""))
    except Exception as e:
        print(f"[batch] 版本获取失败: {e}", flush=True)
    db.migrate()

    done = _done_set(franchise, canon) if canon and not args.force else set()
    targets = [c for c in chars if str(c["id"]) not in done]
    if args.names:
        q = {n.strip() for n in args.names.split(",") if n.strip()}
        targets = [c for c in targets if c["name"] in q]
    if args.force and not args.names:
        targets = list(chars)
    # 按名字去重（数据源可能有重名角色如「三月七」×2，避免后一个覆盖前一个）
    seen = set()
    dedup = []
    for c in targets:
        if c["name"] in seen:
            print(f"[batch] 跳过重名角色: {c['name']} id={c['id']}", flush=True)
            continue
        seen.add(c["name"])
        dedup.append(c)
    targets = dedup

    print(f"[batch] 数据源 {franchise} 当前版本={canon or '?'} 总角色={len(chars)} "
          f"待蒸馏={len(targets)} 已跳过={len(chars) - len(targets)}", flush=True)

    sem = asyncio.Semaphore(args.concurrency)
    stat = {"ok": 0, "fail": 0, "skip": 0, "errs": []}

    async def work(c: dict) -> None:
        async with sem:
            try:
                last_err = None
                for attempt in range(4):
                    try:
                        r = await sync_character(franchise, c["name"], apply=True, char=c)
                        stat["ok"] += 1
                        print(f"[OK {stat['ok']}] {c['name']} id={r['persona'].get('id')} "
                              f"canon={r.get('canon_version')}", flush=True)
                        return
                    except NoFetterData as e:
                        stat["skip"] += 1
                        print(f"[SKIP] {c['name']}: {e}", flush=True)
                        return
                    except Exception as e:
                        last_err = e
                        if attempt < 3:
                            wait = 6 * (attempt + 1) + random.random() * 4
                            print(f"[retry{attempt + 1}] {c['name']}: {e} -> 等 {wait:.0f}s", flush=True)
                            await asyncio.sleep(wait)
                raise last_err
            except Exception as e:
                stat["fail"] += 1
                stat["errs"].append((c["name"], str(e)[:200]))
                print(f"[FAIL] {c['name']}: {e}", flush=True)
                db.log_sync(franchise, "batch", c["name"], "error", str(e)[:500])
            await asyncio.sleep(1.2)  # 限流间隔

    t0 = time.time()
    await asyncio.gather(*(work(c) for c in targets))
    dt = time.time() - t0
    print(f"\n[batch] 完成：成功={stat['ok']} 失败={stat['fail']} 跳过={stat['skip']} "
          f"已跳过旧={len(chars) - len(targets)} 耗时={dt / 60:.1f} 分钟", flush=True)
    if stat["errs"]:
        print("[batch] 失败列表：", flush=True)
        for n, e in stat["errs"]:
            print(f"  {n}: {e}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="批量蒸馏 IP 角色")
    ap.add_argument("franchise", choices=list(SOURCES.keys()))
    ap.add_argument("--names", default="", help="逗号分隔的指定角色名（默认全部）")
    ap.add_argument("--concurrency", type=int, default=2, help="并发数（默认2）")
    ap.add_argument("--force", action="store_true", help="强制重蒸馏（忽略跳过）")
    args = ap.parse_args()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
