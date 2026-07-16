# 📡 Telegram 文件监控系统

<div align="center">

**功能完善的 Telegram 消息和文件监控管理系统**

[![Python](https://img.shields.io/badge/Python-3.8+-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Version](https://img.shields.io/badge/Version-0.7.90-orange.svg)](.)

</div>

## ✨ 核心功能

### 📱 Telegram 监控
- 🔄 **频道消息监控** - 实时监控多个 Telegram 频道
- 📤 **自动转发** - 智能转发消息给指定用户
- 📥 **文件下载** - 自动下载频道文件和视频
- 🤖 **机器人链接下载** - 给 Bot 发送视频平台链接，支持 YouTube、Bilibili、Instagram、TikTok、Threads 等自动下载并回传上传到 TG，含平台化 Cookies 提示与 Telegram 兼容转码
- ☁️ **115 分享链接转存** - Bot 私聊接收 115 分享链接并转存到指定目录
- 🖼️ **TG 表情转 GIF** - Bot 私聊支持贴纸/自定义表情自动转 GIF 并回传下载
- 🎯 **关键词过滤** - 正则表达式内容过滤
- 🛡️ **下载风控** - 频道限流、重复下载冷却、文件大小和磁盘空间保护
- ⏱️ **动态下载超时** - 按文件大小动态计算超时（含上限/缓冲）并输出超时日志

### 📂 文件监控
- 👀 **目录监控** - 实时监控本地文件变化
- ☁️ **自动上传** - 新文件自动上传到 Telegram
- 🔁 **文件同步** - 支持复制/移动模式
- ✅ **智能验证** - 中途检查保证传输完整性

### 🌐 Web 管理界面
- 💎 **现代化 UI** - 渐变配色，响应式设计
- ⚙️ **可视化配置** - 无需编辑配置文件
- 📊 **实时日志** - 彩色日志，方便调试
- 🔐 **安全认证** - 用户登录保护

### 📺 追剧日历与正则同步
- 🧩 **多数据源抓取** - 支持追剧日历、猫眼票房、网播热度与 `all` 合并
- 🤖 **自动调度** - 支持间隔执行与 Cron 表达式定时同步
- ✅ **完结剔除策略** - 关键词 / TMDB / hybrid 判定，支持年份容差与置信分
- 🎬 **电影超期剔除** - 猫眼来源可按 TMDB 首映日期自动移除超期电影（天数可配）
- 🔗 **MoviePilot 联动** - 追剧白名单写入后可同步新增/删除订阅，并保护订阅状态
- 🧪 **Emby 补缺严格模式** - 可仅认 Emby 缺失标记，禁用整季/断档与 TMDB 推断补齐
- 📝 **追剧独立日志** - 支持查看、下载、清空，手动/自动执行均可追踪

## 🚀 快速开始

### 📋 环境要求

- Python 3.8+
- Telegram API 凭据（[获取地址](https://my.telegram.org)）

### ⚡ 5分钟部署

```bash
# 1. 创建并激活虚拟环境（推荐）
python3 -m venv .venv
source .venv/bin/activate

# 2. 安装依赖
pip install -r requirements.txt

# 3. 配置API（在config/.env中）
TELEGRAM_API_ID=your_api_id
TELEGRAM_API_HASH=your_api_hash

# 4. 启动Web界面
python app/app.py

# 5. 访问 http://localhost:5001/web_login
# 首次访问会引导设置初始密码（用户名默认为 admin）
```

### 🐳 Docker 一键部署

```bash
docker compose up -d
```

当前最新镜像：`y1nf0x/tg-file-monitor:0.7.90`

升级示例：

```bash
docker compose pull
docker compose up -d
```

如需固定版本，建议在 `docker-compose.yml` 中将 `image` 改为：

```
y1nf0x/tg-file-monitor:0.7.90
```

### ☁️ 115 分享链接转存（Bot）

前置条件：
- 在 Web 配置页保存 `115 Cookie`
- （可选）设置 **115 默认目标目录 CID**

使用方式（私聊 Bot）：
```
https://115.com/s/xxxx?password=yyyy cid=123456
```
或
```
xxxx-yyyy cid=123456
```

说明：
- 若链接包含多个项目，Bot 会自动全部转存
- 支持隐藏链接/文字链接、网页预览链接、带图片的消息
- 仅私聊生效（群里不处理）

### ☁️ 光鸭云盘分享转存（Bot）

前置条件：
- 在 Web 配置页保存 `光鸭 Access Token`
- （可选）设置 **光鸭默认目标目录 ID**

使用方式（私聊 Bot）：
```
https://www.guangyapan.com/s/xxxx cid=123456
```
或
```
https://www.guangyapan.com/s/xxxx gy=123456
```
或按目录路径指定：
```
https://www.guangyapan.com/s/xxxx gypath=影视/电视剧/国产剧
```

说明：
- 交互逻辑与 115 转存一致：多项目分享会自动全部转存
- `cid=目录ID` 与 `gy=目录ID` 都可临时覆盖默认目标目录
- 找不到目录 ID 时可用 `gypath=目录/子目录`，Bot 会逐级解析到真实目录 ID
- 仅私聊生效（群里不处理）

### 📺 频道监控正则（内置配置文件）

不再依赖外部 `.env`。新增内部配置文件 `config/tvchannel_filters.json`，用于监控频道的全局黑白名单（支持正则表达式）。

示例：
```json
{
  "global": {
    "whitelist": ["^(?=.*临安若梦).*$", "S\\d{2}E\\d{2}"],
    "blacklist": ["预告", "花絮"]
  },
  "channels": {
    "-1001234567890": {
      "whitelist": ["4K", "WEB-DL"],
      "blacklist": ["试看"]
    }
  }
}
```

说明：
- `global`：对所有监控频道生效
- `channels`：针对单个频道（key 为频道 ID）
- 黑名单命中直接跳过；有白名单时必须命中才处理

使用方式：
- 在「TG 采集设置」里勾选 **使用 TV 频道正则配置**（按频道启用）
```

如果你要写入“另一个容器使用的 `.env` 文件”，请先把该 `.env` 所在宿主机目录挂载到本容器。

当前示例已固定为：

```yaml
- /data/docker_app/tgto123/db:/external-env
```

重启后，在“追剧日历正则”页面里填写目标 `.env` 时应写容器内路径：`/external-env/user.env`。

## 🖥️ VPS 部署建议

### 基础检查

```bash
# 时间同步（Telethon 强依赖）
timedatectl status

# 防火墙确保放行 Web 端口
sudo ufw allow 5001/tcp
```

### 进程运行建议

- 优先使用 Docker/Compose 运行，便于重启与回滚。
- 若使用 Python 直接运行，建议配合 systemd 守护进程，避免 SSH 断开导致服务退出。
- 不要让多个进程同时占用同一个 `.session` 文件。

### 升级建议

```bash
git pull
docker compose up -d --build
```

## 📖 使用指南

### 第一次使用

1. **登录 Web 界面** (`http://localhost:5001/web_login`)
2. **Telegram 认证** - 输入手机号，填写验证码
3. **配置频道** - 添加要监控的频道 ID
4. **启动监控** - 点击"启动监控"按钮
5. **查看日志** - 实时查看运行状态

### 配置频道转发

```
配置页面 → Telegram 监控配置
- 源频道 ID: -1001234567890  (必须是负数)
- 目标用户 ID: user1,user2    (用逗号分隔)
```

### 配置文件监控

```
文件监控 → 任务管理 → 添加任务
- 源目录: /path/to/watch
- 目标目录: /path/to/sync
- 操作模式: 复制 / 移动
- 稳定时间: 10 (秒，等待文件写入完成)
```

### 机器人平台链接下载并回传 TG

```
在 Telegram 中给 Bot 发送视频平台链接（如 YouTube 等）
→ Bot 自动解析并下载
→ 完成后回传到当前 TG 会话（并输出下载进度/超时日志）
```

说明：
- 可通过 `/start` → `🍪 更新 Cookies` 上传或粘贴 `cookies.txt`；合并时会保留 Netscape `#HttpOnly_` 行，避免 Instagram / Threads 等登录态 Cookie 丢失
- YouTube、Instagram、Threads 等平台需要登录态时会按来源平台提示；敏感/不适合部分受众内容会显示内容受限提示，避免误导为 Cookies 缺失
- 上传 Telegram 前会检查视频流兼容性；全范围色彩视频会修正为 BT.709 limited range，减少上传后画面偏暗或只有声音无画面的问题

### TG 表情转 GIF（Bot）

```
给 Bot 私聊发送贴纸或自定义 emoji
→ Bot 自动下载并转换为 GIF
→ 回传 GIF 文件，可直接下载
```

## 📁 项目结构

```
tg-file-monitor/
├── app/
│   ├── app.py                 # Flask 主程序
│   ├── bot_monitor.py         # Bot 监控
│   ├── downloader_module.py   # 文件下载器
│   ├── api_115.py             # 115网盘集成
│   └── templates/             # HTML 模板
├── config/
│   ├── config.json            # 配置文件
│   └── .env                   # API 凭据
├── telegram_monitor.py        # Telegram 监控
├── file_monitor.py            # 文件监控
└── requirements.txt           # 依赖列表
```

## 🔧 高级配置

### 📺 追剧日历转正则并写入 Docker `.env`

新增脚本：`scripts/update_drama_calendar_env.py`

功能：
- 自动抓取 `https://blog.922928.de/` 最新“追剧日历”文章
- 仅处理包含“上线”或“开播”的行
- 提取 `《剧名》` 中的剧名并生成正则
- 写入一个或多个 Docker 使用的 `.env` 文件变量（默认变量名：`DRAMA_CALENDAR_REGEX`）

示例：

```bash
# 先预览（不写入）
python scripts/update_drama_calendar_env.py \
  --env-files /opt/docker/a/.env,/opt/docker/b/.env \
  --dry-run

# 确认后写入
python scripts/update_drama_calendar_env.py \
  --env-files /opt/docker/a/.env,/opt/docker/b/.env
```

可选参数：
- `--source`：数据源，`calendar`(追剧日历) / `maoyan`(猫眼票房) / `douban`(豆瓣热播美剧) / `all`(三者合并)
- `--post-url`：手动指定某篇追剧日历文章
- `--maoyan-url`：猫眼票房页面地址
- `--maoyan-top-n`：猫眼仅提取前 N 名（0 表示不限制）
- `--include-maoyan-web-heat`：猫眼来源时，同时抓取网播热度电视剧榜
- `--maoyan-web-heat-url`：猫眼网播热度页面地址（默认 `https://piaofang.maoyan.com/web-heat`）
- `--maoyan-web-heat-top-n`：网播热度仅提取前 N 名（0 表示不限制）
- `--remove-finished-after-days`：仅追剧日历生效，完结 N 天后从生成结果中移除（`-1` 不移除，`0` 立即移除）
- `--line-keywords`：行筛选关键词，默认 `上线,开播`
- `--env-key`：写入 `.env` 的变量名，默认 `DRAMA_CALENDAR_REGEX`
- `--backup`：写入前先备份原 `.env`（生成 `.bak_时间戳`）
- `--append`：将结果追加到目标变量（适合关键词白名单变量）
- `--managed-scope`：追加替换范围，`source`(默认，仅替换同数据源自动值) 或 `key`(同变量名下全部自动值)
- `--tv-filters-file`：写入内部配置 `tvchannel_filters.json`（可替代 `--env-files`）
- `--moviepilot-sync`：写入后同步到 MoviePilot 订阅（新增 + 删除 + 状态保护）
- `--moviepilot-url`：MoviePilot 地址（如 `http://127.0.0.1:3000`）
- `--moviepilot-token`：MoviePilot API Token（即 MP 的 `API_TOKEN`）
- `--moviepilot-timeout`：MoviePilot 请求超时秒数（默认 15）

写入关键词白名单示例：

```bash
python scripts/update_drama_calendar_env.py \
  --env-files /external-env/user.env \
  --env-key KEYWORD_WHITELIST \
  --append --backup

# 追剧日历：完结满14天自动从白名单中移除
python scripts/update_drama_calendar_env.py \
  --source calendar \
  --remove-finished-after-days 14 \
  --env-files /external-env/user.env \
  --env-key KEYWORD_WHITELIST \
  --append --backup
```

写入猫眼票房影片名到白名单示例：

```bash
python scripts/update_drama_calendar_env.py \
  --source maoyan \
  --maoyan-url "https://piaofang.maoyan.com/box-office?ver=normal" \
  --include-maoyan-web-heat \
  --maoyan-web-heat-url "https://piaofang.maoyan.com/web-heat" \
  --maoyan-top-n 10 \
  --maoyan-web-heat-top-n 20 \
  --env-files /external-env/user.env \
  --env-key KEYWORD_WHITELIST \
  --append --backup
```

写入 TV 白名单并联动 MoviePilot 订阅示例：

```bash
python scripts/update_drama_calendar_env.py \
  --source calendar \
  --tv-filters-file /app/config/tvchannel_filters.json \
  --append \
  --moviepilot-sync \
  --moviepilot-url "http://127.0.0.1:3000" \
  --moviepilot-token "your_moviepilot_api_token"
```

### 代理设置

Web 界面 → 配置 → 代理配置

```json
{
  "addr": "127.0.0.1",
  "port": "7890",
  "username": "",
  "password": ""
}
```

### 文件名黑名单

自动清理文件名中的推广信息：

```
配置 → 文件名黑名单 → 添加关键词
例如: "频道名称", "t.me/xxx"
```

## 🔐 安全建议

- 不要提交 `config/config.json`、`config/.env`、`*.session` 到 GitHub。
- API 凭据优先放在环境变量或 `.env`，避免硬编码。
- 建议将 Web 管理面板放在反向代理后，并限制访问来源 IP。
- 生产环境建议开启 HTTPS（如 Nginx + Let's Encrypt）。

## 💡 常见问题

<details>
<summary><b>Q: Telegram 认证失败怎么办？</b></summary>

**解决方案：**
1. 确认 API_ID 和 API_HASH 正确
2. 检查网络连接（可能需要代理）
3. 确保手机号格式正确（+86xxxxxxxxxx）
</details>

<details>
<summary><b>Q: 如何获取频道 ID？</b></summary>

**方法：**
1. 转发频道消息给 [@userinfobot](https://t.me/userinfobot)
2. Bot 会显示频道 ID（负数，如 -1001234567890）
3. 或使用 Telegram Desktop 查看频道链接
</details>

<details>
<summary><b>Q: 文件监控不生效？</b></summary>

**检查项：**
1. 源目录路径是否正确
2. 是否有读取权限
3. 稳定时间是否设置合理
4. 查看"文件监控日志"了解详情
</details>

<details>
<summary><b>Q: 出现 <code>Server sent a very old message with ID ...</code> 怎么办？</b></summary>

**原因：**
常见于系统时间漂移、NTP 未同步、或旧会话文件异常。

**处理步骤：**
1. 检查时间同步：`timedatectl status`
2. 开启 NTP：`sudo timedatectl set-ntp true`
3. 停止相关进程后重建 session（备份并删除 `config/*.session*`）
4. 重新登录 Telegram 授权
</details>

<details>
<summary><b>Q: Bot/监控启动提示数据库锁定（database is locked）？</b></summary>

**处理方式：**
1. 停止所有相关进程（Web / monitor / bot）
2. 执行仓库内脚本：`bash fix_database_lock.sh`
3. 再次启动服务并观察日志
</details>

## 🛠️ 技术栈

| 类别 | 技术 |
|------|------|
| 后端 | Python 3.8+, Flask, Telethon |
| 前端 | Bootstrap 5, JavaScript |
| 存储 | JSON 配置 |
| 部署 | Docker, Docker Compose |

## 📊 版本历史

（自动生成：`python scripts/update_version_history.py`）

<!-- AUTO-GEN:VERSION_HISTORY:START -->
### v0.7.90 (2026-07-16) - Current Version
- ✅ Added MoviePilot-inspired light and dark themes with persistent switching from the sidebar, mobile header, and dashboard
- ✅ Unified theme colors, component hierarchy, text contrast, and responsive icon layouts across configuration, extension, log, authentication, and Emby pages
- ✅ Restored Emby playback Top 20 posters by resolving media IDs from titles and loading covers through an authenticated local proxy
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.90` and updated `latest`

### v0.7.89 (2026-07-13)
- ✅ The home update-log generator now keeps the newest fix and skips semantically duplicated fix descriptions from older versions
- ✅ Docker image and GitHub Release synchronization entries are filtered so the log focuses on user-visible feature and behavior changes
- ✅ Conservative text similarity and containment checks preserve distinct additions made to the same feature
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.89` and updated `latest`

### v0.7.88 (2026-07-13)
- ✅ The home update log now includes the complete version history, showing the latest five by default with controls to expand or collapse all records
- ✅ Release history is generated from README into structured JSON so the dashboard log and documentation stay synchronized
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.88` and updated `latest`

### v0.7.87 (2026-07-13)
- ✅ Added an Update Log entry to the home dashboard, with a dialog grouped by version showing release dates, concrete changes, and GitHub Release links
- ✅ The log initially includes `v0.7.87` and `v0.7.86`, with one structured source for adding future versions
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.87` and updated `latest`

### v0.7.86 (2026-07-13)
- ✅ Synced the GitHub Release and source version to `v0.7.86`; Docker image `y1nf0x/tg-file-monitor:0.7.86` is published and `latest` now points to it
- ✅ Emby gap filling now has an independent library scope, pause/resume controls, live progress, bulk Episode-index scanning, improved missing-episode detection, aired-date validation, and suspicious-empty-result protection
- ✅ Gap filling can search MoviePilot and download resources covering missing episodes, prioritizing precise full coverage with season-pack size limits, token redaction, and submission safeguards
- ✅ Emby poster management can scan existing portrait or landscape posters, convert orientation, restore cross-page state, and delete confirmed unplayable movie items that cannot produce a preview
- ✅ Emby duplicate and organize scans now better handle split movie versions, season-level episode grouping, equal-size file filtering, and complete scans of large libraries
- ✅ Guangya now supports flash-upload JSON imports from the Web UI and Telegram Bot, including automatic media-folder creation, background progress, and unmatched-GCID counts
- ✅ Saving custom drama categories synchronizes both newly added and existing titles to MoviePilot for consistent category and subscription state

### v0.7.77 (2026-07-10)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.77` and updated `latest`
- ✅ Poster-completion scan results now use frontend pagination with at most 50 rendered cards per page, avoiding heavy all-at-once browser rendering
- ✅ In-result title location now searches across all paged results and automatically jumps to, highlights, and scrolls to matches on other pages

### v0.7.76 (2026-07-10)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.76` and updated `latest`
- ✅ The poster-completion page now restores filters, scan progress, scanned items, and existing previews after navigating away and back
- ✅ Scans or batch previews that were running when the page was left are restored as paused and can continue from the saved progress

### v0.7.75 (2026-07-10)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.75` and updated `latest`
- ✅ Batch poster-preview generation can now be paused and resumed while preserving completed and partially generated previews
- ✅ Resuming automatically reuses existing previews and continues from unfinished items

### v0.7.74 (2026-07-10)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.74` and updated `latest`
- ✅ Emby poster scanning can now be paused and resumed from its cursor so already scanned items can be completed individually or in batches first
- ✅ Removed the TV subtitle-check page, navigation entry, and legacy action submissions from Emby management

### v0.7.73 (2026-07-10)
- ✅ Synced GitHub Release source version to `v0.7.73`
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.73` and updated `latest`
- ✅ Emby management now includes manual poster completion for movies, series, and mixed-library folders, with generated images saved as `poster.jpg`; orientation is determined by image dimensions
- ✅ Poster management can list all existing posters, filter portrait or landscape images, and convert orientation for one or multiple posters
- ✅ Poster generation supports random or smart video frame extraction, uses OpenCV to prioritize faces and people, and crops output to `1000 × 1500` / `1920 × 1080`
- ✅ Generated images can be uploaded through the Emby API and written as media sidecars, with explicit mappings from Emby paths to writable container paths

### v0.7.72 (2026-07-09)
- ✅ Synced GitHub Release source version to `v0.7.72`
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.72` and updated `latest`
- ✅ Relay bridge log cards now show only the real media title in the summary, stripping overview text, share-link noise, 115 links, and release tags while keeping `share_url` visible in expanded fields for troubleshooting
- ✅ HDHive OpenAPI / Symedia bridge now carries media titles through relay requests, caches resource metadata and 115 share titles, and deduplicates local in-flight unlocks to reduce repeated upstream work
- ✅ 115 share links can now be inspected without receiving the share, and transfer logs extract cleaner media titles from message text and release file names
- ✅ Home, config, file sync, log, extension, and Emby management pages remove redundant eyebrow labels and tighten mobile/button/log-card layouts

### v0.7.51 (2026-07-06)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.51` and updated `latest`
- ✅ Relay bridge logs now render as structured cards grouped by time, level, relay, action, status, duration, path, IP, and client labels
- ✅ Relay bridge logs keep the original raw line in collapsible details and add success/warning/error/slow-request summary chips with long paths wrapping cleanly

### v0.7.50 (2026-07-06)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.50` and updated `latest`
- ✅ Final short-drama verification now prioritizes titles from the current drama-calendar/Douban-domestic batch, preventing short dramas such as `逆时追捕` from being missed when historical whitelist entries hit the verification cap first

### v0.7.49 (2026-07-06)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.49` and updated `latest`
- ✅ MoviePilot linkage now syncs by drama whitelist diff: both automatic writes and manual whitelist edits can add and delete subscriptions
- ✅ MoviePilot subscription deletion now supports both TV and movie types so web-movie entries can be removed after leaving the whitelist

### v0.7.48 (2026-07-06)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.48` and updated `latest`
- ✅ The final whitelist is now also checked with Douban short-drama verification before writing, so historical leftovers and ordinary update rows can be pruned
- ✅ Verified that `京城奇探` (20 min) and `逆时追捕` (15 min) are removed from the final drama whitelist while `灿如繁星` (40 min) is preserved

### v0.7.47 (2026-07-06)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.47` and updated `latest`
- ✅ Added Douban online verification before short-drama pruning, using short-drama markers and per-episode duration to avoid wrongly deleting domestic long-form dramas
- ✅ Douban verification can preserve confirmed non-short dramas, confirm short dramas, and fall back to the existing drama-calendar judgment when online metadata is insufficient

### v0.7.46 (2026-07-06)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.46` and updated `latest`
- ✅ Fixed drama-calendar summaries such as "long dramas and short dramas updated" being misclassified as short-drama sections, which could wrongly remove long dramas like `灿如繁星` from the whitelist
- ✅ Drama-calendar parsing now separates real short-drama section headings from ordinary summary text

### v0.7.45 (2026-07-06)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.45` and updated `latest`
- ✅ Coalesced concurrent HDHive OpenAPI / relay / Symedia unlock requests by resource slug to avoid duplicate risk-control hits
- ✅ Reused in-flight Bot forwarding resolutions for the same HDHive resource to reduce repeated unlocks

### v0.7.44 (2026-07-06)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.44` and updated `latest`
- ✅ Deleted the HDHive intermediate "resolved 115 link / starting transfer" progress message after the transfer flow finishes
- ✅ Also clears the HDHive progress message when the transfer is duplicated, fails, or requires manual item selection

### v0.7.43 (2026-07-06)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.43` and updated `latest`
- ✅ Fixed the missing log tail reader that made transfer logs and relay bridge logs appear empty in the web UI
- ✅ Added client-side Symedia/OpenAPI relay bridge logging with path, status, duration, and token short hash for HDHive/Symedia troubleshooting
- ✅ Added tests for Bot transfer records and client relay bridge logs

### v0.7.42 (2026-07-06)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.42` and updated `latest`
- ✅ Removed stale "public direct link not found" text from successful HDHive Symedia bridge notes
- ✅ Propagated nested Symedia/Relay `points` values into Bot `解锁积分` notes
- ✅ Deleted the intermediate HDHive Bot progress message after successful transfer, leaving only the source and final success messages
- ✅ Archived the Symedia host-side `sitecustomize.py` patch and bridge mechanism notes for future troubleshooting

### v0.7.41 (2026-07-06)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.41` and updated `latest`
- ✅ Added unlock-points display to successful HDHive link resolve notes
- ✅ Filtered stale external bridge session notes from Bot resolve output so transfer results stay clear
- ✅ Restored lazy loading for Bot LSP115 detail-page helpers, including detail/ed2k extraction paths

### v0.7.40 (2026-07-06)
- ✅ Synced GitHub Release source to `v0.7.40`
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.40` and updated `latest`
- ✅ Bumped from the v0.7.39 baseline while preserving the original Symedia bridge resolve behavior
- ✅ Kept the Emby Top 20 media panel as poster cards with a fixed 10 x 2 wide-screen layout and clearer rank/play-count badges

### v0.7.39 (2026-07-05)
- ✅ Synced GitHub Release source to `v0.7.39`
- ✅ Restored the 0.7.39 baseline while preserving the original Symedia bridge resolve behavior
- ✅ Updated the Emby Top 20 media panel to poster cards with a fixed 10 x 2 layout on wide screens
- ✅ Improved poster rank and play-count badges for clearer contrast

### v0.7.34 (2026-07-04)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.34` and updated `latest`
- ✅ 115 share transfers now rebuild the request session and cached client before retrying upstream HTTP 405 failures, reducing cases that require a manual service restart
- ✅ Updated 115-related dependencies for upstream API changes affecting share transfers and instant-upload checks
- ✅ Improved drama calendar Douban defaults, season suffix normalization, and retained historical subscription source tracking

### v0.7.32 (2026-07-04)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.32` and updated `latest`
- ✅ Drama calendar sync now excludes short-drama sections and upcoming short-drama lines from `blog.922928.de` before writing the whitelist

### v0.7.30 (2026-06-26)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.30` and updated `latest`
- ✅ 115 share transfers now retry direct Web API requests when reading the share list hits an intermittent HTTP 405

### v0.7.23 (2026-06-10)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.23` and updated `latest`
- ✅ Fixed Emby library notification scheduler startup under Gunicorn/Docker so library pushes resume automatically after service restarts

### v0.7.22 (2026-06-09)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.22` and updated `latest`
- ✅ Emby library WxPusher notifications now dedupe episodes by logical series/season/episode key, preventing repeated pushes when a repack replaces the same episode with a new Emby ID

### v0.7.20 (2026-06-08)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.20` and updated `latest`
- ✅ Instagram / Threads videos are normalized to BT.709 limited range before Telegram upload, reducing darkened playback caused by misinterpreted full-range color metadata

### v0.7.19 (2026-06-08)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.19` and updated `latest`
- ✅ Instagram sensitive / not-suitable-for-some-audiences failures now show a platform content restriction message instead of misleading cookie guidance

### v0.7.18 (2026-06-08)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.18` and updated `latest`
- ✅ Cookie merging now preserves Netscape `#HttpOnly_` rows, preventing Instagram login cookies such as `sessionid` from being treated as comments and dropped

### v0.7.17 (2026-06-08)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.17` and updated `latest`
- ✅ Fixed non-YouTube login-required downloads such as Instagram / Threads being incorrectly reported as "YouTube requires login"

### v0.7.16 (2026-06-08)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.16` and updated `latest`
- ✅ WxPusher HTML notifications now include dark-mode-safe fallback styles so body text remains visible in WeChat dark mode

### v0.7.15 (2026-06-07)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.15` and updated `latest`
- ✅ Emby library notifications now wait and group episodes by season to reduce per-episode message spam
- ✅ Emby library messages now use HTML pushes with cover images and show the movie/series year in titles and details

### v0.7.14 (2026-06-06)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.14` and updated `latest`
- ✅ Emby newly added media can now notify multiple specified WeChat users through WxPusher, covering all Emby ingestion channels including 115, self-service requests, MoviePilot, and manual imports

### v0.7.13 (2026-06-06)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.13` and updated `latest`
- ✅ PanSou/Lsp115 candidates now preserve size metadata from Telegram message blocks and telegra detail pages, so self-service results can show sizes such as `2.18 TB` and `48.66 GB`

### v0.7.12 (2026-06-06)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.12` and updated `latest`
- ✅ Self-service search results now show resource size, including explicit size fields and title text such as `48.66GB` / `1.2T`

### v0.7.11 (2026-06-05)
- ✅ 115 share transfers now run with process-level isolation and hard API timeouts, preventing stuck p115client calls from requiring a container restart
- ✅ Timed-out or failed 115 transfers now discard the cached client so the next request starts with a clean login/session state

### v0.7.10 (2026-06-05)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.10` and updated `latest`
- ✅ Manual self-service imports now resolve HDHive resource pages through the same Cookie resolver used by Telegram subscription conversion before importing 115 links
- ✅ This self-service resolver path isolates HDHive OpenAPI/Relay/Symedia bridge settings so it does not loop back into the broken relay path before resolving

### v0.7.6 (2026-06-04)
- ✅ Published Docker image `y1nf0x/tg-file-monitor:0.7.6` and updated `latest`
- ✅ Fixed manual import for Symedia HDHive resource pages when `share/resolve` is unavailable: it no longer falls back to Cookie parsing or misreports missing official OpenAPI, and continues through Symedia relay resolve
- ✅ Symedia relay resolve now falls back to server-side HDHive OpenAPI relay/OAuth unlock when the legacy share resolver is unavailable
- ✅ Resources without a separate slug now derive it from the HDHive resource URL before resolving and importing

### v0.6.90 (2026-05-30)
- ✅ Fixed file sync overwrite mode on CloudNAS/network mounts where stale target reads could falsely report size mismatches; overwrite now uses temp-file replacement plus short delete-before-verify retries
- ✅ When mid-copy 115 checks are enabled, duplicate strategy `skip` now correctly keeps the source file and avoids overwriting the target

### v0.6.89 (2026-05-30)
- ✅ Added a transfer log table with movie title, transfer link, source, target CID, status, search, filters, pagination, and export

### v0.6.83 (2026-05-26)
- ✅ File sync adds recursive incremental mode for `Douyin Live/streamer/recording files`, reuses existing streamer folders in the target, and only moves/deletes synced files

### v0.6.82 (2026-05-25)
- ✅ File sync tasks now support extension allowlists, recording auto-archive by timestamp prefix, and configurable parallel sync workers

### v0.6.81 (2026-05-23)
- ✅ Bot share transfers now automatically save every item from multi-item 115/Guangya shares instead of asking for an index or `all/全部`

### v0.6.80 (2026-05-22)
- ✅ Added an HDHive Open API relay: this instance can run OAuth authorization, store user tokens, and proxy resource queries/unlocks through a Bearer relay token
- ✅ Self-service Open API mode can use an external relay, so every instance no longer needs to store the HDHive app secret and user OAuth tokens locally

### v0.6.79 (2026-05-22)
- ✅ Emby role localization now records final AI request failures in a retryable failure list with title, item ID, error, and failure count
- ✅ The role localization page can retry or clear the failure list, and successful retries remove resolved items automatically

### v0.6.78 (2026-05-21)
- ✅ Fixed Docker/Gunicorn startup so the Emby role-localization auto scheduler is started with the worker and new library items are checked on schedule
- ✅ Worker shutdown now also stops the Emby gap-fill and role-localization schedulers, completing background task lifecycle cleanup

### v0.6.77 (2026-05-21)
- ✅ Bot now converts incoming Telegram GIF animations into real downloadable `.gif` files instead of falling through to the Cookies-file prompt
- ✅ Supports Telegram's common `video/mp4 + Animated` GIF carrier and reuses FFmpeg to generate downloadable GIF output

### v0.6.76 (2026-05-21)
- ✅ Fixed an Emby delete logging field collision that raised `_emby_manage_log_line()` TypeError before the delete request could reach Emby
- ✅ Added regression coverage for the delete action logging path so the `action` field cannot collide again

### v0.6.75 (2026-05-21)
- ✅ Emby multi-version delete exceptions now return JSON errors and are written to the management log, so the UI no longer only shows `HTTP 500 @ /emby`
- ✅ Delete request handling now preserves a readable backend error snippet even when the response is not JSON

### v0.6.74 (2026-05-21)
- ✅ Aligned HDHive OpenAPI auth/error handling with the docs: missing OAuth token, expired token, and insufficient scope now produce clear diagnostics
- ✅ Recognize official 429 cooldown codes and back off using `retry_after_seconds` / `Retry-After`; config text now clarifies that new business APIs require OAuth tokens

### v0.6.73 (2026-05-21)
- ✅ Compatible with the updated HDHive OpenAPI SDK: optional OAuth Access/Refresh Token config is supported, and `OPENAPI_REFRESH_REQUIRED` now refreshes once before retrying
- ✅ Telegram monitor and self-service now share the updated OpenAPI token handling path; refreshed tokens are persisted back to config

### v0.6.72 (2026-05-20)
- ✅ In self-service `HDHive + PanSou` mode with Open API disabled, advanced interaction now returns HDHive Cookie-search candidates first and uses PanSou only as fallback
- ✅ The PanSou enabled switch now uses strict boolean parsing too, so string `false` no longer routes requests into the wrong provider branch

### v0.6.71 (2026-05-20)
- ✅ Fixed Telegram monitor startup failure caused by a stray bare Chinese character in `log_message` (`NameError: name '我' is not defined`)

### v0.6.70 (2026-05-20)
- ✅ If self-service is still configured for PanSou while PanSou is disabled, it now falls back to HDHive so disabling Open API does not block HDHive search

### v0.6.69 (2026-05-20)
- ✅ Self-service advanced mode continues using HDHive Cookie search after Open API is disabled
- ✅ HDHive Cookie-search candidates can be manually transferred through Cookie resolution without bypassing the Open API switch

### v0.6.68 (2026-05-20)
- ✅ Self-service Open API switch now strictly takes effect: string config values such as `false` are no longer treated as enabled
- ✅ Advanced manual transfer now respects the self-service Open API switch and no longer calls HDHive Open API when disabled
- ✅ PanSou-only resource mode no longer displays an Open API service label, avoiding misleading status text

### v0.6.48 (2026-05-06)
- ✅ Guangya 401/403 responses now show a clear token-expired message instead of being reported as folder-path parsing failures
- ✅ When a Refresh Token is configured, Guangya Access Token is refreshed automatically and persisted back to config

### v0.6.47 (2026-05-06)
- ✅ Emby settings now expose duplicate-scan protection options for detail timeout, read limits, and enrich candidate limits
- ✅ Duplicate detail deep-scan timeout can be changed in Web UI without manually editing `duplicate_scan_enrich_timeout_seconds`

### v0.6.46 (2026-05-06)
- ✅ Fixed Bilibili mobile fallback URLs being incorrectly forced through the `BiliBili` extractor

### v0.6.45 (2026-05-06)
- ✅ Canonical Bilibili video links now force yt-dlp's `BiliBili` extractor, avoiding `[generic]` fallback
- ✅ Bilibili download logs now show the forced extractor, making stale Bot subprocesses easier to spot

### v0.6.44 (2026-05-06)
- ✅ Bilibili URLs are normalized before download, stripping tracking parameters such as `spm_id_from`
- ✅ Fixed tracked Bilibili links falling into yt-dlp's generic extractor and returning 412

### v0.6.43 (2026-05-06)
- ✅ Bilibili downloads now use stronger browser-like headers and avoid default `Origin`, reducing `HTTP 412 Precondition Failed`
- ✅ Bilibili video pages now automatically retry through `m.bilibili.com` mobile-page fallback

### v0.6.42 (2026-05-06)
- ✅ Universal downloader/Bot link download now recognizes Bilibili links, including `bilibili.com` and `b23.tv`
- ✅ Bilibili downloads use dedicated Referer/User-Agent headers and quality-mode aware format selection

### v0.6.41 (2026-05-06)
- ✅ Guangya folder paths now support system-folder aliases, so `分享` can match the Web label `来自：分享`

### v0.6.40 (2026-05-06)
- ✅ Fixed Guangya folder path resolution still calling the obsolete `file/fs_files` endpoint and returning 404
- ✅ Switched Guangya file listing to the current `/userres/v1/file/get_file_list` endpoint with compatible list parsing

### v0.6.39 (2026-05-06)
- ✅ Fixed the Web “Save Guangya config” action not being handled by the main `/config` route
- ✅ Saving Guangya settings now restarts Bot monitoring automatically so Access Token and target folder changes take effect immediately

### v0.6.38 (2026-05-06)
- ✅ Guangya transfer supports `gypath=folder/subfolder`, so target folders can be selected without manually finding hidden folder IDs
- ✅ Guangya Web settings now include a default target folder path that is resolved automatically

### v0.6.37 (2026-05-06)
- ✅ Bot now supports Guangya cloud-drive share transfer with default targets, `cid=`/`gy=` overrides, and multi-item selection
- ✅ Added Guangya Web settings for Access Token, Refresh Token, and default target folder ID
- ✅ Guangya share links no longer fall through to the generic video downloader, avoiding yt-dlp Unsupported URL errors

### v0.6.36 (2026-05-06)
- ✅ PanSou/Lsp115 search now matches public-channel message blocks and prioritizes complete, 4K/HDR, and richer packs
- ✅ Self-service `all` provider mode keeps PanSou and HDHive candidates together, including when HDHive cache hits
- ✅ Emby gap fill now shows exact missing episode numbers and carries those details into automatic/manual submissions
- ✅ Emby duplicate media scanning adds background status, year/path/media filters, scan limit settings, and bulk delete actions
- ✅ 115 offline tasks and rapid-upload checks are more tolerant, with upload_init fallback after credential timeouts

### v0.6.12 (2026-05-03)
- ✅ Self-service advanced interaction is enabled by default for choosing PanSou/HDHive candidates
- ✅ PanSou default channels now include `Lsp115`, `oneonefivewpfx`, `QukanMovie`, and other 115 resource channels
- ✅ PanSou search can follow Lsp115 two-step Telegram button/detail-page redirects to real 115 links
- ✅ Emby settings are centralized in Emby Management, with gap-fill provider selection for HDHive, PanSou, or both

### v0.6.3 (2026-05-03)
- ✅ PanSou 在容器内配置为 localhost 时会自动重试 Compose 服务地址 `http://pansou:8888`

### v0.6.2 (2026-05-03)
- ✅ Docker Compose now includes the PanSou service and starts it with the main app by default
- ✅ Self-service requests can use PanSou as a resource provider alongside HDHive
- ✅ PanSou direct-link candidates support manual one-click import in advanced mode; automatic import prioritizes 115 links

### v0.6.1 (2026-04-30)
- ✅ 自助观影无资源判断更稳：空结果不再进入长缓存，临时风控/网络失败不缓存为无资源
- ✅ 自助结果新增原因反馈，可区分 Open API 风控/冷却、网络异常、TMDB 未命中、筛选过滤等场景
- ✅ Open API 解锁遇到风控/冷却/网络异常时，结果页会明确反馈失败原因，不再回落到旧解析路径
- ✅ Open API 本地限速同步官方 3 次/分钟，配置页与示例配置保持一致

### v0.6.0 (2026-04-30)
- ✅ 监控频道新增 HDHive 资源类型筛选（包含/排除），避免同片多版本命中后重复解锁
- ✅ 自助观影 Open API 模式下强制选择电影/电视剧类型，避免电影/电视剧双搜，减少 API 调用

### v0.5.99 (2026-04-30)
- ✅ HDHive OpenAPI 资源查询增加本地参数校验与 `tv:12345`/`movie:12345` 兼容，避免无效 GET 400 消耗调用

### v0.5.98 (2026-04-30)
- ✅ 修复 HDHive 授权流程误匹配 Telegram 登录 Server Action 导致的参数错误

### v0.5.97 (2026-04-30)
- ✅ HDHive 资源更新解析改为实时获取当前 115 链接，避免 slug 不变导致转存旧链接
- ✅ HDHive OpenAPI 对齐新版文档：资源列表只查元信息，直链统一通过官方 unlock 获取
- ✅ HDHive OpenAPI 授权与资源解锁错误提示继续细化，区分站点不可达与授权异常
- ✅ 清理红包题库与旧验证码红包残留，降低镜像体积与维护噪音

### v0.5.87 (2026-04-29)
- ✅ Bot 新增 TG 表情转 GIF：支持贴纸与自定义 emoji，自动转换并回传可下载 GIF
- ✅ HDHive 旧签到兼容逻辑已废弃，配置入口精简为 Open API / Symedia 相关能力
- ✅ Docker / 依赖补齐表情转换环境：新增 `libcairo2` 与 `lottie` / `Pillow` / `cairosvg`

### v0.5.82 (2026-04-28)
- ✅ 受限频道自动点击新增点击延时配置，可按频道设置 0-60 秒延迟，降低过快点击风险

### v0.5.80 (2026-04-28)
- ✅ 自助观影 Open API 增加本地限速、缓存与“仅走 Open API”选项，降低站点回退与重复请求压力
- ✅ 自助观影公共页新增访问授权与最近申请记录体验优化，申请结果与历史回看更稳定
- ✅ Emby 自动补缺与季匹配回退继续加固，补充覆盖回归测试
- ✅ Web 配置页与移动端界面细节优化，并同步示例配置与文档镜像版本

### v0.5.71 (2026-04-21)
- ✅ 追剧页新增 MoviePilot 联动配置，支持白名单写入后自动同步新增/删除订阅并做状态保护
- ✅ `update_drama_calendar_env.py` 新增 `--moviepilot-*` 参数，支持 TMDB enrich 后写入订阅（TV 未命中时自动回退电影匹配）
- ✅ Emby 自动补缺新增“严格模式”，可仅依赖 Emby 缺失标记，禁用整季/断档与 TMDB 推断补季
- ✅ HDHive Open API 调用新增分钟级限流与 429 重试，Cloudflare 拦截错误提示更明确
- ✅ 补充 MoviePilot/Emby/HDHive 回归测试，覆盖同步、季匹配回退与长文案分片逻辑

### v0.5.57 (2026-04-12)
- ✅ Emby 自动补缺调度改为全量提交，不再受“单次提交上限”限制；保留同季冷却控制，减少重复申请
- ✅ 115 秒传/上传链路继续加固：`upload_key` 异常可回退 `upload_info`，秒传命中后目标目录补全失败会自动回退本地同步
- ✅ 自助观影 Open API 资源筛选与回退策略增强，季匹配、网盘识别与过滤行为更稳定
- ✅ 文档统一为中文，并同步镜像版本标注到 `y1nf0x/tg-file-monitor:0.5.57`

### v0.5.44 (2026-04-09)
- ✅ HDHive 旧签到与积分入口已从当前配置页移除，避免继续依赖站点登录态
<!-- AUTO-GEN:VERSION_HISTORY:END -->

### v0.5.30 (2026-03-19)
- ✅ 影巢相关配置收敛到 Open API / Relay / Symedia 桥接与自助观影解析

### v0.5.29 (2026-03-19)
- ✅ 追剧白名单新增《猎杀史卡佩塔》

### v0.4.89 (2026-03-15)
- ✅ 自助申请页面精简字段并强化关键项展示
- ✅ 自助申请结果改为统一提示：入库成功/未找到

### v0.4.88 (2026-03-15)
- ✅ 修复 Bot 监控启动失败（缩进错误导致 /status 无响应）

### v0.4.87 (2026-03-15)
- ✅ 115 转存支持“隐藏链接/文字链接”识别（含网页预览链接）

### v0.4.86 (2026-03-15)
- ✅ 115 转存支持带图片的消息（不再被文件拦截逻辑阻断）

### v0.4.85 (2026-03-15)
- ✅ Bot 支持 115 分享链接转存到指定 CID（支持多条目选择）
- ✅ 115 默认目标目录 CID 可在网页配置中设置

### v0.4.84 (2026-03-15)
- ✅ 修复 Threads `unknown_video` 扩展导致的“文件上传”问题：自动重封装/转码为 mp4
- ✅ ffprobe 探测增强（格式名），便于容器修复判断

### v0.4.83 (2026-03-15)
- ✅ Threads：embed 直链优先，失败回退 yt-dlp，恢复旧链接兼容性
- ✅ Threads 文件名改为「标题 + shortcode」，降低重名覆盖风险
- ✅ 上传兼容性转码加强，减少以文件方式发送的情况
- ✅ 下载页展示最近任务标题/分辨率/文件名/原链接

### v0.4.82 (2026-03-15)
- ✅ Threads 直链改为直接下载（绕过 yt-dlp）
- ✅ 直链下载写入正确 mp4 文件名，避免 unknown_video

### v0.4.81 (2026-03-15)
- ✅ Threads embed 解析增强：支持转义 URL、附带 Cookies
- ✅ 当帖子无视频时给出明确提示

### v0.4.80 (2026-03-15)
- ✅ Threads 跳过原生 yt-dlp 解析，直接走 embed 直链
- ✅ Threads 下载日志不再出现 Unsupported URL 噪音

### v0.4.79 (2026-03-15)
- ✅ Threads 直链默认视为兼容流媒体，避免误触发转码失败
- ✅ Threads 直链下载标记源平台，上传流程优化

### v0.4.78 (2026-03-15)
- ✅ Threads 通过 embed 页面解析直链（无需 yt-dlp 原生支持）
- ✅ Threads 直链可达性校验并自动下载

### v0.4.77 (2026-03-15)
- ✅ Threads 链接在 Bot 侧强制规范化到 /t/ 短链
- ✅ Threads 解析候选顺序优化（优先 /t/）

### v0.4.76 (2026-03-15)
- ✅ Threads 链接新增备用解析（/t/ 短链），进一步规避 Unsupported URL
- ✅ yt-dlp 最低版本提升，确保最新站点支持

### v0.4.75 (2026-03-15)
- ✅ Threads 链接自动规范化（threads.com -> threads.net，移除追踪参数）
- ✅ Bot 下载链接 15 秒内去重，避免重复回复

### v0.4.74 (2026-03-15)
- ✅ Threads 链接下载支持（threads.com / threads.net）
- ✅ Telegram 链接自动忽略（避免误触发下载）

### v0.4.73 (2026-03-15)
- ✅ 公共自助观影提交页面（可选访问口令）
- ✅ 公共入口防刷（IP 限流，窗口/次数可配）
- ✅ 自助观影网盘筛选：不限 / 仅 115 / 仅 123 / 115/123
- ✅ Open API 直链解锁开关，避免绕过积分阈值
- ✅ Open API Key 测试优先验证 ping 接口

### v0.4.72 (2026-03-14)
- ✅ 日志页性能优化：仅加载尾部日志、缓存渲染、支持手动刷新与可配置刷新间隔
- ✅ 默认关闭日志自动刷新，降低 Web UI 负载
- ✅ 文件监控可配置扫描间隔，空任务不启动监控进程
- ✅ 下载并发可配置，避免高峰时 CPU 过载

### v0.4.70 (2026-03-13)
- ✅ 追剧标题清洗优化：保留括号、移除 `×/✕` 等装饰符，避免“脏标题”写入正则

### v0.4.69 (2026-03-13)
- ✅ 豆瓣各来源独立前 N 配置，修复保存后被重置为 0
- ✅ 正则生成去重与空格清理，避免 `\ ` 等噪音规则

### v0.4.68 (2026-03-13)
- ✅ 追剧配置页增强：豆瓣来源参数拆分为独立标签
- ✅ 新增全局识别词替换（提取后统一别名）
- ✅ Env 可视化编辑：按数据源分组，可勾选删除/编辑写回
- ✅ 自动调度状态修复与自动启动
- ✅ 提示消息自动关闭、完结移除天数调整为全局参数

### v0.4.67 (2026-03-13)
- ✅ 修复追剧正则追加格式：不再把规则按 `,` 追加，统一重建为 `|` 分隔的正则表达式
- ✅ 追加写入时自动清理历史转义噪音（如 `海贼王\\(真人版\\)`），避免旧脏数据继续扩散

### v0.4.66 (2026-03-12)
- ✅ 追剧配置页重构：数据源支持多选、卡片选择、来源参数 Tabs、顶部调度状态卡与更紧凑布局
- ✅ 追剧同步稳定性增强：修复 TMDB 电视剧/电影请求串线、自动纠正异常豆瓣合集 URL、增加任务并发保护与动态超时
- ✅ 追剧摘要与日志增强：新增结构化顶部摘要、清空环境变量内容按钮，并让日志优先保留提取数/剔除数/写入结果等关键信息

### v0.4.64 (2026-03-12)
- ✅ 下载超时策略升级：支持按文件大小动态计算超时（含上限/缓冲），减少大文件误超时
- ✅ 下载日志增强：新增“本次下载超时设置”输出，便于排查慢速链路

### v0.4.63 (2026-03-11)
- ✅ 修复追剧日历“无新增可写入”被误判为执行失败的问题（改为成功跳过）

### v0.4.62 (2026-03-11)
- ✅ 追剧页新增“电影首映超期移除天数”可配置项（默认 365，支持自定义，-1 关闭）
- ✅ 猫眼来源支持按 TMDB 电影首映日期自动剔除超期电影

### v0.4.61 (2026-03-11)
- ✅ 修复追剧页手动“预览/写入”无日志问题（表单 action 解析冲突）

### v0.4.60 (2026-03-11)
- ✅ 追剧规则去重增强：历史已监控剧名不再重复写入
- ✅ 增强 TMDB 可观测性：新增启用状态、缓存命中、发起请求与跳过原因日志

### v0.4.38 (2026-03-10)
- ✅ 修复固定样本 Shorts 拉伸：新增旋转元数据(`rotate/displaymatrix`)识别，非 0 角度强制进入兼容转码
- ✅ 转码滤镜新增旋转矫正（`transpose/hflip+vflip`）并统一清零 `rotate=0`，避免 Telegram 侧按错误方向渲染

### v0.4.37 (2026-03-10)
- ✅ 修复极少数视频拉伸残留：新增“转码后比例漂移检测”，超阈值自动执行二次比例锁定转码
- ✅ 下载完成信息增强（Bot/监控）：新增输出原视频链接、视频标题、视频分辨率，便于追踪与复核

### v0.4.36 (2026-03-10)
- ✅ 修复 YouTube 仍有拉伸：兼容转码目标分辨率不再依据 `DAR` 计算，避免把异常显示比例烘焙进像素
- ✅ 比例策略收敛：仅在 `SAR` 合理时按 `SAR` 修正宽度，否则回退编码宽高并统一 `setsar=1,setdar=iw/ih`

### v0.4.35 (2026-03-10)
- ✅ 修复 Bot 交互下载链路：从 `download_video` 切换为 `download_task`，确保兼容转码逻辑会执行
- ✅ 修复“部分视频仍拉伸”根因：机器人模式此前未触发 `_maybe_make_telegram_compatible` 导致旧样本漏修

### v0.4.34 (2026-03-10)
- ✅ 新增 Bot 交互式下载设置：支持在 Telegram 里直接修改下载目录与画质，无需进入 Web 端
- ✅ 新增 YouTube 超快模式：`super_fast_720p`，进一步缩小文件体积并提升上传速度
- ✅ 设置流程增强：支持按钮切换 `youtube_quality_mode/quality_mode` 与路径输入校验、`/cancel` 取消

### v0.4.33 (2026-03-10)
- ✅ 修复仍有视频 `00:00/拉伸`：弃用脆弱的 `sar` 运行时表达式，改为 Python 预计算固定目标分辨率
- ✅ 转码参数增强：新增 `profile=high`、`level=4.1`，提升 Telegram 侧识别稳定性
- ✅ 转码日志新增 `target=宽x高`，便于复盘异常样本

### v0.4.32 (2026-03-10)
- ✅ 进一步修复视频拉伸：新增 `DAR(display_aspect_ratio)` 异常检测，避免漏判
- ✅ 转码滤镜增强：`setsar=1,setdar=iw/ih`，并按 `sar` 双向归一化分辨率
- ✅ 日志补充 `dar` 字段，便于追踪比例元数据异常

### v0.4.31 (2026-03-10)
- ✅ 修复视频可播放但画面变形：转码时增加 `setsar=1`，归一化像素宽高比
- ✅ 兼容性触发条件增强：当源视频 `sample_aspect_ratio` 异常时自动转码
- ✅ 转码日志新增 `sar` 字段，便于排查比例异常

### v0.4.30 (2026-03-10)
- ✅ 修复下载器运行时报错：补充 `shutil` 导入，解决 `name 'shutil' is not defined`
- ✅ 已通过 `py_compile` 快速语法校验

### v0.5.14 (2026-03-17)
- ✅ 自助观影表单提示：季留空表示全部季

### v0.5.13 (2026-03-17)
- ✅ 自助观影季支持多选输入（如 1,2 / 1-2 / S01,S02）
- ✅ 多季严格匹配，避免误解锁到错误季

### v0.5.12 (2026-03-17)
- ✅ 自助观影季匹配增强：支持从嵌套字段/文件名中识别 S01/S02

### v0.5.11 (2026-03-17)
- ✅ 自助观影季提示与失败说明优化（未标注季给出明确提示）

### v0.5.10 (2026-03-17)
- ✅ TG 监控断线自动重连，避免运行一段时间后停止处理
- ✅ 配置/TV 白名单读取更稳：写入原子化，读取失败保留上次有效配置
- ✅ 启动回溯 TV 白名单（可配置回溯条数，默认 20，仅对启用 TV 过滤频道生效）

### v0.5.08 (2026-03-16)
- ✅ 自助观影季匹配兼容：支持 `S01+S02` / `S01-02` / `S01E02` 等标题格式

### v0.5.06 (2026-03-16)
- ✅ 自助观影新增季/分辨率可选项
- ✅ 选择季后严格匹配，避免跳季
- ✅ 分辨率偏好参与资源排序与过滤

### v0.5.05 (2026-03-16)
- ✅ 自助观影资源选择优化：官组优先、积分从低到高

### v0.5.04 (2026-03-16)
- ✅ HDHive Cookie 测试/监测优化：积分解析兜底、强制 Cookie 测试、测试结果同步到状态
- ✅ 自助观影记录优化：右侧显示、默认折叠详情、展示条数限制
- ✅ 追剧调度日志仅保留最近一次

### v0.4.29 (2026-03-10)
- ✅ 修复下载页保存设置交互：按钮文案与状态统一为“保存下载设置（含画质）”
- ✅ 修复画质独立保存体验：移除目录输入框 `required` 校验干扰
- ✅ 增强下载后兼容探测稳定性：统一复用已解析的 `ffmpeg/ffprobe` 路径，避免部分环境下探测/转码未生效

### v0.4.28 (2026-03-10)
- ✅ 修复下载器设置保存体验：画质模式可独立保存，不再依赖先执行下载任务
- ✅ 新增 Telegram 视频兼容兜底：下载后自动探测并在必要时转码为 `H.264 + AAC + yuv420p + faststart`
- ✅ 上传侧增强：显式按视频语义发送，降低“00:00/只有声音”概率

### v0.4.27 (2026-03-10)
- ✅ 新增下载画质模式可选：`极速兼容 / 高清平衡 / 超清优先`
- ✅ Web 下载页支持直接切换并保存画质模式，无需手改配置文件
- ✅ 下载策略改为按模式动态选择 yt-dlp format，兼顾清晰度、兼容性与上传速度

### v0.4.26 (2026-03-10)
- ✅ YouTube 下载格式优化：优先 `H.264(avc1)+AAC(mp4a)` 并限制 `<=1080p`，降低 Telegram 兼容性问题
- ✅ 修复“上传后只有声音无画面”高频场景：避免选择 AV1/VP9 等部分客户端兼容较差的视频流
- ✅ 上传参数优化：启用 `supports_streaming` 并调整分片，改善上传与在线播放体验

### v0.4.25 (2026-03-10)
- ✅ 修复 Bot Token 切换后仍复用旧会话问题：启动前校验 `bot_session` 身份
- ✅ 自动重建失配会话：当会话绑定用户账号或 Bot ID 与 token 不一致时，自动清理并重登
- ✅ 避免 Telethon 忽略新 `bot_token`，确保 Bot 指令菜单与 `/start` 对应新 Bot 生效

### v0.4.24 (2026-03-10)
- ✅ 修复 Bot 启动日志崩溃：`load_config()` 返回值异常导致的 `NoneType.get` 报错
- ✅ 加固配置读取：配置格式异常时安全回退，避免启动链路中断

### v0.4.23 (2026-03-10)
- ✅ Bot Token 生效逻辑优化：Web 配置优先，环境变量仅作为兜底
- ✅ Web 端更新 Bot Token 后自动重启 Bot 监控进程，修改后立即生效
- ✅ 新增 Bot 启动诊断日志：输出 token 来源与脱敏指纹，便于排查配置覆盖

### v0.4.22 (2026-03-09)
- ✅ 优化 YouTube 失败诊断：区分“未提供 Cookies”与“已提供但可能失效/出口受限”
- ✅ Bot 提示更准确：避免始终提示重新上传 Cookies，优先引导排查网络出口/IP 风控

### v0.4.21 (2026-03-09)
- ✅ 修复 Web 端版本显示未同步问题：统一更新页面版本变量为 `0.4.21`
- ✅ 补丁发布：同步 Docker 镜像与页面显示版本，避免“镜像版本/页面版本”不一致

### v0.4.20 (2026-03-09)
- ✅ Docker 发布链路增强：补齐 `deno` 安装依赖 `unzip`，避免镜像构建中断
- ✅ 运行环境补齐：镜像内置 `nodejs`/`npm`/`deno` + `ffmpeg`，提升 yt-dlp 可用性
- ✅ Python 依赖完善：新增 `imageio-ffmpeg`，在受限环境提供 ffmpeg 兜底
- ✅ 监控日志体验优化：`telegram_monitor.py` 日志输出实时 `flush`
- ✅ 新增发布脚本：`scripts/docker_release.sh`、`scripts/netcup_deploy.sh`

### v0.4.18 (2026-03-08)
- ✅ 下载风控优化：限频/冷却触发时进入队列等待并自动重试
- ✅ 不再直接跳过可重试下载任务，避免消息丢下载
- ✅ 不可重试场景（体积超限/磁盘不足）仍按策略跳过

### v0.4.17 (2026-03-08)
- ✅ 优化文件监控心跳日志：任务数未变化时不重复刷屏
- ✅ 保留异常与错误日志完整输出，排障信息不丢失
- ✅ 日志更简洁：默认仅关键状态变化时输出

### v0.4.16 (2026-03-08)
- ✅ 修复下载进度日志多行刷屏问题：Web UI 始终只显示 1 条进度
- ✅ 进度日志单行刷新，完成后自动替换为完成消息
- ✅ ANSI 颜色渲染完善：青色进度、绿色完成、红色错误等

### v0.4.15 (2026-03-08)
- ✅ 下载进度日志单行刷新：Web UI 中始终只显示 1 条进度，不再刷屏
- ✅ 完善 ANSI 颜色渲染：Web UI 正确显示青色进度、绿色完成等彩色日志
- ✅ 优化日志体验：进度流畅更新（1s/5%），完成后自动替换为完成消息

### v0.4.14 (2026-03-08)
- ✅ 优化文件监控日志格式：添加 ANSI 颜色支持
- ✅ 成功/失败/警告等日志关键词彩色高亮显示
- ✅ 提升日志可读性，便于快速定位问题

### v0.4.13 (2026-03-08)
- ✅ 修复文件命名优先级问题：消息文本 > 原始文件名 > fallback
- ✅ 避免使用带黑名单关键词的视频原始文件名
- ✅ 用户自定义消息描述优先级最高，符合实际使用习惯

### v0.4.12 (2026-03-08)
- ✅ 新增媒体精确追踪日志开关（trace_media_detection，默认关闭）
- ✅ TRACE_DETECT / TRACE_SKIP 改为可控输出，便于按需排障
- ✅ Web 文件配置页新增 TRACE 开关并支持热生效

### v0.4.11 (2026-03-08)
- ✅ 修复相册多视频下载同名覆盖导致丢文件
- ✅ 增强视频识别（mime/属性/扩展名）
- ✅ 修复 monitor_types 列表配置兼容与相册文案白名单匹配

### v0.4.10 (2026-03-08)
- ✅ 新增下载风控（限流/重复冷却/体积与磁盘保护）
- ✅ Web 可配置下载风控参数
- ✅ 首页与文件监控页新增风控拦截统计与清零

### v0.4.9 (2026-03-08)
- ✅ 修复目录写入未完成被提前转存的问题
- ✅ 新增目录稳定时间（dir_stable_time）配置

### v0.3.1 (2026-02-11)
- ✅ 完整的 Web 管理界面
- ✅ 渐变色现代化 UI
- ✅ Telegram/文件/Bot 三大监控模块
- ✅ Docker 一键部署
- ✅ 完善的错误处理

## 🗺️ 开发路线图

- [ ] 多云存储支持（阿里云OSS、腾讯云COS）
- [ ] 消息模板自定义
- [ ] Webhook 集成
- [ ] 性能优化和缓存机制
- [ ] 多语言支持

## 🤝 贡献

欢迎提交 Issue 和 Pull Request!

## 📄 许可证

MIT License - 详见 [LICENSE](LICENSE)

## ⭐ Star History

如果这个项目对你有帮助，请给个 Star ⭐

---

<div align="center">
Made with ❤️ by Telegram File Monitor Team
</div>
