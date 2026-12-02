# -*- coding: utf-8 -*-
"""修「白沙皇」事件：planner 把域判成 guji，百科库被整段跳过，模型凭记忆答成别的作品。

链路复盘（2026-09-26 09:46 麦卡恩 /灰眸 白沙皇）：
  1. plan("白沙皇") → world=guji  ← 古籍库里真有《白沙语录》《陈白沙集》（明·陈献章）
  2. 旧条件 `world in ("gi", "none")` 把 collect_corpus 挡掉 → 原神百科库一次没查
  3. collect_akasha("guji") 返回的是明代古籍元数据，跟原神毫无关系
  4. global_lore 里只有绝区零/Re0，命中 0
  5. 证据是一堆无关资料，模型被要求「尽可能详细」，于是凭记忆写了一整篇别的作品的设定

两处修改：
  A. 本地百科库**不再受 world 约束**——先查，命中就说明域判错了，直接把 world 纠正成 gi
  B. 输出规则加一条硬红线：资料里没有的不许写，尤其不许凭记忆补同名异作品的设定
"""
from __future__ import annotations

import ast
import shutil
import sys
import time

P = "/opt/qq-roleplay-bot/plugins/roleplay/huimou.py"
src = open(P, encoding="utf-8").read()
n = 0


def sub(old, new, tag):
    global src, n
    if new in src:
        print("  [skip] %s 已打过" % tag)
        return
    if src.count(old) != 1:
        print("  [FAIL] %s 锚点出现 %d 次" % (tag, src.count(old)))
        sys.exit(1)
    src = src.replace(old, new)
    n += 1
    print("  [ok]   %s" % tag)


# ── A. 百科库不再受 world 约束 ────────────────────────────────
sub(
    '''    # 本地库是原神专用的（《日月全事》百科）：world 判成 none 时也查一次，
    # 判错域不该让本地资料白白丢掉。
    corpus_docs = collect_corpus(keywords, max_docs) if (use_corpus and world in ("gi", "none")) else []
    if corpus_docs:
        ak_docs, upstream_ok = [], True''',
    '''    # 本地库是原神专用的（《日月全事》百科），而且是**按关键词**命中的。
    # 所以不管 planner 判成哪个域都先查一遍 —— 判错域的代价太大。
    # 实测（2026-09-26 「白沙皇」）：planner 判成 guji（古籍里真有《白沙语录》），
    # 旧条件把百科库整段跳过，模型没资料可依，凭记忆答成了一整篇别的作品。
    corpus_docs = collect_corpus(keywords, max_docs) if use_corpus else []
    if corpus_docs:
        if world != "gi":
            logger.info(f"[灰眸] {session_id} 本地百科命中 {len(corpus_docs)} 篇，"
                        f"域由 {world} 纠正为 gi")
            world = "gi"
        ak_docs, upstream_ok = [], True''',
    "百科库不受 world 约束 + 命中即纠正域",
)

# ── B. 输出规则加硬红线 ──────────────────────────────────────
sub(
    '''- 分段用【小标题】、或者「一、二、三」、或者 1. 2. 3.，用空行隔开。
- **不要写「（出处：xxx 第X行）」这类行号标注，也不要写资料的文件名。**''',
    '''- 分段用【小标题】、或者「一、二、三」、或者 1. 2. 3.，用空行隔开。
- **最重要的一条：只讲检索到的资料里有的内容。** 资料里没有的，一律不要写；
  绝不要用自己的记忆去补，更不要把「同一个名字但属于另一部作品」的设定写进来
  （实测过：问原神的某个名号，检索没命中，模型就写了一整篇崩坏3的内容交差）。
  如果这次给的资料跟问题根本对不上，就直接说「本次没有检索到对应的档案」，
  给出 2~3 个更具体的检索方向，然后停住。**宁可答得短，也不要答错。**
- **不要写「（出处：xxx 第X行）」这类行号标注，也不要写资料的文件名。**''',
    "输出规则·资料优先红线",
)

sub(
    '''- **尽可能详细是硬要求**：''',
    '''- **在资料充足的前提下，尽可能详细**：''',
    "详细要求限定在资料充足时",
)

if not n:
    print("无需改动")
    sys.exit(0)
shutil.copy2(P, P + ".bak-%s" % time.strftime("%Y%m%d%H%M%S"))
open(P, "w", encoding="utf-8").write(src)
ast.parse(open(P, encoding="utf-8").read())
print("语法 OK")
