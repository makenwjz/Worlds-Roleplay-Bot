#!/usr/bin/env bash
# rebuild_all.sh —— 从数据源干净重建 lore_v2 到新库（R1/R2/R3 已在 lore_lib 里统一生效）
# 不动线上库；建完由 swap_db.sh 切换。
set -u
P=/opt/qq-roleplay-bot
PY=$P/venv/bin/python
NEW=$P/data/lore_v2/lore_v2.new.db
export LORE_DB=$NEW

say() { echo "[$(date +%H:%M:%S)] $*"; }

rm -f "$NEW" "$NEW-wal" "$NEW-shm"
cd "$P/lore_v2"

say "1/5 原神官方库 + wiki（本地，约 2 分钟）"
nice -n 19 $PY build_gi.py 2>&1 | tail -3

say "2/5 原神剧情任务（网络 4 并发，约 8 分钟）"
nice -n 19 $PY build_gi_quest.py --workers 4 2>&1 | tail -3

say "3/5 崩铁 yatta 官方（网络，约 40 分钟）"
nice -n 19 $PY build_hsr.py --types terms,book,message,item,equipment,relic 2>&1 | tail -4

say "4/5 崩铁 wiki 基础层（本地 hsr_corpus.db）"
nice -n 19 $PY build_hsr.py --types wiki 2>&1 | tail -3

say "5/5 崩铁 wiki 全量补齐（B站 MediaWiki API，约 6 分钟）"
nice -n 19 $PY build_hsr_wiki_full.py 2>&1 | tail -3

say "全部完成，新库统计："
$PY - <<'PY'
import sqlite3, os
p=os.environ["LORE_DB"]
con=sqlite3.connect("file:%s?mode=ro"%p, uri=True)
d=con.execute("select count(*) from doc").fetchone()[0]
c=con.execute("select count(*) from chunk").fetchone()[0]
h=con.execute("select coalesce(sum(chars),0) from chunk").fetchone()[0]
print("  docs=%d chunks=%d chars=%.0f万" % (d,c,h/10000))
for r in con.execute("select world,kind,count(*),sum(chars) from doc group by world,kind order by 1,4 desc"):
    print("   %-4s %-12s %6d 篇 %9d 字" % r)
PY
