# HDHive OpenAPI

HDHive OpenAPI 面向第三方应用、自动化工具和可信服务端集成，提供资源查询、资源解锁、分享管理、用户信息、签到、VIP 状态和用量查询能力。

本文档以当前后端 OpenAPI 路由、中间件和 `openapi_access_config` 配置为准。OpenAPI 属于对外契约，任何路由、认证、scope、限流、响应字段或错误码变更，都应同步更新本目录文档。

## 当前接入模型

新的第三方接入统一使用 **OpenAPI 应用**：

1. 开发者在 HDHive 创建 OpenAPI 应用并提交审核。
2. 应用审核通过后获得公开 `client_id` 和应用 Secret。
3. 调用 `/api/open/*` 时，应用 Secret 放在 `X-API-Key` 请求头中。
4. 需要代表具体用户执行操作时，第三方应用应通过 OAuth 授权获得 OpenAPI 用户 Access Token，并在业务请求中附加 `Authorization: Bearer <access_token>`。

旧的个人 API Key 不再作为新的 OpenAPI 接入方式。迁移灰度期默认通过 `allow_legacy_personal_keys` 兼容历史个人 Key；迁移完成后应关闭该开关，并切换到 OpenAPI 应用和 OAuth 用户授权。

## Base URL

生产环境示例：

| 用途 | Base URL |
|---|---|
| 用户授权页 | `https://hdhive.com/openapi/authorize` |
| OAuth 授权接口 | `https://hdhive.com/api/public/openapi/oauth` |
| OpenAPI 业务接口 | `https://hdhive.com/api/open` |

本地或私有部署环境根据实际域名替换 `https://hdhive.com`。

## 能力范围

OpenAPI 按接口组进行 scope 管理：

| scope | 能力 | 典型接口 |
|---|---|---|
| `meta` | 健康检查、配额、用量 | `/ping`、`/quota`、`/usage` |
| `query` | 查询资源和分享信息、解析资源链接 | `/resources/:type/:tmdb_id`、`/shares/:slug`、`/check/resource` |
| `query` | 当前授权用户基础信息 | `/me` |
| `unlock` | 代表用户解锁资源 | `/resources/unlock` |
| `write` | 代表用户管理分享和签到 | `/shares`、`/shares/:slug`、`/checkin` |
| `vip` | Premium 用户能力 | `/vip/entitlements`、`/vip/weekly-free-quota` |

应用本身必须拥有接口组 scope。若请求携带 OpenAPI 用户 Access Token，用户授权 scope 也必须覆盖目标接口组。

## 推荐接入流程

1. 创建并提交 OpenAPI 应用，配置应用名称、用途、回调模式、回调地址和需要的 scope。
2. 审核通过后保存 `client_id` 和应用 Secret。应用 Secret 只允许保存在服务端。
3. 使用 `X-API-Key: <app-secret>` 调用 `GET /api/open/ping` 验证应用 Secret。
4. 将用户引导到授权页 `/openapi/authorize`，传入 `client_id`、`redirect_uri`、`scope` 和 `state`。
5. 用户确认授权后，按应用固定的 `callback_mode` 收到授权码。
6. 第三方服务端使用应用 Secret 调用 `POST /api/public/openapi/oauth/token` 换取用户 Token。
7. Access Token 过期时，第三方服务端调用 `POST /api/public/openapi/oauth/refresh` 刷新。
8. 调用业务接口时同时携带：

```http
X-API-Key: app-secret
Authorization: Bearer user-access-token
```

`/api/open/*` 不再接受站内登录态 JWT。

## 文档索引

- [认证与授权](authentication.md)：应用 Secret、用户 Token、授权页参数、回调模式、scope。
- [接口列表](endpoints.md)：OAuth 接口和 `/api/open/*` 业务接口。
- [通用响应格式](response-format.md)：成功响应、错误响应、错误码和 429 退避字段。
- [OpenAPI 应用等级](openapi-app-tiers.md)：A/B/C 等级、IP 策略、用户等级、QPS 和冷却配置。
- [第三方开发者接入指南](third-party-developer-guide.md)：可直接发送给外部接入方的完整接入文档。
- [管理员指南](openapi-admin-guide.md)：后台审核、策略配置和运营管理说明。
- [OAuth Smoke Checklist](oauth-smoke-checklist.md)：本地联调和 smoke 验证清单。

## 迁移说明

历史个人 API Key 的迁移目标是：

- 不再把个人 Key 作为第三方应用凭证。
- 第三方应用使用 OpenAPI 应用 Secret 认证。
- 用户级操作通过 OAuth 用户 Token 明确归属到授权用户。
- 限流和冷却按全局、应用、授权用户和特定解锁行为分层执行。

迁移灰度期默认开启 `allow_legacy_personal_keys` 时，历史个人 Key 可以暂时继续访问 `/api/open/*`，但该模式仅用于兼容，不应写入新接入文档或 SDK 示例。

## 维护原则

1. `/api/open/*` 路由以 `app/server/routes/open/open_routes.go` 为准。
2. OAuth 路由以 `app/server/routes/public/public.go` 中 `/api/public/openapi/oauth/*` 为准。
3. 应用认证、用户身份、个人 Key 兼容、VIP 校验以 `app/middleware/open_api_auth.go` 为准。
4. scope、IP 策略、应用/用户 QPS 和冷却以 `app/service/openapi_access_service.go` 与 `openapi_access_config` 为准。
5. 文档不公开具体生产 QPS 阈值。接入方应按 `429`、`Retry-After`、`limit_scope` 和 `retry_after_seconds` 进行退避。
