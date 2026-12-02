#!/bin/bash
# 原神 wiki 抓取循环。单独成文件，避免和「杀进程」的脚本写在同一个命令里
# —— 同一个命令里出现进程名的话，pgrep/pkill 会把执行中的自己一起杀掉。
source /opt/qq-roleplay-bot/venv/bin/activate
cd /opt/qq-roleplay-bot
echo $$ > /tmp/gi_loop.pid
for i in $(seq 1 80); do
  echo "########## 第 $i 轮 $(date +%H:%M:%S) ##########"
  python tools/fetch_bwiki.py --site ys 2>&1 \
    | grep -E '已列出|列完|续列|共 |剔除|已入库|入库 |完成|中断|失败|本地库'
  python - <<'PY'
import json, sys, sqlite3
sys.path.insert(0, '/opt/qq-roleplay-bot')
d = json.load(open('/opt/qq-roleplay-bot/data/gi_corpus/.titles_ys.json', encoding='utf-8'))
n, done = (len(d), False) if isinstance(d, list) else (len(d.get('titles') or []), bool(d.get('done')))
c = sqlite3.connect('/opt/qq-roleplay-bot/data/gi_corpus/gi_corpus.db')
got = c.execute("select count(*) from docs where type='B站Wiki'").fetchone()[0]
print('  条目 %d / done=%s / 原神WIKI 入库 %d 篇' % (n, done, got))
if done and got >= 3000:
    open('/tmp/gi_done', 'w').write('ok')
    sys.exit(7)
PY
  [ $? -eq 7 ] && echo "=== 原神抓取完成 ===" && break
  sleep 20
done
