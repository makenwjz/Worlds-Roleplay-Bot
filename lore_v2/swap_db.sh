#!/usr/bin/env bash
# swap_db.sh —— 把干净重建的新库切换上线（旧库保留可回滚）
#   bash swap_db.sh            # 校验 + 切换 + 重启
#   bash swap_db.sh --rollback # 回滚到切换前的库
set -u
P=/opt/qq-roleplay-bot
D=$P/data/lore_v2
LIVE=$D/lore_v2.db
NEW=$D/lore_v2.new.db
PY=$P/venv/bin/python
say() { echo "[$(date +%H:%M:%S)] $*"; }

if [ "${1:-}" = "--rollback" ]; then
  OLD=$(ls -t $D/lore_v2.db.pre-rebuild.* 2>/dev/null | head -1)
  [ -n "$OLD" ] || { echo "找不到切换前的备份"; exit 1; }
  say "回滚：$LIVE ← $OLD"
  mv "$LIVE" "$D/lore_v2.db.bad.$(date +%s)"
  mv "$OLD" "$LIVE"
  chown admin:admin "$LIVE" "$LIVE"-wal "$LIVE"-shm 2>/dev/null
  systemctl restart qq-roleplay-bot && sleep 8 && systemctl is-active qq-roleplay-bot
  exit 0
fi

say "0) 校验新库"
[ -f "$NEW" ] || { echo "  ✗ 新库不存在：$NEW"; exit 1; }
$PY - <<PY
import sqlite3, sys
sys.path.insert(0, "$P")
from core import lore_v2 as RT
con = sqlite3.connect("file:$NEW?mode=ro", uri=True)
d = con.execute("SELECT COUNT(*) FROM doc").fetchone()[0]
c = con.execute("SELECT COUNT(*) FROM chunk").fetchone()[0]
if c < 100000:
    print("  ✗ 切片数异常（%d），拒绝切换" % c); sys.exit(1)
meta = sum(1 for (t,) in con.execute("SELECT text FROM chunk") if RT._meta_only(t or ""))
print("  新库：%d 篇 / %d 片 / 纯元数据 %.1f%%" % (d, c, 100.0 * meta / c))
if 100.0 * meta / c > 8.0:
    print("  ✗ 纯元数据比例过高，拒绝切换"); sys.exit(1)
con.close()
PY
[ $? -eq 0 ] || { echo "  ✗ 校验未通过，中止"; exit 1; }

STAMP=$(date +%Y%m%d_%H%M%S)
say "1) 备份现网库并切换（备份后缀 .pre-rebuild.$STAMP）"
systemctl stop qq-roleplay-bot
sleep 2
mv "$LIVE" "$D/lore_v2.db.pre-rebuild.$STAMP"
mv "$NEW" "$LIVE"
rm -f "$NEW-wal" "$NEW-shm"
chown admin:admin "$LIVE" "$LIVE"-wal "$LIVE"-shm 2>/dev/null
chmod 644 "$LIVE" 2>/dev/null
ls -la "$D" | sed 's/^/  /'

say "2) 以 admin 身份验证可读 + 检索"
if su -s /bin/bash admin -c "cd $P && $PY -c \"
import sys; sys.path.insert(0,'$P')
from core import lore_v2
print('  stats=', lore_v2.stats())
for w,q in (('gi','钟离'),('hsr','流萤')):
    rows=lore_v2.search(w,q,limit=6)
    print('  %s/%s → %d 片 %d 字符' % (w,q,len(rows),sum(len(r['content']) for r in rows)))
\""; then
  say "  ✓ 通过"
else
  echo "  ✗ admin 读不了，回滚"
  mv "$LIVE" "$D/lore_v2.db.bad.$(date +%s)"
  mv "$D/lore_v2.db.pre-rebuild.$STAMP" "$LIVE"
  chown admin:admin "$LIVE"*
  systemctl start qq-roleplay-bot
  exit 1
fi

say "3) 重启机器人"
systemctl restart qq-roleplay-bot
sleep 10
systemctl is-active qq-roleplay-bot
LAST=$(systemctl show qq-roleplay-bot -p ExecMainStartTimestamp --value)
journalctl -u qq-roleplay-bot --since "$LAST" --no-pager 2>/dev/null | grep -cE 'Traceback|Failed to import|\[ERROR\]' | sed 's/^/  启动后错误数: /'
say "完成。回滚：bash $0 --rollback"
