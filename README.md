# 米游宇宙角色扮演机器人

基于 NoneBot2 与 OneBot V11 的 QQ 群聊 / 私聊角色扮演机器人。支持可编辑角色卡、原神 / 崩坏：星穹铁道 / 绝区零剧情考据、双引擎 AI 生图、视频解析、跨群用户印象和网页管理后台。

> 本仓库保存的是**程序源码与部署脚本**。角色数据库、语料库、对话、Cookie、API 密钥和生成图片等运行数据不会提交到 GitHub。

## 功能一览

- **角色扮演**：从网页后台创建、导入和管理人设，按群或私聊切换角色；角色卡与世界观分开维护。
- **剧情考据**：`/灰眸` 查询原神、`/德谬歌` 查询崩铁、`/fairy` 查询绝区零。Agent 可搜索本地语料、精读原文、核对来源，并在需要时查询实时资料。
- **双引擎生图**：普通 `画：` 请求优先使用 Gemini 图片模型与角色官方立绘参考图；无法生成时可降级至 Anima。可用 `精画：`、`自由画：` 手动指定引擎。
- **图片改图**：回复或附带图片并发送 `改图：<修改要求>`，使用 Gemini 图生图生成修改稿。
- **视频与图文**：解析 B 站短链与视频、小红书视频或图文、LOFTER 等支持的链接；下载和发送范围可配置。
- **跨群用户追踪与关系记忆**：以 QQ 号关联用户在不同群的活动；关系与好感按「角色 + QQ 号」保存。
- **网页管理后台**：查看运行状态、管理人设与视觉档案、编辑模型和功能配置、查看实时日志及健康巡检结果。
- **维护工具**：包含语料增量采集、索引更新、视觉档案同步与数据库维护脚本。

## 系统架构

```text
QQ 客户端
  └─ SnowLuma / 兼容 OneBot V11 的协议端
       └─ WebSocket 反向连接到 NoneBot2
            ├─ plugins/roleplay/  群聊、私聊、角色切换、生图和解析命令
            ├─ core/             LLM、检索、记忆、绘图、视频和数据库逻辑
            ├─ franchise/        官方角色资料采集与人设同步
            ├─ lore_v2/          原神 / 崩铁剧情考据语料构建工具
            └─ web_admin/        FastAPI 管理后台
```

运行需要 QQ 协议端保持登录，并通过 OneBot V11 反向 WebSocket 连接机器人。仓库不包含 SnowLuma 或其他协议端的安装包和账号登录数据。

## 环境要求

- Linux 服务器；建议 Python 3.11。
- 可用的 QQ 协议端，并启用 OneBot V11 反向 WebSocket。
- Python 依赖：`requirements.txt`；可选功能可能需要 `requirements_full.txt` 中的包。
- 视频处理需要 `yt-dlp` 和 `ffmpeg`。
- 档案卡图片渲染需要 Playwright Chromium 及系统中文字体。
- 运行时 SQLite 数据目录应位于服务器持久化磁盘。

## 安装与启动

以下示例在 Linux shell 中执行。请在服务器上自行准备协议端、LLM/API 账号及所需的外部服务。

```bash
git clone <repository-url> qq-roleplay-bot
cd qq-roleplay-bot
python3.11 -m venv venv
. venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

创建本地 `.env`。至少需要按实际部署填写 NoneBot Web 服务、数据库路径与独立的后台令牌：

```dotenv
DRIVER=~fastapi+~httpx
HOST=127.0.0.1
PORT=8080
LOG_LEVEL=INFO
BOT_DB_PATH=data/bot.db
WEB_ADMIN_TOKEN=请在本机生成一个独立的长随机字符串
```

之后启动：

```bash
mkdir -p data logs
python bot.py
```

正式部署建议用 systemd 管理进程，并让反向代理或防火墙只开放实际需要的端口。把 `.env`、数据库、Cookie 和参考图缓存保存在有权限控制的运行目录中。

### OneBot 连接

在协议端将 OneBot V11 **反向 WebSocket** 指向：

```text
ws://<机器人服务器地址>:8080/onebot/v11/ws
```

如果通过 Nginx、隧道或容器网络连接，需相应调整地址和转发配置。不要把 OneBot HTTP Token、VNC 密码或后台令牌写进仓库。

### 初次配置

1. 启动机器人并打开网页管理后台。
2. 在「模型与考据」配置主 LLM 与 Agent API 地址、模型和密钥。
3. 在「画图与功能」配置绘图引擎及 OneBot / 视频解析选项。
4. 在「角色管理」导入角色卡，或创建并分配角色库。
5. 在「运行总览」检查 QQ 登录状态、API 连通性和数据库状态。

API 地址、模型选择和具体功能依赖部署者可使用的服务与账号；仓库不附带可直接使用的密钥。

## 常用命令

在 QQ 群中 @机器人，或私聊机器人：

| 命令 | 用途 |
|---|---|
| `/切换 <角色名>` | 切换当前群或私聊中的角色；支持视觉库中配置的角色别名 |
| `/角色列表` | 查看可用人设 |
| `/好感` | 查看当前角色与你的关系记录 |
| `/追踪 <QQ号或昵称>` | 管理员查看某个 QQ 号的跨群足迹 |
| `画：<描述>` | 智能双引擎生图 |
| `精画：<描述>` | 强制 Gemini 图片模型与角色参考图 |
| `自由画：<描述>` | 强制 Anima 生图引擎 |
| `改图：<要求>` | 附图或回复图片后进行图生图修改 |
| `正向提示词：<英文 tags>` | 将英文提示词直接交给生图引擎 |
| `画图信息` | 查看当前会话最近一次生图使用的模型与提示词 |
| `/灰眸 <问题>` | 原神剧情与设定考据 |
| `/德谬歌 <问题>` | 崩铁剧情与设定考据 |
| `/fairy <问题>` | 绝区零剧情与设定考据 |
| `/总结` | 总结当前群近期聊天 |

部分命令受管理员权限、群范围设置或对应 API 配置影响。以 `plugins/roleplay/handlers.py` 及后台当前配置为准。

## 数据与备份

`.gitignore` 排除了 `.env`、`data/`、`logs/`、`emojis/`、数据库文件、Cookie、缓存和虚拟环境。部署和升级前应独立备份这些运行数据，尤其是：

- `data/bot.db`：角色、设置、会话、记忆、好感度与跨群追踪数据。
- `data/lore_v2/`、`data/gi_corpus/`、`data/hsr_corpus/`、`data/zzz_corpus/`：检索语料及索引。
- `data/char_refs/`、`data/char_tag_cache.json`：绘图参考图及在线标签缓存。
- `.env`、站点 Cookie 与其他部署密钥：仅保存到可信的秘密管理或离线备份位置。

恢复数据库时，请先停止机器人进程，并一并检查 SQLite WAL 文件，再恢复备份。

## 语料与视觉档案维护

项目提供的工具按需运行；完整抓取可能耗时较久或受上游站点限流。

```bash
# 更新视觉档案中的官方立绘 URL 和角色资料
python tools/build_char_visuals.py

# 给部分非米游热门角色补充标签与参考图
python tools/enrich_non_hoyo_visuals.py

# 更新语料 / 索引（按工具帮助和项目维护脚本的顺序执行）
python tools/fetch_zzz_official.py --help
python tools/fetch_bwiki.py --help
```

自动定时脚本 `tools/weekly_sync.sh` 和 `tools/db_maintain.py` 面向已部署的 Linux 服务器路径，执行前请检查脚本内路径、权限、crontab 时间与备份策略。

## 测试与验证

项目包含若干 Python 测试脚本，例如：

```bash
python tests/test_agent_tools.py
python -m compileall -q bot.py core plugins web_admin
```

部分集成工具会访问外部 API、需要有效的本地配置或可能写入运行数据库；运行前请阅读对应脚本说明。不要在公开 CI 日志中输出密钥或用户消息内容。

## 安全说明

- 不要提交 `.env`、API 密钥、OneBot Token、Cookie、备份数据库、群聊导出或用户隐私数据。
- `WEB_ADMIN_TOKEN` 应独立于 SSH、root、VNC 等其他密码。
- 管理后台、VNC、WebUI 和 OneBot HTTP/WebSocket 应通过防火墙、私网或受信任的反向代理限制访问。
- 跨群追踪以 QQ 号关联群内公开发言。部署者应限制后台权限、日志保留时间和数据库访问权限，并仅用于机器人需要的上下文连续性。
- 在线检索和外部绘图服务可能会收到用户提交的查询或图像；部署时应向使用者说明并按自身隐私要求配置。

## 代码目录

```text
core/                 数据库、LLM、考据、记忆、绘图、视频解析等核心逻辑
plugins/roleplay/      QQ 聊天命令与互动功能
plugins/special/       特殊互动模式
web_admin/             FastAPI 管理后台
franchise/             官方角色资料同步与验证
lore_v2/               原神 / 崩铁考据语料工具
 tools/                数据构建、同步、检查及运维脚本
tests/                 测试脚本
```

## 贡献

欢迎提交 Issue 或 Pull Request。涉及聊天行为、数据 schema、提示词、同步和删除逻辑的改动，请说明对现有数据库与运行配置的影响，并避免附上真实用户数据或密钥。
