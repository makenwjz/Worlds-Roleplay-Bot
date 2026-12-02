# -*- coding: utf-8 -*-
"""核对人格导入结果：数量、被替换角色的新正文、以及 prompt 体积变化。"""
import sqlite3

con = sqlite3.connect('/opt/qq-roleplay-bot/data/bot.db')
con.row_factory = sqlite3.Row
c = con.cursor()

print('=== 1. 角色总数与来源分布 ===')
print('   总数：%d' % c.execute("select count(*) from personas").fetchone()[0])
for r in c.execute("select coalesce(source,'?') s, count(*) n from personas group by s order by n desc"):
    print('   %-14s %4d' % (r['s'], r['n']))

print()
print('=== 2. 站点导入的角色（source=zhiyegongwen）===')
rows = c.execute("""select id,name,library,length(system_prompt) plen from personas
                    where source='zhiyegongwen' order by library, name""").fetchall()
print('   共 %d 个' % len(rows))
for r in rows[:8]:
    print('   id=%-4s %-12s %-14s 人设 %6d 字' % (r['id'], r['name'], r['library'], r['plen']))
print('   …')
for r in rows[-6:]:
    print('   id=%-4s %-12s %-14s 人设 %6d 字' % (r['id'], r['name'], r['library'], r['plen']))

print()
print('=== 3. 被替换角色的对比（备份 vs 现状）===')
import json
bak = json.load(open('/opt/qq-roleplay-bot/data/personas-backup-20260925171513.json', encoding='utf-8'))
print('   备份 %d 条' % len(bak))
for old in bak[:6]:
    now = c.execute("select length(system_prompt) l, source s from personas where id=?",
                    (old['id'],)).fetchone()
    print('   %-10s 人设 %5d → %5d 字   source %s → %s' % (
        old['name'], len(old['system_prompt'] or ''), now['l'], old['source'], now['s']))

print()
print('=== 4. prompt 体积影响（一次群聊回复的 system prompt 估算）===')
# 复现 llm.chat 的拼装：identity + jailbreak + system_prompt + living + BEHAVIOR_PROMPT
row = c.execute("""select name, length(system_prompt) sp from personas
                   where source='zhiyegongwen' and library='原神'
                   order by length(system_prompt) desc limit 1""").fetchone()
new_len = row['sp']
old_avg = c.execute("""select avg(length(system_prompt)) a from personas
                       where source='genshin' and source<>'zhiyegongwen'""").fetchone()['a']
print('   导入前：本地原神角色平均人设 %d 字' % (old_avg or 0))
print('   导入后：站点人格最大 %d 字（%s）' % (new_len, row['name']))
print('   估算：单次请求人设部分从约 %.0f 字 → 约 %d 字（约 %.1f 倍）' % (
    old_avg or 0, new_len, new_len / max(1, old_avg or 1)))
tok = int(new_len * 0.75)   # 中文大致 0.7~0.8 token/字
print('   粗算人设部分约 %d tokens（中文按 0.75 token/字）' % tok)

print()
print('=== 5. 崩坏3 库 ===')
for r in c.execute("select id,name,length(system_prompt) l from personas where library='崩坏3'"):
    print('   id=%-4s %-10s %6d 字' % (r['id'], r['name'], r['l']))
con.close()
