# OpenAPI 接口列表

本文档列出当前公开 OpenAPI 接口。生产环境示例域名为 `https://hdhive.com`。

## 总览

OpenAPI 分两类：

| 类型 | 前缀 | 说明 |
|---|---|---|
| 用户授权接口 | `/api/public/openapi/oauth` | 授权预览、确认授权、换取 Token、刷新 Token、撤销 Refresh Token |
| 业务接口 | `/api/open` | 资源查询、解锁、分享管理、用户信息、签到、用量查询 |

业务接口都需要：

```http
X-API-Key: app-secret
```

除 `meta` 接口外，业务接口必须同时携带 OpenAPI 用户 Access Token；站内登录态 JWT 不再适用于 `/api/open/*`：

```http
Authorization: Bearer user-access-token
```

## 用户授权接口

| 方法 | 路径 | 认证 | 说明 |
|---|---|---|---|
| GET | `/api/public/openapi/oauth/authorize` | HDHive 登录 Cookie | 获取授权页展示信息 |
| POST | `/api/public/openapi/oauth/authorize` | HDHive 登录 Cookie | 用户确认授权并生成授权码 |
| POST | `/api/public/openapi/oauth/token` | `X-API-Key` 应用 Secret | 授权码换取用户 Token |
| POST | `/api/public/openapi/oauth/refresh` | `X-API-Key` 应用 Secret | 使用 Refresh Token 刷新用户 Token |
| POST | `/api/public/openapi/oauth/revoke` | `X-API-Key` 应用 Secret | 撤销 Refresh Token |

## 业务接口

| scope | 方法 | 路径 | 说明 |
|---|---|---|---|
| `meta` | GET | `/api/open/ping` | 验证应用 Secret |
| `meta` | GET | `/api/open/quota` | 查询当前应用配额状态 |
| `meta` | GET | `/api/open/usage` | 查询历史用量统计 |
| `meta` | GET | `/api/open/usage/today` | 查询今日用量统计 |
| `query` | GET | `/api/open/resources/:type/:tmdb_id` | 根据 TMDB ID 获取资源列表 |
| `query` | POST | `/api/open/check/resource` | 检查资源链接网盘类型 |
| `query` | GET | `/api/open/shares/:slug` | 获取分享详情 |
| `unlock` | POST | `/api/open/resources/unlock` | 解锁资源并获取链接 |
| `write` | GET | `/api/open/shares` | 获取当前用户的分享列表 |
| `write` | POST | `/api/open/shares` | 创建分享 |
| `write` | PATCH | `/api/open/shares/:slug` | 更新分享 |
| `write` | DELETE | `/api/open/shares/:slug` | 删除分享 |
| `write` | POST | `/api/open/checkin` | 当前用户每日签到 |
| `query` | GET | `/api/open/me` | 获取当前授权用户基础信息 |
| `vip` | GET | `/api/open/vip/entitlements` | 查询当前 Premium 用户权益摘要 |
| `vip` | GET | `/api/open/vip/weekly-free-quota` | 查询长期 Premium 每周免费解锁状态 |

## GET /api/public/openapi/oauth/authorize

获取授权页展示信息。该接口需要 HDHive 站内登录 Cookie；未登录时前端授权页会跳转到登录页。

### Query 参数

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `client_id` | string | 是 | OpenAPI 应用公开 Client ID |
| `redirect_uri` | string | 是 | 授权完成回调地址，必须是完整 URL |
| `scope` | string | 否 | 请求 scope，空格分隔 |
| `state` | string | 是 | 第三方应用状态值 |
| `response_mode` | string | 否 | `redirect`、`postmessage` 或 `webhook`，必须与应用固定模式一致 |

### 成功响应字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `data.client_id` | string | 应用 Client ID |
| `data.app_name` | string | 应用名称 |
| `data.description` | string | 应用描述 |
| `data.icon_url` | string | 应用图标 |
| `data.auth_level` | string | 应用等级 |
| `data.callback_mode` | string | 应用固定回调模式 |
| `data.webhook_url_masked` | string | Webhook 模式下的脱敏地址 |
| `data.redirect_uri` | string | 本次授权回调地址 |
| `data.state` | string | 原样回显 state |
| `data.requested_scopes` | string[] | 本次请求 scope |
| `data.allowed_scopes` | string[] | 应用允许 scope |
| `data.user` | object | 当前登录用户摘要 |
| `data.expires_in` | integer | 授权码有效期秒数 |

## POST /api/public/openapi/oauth/authorize

用户确认授权并生成一次性授权码。该接口由 HDHive 授权页调用，第三方应用通常不直接调用。

### Body 参数

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `client_id` | string | 是 | OpenAPI 应用公开 Client ID |
| `redirect_uri` | string | 是 | 授权完成回调地址 |
| `scope` | string | 否 | 请求 scope，空格分隔 |
| `state` | string | 是 | 第三方应用状态值 |
| `response_mode` | string | 否 | 期望回调模式，必须与应用固定模式一致 |

### 成功响应

```json
{
  "success": true,
  "code": "200",
  "message": "success",
  "data": {
    "code": "authorization-code",
    "response_mode": "redirect",
    "redirect_uri": "https://client.example.com/callback",
    "expires_in": 600
  }
}
```

HDHive 前端会根据 `response_mode` 完成 redirect、postMessage 或 webhook 回传。

## POST /api/public/openapi/oauth/token

使用授权码换取 OpenAPI 用户 Token。

### Header

```http
X-API-Key: app-secret
Content-Type: application/json
```

### authorization_code Body

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `grant_type` | string | 是 | 固定为 `authorization_code` |
| `code` | string | 是 | 一次性授权码 |
| `redirect_uri` | string | 是 | 必须与创建授权码时的 `redirect_uri` 完全一致 |

### 请求示例

```bash
curl -X POST https://hdhive.com/api/public/openapi/oauth/token \
  -H "X-API-Key: app-secret" \
  -H "Content-Type: application/json" \
  -d '{
    "grant_type": "authorization_code",
    "code": "authorization-code",
    "redirect_uri": "https://client.example.com/callback"
  }'
```

### 成功响应字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `data.access_token` | string | OpenAPI 用户 Access Token |
| `data.refresh_token` | string | Refresh Token |
| `data.token_type` | string | 固定为 `Bearer` |
| `data.expires_in` | integer | Access Token 有效期秒数 |
| `data.refresh_expires_in` | integer | Refresh Token 有效期秒数 |
| `data.scope` | string | 空格分隔 scope |
| `data.scopes` | string[] | scope 数组 |

## POST /api/public/openapi/oauth/refresh

使用 Refresh Token 刷新 OpenAPI 用户 Token。

### Header

```http
X-API-Key: app-secret
Content-Type: application/json
```

### Body 参数

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `refresh_token` | string | 是 | Refresh Token |

### 说明

- Access Token 过期后，业务接口会返回 `OPENAPI_REFRESH_REQUIRED`。
- Refresh Token 无效、已撤销、已过期，或授权用户/应用状态变化时，会返回 `OPENAPI_REAUTH_REQUIRED`，此时应重新发起 OAuth 授权。

## POST /api/public/openapi/oauth/revoke

撤销 Refresh Token。撤销后该 Refresh Token 不能再换取新的用户 Access Token。

### Header

```http
X-API-Key: app-secret
Content-Type: application/json
```

### Body 参数

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `refresh_token` | string | 是 | 要撤销的 Refresh Token |

### 请求示例

```bash
curl -X POST https://hdhive.com/api/public/openapi/oauth/revoke \
  -H "X-API-Key: app-secret" \
  -H "Content-Type: application/json" \
  -d '{"refresh_token":"refresh-token"}'
```

## GET /api/open/ping

验证应用 Secret 是否有效。

### 认证

```http
X-API-Key: app-secret
```

### 请求示例

```bash
curl -H "X-API-Key: app-secret" https://hdhive.com/api/open/ping
```

### 成功响应

```json
{
  "success": true,
  "code": "200",
  "message": "success",
  "data": {
    "message": "pong",
    "api_key_id": 1,
    "name": "My OpenAPI App"
  }
}
```

## GET /api/open/quota

查询当前应用在服务端看到的配额状态。具体生产阈值以服务端配置为准，客户端不应写死。

### 认证

```http
X-API-Key: app-secret
```

### 响应字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `data.daily_reset` | integer | 日配额重置时间戳 |
| `data.endpoint_limit` | integer / null | 当前接口配额限制，未配置时为空 |
| `data.endpoint_remaining` | integer / null | 当前接口剩余配额，未配置时为空 |

## GET /api/open/usage

查询当前应用的历史用量统计。

### Query 参数

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `start_date` | string | 否 | 开始日期，格式 `YYYY-MM-DD` |
| `end_date` | string | 否 | 结束日期，格式 `YYYY-MM-DD` |

### 请求示例

```bash
curl -H "X-API-Key: app-secret" \
  "https://hdhive.com/api/open/usage?start_date=2026-05-01&end_date=2026-05-19"
```

### 响应字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `data.daily_stats` | array | 每日调用统计 |
| `data.endpoint_stats` | array | 按接口聚合统计 |
| `data.summary` | object | 汇总统计 |

## GET /api/open/usage/today

查询当前应用今日用量。

### 响应字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `data.total_calls` | integer | 总调用次数 |
| `data.success_calls` | integer | 成功调用次数 |
| `data.failed_calls` | integer | 失败调用次数 |
| `data.avg_latency` | number | 平均耗时 |

## GET /api/open/resources/:type/:tmdb_id

根据媒体类型和 TMDB ID 获取资源列表。

### 认证与权限

| 项 | 要求 |
|---|---|
| Header | `X-API-Key` |
| 用户身份 | 推荐携带用户 Access Token，用于返回 `is_unlocked` |
| scope | `query` |

### Path 参数

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `type` | string | 是 | `movie` 或 `tv` |
| `tmdb_id` | string | 是 | TMDB ID |

### 请求示例

```bash
curl -H "X-API-Key: app-secret" \
  -H "Authorization: Bearer user-access-token" \
  https://hdhive.com/api/open/resources/movie/550
```

### 响应字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `data[].slug` | string | 资源 slug，无横杠 UUID |
| `data[].title` | string / null | 资源标题 |
| `data[].pan_type` | string / null | 网盘类型 |
| `data[].media_url` | string | 站内媒体详情 URL |
| `data[].media_slug` | string | 媒体 slug |
| `data[].share_size` | string / null | 分享大小 |
| `data[].video_resolution` | string[] | 分辨率 |
| `data[].source` | string[] | 片源 |
| `data[].subtitle_language` | string[] | 字幕语言 |
| `data[].subtitle_type` | string[] | 字幕类型 |
| `data[].unlock_points` | integer / null | 解锁积分 |
| `data[].is_unlocked` | boolean | 当前用户是否已解锁 |
| `data[].user` | object / null | 分享者摘要 |
| `meta.total` | integer | 返回数量 |

## POST /api/open/resources/unlock

代表当前用户解锁资源并获取链接。

### 认证与权限

| 项 | 要求 |
|---|---|
| Header | `X-API-Key`、`Authorization: Bearer <user-access-token>` |
| 用户身份 | 必须 |
| scope | `unlock` |

### Body 参数

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `slug` | string | 否 | 单个资源 slug，兼容旧版调用 |
| `slugs` | string[] | 否 | 批量资源 slug 列表，支持带横杠或不带横杠 UUID |

### 批量解锁限制

- 普通用户：单次最多 1 个资源。
- 普通 VIP：单次最多 5 个资源。
- 长期 VIP：单次最多 10 个资源。
- 一次批量请求无论包含多少个资源，都只计 1 次解锁 QPS。

### 请求示例

```bash
curl -X POST https://hdhive.com/api/open/resources/unlock \
  -H "X-API-Key: app-secret" \
  -H "Authorization: Bearer user-access-token" \
  -H "Content-Type: application/json" \
  -d '{"slug":"a1b2c3d4e5f647898765432112345678"}'
```

```bash
curl -X POST https://hdhive.com/api/open/resources/unlock \
  -H "X-API-Key: app-secret" \
  -H "Authorization: Bearer user-access-token" \
  -H "Content-Type: application/json" \
  -d '{"slugs":["a1b2c3d4e5f647898765432112345678","b2c3d4e5f64789876543211234567890"]}'
```

### 成功响应

```json
{
  "success": true,
  "code": "200",
  "message": "解锁成功",
  "data": {
    "url": "https://pan.example.com/s/abc123",
    "access_code": "x1y2",
    "full_url": "https://pan.example.com/s/abc123?pwd=x1y2",
    "already_owned": false
  }
}
```

批量请求会返回：

- `data.items[].slug`
- `data.items[].success`
- `data.items[].message`
- `data.items[].error_code`
- `data.items[].url`
- `data.items[].access_code`
- `data.items[].full_url`
- `data.items[].already_owned`
- `data.total`
- `data.success_count`
- `data.failed_count`

## POST /api/open/check/resource

检查资源链接所属网盘类型，并尝试解析部分网盘访问码。

### 认证与权限

| 项 | 要求 |
|---|---|
| Header | `X-API-Key`、`Authorization: Bearer <user-access-token>` |
| 用户身份 | 必须 |
| scope | `query` |

### Body 参数

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `url` | string | 是 | 资源分享链接 |

### 成功响应字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `data.website` | string | 识别出的网盘类型 |
| `data.url` | string | 规范化后的 URL |
| `data.base_link` | string | 解析出的基础链接 |
| `data.access_code` | string | 解析出的访问码 |
| `data.default_unlock_points` | integer / null | 当前用户默认解锁积分 |

## GET /api/open/me

获取当前授权用户基础信息。需要 `query` scope。

### 认证与权限

| 项 | 要求 |
|---|---|
| Header | `X-API-Key`、`Authorization: Bearer <user-access-token>` |
| 用户身份 | 必须 |
| scope | `query` |
| 用户要求 | 无 |

### 响应字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `data.id` | number | 用户 ID |
| `data.level` | string | 用户等级，可能为 `normal`、`vip`、`forever_vip` |
| `data.username` | string | 用户名 |
| `data.avatar_url` | string | 头像 URL |
| `data.is_blocked` | boolean | 当前授权用户是否已被封禁 |

## GET /api/open/vip/entitlements

查询当前 Premium 用户权益摘要。需要 `vip` scope。

### 认证与权限

| 项 | 要求 |
|---|---|
| Header | `X-API-Key`、`Authorization: Bearer <user-access-token>` |
| 用户身份 | 必须 |
| scope | `vip` |
| 用户要求 | Premium |

### 响应字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `data.level` | string | 用户等级，可能为 `vip`、`forever_vip` |
| `data.is_blocked` | boolean | 当前授权用户是否已被封禁 |
| `data.is_forever_vip` | boolean | 是否长期 Premium |
| `data.weekly_free_quota` | number | 每周免费解锁总额度 |
| `data.weekly_free_quota_remaining` | number | 剩余免费解锁额度 |
| `data.weekly_free_quota_unlimited` | boolean | 是否无限额 |
| `data.bonus_quota` | number | 额外奖励额度 |
| `data.can_use_vip_unlock` | boolean | 当前是否可使用 Premium 解锁权益 |

## POST /api/open/checkin

代表当前授权用户执行每日签到。需要 `write` scope；Premium 用户仍按站内签到规则获得额外积分倍率。

### Body 参数

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `is_gambler` | boolean | 否 | 是否使用高波动签到模式 |

### 成功响应

```json
{
  "success": true,
  "code": "200",
  "message": "签到成功",
  "data": {
    "checked_in": true,
    "message": "签到成功"
  }
}
```

如果当天已签到，接口仍返回 `200`，`data.checked_in=false`，并在 `message` 中说明原因。

## GET /api/open/vip/weekly-free-quota

查询当前用户长期 Premium 每周免费解锁状态。

### 响应字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `data.is_forever_vip` | boolean | 是否长期 Premium |
| `data.limit` | integer | 每周基础额度上限 |
| `data.used` | integer | 本周已使用次数 |
| `data.remaining` | integer | 当前可用总免费次数，`-1` 表示不限 |
| `data.unlimited` | boolean | 是否不限制 |
| `data.bonus_quota` | integer | 当前累积额度 |
| `data.bonus_quota_max` | integer | 累积额度上限 |

## GET /api/open/shares

获取当前授权用户创建的分享列表，包含普通资源和音乐资源。

### 认证与权限

| 项 | 要求 |
|---|---|
| Header | `X-API-Key`、`Authorization: Bearer <user-access-token>` |
| 用户身份 | 必须 |
| scope | `write` |

### Query 参数

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `page` | integer | 否 | 页码，默认 1 |
| `page_size` | integer | 否 | 每页数量，默认 20，最大 100 |

### 响应字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `data[].type` | string | `resource` 或 `music` |
| `data[].slug` | string | 分享 slug |
| `data[].title` | string / null | 分享标题 |
| `data[].unlock_points` | integer / null | 解锁积分 |
| `meta.total` | integer | 总数 |
| `meta.page` | integer | 当前页 |
| `meta.page_size` | integer | 每页数量 |

## GET /api/open/shares/:slug

获取指定分享详情。该接口不返回原始下载链接；需要调用 `/api/open/resources/unlock` 解锁后获取。

### Path 参数

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `slug` | string | 是 | 分享 slug，支持无横杠 UUID |

### 关键响应字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `data.slug` | string | 分享 slug |
| `data.pan_type` | string / null | 网盘类型 |
| `data.actual_unlock_points` | integer | 当前用户实际解锁积分 |
| `data.is_unlocked` | boolean | 是否已解锁 |
| `data.is_free_for_user` | boolean | 对当前用户是否免费 |
| `data.unlock_message` | string | 解锁提示 |
| `data.media` | object / null | 关联媒体 |
| `data.user` | object / null | 分享者摘要 |

## POST /api/open/shares

创建新的资源分享。

### 认证与权限

| 项 | 要求 |
|---|---|
| Header | `X-API-Key`、`Authorization: Bearer <user-access-token>` |
| 用户身份 | 必须 |
| scope | `write` |

### Body 参数

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `url` | string | 是 | 分享链接 |
| `tmdb_id` | string | 条件必填 | TMDB ID，需配合 `media_type` |
| `media_type` | string | 条件必填 | `movie` 或 `tv` |
| `movie_id` | integer | 条件必填 | 系统电影 ID |
| `tv_id` | integer | 条件必填 | 系统电视剧 ID |
| `collection_id` | integer | 条件必填 | 系统合集 ID |
| `title` | string | 否 | 分享标题 |
| `share_size` | string | 否 | 资源大小 |
| `video_resolution` | string[] | 否 | 分辨率 |
| `source` | string[] | 否 | 片源 |
| `subtitle_language` | string[] | 否 | 字幕语言 |
| `subtitle_type` | string[] | 否 | 字幕类型 |
| `remark` | string | 否 | 备注 |
| `access_code` | string | 否 | 访问码 |
| `subscrip_url` | string | 否 | 订阅链接 |
| `unlock_points` | integer | 否 | 解锁积分 |
| `is_anonymous` | boolean | 否 | 是否匿名分享 |
| `hide_link` | boolean | 否 | 通知时是否隐藏原始链接，默认隐藏 |

影视关联至少提供 `tmdb_id + media_type`、`movie_id`、`tv_id` 或 `collection_id` 之一。

## PATCH /api/open/shares/:slug

部分更新已有分享。只能更新当前用户有权限操作的分享。

### Body 参数

可更新字段：

| 参数 | 类型 | 说明 |
|---|---|---|
| `title` | string | 分享标题 |
| `url` | string | 分享链接 |
| `share_size` | string | 资源大小 |
| `video_resolution` | string[] | 分辨率 |
| `source` | string[] | 片源 |
| `subtitle_language` | string[] | 字幕语言 |
| `subtitle_type` | string[] | 字幕类型 |
| `remark` | string | 备注 |
| `access_code` | string | 访问码 |
| `unlock_points` | integer | 解锁积分 |
| `is_anonymous` | boolean | 是否匿名 |
| `hide_link` | boolean | 通知时是否隐藏链接 |
| `notify` | boolean | 是否发送通知，仅管理员或有权限用户有效 |

至少需要提供一个可更新字段。

## DELETE /api/open/shares/:slug

删除分享。只能删除当前用户有权限操作的分享。

### 成功响应

```json
{
  "success": true,
  "code": "200",
  "message": "删除成功"
}
```
