"""franchise/sync.py — 同步编排 + CLI。

用法：
  python franchise/sync.py genshin 温迪            # 采集→蒸馏→入库
  python franchise/sync.py genshin 温迪 --dry      # 只生成不入库（草稿）
  python franchise/sync.py genshin --list          # 列出全部角色
  python franchise/sync.py genshin --version       # 检查当前版本
  python franchise/sync.py genshin --new           # 找出库中还没有的新角色
"""
import argparse
import asyncio
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from franchise import db  # noqa: E402
from franchise.sources import SOURCES  # noqa: E402
from franchise.distill import distill_character  # noqa: E402

REGION_CN = {
    "MONDSTADT": "蒙德",
    "LIYUE": "璃月",
    "INAZUMA": "稻妻",
    "SUMERU": "须弥",
    "FONTAINE": "枫丹",
    "NATLAN": "纳塔",
    "SNEZHNAYA": "至冬",
    "MAINACTOR": "旅行者",
}


class NoFetterData(ValueError):
    """数据源中该角色没有故事/语音数据（如旅行者元素变体），应跳过而非失败。"""


def _default_library(src_name: str, detail: dict) -> str:
    raw = (detail.get("region") or "").strip()
    region = REGION_CN.get(raw.upper(), raw)  # 原神英文地区走映射；星铁中文派系原样保留
    return f"{src_name}·{region}" if region else src_name


async def sync_character(franchise: str, name: str, apply: bool = True, library: str = "",
                         char: dict | None = None) -> dict:
    db.migrate()
    src = SOURCES[franchise]
    if char is None:
        chars = await src.list_characters()
        char = src.find_character(chars, name)
        if not char:
            raise ValueError(f"在「{src.display}」里找不到角色：{name}")
    detail = await src.get_detail(char["id"])
    fetter = await src.get_fetter(char["id"])
    if not (fetter.get("quotes") or fetter.get("story")):
        raise NoFetterData(f"{char['name']} 无故事/语音数据，跳过")
    version = {}
    try:
        version = await src.get_version()
    except Exception:
        pass
    canon_version = str(version.get("version", ""))

    persona = await distill_character(char["name"], detail, fetter, source_display=src.display)

    stories = fetter.get("story", {})
    world_setting = "\n\n".join(
        f"【{s.get('title', '')}】\n{s.get('text', '')}" for s in stories.values() if isinstance(s, dict)
    ) if isinstance(stories, dict) else ""

    existing = (
        db.get_persona_by_source(franchise, str(char["id"]))
        or db.get_persona_by_name(char["name"])
    )
    target_lib = library or (existing["library"] if existing else _default_library(src.display, detail))

    record = {
        "name": char["name"],
        "nickname": persona.get("nickname", "") or char["name"],
        "description": persona.get("description", "") or fetter.get("detail", ""),
        "system_prompt": persona["system_prompt"],
        "greeting": persona.get("greeting", ""),
        "world_setting": world_setting,
        "library": target_lib,
        "source": franchise,
        "source_id": str(char["id"]),
        "canon_version": canon_version,
        "story_point": persona.get("story_point", ""),
        "voice_fingerprint": (persona.get("voice_fingerprint") or "").strip(),
        "voice_lines": json.dumps(persona.get("voice_lines_all", []), ensure_ascii=False),
        "lore_keywords": json.dumps(persona.get("lore_keywords", []), ensure_ascii=False),
        "relationship_map": json.dumps(fetter.get("quotes", {}), ensure_ascii=False),
        "last_synced_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "sync_status": "ok",
        "is_active": existing["is_active"] if existing else 1,
        "temperature": existing["temperature"] if existing else 0.8,
        "model": existing["model"] if existing else "",
    }

    if not apply:
        return {"dry": True, "canon_version": canon_version, "persona": record,
                "voice_fingerprint": persona.get("voice_fingerprint", "")}

    pid = db.upsert_persona(record)
    if canon_version:
        db.set_franchise_state(franchise, canon_version)
    db.log_sync(franchise, "character", char["name"], "ok",
                f"applied persona id={pid} canon={canon_version}")
    record["id"] = pid
    return {"dry": False, "canon_version": canon_version, "persona": record,
            "voice_fingerprint": persona.get("voice_fingerprint", "")}


async def list_characters(franchise: str, q: str = "") -> list:
    src = SOURCES[franchise]
    chars = await src.list_characters()
    if q:
        ql = q.lower()
        chars = [c for c in chars if ql in c["name"].lower() or ql in (c.get("route") or "").lower()]
    return sorted(chars, key=lambda c: c.get("name", ""))


async def find_new_characters(franchise: str) -> list:
    """对照库里已有的 source_id，找出数据源中尚未入库的角色。"""
    src = SOURCES[franchise]
    chars = await src.list_characters()
    db.migrate()
    conn = db._connect()
    have = set(
        str(r[0]) for r in conn.execute(
            "SELECT source_id FROM personas WHERE source=?", (franchise,)
        ).fetchall()
    )
    conn.close()
    return [c for c in chars if str(c["id"]) not in have]


async def check_version(franchise: str) -> dict:
    src = SOURCES[franchise]
    version = await src.get_version()
    state = db.get_franchise_state(franchise)
    return {
        "current": version.get("version", ""),
        "versions": version.get("versions", [])[:8],
        "last_known": (state or {}).get("canon_version", ""),
        "is_new": bool(state) and (state.get("canon_version", "") != version.get("version", "")),
    }


async def backfill_sources(franchise: str) -> int:
    """把库里已有角色按名字补上 source / source_id 标记（迁移用），返回回填数。"""
    src = SOURCES[franchise]
    chars = await src.list_characters()
    name2id = {}
    for c in chars:
        name2id.setdefault(c.get("name"), str(c["id"]))
    db.migrate()
    conn = db._connect()
    rows = conn.execute(
        "SELECT id, name FROM personas WHERE (source IS NULL OR source='')"
    ).fetchall()
    n = 0
    for pid, name in rows:
        sid = name2id.get(name)
        if not sid:
            continue
        conn.execute(
            "UPDATE personas SET source=?, source_id=? WHERE id=?",
            (franchise, sid, pid),
        )
        n += 1
    conn.commit()
    conn.close()
    db.log_sync(franchise, "backfill", "", "ok", f"backfilled {n} personas by name")
    return n


def main():
    ap = argparse.ArgumentParser(description="IP 角色还原管线")
    ap.add_argument("franchise", choices=list(SOURCES.keys()))
    ap.add_argument("name", nargs="?", default="")
    ap.add_argument("--dry", action="store_true", help="只生成不入库")
    ap.add_argument("--list", action="store_true", help="列出角色")
    ap.add_argument("--version", action="store_true", help="检查版本")
    ap.add_argument("--new", action="store_true", help="列出未入库的新角色")
    ap.add_argument("--backfill", action="store_true", help="按名字给老角色补 source 标记")
    ap.add_argument("--library", default="", help="指定入库角色库")
    args = ap.parse_args()

    async def run():
        if args.backfill:
            n = await backfill_sources(args.franchise)
            print(f"回填完成：{n} 个老角色已补上 source 标记")
            return
        if args.list:
            chars = await list_characters(args.franchise, args.name)
            for c in chars:
                print(f"{c['id']}\t{c.get('name')}\t{c.get('element')}\t{c.get('region')}")
            return
        if args.version:
            info = await check_version(args.franchise)
            print(json.dumps(info, ensure_ascii=False, indent=2))
            return
        if args.new:
            news = await find_new_characters(args.franchise)
            print(f"新角色 {len(news)} 个：")
            for c in news:
                print(f"  {c['id']}\t{c.get('name')}\t{c.get('region')}")
            return
        if not args.name:
            ap.error("需要指定角色名")
        result = await sync_character(args.franchise, args.name, apply=not args.dry, library=args.library)
        if result.get("dry"):
            print("=== 草稿（未入库）===")
            print("canon_version:", result["canon_version"])
            print("voice_fingerprint:", result["voice_fingerprint"])
            print(json.dumps(result["persona"], ensure_ascii=False, indent=2))
        else:
            p = result["persona"]
            print(f"✅ 已入库 persona id={p.get('id')} name={p['name']} canon={result['canon_version']}")
            print(f"   library: {p['library']}")
            print(f"   voice_lines: {len(json.loads(p['voice_lines'] or '[]'))} 条语音")
            print("voice_fingerprint:", result["voice_fingerprint"])

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
