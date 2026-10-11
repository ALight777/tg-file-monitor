# 《幸福伽菜子的快乐杀手生活》S02 进度修复

2026-10-08，Netcup MoviePilot v3 订阅 `1690`，TMDB `253797`，第二季卡片显示 `0/5`，实际 Emby 已有第 1、2、3 集。

## 原因

Emby 剧集 `857354` 显示名为「幸福伽菜子的快乐生活」，MP 订阅名为「幸福伽菜子的快乐杀手生活」。两者 TMDB ID 相同。原 Emby override 先通过完整标题搜索且要求 Name 完全一致，没有按 TMDB ID 查询，导致实时接口返回空：

```json
{"success":true,"message":"","data":{}}
```

实际第二季条目 `857359`、`857358`、`884088` 分别对应第 1、2、3 集，STRM 位于 `/media/电视剧/日剧/幸福伽菜子的快乐杀手生活 (2025) {tmdb-253797}/Season 2/`，逐个确认指向 `/CloudNAS/115open/`。

订阅 `best_version=0`，并非《雷霆令》分集洗版 note 缺失问题。

## 修复与部署

`scripts/patch_moviepilot_emby_series_identity.py` 对已有 115 来源适配器新增精确身份查询：

- 已知 TMDB ID 时使用 Emby `AnyProviderIdEquals=tmdb.<ID>` 查询 Series，不依赖显示名或译名。
- 本地再核实返回条目的 ProviderIds，且仅接受已有 115 电视剧／动漫路径。
- 查询分页；明确身份未命中时不回退到可能属于其他作品的同名结果。
- 无 TMDB 身份时保留原标题查找；连接失败保持未知结果；缓存身份冲突继续拒绝。

已部署到 `/data/docker_app/moviepilot-v2/overrides/emby.py`，保留 bind mount 的 inode，并重启现有 `moviepilot-v3`。容器最终 healthy，容器文件与宿主 override SHA256 一致，既有 `priority.py` 未更改。

代码备份：`/data/docker_app/moviepilot-v2/overrides/kanako-identity-20261008-124424/`。

## 进度校正与验证

- 修复后的真实 MP `/api/v1/mediaserver/exists_remote` 返回 `data={"2":[1,2,3]}`。
- 使用 MP 原生 `prepare_subscribe_progress_fields` 对缺集 `[4,5]` 计算得到 `lack_episode=2`。
- 公共更新接口不接受直接写运行进度，因此使用带订阅 ID、媒体 ID、季号、洗版状态、总集数和原缺集数条件的单行事务仅更新 `lack_episode`。
- MP `/api/v1/subscribe/1690` 回读确认 `3/5`，总集数和订阅设置保持原样。
- 实际候选适配器同时验证《雷霆令》仍返回第一季 1–22 集，缓存剧集身份与请求身份冲突时返回空。
- 4 项单元测试覆盖不同译名、光鸭排除、错误 ID 排除、分页和无身份时标题回退。

进度备份与验证记录在宿主配置目录：

- `/data/docker_app/moviepilot-v2/config/repair-1690-20261008-before.json`
- `/data/docker_app/moviepilot-v2/config/repair-1690-20261008-verification.json`

未触发全体订阅搜索或补下这三集。后续刷新会使用新的身份查询；本次未等待下一轮定时刷新。
