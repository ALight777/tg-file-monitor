# MDC v1.36.0 日期番号误识别修复

部署：192.168.5.7，容器 `mdc`，2026-09-19。

内置国产分类规则 `(?i)91[a-z]{0,}-?\d{3,}` 没有左侧边界，将 `091726_100` 中的 `91726` 抢先识别成国产 `91-726`。单独设置无码类型只改变数据源，不能纠正已经解析错的番号，会导致模糊搜索匹配另一部影片，不能作为独立修复。

## 部署的修复

`scripts/mdc_date_number_entrypoint.sh` 在启动时校验后端二进制 SHA-256，只对已验证的 v1.36.0 构建执行等长正则替换：

```text
(?i)91[a-z]{0,}-?\d{3,}
(?i)\b91[a-z]*?-?\d{3,}
```

这是对闭源后端构建的本地二进制修正，不是官方版本更新。长度、唯一匹配和修改后完整文件 SHA-256 均校验；原文件保留于宿主机。其他构建不会盲目打补丁，启动时会记录跳过警告，需要重新验证日期番号识别。

宿主机脚本：`/data/docker_app/mdc/patches/date-number-entrypoint.sh`。
Compose：`/data/docker_app/dpanel/config/compose/mdcng/docker-compose.yaml`，挂载脚本后将其设为入口，最后调用原 `/usr/local/bin/entrypoint.sh`。容器重建时自动重应用相同构建的修正。

同时使用原生配置：

- 全局及两个日本监控目录的独立 `file_sanitize_list` 增加 `4k688.com@` 和 `r:(?i)-(?:PACO|1PON|10MU)$`；只过滤解析文本，不改原文件名。
- `provider.series_type_keywords_in_path.jav_uncensored` 增加 `-PACO`、`-1PON`、`-10MU`、`-CARIB`，按明确的来源尾标选择无码数据源。

## 验证

在无网络、无真实媒体挂载的隔离 MDC 容器里通过真实任务解析测试：

| 文件名 | 解析番号 |
|---|---|
| `4k688.com@091726_100-PACO.mp4` | `091726_100` |
| `4k688.com@091726_01-10MU.mp4` | `091726_01` |
| `4k688.com@091726_001-1PON.mp4` | `091726_001` |
| `4k688.com@091726-001-CARIB.mp4` | `091726-001` |
| `91CM-209.mp4` | `91CM-209` |
| `91-123.mp4` | `91-123` |
| `HEYZO-3964.mp4` | `HEYZO-3964` |
| `FC2PPV-4978784.mp4` | `FC2-4978784` |

生产自动重试中，12024 自动识别 `091726_01` 并归档成功；12023 自动识别 `091726_001`，但各数据源未查到条目，仍为刮削失败。识别正确与数据源收录是两个不同结果。

12019 使用空重试参数、无手动番号覆盖，自动将 `4k688.com@091526_100-PACO.mp4` 识别为 `091526_100`，11:20:29 完成元数据、视频归档和 NFO 写入。生产侧覆盖了 PACO 与 10MU 的自动识别和归档。隔离测试容器已删除，8 项回归结果保存在宿主机 `/data/docker_app/mdc/patches/parser-regression-results.json`。

测试分类配置时 12025 曾被模糊匹配为 `091726-001` 并归档。已按 `091726_100` 修正重试，成功移动至正确的 pacopacomama 目录，重新生成元数据；错误目录已无媒体和元数据。该次修复使用手动覆盖恢复错误记录，后续自动识别由解析补丁实现。

## 回退

变更前备份：

- `/data/docker_app/mdc/data/config.json.bak-date-code-20260919`
- `/data/docker_app/dpanel/config/compose/mdcng/docker-compose.yaml.bak-date-number-20260919`
- `/data/docker_app/mdc/patches/mdc_ng_app.v1.36.0.original`

移除 Compose 中此次新增的 entrypoint 和脚本挂载后重建容器，即恢复镜像原始后端。配置回退应只移除本次新增的过滤项和类型关键词，避免覆盖用户后续保存的 Cookie 等配置。
