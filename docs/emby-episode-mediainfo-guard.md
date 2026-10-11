# Emby STRM 剧集媒体信息自动复查

> 2026-09-18 后续根因验证：已在神医插件界面开启 `ExclusiveExtract`，恢复插件对刷新阶段媒体信息的接管；此文中的定时补全已禁用。它只保留为应急工具，不是当前自动入库方案。详见 [原生链路修复验证](emby-strm-native-refresh-fix.md)。

2026-09-18 在本地 Debian 的 Emby 4.10.0.40 / Strm Assistant 3.0.0.52 上复现：

- 剧集已经成功探测并写出 `-mediainfo.json`，后续完整元数据刷新仍可将 Emby 中的 `MediaStreams` 清空，时长、大小和缓存文件保留。
- 样本 `858538`：指定源探测后获得 7 条轨道；`MetadataRefreshMode=FullRefresh` 刷新后为 0；普通 `Default` 刷新保留轨道。
- `Users/{user}/Items/{id}` 可以合并其他版本的媒体源。另一版本正常不能证明当前版本正常。
- 原 `emby-domestic-mediainfo-backfill` 仅覆盖指定成人媒体库的 Movie/Video，不覆盖电视剧 Episode。

`scripts/emby_episode_mediainfo_guard.py` 是上述刷新行为的自动恢复措施，不修改第三方插件或 Emby 数据库。它每轮复查最近 7 天入库的 STRM 剧集，并继续分页检查更早的剧集，避免文件日期较旧的新入库内容被漏掉。单轮最多补全 100 集、并发 2，新入库后等待至少 120 秒给原插件留出处理时间。

每个缺失项优先通过插件的 `Items/SyncMediaInfo` 接口恢复已有缓存：要求缓存晚于 STRM 修改时间，且该版本文件大小、时长完全一致；不满足条件则使用明确的 `MediaSourceId` 请求 Emby 自身探测。随后重新读取 `Items?Ids=...`，确认该项自己的视频轨道已写入。失败和未处理项落盘，失败按 2 分钟至 1 小时退避重试。不会发送观看进度或已播放记录，也不会将接口 HTTP 200 当作成功。

部署到 Emby 所在宿主机：

```sh
install -m 755 scripts/emby_episode_mediainfo_guard.py /usr/local/sbin/emby-episode-mediainfo-guard
install -m 644 scripts/emby-episode-mediainfo-guard.service /etc/systemd/system/
install -m 644 scripts/emby-episode-mediainfo-guard.timer /etc/systemd/system/
# 在 /etc/default/emby-episode-mediainfo-guard 中设置 EMBY_USER_ID=实际管理员用户ID
chmod 600 /etc/default/emby-episode-mediainfo-guard
systemctl daemon-reload
systemctl enable --now emby-episode-mediainfo-guard.timer
systemctl start emby-episode-mediainfo-guard.service
```

Emby 地址和 API 密钥从本机 `/data/docker_app/symedia/config/config.yaml` 的第一个 `emby_server` 配置读取；凭据放在请求头中，不写进日志。多服务器环境应单独指定对应配置。部署不需要重启 Emby。

验证和排查：

```sh
systemctl list-timers emby-episode-mediainfo-guard.timer
journalctl -u emby-episode-mediainfo-guard.service -n 30 --no-pager
cat /var/lib/emby-episode-mediainfo-guard/state.json
```

`last_run` 记录该轮扫描、成功和失败数量，`pending` 保留未完成项和下一次重试时间。定时器在上一轮完成两分钟后执行；批量入库或探测超时会增加恢复延迟。完整刷新导致轨道丢失后，到下一轮补全前仍可能短暂显示空媒体信息。

停止自动恢复只需 `systemctl disable --now emby-episode-mediainfo-guard.timer`。这不会删除媒体文件、已提取信息或持久状态。

## 本次现场验证

2026-09-18 21:06（北京时间），定时器自动执行，扫描 1737 项，处理 8 项，其中 6 项成功恢复。样本 `858538` 在完整刷新后轨道为 0，此轮自动恢复至 7，未手动调用探测；服务退出状态为成功，定时器已启用并排定下一轮。

最近 7 天的 1237 集重新查询，缺失数从部署前的 135 降至 2。剩余 `857996`、`858004` 的 STRM 所指云盘路径均返回 `FileNotFoundError`，没有可恢复缓存，已保留重试。这个结果只代表该时间窗口；更早内容由持续分页检查覆盖，未宣称整个历史库扫描完毕。
