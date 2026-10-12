# 查漏补缺「扫不出漏集」排查单

> 现象：某客户端扫描 228 部剧，结果 `缺集剧 0 部，缺季 0，共缺 0 集`，但同一镜像在另一台部署上能正常发现漏集。
> 结论摘要：**大概率是客户端 Emby 侧的差异，不是镜像本身的 bug**；但代码里确实存在一条「静默归零」路径，会把“查不到原因”伪装成 `status: success`，这部分需要修。

---

## 一、先说结论

查漏补缺的“缺集”完全依赖 **Emby 提供的两类信号**，代码不会自己去猜“这一季应该有几集”：

| 信号 | 来源 | 代码里的位置 |
|---|---|---|
| ① 显式缺失标记 | Emby 的「缺失剧集」虚拟条目（`IsMissing=true` / `LocationType=virtual\|missing`） | `_extract_emby_missing_seasons` |
| ② 集号断档推断 | 该剧 Episode 索引里 `ParentIndexNumber` + `IndexNumber` 的编号空洞 | `_extract_emby_missing_episode_numbers_from_index` |

**② 的能力边界很关键**（很多“扫不出”都栽在这里）：

- 只能发现 **同一季内部/开头的断档**（如 E01、E02、E04 → 缺 E03）；
- **发现不了季尾缺集**：某季只到 E20，但实际应有 E24 → 无信号，判定为不缺；
- **发现不了“整季不存在”**：只有 S01，而实际应有 S01–S03 → 无信号（代码只在 `1 .. max(已有季)` 范围内推断）；
- 开头断档还有额外限制：首个集号必须比较小（≤9，另一条路径为 ≤20）才推断，避免把绝对集号误判成漏集；

所以：**如果客户端 Emby 没有开启「缺失剧集」，那么季尾缺集、整季缺失天然扫不出来**，而这类正是最常见的漏集形态。

---

## 二、两条决定性证据（请客户端提供）

### 证据 1：日志里的这行明细（最直接）

查漏补缺每次跑完都会写一行明细日志，请在该客户端日志里搜索 **`missing_fetch_mode=`**：

```
[INFO] trigger=... mode=preview scanned=228 missing=0 ... inferred_missing=0 api_errors=0 ... \
missing_fetch_mode=episode_index|per_series bulk_missing_error=... season_level_probe_skipped=... strict_missing=...
```

怎么读：

| 字段 | 取值 | 含义 |
|---|---|---|
| `missing_fetch_mode` | `per_series` | Episode 索引读取失败，退回逐剧查漏 → **基本可确定是这条静默路径** |
| | `episode_index` | 索引正常，但确实没识别出缺集 → 看下面证据 2（Emby 侧） |
| `bulk_missing_error` | 非 `-` | 索引读取的具体报错（网络/反代/权限/超时） |
| `season_level_probe_skipped` | ≈ 剧集总数 | 大库跳过了「逐剧季度兜底」（阈值 `max(24, 并发数×4)`，228 部必然跳过） |
| `strict_missing` | `true` | 勾了「仅按 Emby 缺失标记」，所有推断被关闭 |

### 证据 2：直接用 API 探测客户端 Emby 有没有缺失信号

```bash
# A. 带 IsMissing=true 的查询（把地址/KEY 换成客户端的）
curl -s -H "X-Emby-Token: <API_KEY>" \
  "http://<emby-host>:8096/Items?Recursive=true&IncludeItemTypes=Episode&IsMissing=true&Limit=1"

# A2. 对照：不带 IsMissing 的同一查询（判断过滤是否真的生效）
curl -s -H "X-Emby-Token: <API_KEY>" \
  "http://<emby-host>:8096/Items?Recursive=true&IncludeItemTypes=Episode&Limit=1"
```

判读方法（**已在一台 Emby 4.10.0.40 上实测**）：

| 现象 | 含义 |
|---|---|
| A 的 `TotalRecordCount` == A2 的 `TotalRecordCount` | **`IsMissing=true` 过滤被服务端忽略**（实测 4.10：全部 / =true / =false 三者全等，均为 80727）→ 该版本虚拟缺失条目已不存在 |
| 返回条目里 `LocationType` / `IsMissing` 全为 `null` | 同上：新版**不再返回这两个字段**（实测 200 条 Episode + 100 条 Season 全为 null） |
| A 命中且条目 `LocationType=virtual` 或 `IsMissing=true` | 老版 Emby，缺失标记信号可用 |

> **实测事实（Emby 4.10.0.40，2026-10-12）**：`/Items?IsMissing=true` 返回的是**全部剧集**，`LocationType`/`IsMissing` 字段也不再输出 → **信号 ① 在新版 Emby 上已彻底失效**。`/Shows/Missing` 在 8 万条 Episode 规模下响应超时（25s / 180s 均超时），不可作为替代接口。
>
> **推论**：跑在新版 Emby 上的实例，能否扫出漏集**完全取决于信号 ②（集号断档推断）**。本项目生产实例（4.10.0.40）工作正常，其日志为 `missing_fetch_mode=episode_index ... inferred_missing=128` —— 128 个缺集**全部**来自断档推断，没有一条来自 Emby 标记。
> 所以「我的 Emby 版本更高却能扫出来」与「客户端扫不出来」**并不矛盾**：分水岭不是 Emby 版本，而是**这次运行走没走通 Episode 索引**（`missing_fetch_mode` 是 `episode_index` 还是 `per_series`）。

---

## 三、客户端需要检查的 Emby 设置（按顺序）

1. **先确认 Emby 版本，再决定找哪个入口（2026-10 实测补充）**
   Emby 官方论坛确认（2025-08 帖 #141476）：**新版 Emby（约 4.9.x 起）已移除媒体库级的「显示每季里缺少的剧集」选项，且不再生成虚拟缺失剧集条目**（原话：*The virtual Missing Episodes no longer exist*）。本项目在一台 **4.10.0.40** 上实测确认：`IsMissing=true` 过滤被忽略、`LocationType`/`IsMissing` 字段不再返回。
   - **旧版（4.8.x 及更早）**：两处开关都要开 —— 媒体库级别（编辑库 → 高级 → 「显示每季里缺少的剧集」）+ 用户级别（设置 → 显示），开完**重新扫描媒体库**。
   - **新版（4.9.x+）**：这个开关**已经不存在了，找不到是正常的**，不用再找。新版查看缺失的入口是：控制台 → **元数据管理器 → 视图 → 缺失剧集**（全库），或剧集/季的**三点菜单 → 查看缺失剧集**。
   - **对查漏补缺的实际影响**：新版 Emby 上信号 ① 已失效，程序自动退化为只用信号 ②（集号断档推断）。这本身能工作（本项目生产实例就是这条路），但如果**这次运行的 Episode 索引读取失败**（`missing_fetch_mode=per_series`），就会退到只认缺失标记的逐剧路径 → 在新版 Emby 上必然得 0。**这是最可能的成因，务必核对证据 1 的那行日志。**
2. **「查漏媒体库」要覆盖目标剧集**：留空＝全部媒体库；若只选了部分库，会扫到一堆本来就完整的库。
3. **别勾「严格模式：仅认 Emby 明确缺失标记」**（`strict_missing_markers_only`）：勾上后连集号断档推断都没有了。
4. **「仅处理已播出的缺失剧集」**（`only_aired`）默认勾选：季尾还没播的集不会算缺，属正常。
5. **忽略名单**：确认没有把剧名/剧集 id 加进去（命中会直接跳过，日志里有“忽略名单已过滤剧集 N 部”）。
6. **网络与反代**：若 Emby 在反向代理后面，注意大响应被截断/超时（索引读取是 `Limit=2000` 的分页请求，超时 25s）——这会让 `missing_fetch_mode` 变成 `per_series`。

---

## 四、代码侧已做/待做的改进

> 以下 1、2 两项**已在 0.10.86 修复并上线**（2026-10-12），并新增日志字段 `missing_markers_supported=true|false|unknown`：true 表示该 Emby 仍返回 `IsMissing`/`LocationType` 字段，false 表示不再返回（新版 Emby），unknown 表示本次没采到条目。判断方式为「抓到的条目里是否出现过这两个键」，零额外请求。

1. **静默归零（已在 0.10.86 修复）**
   原先 `bulk_missing_error` 非空时只写一条 `[WARN]`，**不计入 `api_errors`、不改 `status`、不写进结果消息** → 用户看到的是 `status: success, 缺 0 集`，完全看不出“索引没读到”。
   现在：「Episode 索引读取失败」「大库跳过季度兜底」「Emby 缺失标记不可用」三种情况都会写进结果消息；其中索引失败且本次一个缺集都没扫到时，`status` 降级为 `warning`。
2. **回退路径在新版 Emby 上等于死路（已在 0.10.86 处理）**
   索引读取失败 → 回退逐剧 `IsMissing=true`（`_emby_fetch_missing_episode_items`）。实测 4.10 上该过滤被忽略、`LocationType`/`IsMissing` 字段不再返回，而 `_extract_emby_missing_seasons` 出于防误报设计**只认显式标记**。现在通过字段探测识别出这种情况，并在结果消息里明确告知「该 Emby 不再提供缺失标记，只能靠集号断档推断；季尾缺集与整季缺失不会被识别」；若同时开了严格模式，直接给出「本次不会发现任何缺集，请取消严格模式」的警告。
3. **季尾/整季缺失检测（未做，改动较大）**
   现有算法只能靠 Emby 虚拟条目感知“应该在但不存在的集”。在**新版 Emby 上这条路已死**（实测 4.10 无虚拟条目），所以“季尾缺集 / 整季缺失”目前**无法发现**。可用 TMDB 的季集数（`number_of_episodes`）来补，但这会引入 TMDB 依赖与额外请求量。
4. 「大库跳过季度兜底」阈值（`max(24, 并发数×4)`）对 228 部这种库等于完全关闭兜底，值得重新评估。

---

## 五、一句话给客户端

> 请把**查漏补缺日志里含 `missing_fetch_mode=` 的那一整行**发来（这是决定性证据）。若它是 `per_series`，说明 Episode 索引没读到、走的是只认 Emby 缺失标记的旧路径 —— 而新版 Emby（4.9+）已不再生成缺失标记，所以必然得 0，这与 Emby 里怎么设置无关。
> 顺带告知 Emby 版本号：4.8.x 及更早才有「显示每季里缺少的剧集」开关（媒体库「高级」页签 + 用户「设置 → 显示」两处，开完重扫库）；4.9.x+ 这个选项已被官方移除，找不到是正常的，改看「元数据管理器 → 视图 → 缺失剧集」。
