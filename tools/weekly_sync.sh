#!/usr/bin/env bash
set -u
cd /opt/qq-roleplay-bot
PY=/opt/qq-roleplay-bot/venv/bin/python

echo "[$(date '+%F %T')] === WEEKLY CORPUS & VISUALS SYNC START ==="
$PY -u tools/fetch_zzz_official.py || true
$PY -u tools/fetch_zzz_official_wiki.py --relist || true
$PY -u tools/fetch_bwiki.py --site sr --relist --sleep 1.5 || true
$PY -u lore_v2/build_hsr_wiki_full.py || true
$PY -u tools/sync_hsr_wiki.py --apply --rebuild-fts || true
$PY -u tools/fetch_bwiki.py --site ys --relist --sleep 1.5 || true
$PY -u lore_v2/import_corpus_gap.py || true
$PY -u tools/ev_增量.py --apply || true
$PY -u tools/ev_index_inc.py --apply || true

# Verify lore_v2 integrity before cleaning temp ev_inc backup
if $PY -c 'import sqlite3; c=sqlite3.connect("data/lore_v2/lore_v2.db"); assert c.execute("PRAGMA quick_check").fetchone()[0]=="ok"'; then
    rm -f /opt/qq-roleplay-bot/data/lore_v2/lore_v2.db.bak.ev_inc_*
fi

$PY -u tools/build_char_visuals.py || true
$PY -u tools/enrich_non_hoyo_visuals.py || true
chown -R admin:admin /opt/qq-roleplay-bot/data /opt/qq-roleplay-bot/logs
echo "[$(date '+%F %T')] === WEEKLY SYNC DONE ==="
