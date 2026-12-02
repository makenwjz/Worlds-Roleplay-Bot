# 剧情 / 世界观数据库 v2 —— 流水线与运维说明

> 目标：给**灰眸（原神）**和**德谬歌（崩铁）**提供「剧情 + 世界观设定」的可检索数据库。
> 关键改动：检索单位从**整篇文档**改成 **400~900 字切片**。
> 旧路径最坏一次提问注入 272,813 字符（问「若娜瓦」），新路径固定 ≤5,000 字符。

---

## 一、文件清单（`/opt/qq-roleplay-bot/lore_v2/`）

| 文件 | 作用 |
|---|---|
| `lore_lib.py` | schema（doc / chunk / chunk_fts / entity / build_log）+ 中文感知切片器 |
| `build_hsr.py` | 崩铁抽取（yatta 官方接口 + wiki 考据 + 术语） |
| `build_gi.py` | 原神导入（归档官方库 + 线上 wiki） |
| `build_gi_quest.py` | 原神剧情任务（yatta quest，含剧情梗概与对白） |
| `patch_lore_v2.py` | 给 huimou.py / demiurge.py 打接入补丁（锚点精确匹配 + 自动备份） |
| `rollout_lore_v2.sh` | 一键上线 / `--rollback` 一键回滚 |
| `verify_lore.py` | 覆盖度 + 检索效果验收 |
| `compare_and_coverage.py` | 新旧路径注入量对比 + 角色覆盖度 |
| `sample_gi_test.py` | 用样本在临时库验证切片质量（不污染主库） |
| `smoke_v2.py` | 冒烟测试运行时接口 |

数据库：`/opt/qq-roleplay-bot/data/lore_v2/lore_v2.db`
运行时接口：`/opt/qq-roleplay-bot/core/lore_v2.py`（插件从这里读）

> ⚠️ `lore_v2/` 下的 `.py` **全部只用英文注释**会踩坑：这台机器的 shell 是
> Windows PowerShell 5.1（本地编辑时），远程执行用 bash。脚本本身 UTF-8 传输没问题。

---

## 二、数据源（全部实测可用）

### 原神（灰眸）
| 来源 | 内容 | 规模 |
|---|---|---|
| 归档官方库 | 对话 24,811 / 角色 165 / 书籍 1,491 / 字幕 267 / 材料 5,028 / 圣遗物 4,008 / 章节 429 / 武器 261 … | 39,916 篇（过阈值后） |
| 线上 wiki 库 | B站Wiki 8,644 + 日月全事 358 | 9,002 篇 |
| yatta quest | 1712 个剧情任务（梗概 + 对白 + 任务步骤） | 1,712 篇 |
| yatta avatar/book | 角色档案、书籍（与上面重复，默认不导） | — |

归档库位置（**不要原地修改**）：
`data/archive/20260928-1951/legacy/gi_corpus.official-710-20260926090645.db`

### 崩铁（德谬歌）
| 来源 | 内容 | 规模 |
|---|---|---|
| yatta `avatar` | 官方介绍 + 角色故事 + **全部官方语音** | 98 篇 |
| yatta `book` | 游戏内书籍原文 | 828 条 |
| yatta `message` | **短信/对话剧情**（含玩家选项） | 228 条 |
| yatta `item` / `equipment` / `relic` | 道具来历 / 光锥描述 / 遗器故事 | 780 / 170 / 62 |
| theBowja（gh-proxy 镜像） | 世界观术语、命途定义 | 421 条 |
| 本地 wiki 库 | B站Wiki | 4,187 篇 |

**已知缺口**：崩铁的**主线任务对白原文**没有可靠源 —— 社区经典解包库
`Dimbreath/StarRailData` 已被 DMCA 下架（GitHub 返回 451 blocked）。
现在靠短信剧情 + wiki 剧情页 + 官方角色语音补，覆盖不到的部分需另找来源。

---

## 三、怎么重跑

```bash
cd /opt/qq-roleplay-bot/lore_v2

# 崩铁（约 40 分钟，2166 个请求）
nice -n 19 /opt/qq-roleplay-bot/venv/bin/python build_hsr.py --types terms,book,message,item,equipment,relic,wiki

# 原神官方库 + wiki（纯本地，约 20 分钟）
nice -n 19 /opt/qq-roleplay-bot/venv/bin/python build_gi.py

# 原神剧情任务（并发 4，约 10 分钟）
nice -n 19 /opt/qq-roleplay-bot/venv/bin/python build_gi_quest.py --workers 4
```

**可断点续跑**：`doc.path` 已存在即跳过，中途断掉直接重跑即可。

### 踩过的坑（重跑时会遇到）

1. **`raw.githubusercontent.com` 从这台腾讯云机器完全不通**（v4/v6 都超时，
   进程会卡在 IPv6 SYN-SENT）。`build_hsr.py` 里已强制 IPv4 并改走 `gh-proxy.com` 镜像。
2. **trigram 要求查询 ≥3 字**。中文人名多为 2 字（流萤/黄泉/钟离），
   走不了 FTS 只能 LIKE，**默认无序**，会答成别人。所以 `core/lore_v2.py`
   做了「标题全等 > 小节全等 > entity 表精确命中 > 标题包含 > 正文」分层。
3. 官方解包数据里混着编辑器测试文本（`$UNRELEASED` / `$HIDDEN`），
   `lore_lib.strip_test_lines()` 会在入库时剥掉。

---

## 四、上线与回滚

```bash
bash /opt/qq-roleplay-bot/lore_v2/rollout_lore_v2.sh            # 上线
bash /opt/qq-roleplay-bot/lore_v2/rollout_lore_v2.sh --rollback # 回滚
```

上线脚本会依次：
1. 权限归位（机器人跑在 `admin` 下；WAL 需要目录可写）
2. **以 `admin` 身份实跑一次检索**（读不到就中止，绝不带病上线）
3. 打插件补丁（自动备份 `*.bak.lorev2.<时间戳>`）
4. 打开开关 `settings.lore_v2_enabled=true`、`lore_v2_budget=5000`
5. 重启机器人并检查日志

开关是纯设置项，**关掉即回旧路径**（旧库文件从未改动）。

---

## 五、数据库结构

```sql
doc(id, world, kind, source, canon_version, src_id, path UNIQUE, title, url, chars, chunks, fetched_at)
chunk(id, doc_id, ord, heading, text, chars)
chunk_fts  -- FTS5(text, heading) content='chunk' → 正文只存一份，不复制
entity(name, world, kind, doc_id, chunk_id)   -- 两字人名的精确命中
build_log(ts, step, detail)
```

`kind`：quest / dialogue / character / book / subtitle / document / chapter /
npc / lightcone / relic / weapon / loading / achievement / lore / wiki / bbs

`source`：`official-excel` / `official-yatta` / `official-curated`（官方，检索优先）
与 `wiki-bwiki` / `wiki-riyue` / `wiki-moegirl`（社区考据，降权）
