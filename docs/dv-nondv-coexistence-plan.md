# 115 → Symedia → Emby：DV／非 DV 共存方案

## 目标与状态

保留当前待归档入口、影片／季目录和 Emby 媒体库。同一电影或同一集同时保留 DV 与非 DV，升级仅在同类别内比较。

2026-10-08 已在 Debian 主机 `192.168.5.7` 的 Symedia `v1.0.59.35` 启用本方案。下面保留设计及变更前现场，当前实施结果以本节为准。

### 已实施

- 新规则「DV与非DV共存-各自按大小」，ID `d819684c-9a0a-4795-b492-22822a0bf49c`。
- 115 任务切换为 `cover_mode=meta_weight`，电影和剧集均绑定新规则，`covered=false`。
- DV 包含 `dolby_vision` 属性，非 DV 排除该属性；保留不匹配的旧目标文件。
- 仅 `file_size_weight=1`，其余权重全部为 0，包含保存时默认补入的旧字段 `effect_weight=0`。相同或更小资源不覆盖。
- 新规则开启源文件与目标文件元数据提取；115 任务开启 `cache_metadata`。
- 全部命名规则、目录、其他归档任务均保持原样；通过接口前后比较验证。
- 电影旧模板的 `edition` 在实际归档测试中包含 DV，之前“必须修改电影模板”的推断已被测试纠正；无需添加重复标签。

备份与验证记录：`/var/backups/symedia-dv-coexist-20261008-115520/`，含配置 YAML、SQLite 一致性备份、修改前任务和命名规则、最终规则、接口验证以及隔离测试日志。

### 光鸭归档同步启用

2026-10-08 按用户要求，「光鸭转存归档」（`baea8875-78fd-439b-8d8c-a046f22a58f0`）也绑定同一条双版本权重规则。电影／剧集洗版、常规覆盖关闭、元数据缓存、补缺与追更设置均与 115 任务一致。

光鸭自己的来源目录、目标目录、命名规则和任务启用状态保持原样。通过管理接口及持久化 YAML 回读确认，全部命名规则、115／123 任务和共享权重规则均未被修改。复用此前已完成隔离测试的规则，本次未再次执行真实光鸭文件归档。

本次备份：`/var/backups/symedia-guangya-dv-20261008-120959/`，包含原配置、任务列表、命名规则、共享权重规则和回读验证记录。

### SenPlayer 网盘来源标签

2026-10-08 按用户要求增加 SenPlayer 可见的网盘来源标签：

- 115 归档任务改用「115-网盘标签」规则，文件名在扩展名前增加 ` ☁️`。
- 光鸭归档任务改用「光鸭-网盘标签」规则，文件名在扩展名前增加 ` 🦆`。
- DV 标签仍保留在来源标签前，例如 `第12集.DV ☁️.mkv`。
- 只修改这两个任务绑定的命名规则；DV／非 DV 权重规则仍使用原来的 `d819684c-9a0a-4795-b492-22822a0bf49c`。
- 其他媒体规则、任务来源／目标目录和 Emby 媒体库没有变更。

旧资源先只处理《无可替代》：

- 115 云盘重命名 30 个视频，光鸭云盘重命名 19 个视频。
- 通过 CloudDrive2 gRPC 后端逐个重命名，刷新目录后核对每个文件 ID、大小和新名称；没有文件冲突，视频内容未复制或删除。
- 本地对应的 49 个 STRM 已更新为带标签的新文件名和云盘目标；旧 STRM 与关联旧 sidecar 保留在 `/var/backups/symedia-cloud-label-20261008-132828/` 的 `obsolete-*` 目录中。
- Emby 刷新后，S01E12 的四个媒体源实际返回：`☁️`、`🦆`、`DV ☁️`、`DV 🦆`，每个媒体源均恢复 4 条媒体轨道。SenPlayer 读取 Emby 版本名后即可显示网盘来源。

新增规则 ID：115 为 `0d5f3d89-f073-479f-be4c-361b41c9359e`，由原规则 `09a6cd99-821e-423a-bdde-1b80c0afd8f0` 派生；光鸭为 `b1281a71-606f-4552-b207-c88bc3eda22b`，由原规则 `a70bf005-4df5-482c-8e63-20386126a1d2` 派生。原规则保留未删除。完整备份、修改前配置、修改后规则和回读结果在 `/var/backups/symedia-cloud-label-20261008-132828/`。

### 已验证的范围

使用 `/tmp` 下的稀疏占位文件，通过生产 Symedia 的原生测试与手动归档接口执行真实复制／替换操作；目标不在媒体库或 STRM 监控范围。没有使用真实云盘视频进行覆盖测试，测试文件已清理。

- 文件名 DV、DoVi、DV+HDR 均识别为 DV；HDR+Atmos 和 SDR 未误判为 DV。
- 剧集先非 DV 后 DV、电影先 DV 后非 DV，均在同一目录保留两份。
- 剧集 DV 从 20 MB 升为 40 MB，非 DV 的 30 MB 未变；非 DV 从 30 MB 升为 50 MB，DV 的 40 MB 未变；10 MB DV 被拒绝替换。
- 电影 DV 从 20 MB 升为 40 MB，HDR 的 30 MB 未变。
- 显式清零 `effect_weight` 后，60 MB SDR 替换 50 MB HDR，40 MB DV 保持原样，验证类内只看大小。
- 最终接口、YAML 和 SQLite 均已验证规则持久化，生产 115 任务保持启用。

**限制：**原生元数据提取失败会回退文件名识别，不能保证识别“文件名未标 DV 且媒体读取失败”的资源。本次未加入阻断未知资源的补丁，未验证真实云盘 DV 探测或 Emby 播放切换。测试归档会留下原生归档历史，测试路径均以 `/tmp/symedia-dv-` 开头。

## 已核实的现场

配置：`/data/docker_app/symedia/config/config.yaml`。

115 任务「115转存归档」：

- 来源：`/CloudNAS/115open/我的接收/待归档`。
- 目标根：`/CloudNAS/115open`，继续使用既有电影／电视剧分类。
- `cover_mode=normal`、`covered=true`、`cover_rule=size`。
- 电影和电视剧的权重洗版开关均关闭。
- `follow_update=false`、`fill_missing=false`、`force=true`。
- `extract_metadata=false`、`force_extract_metadata=false`、`cache_metadata=false`。
- 失败目录：`/CloudNAS/115open/我的接收/重复归档定时删除`。

当前电影命名：

```jinja
{{title}} ({{year}}) - {{videoFormat}}.{{edition}}.{{videoCodec}}.{{audioCodec}}-{{releaseGroup}}{{fileExt}}
```

当前剧集命名：

```jinja
{{title}}.{{year}}.{{season_episode}}.第{{episode}}集.{{dolby_vision}}..{{fileExt}}
```

电影模板未显式保留 `dolby_vision`，剧集模板已经包含它；不能据此认为共存已经得到保护。

现有 STRM 目录树同步从 `/CloudNAS/115open/电影`、`/CloudNAS/115open/电视剧` 分别到 `/media/电影`、`/media/电视剧`。

数据库 `symedia.db` 的 `meta_weight` 表存在「默认配置」和「dv」规则；默认配置的版本控制关闭，「dv」记录尚无版本控制字段。115 任务当前没有启用这些权重规则。

## 原生能力与实际限制

运行镜像的前端 `transfer_list-DXmvd1eZ.js` 对常规覆盖的说明：

> 电影文件名可以不相同，电影文件开启覆盖时，目标文件夹中电影文件最多只能有一个。
> 剧集覆盖会匹配目标文件夹中集数相同的视频文件。

因此仅给文件加 DV 后缀无法解决当前覆盖规则的问题。

前端 `meta_weight-frzCZpf7.js` 的「版本控制」说明：

> 开启后，文件必须命中某个版本规则才允许入库，并且只与同版本文件比较覆盖。

后端配置模型 `Symedia/core/config/schemas/MetaWeightRule.py` 支持：

- `version_control_enabled`。
- `version_control_versions`，每个版本支持包含／排除条件。
- 条件属性 `attribute`，`values=[]` 表示该属性有值即可。
- `version_control_delete_invalid_dest_files`，可独立禁止清理未匹配的旧文件。

前端关于优先级的说明与模型中的顺序说明并不一致，所以方案使用互斥条件，不依赖拖动顺序。覆盖执行模块受 PyArmor 保护，本次没有验证真实文件操作的完整行为。

## 建议配置

新建「DV与非DV共存」权重规则，避免改变已有规则的其他用途。版本控制部分：

```json
{
  "version_control_enabled": true,
  "version_control_delete_invalid_dest_files": false,
  "version_control_versions": [
    {
      "name": "DV",
      "include_conditions": [{"attribute": "dolby_vision", "values": []}],
      "exclude_conditions": [],
      "file_name_regex": ""
    },
    {
      "name": "非DV",
      "include_conditions": [],
      "exclude_conditions": [{"attribute": "dolby_vision", "values": []}],
      "file_name_regex": ""
    }
  ]
}
```

这是新权重规则中的配置片段，不是可直接替换整个规则的完整 JSON。

115 任务建议变更：

| 配置 | 当前 | 建议 |
| --- | --- | --- |
| 覆盖模式 | 常规覆盖 | 权重洗版 |
| 电影权重洗版 | 关闭 | 开启，选择新规则 |
| 电视剧权重洗版 | 关闭 | 开启，选择新规则 |
| 常规覆盖开关 `covered` | 开启 | 关闭，样本确认不回退到跨版本常规覆盖 |
| 删除未匹配的目标文件 | 新规则未启用 | 关闭 |
| 补缺模式 | 关闭 | 保持关闭，避免按已有集号阻止另一版本入库 |
| 追更模式 | 关闭 | 保持关闭，避免失败资源直接删除 |

评分只决定同类中的升级结果；无需靠给 DV 更高分来实现共存。第一阶段可以继承默认评分，但它与原先单纯按文件大小覆盖并不等价，应通过样本确认升级偏好。

命名继续放在同一电影／季目录。以下是使用当前界面已有字段的候选模板，须预览字段渲染与空值行为后应用。

电影：

```jinja
{{title}} ({{year}}) {tmdb-{{tmdbid}}} - {{videoFormat}}.{{dolby_vision}}.{{dynamic_range}}.{{edition}}.{{videoCodec}}.{{audioCodec}}-{{releaseGroup}}{{fileExt}}
```

剧集：

```jinja
{{title}}.{{year}}.{{season_episode}}.第{{episode}}集.{{videoFormat}}.{{dolby_vision}}.{{dynamic_range}}.{{videoCodec}}-{{releaseGroup}}{{fileExt}}
```

电影公共前缀与其现有文件夹名保持一致，后面的版本标签供区分。STRM 必须保留相同版本差异。不同容器扩展名转成 `.strm` 后也不得冲突；发生冲突时追加稳定来源标识，不能静默覆盖。

## 识别可靠性是保证共存的前提

`dolby_vision` 空值既可能是非 DV，也可能只是没识别出来。上述原生规则本身不能证明空值的原因。

- DV+HDR 双兼容文件归 DV 组。
- Dolby Atmos、TrueHD、DDP 都是音频信息，不能据此判定 DV。
- 启用／验证源文件与目标文件的媒体信息提取及缓存，核实确实写入 `dolby_vision` 字段。
- 文件名未标 DV，但视频实际有 DV 的样本必须正确分组。
- 提取失败或视频信息不完整时，不进入洗版比较；保留到不受定时删除影响的待确认目录。
- 若原生提取失败后仍按空值进入非 DV，严格保证需要在整理前增加识别成功检查；只有明确分类完成的文件才能进入 Symedia 监控入口。
- 若老资源缺少 DV 标记，先补识别／命名，再放开覆盖，避免它被误当成非 DV。

本项目 `app/app.py::_text_has_dolby` 当前把「杜比」「全景声」、`atmos` 等均视为杜比资源，只适合现有宽泛筛选，不可直接复用为 DV 分类器。

当前失败目录名为「重复归档定时删除」，不能用它长期保存待确认资源；上线前核对其清理任务范围。

## 隔离样本验收与上线顺序

先在独立测试来源／目标目录使用复制的样本，不调用生产移动任务：

1. 普通版先到、DV 后到；交换到达顺序；两份都保留。
2. 同一集 DV 与普通版同时到达；不存在并发覆盖。
3. 更好 DV 到达，仅替换 DV；更好非 DV 到达，仅替换非 DV。
4. DV+HDR 只占 DV 类；HDR+Atmos 仍属非 DV。
5. 不带 DV 文件名的真实 DV 能被探测；探测失败停止洗版。
6. 未匹配的旧文件保持原样；电影多剪辑版不互相删除。
7. 两个 STRM 分别指向正确视频；Emby 的两个媒体源及其视频信息与路径相符。
8. Emby 重新扫描／刷新后仍可分别选择和播放；字幕能匹配对应版本。
9. 相同文件重试不增殖；同类淘汰不误删共享海报、NFO 和其他版本的字幕。

验收通过后备份当前任务与命名配置，切换 115 任务到新规则；对存量先做识别清单，再逐批调整命名，不直接对全库重归档。

自动补齐第二版本属于后续独立能力：现有按「此集已存在」的补缺不能代表 DV 与非 DV 都齐全。需要按影片／季集／版本类别分别记录缺失状态。Emby 合并展示和物理文件保留分别验收。
