"""franchise/verify.py — 官网验证器。

用各 IP 的官方数据源（原神=米哈游内容API官网名单；星铁=游戏客户端官方数据
yatta；绝区零=米哈游内容API官网名单）交叉核验已蒸馏入库的角色，
确保「官方正版、零二创」。

用法：
  ./venv/bin/python franchise/verify.py genshin
  ./venv/bin/python franchise/verify.py hsr
  ./venv/bin/python franchise/verify.py zzz
"""
import argparse
import asyncio
import json
import os
import re
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from franchise import db  # noqa: E402
from franchise.sources import SOURCES  # noqa: E402

ROSTER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "official_roster.json")
OFFICIAL_API = ("https://act-api-takumi-static.mihoyo.com/content_v2_user/app/"
                "16471662a82d418a/getContentList")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"

_ELEMENT_CN = {
    "wind": "风", "fire": "火", "water": "水", "ice": "冰", "electric": "雷",
    "rock": "岩", "grass": "草", "dendro": "草",
}


async def refresh_roster(franchise: str, force: bool = False) -> dict:
    """拉取官方角色名单。原神/绝区零走米哈游内容 API，星铁走 yatta 官方数据。"""
    src = SOURCES[franchise]
    roster_file = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               f"official_roster_{franchise}.json")
    if os.path.exists(roster_file) and not force:
        return json.load(open(roster_file, encoding="utf-8"))
    if franchise == "genshin":
        import httpx
        async with httpx.AsyncClient(timeout=30, headers={"User-Agent": UA}) as c:
            r = await c.get(OFFICIAL_API, params={
                "iAppId": "43", "iChanId": "726", "iPageSize": "200",
                "iPage": "1", "sLangKey": "zh-cn", "iOrder": "6",
            })
            r.raise_for_status()
            data = r.json()
            if data.get("retcode") != 0:
                raise RuntimeError(f"官方接口返回异常: {data.get('message')}")
    else:
        chars = await src.list_characters()
        data = {"data": {"list": [{"sTitle": c["name"], "iInfoId": str(c["id"])} for c in chars]}}
    with open(roster_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    return data


def _parse_official(roster: dict) -> dict:
    """把官方名单转成 {名字: {…}}。"""
    out = {}
    for it in roster.get("data", {}).get("list", []):
        name = (it.get("sTitle", "")
                .replace("【角色介绍】", "").replace("角色介绍", "").strip())
        if not name:
            continue
        ext = {}
        try:
            ext = json.loads(it.get("sExt") or "{}")
        except Exception:
            pass
        element = ""
        for k, v in ext.items():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                fn = str(v[0].get("name", ""))
                m = re.search(r"_?([\u4e00-\u9fff]+)\.(png|jpg|jpeg|webp)$", fn)
                if m and m.group(1) in ("风", "火", "水", "冰", "雷", "岩", "草"):
                    element = m.group(1)
        out[name] = {
            "element": element,
            "cv_cn": "",
            "cv_jp": "",
            "desc": "",
            "voices": 0,
            "iInfoId": it.get("iInfoId", ""),
        }
    return out


def _element_of(src: str) -> str:
    if not src:
        return ""
    el = src.strip().lower()
    return _ELEMENT_CN.get(el, src)


async def verify(franchise: str, refresh: bool = False) -> dict:
    roster = await refresh_roster(franchise, refresh)
    official = _parse_official(roster)
    db.migrate()
    conn = db._connect()
    rows = conn.execute(
        "SELECT name, source_id, canon_version, sync_status FROM personas "
        "WHERE source=? AND sync_status IN ('ok','imported')", (franchise,)
    ).fetchall()
    conn.close()

    distilled = {r[0]: {"source_id": r[1], "canon": r[2], "status": r[3]} for r in rows}
    official_names = set(official.keys())

    verified = []
    not_on_official = []
    for name in distilled:
        if name in official_names:
            verified.append(name)
        else:
            not_on_official.append(name)

    gaps = [n for n in official_names if n not in distilled]

    report = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "franchise": franchise,
        "official_total": len(official_names),
        "distilled_total": len(distilled),
        "verified_on_official": len(verified),
        "not_on_official": not_on_official,
        "official_gaps": gaps,
        "samples": {n: official[n] for n in verified[:10]},
    }
    try:
        report_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   f"verify_report_{franchise}.json")
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description="官网验证器")
    ap.add_argument("franchise", choices=list(SOURCES.keys()))
    ap.add_argument("--refresh", action="store_true", help="重新拉取官方名单")
    args = ap.parse_args()
    report = asyncio.run(verify(args.franchise, refresh=args.refresh))
    print(f"生成时间: {report['generated_at']}")
    print(f"官方角色总数: {report['official_total']}")
    print(f"已蒸馏入库: {report['distilled_total']}")
    print(f"官网核验通过: {report['verified_on_official']}")
    print(f"不在官网名单: {len(report['not_on_official'])} {report['not_on_official']}")
    print(f"官网有但未蒸馏(缺口): {len(report['official_gaps'])} {report['official_gaps'][:10]}")


if __name__ == "__main__":
    main()
