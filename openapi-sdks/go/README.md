# HDHive OpenAPI Go SDK

## Installation

Copy the `go/` directory into your project or import it as a local module during evaluation.

## OAuth Helpers

```go
oauth := hdhiveopenapi.NewOAuthClient("https://hdhive.com", "app_client", "app_secret")
authorizeURL, _ := oauth.BuildAuthorizeURL(
  "https://client.example.com/callback",
  "state-123",
  "postmessage",
  "meta query",
)
```

## Business Client

```go
client := hdhiveopenapi.NewClient("https://hdhive.com", "app_secret").WithAccessToken("user-access-token")
quota, err := client.GetQuota(context.Background())
```

## Refresh Retry Helper

```go
resp, updatedTokens, err := hdhiveopenapi.RequestWithRefreshRetry(
  context.Background(),
  tokens,
  func(ctx context.Context, accessToken string) (*hdhiveopenapi.APIResponse[map[string]any], error) {
    return client.WithAccessToken(accessToken).GetQuota(ctx)
  },
  func(ctx context.Context, refreshToken string) (*hdhiveopenapi.TokenSet, error) {
    return oauth.RefreshToken(ctx, refreshToken)
  },
)
_ = resp
_ = updatedTokens
_ = err
```

`RequestWithRefreshRetry` 只会在业务请求返回 `OPENAPI_REFRESH_REQUIRED` 时 refresh 一次；如果 refresh 本身返回 `OPENAPI_REAUTH_REQUIRED`，应重新拉起 OAuth 授权流程。

## Webhook Signature Verification

```go
result, err := hdhiveopenapi.VerifyWebhookSignature(
  "raw-webhook-secret",
  "t=1716055200,v1=<hex>",
  "authorization-code",
  "oauth-state",
  "app_client",
)
```
