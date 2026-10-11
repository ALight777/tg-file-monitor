# 《雷霆令》订阅进度回退排查（2026-10-08）

Netcup MoviePilot v3 的订阅 `1717`（TMDB `336706`，第一季，共 34 集）再次显示 `2/34`。

## 原因

- 10 月 7 日部署的 Emby v3 兼容适配文件仍通过只读挂载生效，本次没有再次出现 `media_source` 参数不兼容。
- Emby 实时接口和 MP 的 `/api/v1/mediaserver/exists_remote` 均确认第一季已有第 1–22 集，来源路径为 `/media/电视剧/国产剧/雷霆令 (2026) {tmdb-336706}`。
- 订阅启用了分集洗版：`best_version=1`、`best_version_full=0`。当前 MP 的 `app/application/subscription/priority.py::compute_lack_episode` 依据 `note` 与大于零的 `episode_priority` 统计已有任意版本的集数，不直接采用 Emby 在库数量。
- 修复前 `note=[21,22]`、`episode_priority=null`、`current_priority=0`。因此自动刷新会将 `lack_episode` 算为 32，卡片显示 2/34。只恢复媒体库读取或改一次进度不足以修复持久事实缺失。
- 洗版搜索里的“缺失剧集”与媒体库缺失不是同一概念：尚未达到洗版目标优先级的集数仍会参与洗版搜索，不能据此判断文件丢失。

## 修复

先通过线上 MP 实时接口核实 1–22 集，再仅针对该订阅将已验证集数合并进 `note`，将 `lack_episode` 更新为 12。未给这些集数虚构画质优先级，原有洗版设置保持原值。

公共订阅更新接口明确排除 `note`、`lack_episode` 等运行事实，因此本次使用带订阅 ID、媒体 ID、季号、洗版状态、原始 `note` 比较条件的单行数据库事务。原始数据备份在远端：

`/data/docker_app/moviepilot-v2/overrides/repair-1717-20261008-before.json`

实时集数及修复后快照在远端：

`/data/docker_app/moviepilot-v2/overrides/repair-1717-20261008-verification.json`

## 验证

- 用运行容器内的 `prepare_subscribe_progress_fields` 复现旧值 `lack_episode=32`。
- 合并核实过的在库集数后，连续三次调用同一函数均返回 `lack_episode=12`。
- 通过 MP `/api/v1/subscribe/1717` 读取确认 `note=1..22`、`lack_episode=12`、总集数 34。
- 北京时间 11:08:37，实际自动刷新日志确认 `订阅 1717 进度刷新：scene=download ... lack_episode 12->12`；刷新后数据库仍为 22/34。
