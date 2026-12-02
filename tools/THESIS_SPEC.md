# 小论文编写规范（灰眸/德谬歌知识库扩充）

## 目标
为 QQ 角色扮演机器人的 lore_v2 语料库**新增小论文体文档**：
- 灰眸（原神，world="gi"）与德谬歌（崩铁，world="hsr"）
- 目标总量 15~30 万字，每篇 2500~3500 字
- 带学术结构：摘要 / 引言 / 一、二、三… / 结论 / 延伸
- **正文里不写出处**（不要写〔原文〕〔二手〕、不要写「据某某文档」「资料来源」）
- 内容基于游戏设定，可以做结构性分析与推论，但不要编造不存在的剧情细节

## 文件格式（严格遵守）

新建 `/opt/qq-roleplay-bot/tools/theses_<批次名>.py`：

```python
# -*- coding: utf-8 -*-
"""小论文：<主题方向>。"""
from __future__ import annotations

THESES_<批次名大写> = [

dict(
    path="thesis/gi/<slug>",                    # gi 或 hsr；slug 用英文或拼音，唯一
    title="<标题>",
    summary="<摘要，100~200 字，说明本文讨论什么、结论是什么>",
    world="gi",                                 # gi 或 hsr
    canon_version="7.1.0",                      # gi 用 7.1.0；hsr 用 4.6
    content="""## 摘要

<摘要正文>

## 引言

<引出问题>

## 一、<小标题>

<正文>

## 二、<小标题>

<正文>

## 三、<小标题>

<正文>

## 结论

<收束>

## 延伸

<可选的延展讨论>""",
),

dict(...),
]
```

**注意**：
- 列表变量名必须是 `THESES_<你的批次名大写>`
- `content` 用三引号，小节标题用 `## `
- 文件必须能 `python -m py_compile` 通过
- `path` 全局唯一，不要与已有重复

## 内容质量要求（关键）

### ✅ 要这样写
- **结构性分析**：不是复述剧情，而是分析「为什么是这个结构」「各部分如何互相支撑」
- **有判断**：每篇要有明确的论点（摘要里点出），正文为这个论点提供论证
- **有边界**：明确说清哪些是材料支持的、哪些是推论。**不要为了显得完整而硬编**
- **有层次**：从原始表述 → 世界观呼应 → 现实原型（如适用），分层讨论
- **语言平实**：学术随笔的语体，不要抒情、不要网络用语、不要「让我们一起来探索」

### ❌ 不要这样写
- 不要写任何出处标注（〔原文〕〔二手〕、文件名、「资料来源」章节）
- 不要空泛赞美（「震撼」「精彩」「神来之笔」）
- 不要编造具体剧情细节（没有材料支撑的对话、事件、角色关系一律不写）
- 不要复述百科式的条目内容（那是 wiki 的活，不是论文的活）
- 不要写成游戏攻略或设定罗列

### 论点的写法（示例）
差：`芙宁娜是一个很有魅力的角色，她的故事令人感动`
好：`芙宁娜这一形象的核心张力在于「扮演神明的凡人」与「被神明选中的凡人」两种身份的重叠，
本文要讨论的是：这种重叠如何使得她的骗局在伦理上无法被简单评判`

## 选题原则
- **优先选有结构性话题的**：体系、机制、母题、权力结构、哲学命题
- **避免纯角色介绍**（那是图鉴的活）
- **可以写角色，但要写角色的结构性意义**，不是生平
- **跨文明的对比**（如提瓦特的神权结构与现实原型）是很好的角度

## 禁止重复
写之前先跑这条，看已有 thesis 的 path 和标题：

```bash
ssh -i C:\Users\19542\.ssh\dsh_tunnel root@62.234.114.96 \
  "cd /opt/qq-roleplay-bot && grep -h 'path=\"thesis' tools/theses_*.py 2>/dev/null | sed 's/.*path=\"//;s/\",.*//' | sort"
```

## 写完自检

```bash
cd /opt/qq-roleplay-bot
./venv/bin/python -m py_compile tools/theses_<批次名>.py
./venv/bin/python - <<'PY'
import sys, importlib
sys.path.insert(0,'/opt/qq-roleplay-bot/tools')
m = importlib.import_module('theses_<批次名>')
mod = [a for a in dir(m) if a.startswith('THESES_')][0]
data = getattr(m, mod)
total = 0
for t in data:
    for k in ('path','title','summary','world','content'):
        assert t.get(k), f"缺字段 {k}: {t.get('title')}"
    total += len(t['content'])
    assert len(t['content']) >= 2000, f"太短: {t['title']} {len(t['content'])}"
print("OK", len(data), "篇", total, "字")
PY
```

## 回报
篇数、总字数、每篇标题与字数、自检结果。不需要贴正文。
