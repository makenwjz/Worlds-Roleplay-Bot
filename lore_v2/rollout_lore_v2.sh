#!/usr/bin/env bash
# rollout_lore_v2.sh —— 把灰眸/德谬歌 切到 lore_v2（切片级检索）
#
# 做的事：1) 权限归位（机器人以 admin 运行）2) 以 admin 身份验证可读
#        3) 打插件补丁（自动备份）4) 打开开关 5) 重启机器人 6) 验证
# 回滚：  bash rollout_lore_v2.sh --rollback
set -u
P=/opt/qq-roleplay-bot
PY=$P/venv/bin/python
DB=$P/data/lore_v2/lore_v2.db

say() { echo "[$(date +%H:%M:%S)] $*"; }

if [ "${1:-}" = "--rollback" ]; then
  say "回滚：关掉开关 + 还原插件"
  $PY - <<'PY'
import sqlite3
con = sqlite3.connect('/opt/qq-roleplay-bot/data/bot.db')
con.execute("INSERT INTO settings(key,value) VALUES('lore_v2_enabled','false')"
            " ON CONFLICT(key) DO UPDATE SET value='false'")
con.commit(); con.close()
print("  lore_v2_enabled=false")
PY
  for f in $P/plugins/roleplay/huimou.py $P/plugins/roleplay/demiurge.py; do
    last=$(ls -t "$f".bak.lorev2.* 2>/dev/null | head -1)
    if [ -n "$last" ]; then cp -a "$last" "$f"; say "  已还原 $f ← $(basename "$last")"; fi
  done
  systemctl restart qq-roleplay-bot
  sleep 8
  systemctl is-active qq-roleplay-bot
  exit 0
fi

say "0) 前置检查"
[ -f "$DB" ] || { echo "  ✗ 库不存在：$DB"; exit 1; }
$PY - <<PY
import sqlite3
con = sqlite3.connect('file:$DB?mode=ro', uri=True)
d = con.execute('SELECT COUNT(*) FROM doc').fetchone()[0]
c = con.execute('SELECT COUNT(*) FROM chunk').fetchone()[0]
print('  库：%d 篇 / %d 切片' % (d, c))
PY

say "1) 权限归位（机器人跑在 admin 下；WAL 需要目录可写）"
chown -R admin:admin $P/data/lore_v2 $P/lore_v2 2>/dev/null
chmod 755 $P/data/lore_v2
chmod 644 $DB* 2>/dev/null
ls -la $P/data/lore_v2 | sed 's/^/  /'

say "2) 以 admin 身份验证可读（这一步失败就绝不继续）"
if su -s /bin/bash admin -c "cd $P && $PY -c \"
import sys; sys.path.insert(0,'$P')
from core import lore_v2
print('  available=', lore_v2.available())
print('  stats=', lore_v2.stats())
rows = lore_v2.search('gi', '钟离', limit=3)
print('  检索 钟离 →', len(rows), '片', sum(len(r['content']) for r in rows), '字符')
rows = lore_v2.search('hsr', '流萤', limit=3)
print('  检索 流萤 →', len(rows), '片', sum(len(r['content']) for r in rows), '字符')
\""; then
  say "  ✓ admin 可读且检索正常"
else
  echo "  ✗ admin 读不了，停止上线"; exit 1
fi

say "3) 打插件补丁"
$PY $P/lore_v2/patch_lore_v2.py --apply || { echo "  ✗ 补丁失败"; exit 1; }

say "3b) 补丁后语法自检（上次就是漏了这步，把角色扮演插件搞挂过）"
if $PY -m py_compile $P/plugins/roleplay/huimou.py $P/plugins/roleplay/demiurge.py; then
  say "  ✓ 语法通过"
else
  echo "  ✗ 语法不通过，立刻还原并中止"
  for f in $P/plugins/roleplay/huimou.py $P/plugins/roleplay/demiurge.py; do
    last=$(ls -t "$f".bak.lorev2.* 2>/dev/null | head -1)
    [ -n "$last" ] && cp -a "$last" "$f" && echo "    已还原 $f"
  done
  exit 1
fi

say "3c) 运行时导入自检（在机器人环境里真跑一次检索）"
if su -s /bin/bash admin -c "cd $P && $PY lore_v2/test_integration.py" >/tmp/lorev2_integ.log 2>&1; then
  say "  ✓ 集成自检通过"; tail -3 /tmp/lorev2_integ.log | sed 's/^/    /'
else
  echo "  ✗ 集成自检失败："; tail -8 /tmp/lorev2_integ.log | sed 's/^/    /'
  echo "  正在回滚..."
  for f in $P/plugins/roleplay/huimou.py $P/plugins/roleplay/demiurge.py; do
    last=$(ls -t "$f".bak.lorev2.* 2>/dev/null | head -1)
    [ -n "$last" ] && cp -a "$last" "$f" && echo "    已还原 $f"
  done
  exit 1
fi

say "4) 打开开关"
$PY - <<'PY'
import sqlite3
con = sqlite3.connect('/opt/qq-roleplay-bot/data/bot.db')
for k, v in (('lore_v2_enabled', 'true'), ('lore_v2_budget', '5000')):
    con.execute("INSERT INTO settings(key,value) VALUES(?,?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
con.commit(); con.close()
print("  lore_v2_enabled=true, lore_v2_budget=5000")
PY

say "5) 重启机器人"
systemctl restart qq-roleplay-bot
sleep 10
systemctl is-active qq-roleplay-bot
say "6) 启动日志（应无 Traceback）"
journalctl -u qq-roleplay-bot --since '1 min ago' --no-pager 2>/dev/null | grep -iE 'error|traceback|failed' | tail -5 || echo "  无错误"
journalctl -u qq-roleplay-bot -n 6 --no-pager | cut -c1-150
say "完成。回滚：bash $0 --rollback"
