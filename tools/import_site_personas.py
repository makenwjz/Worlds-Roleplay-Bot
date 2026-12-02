# -*- coding: utf-8 -*-
"""把智慧宫问问的 54 个角色人格导入机器人：已存在的替换，不存在的新建。

关键设计（都是踩过才会想到的点）：
1. **按作品域限定匹配范围**。站点把「布洛妮娅/希儿/符华」放在 bh3（崩坏3），
   而机器人库里的「布洛妮娅/希儿」是 hsr（星穹铁道）的角色 —— 同名不同人。
   如果只按名字匹配，就会拿崩坏3的人格去覆盖星穹铁道的角色。所以：
     gi  → 只在 source='genshin' 里找
     hsr → 只在 source='hsr' 里找
     bh3 → 只在（不存在的）崩坏3角色里找 → 全部新建
2. 替换时**只改人设正文**（system_prompt）与来源标记，保留 greeting / library /
   temperature / voice_character 等本地配置，不覆盖用户调过的东西。
3. 改之前把受影响的角色整体导出成 JSON，可一键回滚。

用法：
  python import_site_personas.py            # 预演（只报告，不写库）
  python import_site_personas.py --apply    # 真正写库
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sqlite3
import sys
import time

sys.path.insert(0, "/opt/qq-roleplay-bot")
DB = "/opt/qq-roleplay-bot/data/bot.db"
SRC_DIR = "/opt/qq-roleplay-bot/data/site_personas"
BACKUP_DIR = "/opt/qq-roleplay-bot/data"

# 站点域 → 机器人里的 source（用来限定同名匹配范围）
DOMAIN_SOURCE = {"gi": "genshin", "hsr": "hsr", "bh3": None}
DOMAIN_LIBRARY = {"gi": "原神", "hsr": "星穹铁道", "bh3": "崩坏3"}

# 站点的 hsr 库里 丹恒/黑塔/银狼 有变体名，做一层显式对应（只在本域内生效）
ALIAS = {
    ("hsr", "丹恒"): ["丹恒", "丹恒•饮月", "丹恒•腾荒"],
    ("hsr", "黑塔"): ["黑塔", "大黑塔"],
    ("hsr", "银狼"): ["银狼", "银狼LV.<unbreak>999</unbreak>", "银狼LV.999"],
    ("hsr", "阮·梅"): ["阮·梅", "阮梅"],
}


def load_persona(path: str) -> dict | None:
    """从站点的 persona.yaml 里取出 name 与 definition。"""
    txt = io.open(path, encoding="utf-8").read()
    if "definition:" not in txt:
        return None
    lines = txt.split("\n")
    name = ""
    body = []
    in_def = False
    for ln in lines:
        if not in_def and ln.startswith("name:"):
            name = ln.split(":", 1)[1].strip().strip('"').strip("'")
            continue
        if not in_def and ln.startswith("definition:"):
            in_def = True
            rest = ln.split(":", 1)[1].strip()
            if rest in ("|-", "|", ">-", ">"):
                continue
            body.append(rest)
            continue
        if in_def:
            body.append(ln)
    if not name:
        return None
    # 去掉 YAML 块缩进（统一减 2 空格）
    cleaned = []
    for ln in body:
        cleaned.append(ln[2:] if ln.startswith("  ") else ln)
    return {"name": name, "definition": "\n".join(cleaned).strip()}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正写库（默认只预演）")
    a = ap.parse_args()

    files = sorted(f for f in os.listdir(SRC_DIR) if f.endswith(".yaml"))
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row

    plan = []
    for fn in files:
        domain = fn.split("_")[0]
        if domain not in DOMAIN_SOURCE:
            print("跳过（非 gi/hsr/bh3）：%s" % fn)
            continue
        p = load_persona(os.path.join(SRC_DIR, fn))
        if not p:
            print("跳过（解析失败）：%s" % fn)
            continue
        src = DOMAIN_SOURCE[domain]
        names = ALIAS.get((domain, p["name"]), [p["name"]])
        hits = []
        if src:
            q = ",".join("?" * len(names))
            hits = list(con.execute(
                "select id, name, library, source, length(system_prompt) plen, temperature, greeting "
                "from personas where source=? and name in (%s)" % q, [src] + names))
        plan.append((fn, domain, p, hits))

    n_rep = sum(1 for _, _, _, h in plan if h)
    n_new = sum(1 for _, _, _, h in plan if not h)
    print("站点人格文件 %d 个：可替换 %d 个，新建 %d 个\n" % (len(plan), n_rep, n_new))

    print("── 替换（本地同名角色 → 换上站点人格）──")
    for fn, domain, p, hits in plan:
        if not hits:
            continue
        for h in hits:
            print("   %-10s [%s] %-14s 本地 id=%-4s %-16s 人设 %5d 字 → %5d 字"
                  % (fn, domain, p["name"], h["id"], h["library"], h["plen"], len(p["definition"])))

    print("\n── 新建（本地没有的角色）──")
    for fn, domain, p, hits in plan:
        if hits:
            continue
        print("   %-10s [%s] %-14s 人设 %5d 字 → 库「%s」"
              % (fn, domain, p["name"], len(p["definition"]), DOMAIN_LIBRARY[domain]))

    # 未被站点覆盖的本地米哈游角色（保持不动）
    for src, in [("genshin",), ("hsr",)]:
        pass
    local_n = con.execute("select count(*) from personas where source in ('genshin','hsr')").fetchone()[0]
    covered = set()
    for fn, domain, p, hits in plan:
        for h in hits:
            covered.add(h["id"])
    print("\n本地米哈游角色 %d 个，本次替换 %d 个，其余 %d 个保持原样（站点没有对应人格）"
          % (local_n, len(covered), local_n - len(covered)))

    if not a.apply:
        print("\n【预演模式】没有写库。确认无误后加 --apply 执行。")
        return

    # ── 备份 ──
    ts = time.strftime("%Y%m%d%H%M%S")
    bak = os.path.join(BACKUP_DIR, "personas-backup-%s.json" % ts)
    ids = sorted(covered)
    dump = []
    if ids:
        q = ",".join("?" * len(ids))
        for r in con.execute("select * from personas where id in (%s)" % q, ids):
            dump.append(dict(r))
    json.dump(dump, io.open(bak, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("\n原角色已备份（%d 条）→ %s" % (len(dump), bak))

    # 确保根库存在（动态探测列名：libraries 表没有 created_at，硬写会报错）
    lib_cols = [r[1] for r in con.execute("pragma table_info(libraries)")]
    for lib in set(DOMAIN_LIBRARY.values()):
        n = con.execute("select count(*) from libraries where name=?", (lib,)).fetchone()[0]
        if n:
            continue
        vals = {"name": lib}
        if "parent" in lib_cols:
            vals["parent"] = ""
        if "created_at" in lib_cols:
            vals["created_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        cols = ",".join(vals.keys())
        ph = ",".join("?" * len(vals))
        con.execute("insert into libraries (%s) values (%s)" % (cols, ph), list(vals.values()))
        print("   新建库：%s" % lib)

    now = time.strftime("%Y-%m-%d %H:%M:%S")
    n_upd = n_ins = 0
    for fn, domain, p, hits in plan:
        if hits:
            for h in hits:
                con.execute(
                    "update personas set system_prompt=?, source=?, canon_version=?, "
                    "last_synced_at=?, sync_status=?, updated_at=? where id=?",
                    (p["definition"], "zhiyegongwen", "site-1.27.1", now, "ok", now, h["id"]))
                n_upd += 1
        else:
            cur = con.execute(
                "insert into personas (name, nickname, avatar, description, system_prompt, greeting,"
                " world_setting, temperature, model, is_active, card_json, library, voice_character,"
                " source, canon_version, last_synced_at, sync_status, created_at, updated_at)"
                " values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (p["name"], "", "", "", p["definition"], "", "", 0.8, "", 1, "",
                 DOMAIN_LIBRARY[domain], "", "zhiyegongwen", "site-1.27.1", now, "ok", now, now))
            n_ins += 1
    con.commit()
    print("完成：替换 %d 个，新建 %d 个" % (n_upd, n_ins))
    print("当前角色总数：%d" % con.execute("select count(*) from personas").fetchone()[0])
    con.close()


if __name__ == "__main__":
    main()
