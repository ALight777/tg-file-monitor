# HDHive OpenAPI Python SDK

## Requirements

Python 3.11+ with standard library only.

## OAuth Helpers

```python
oauth = HDHiveOAuthClient("https://hdhive.com", "app_client", "app_secret")
authorize_url = oauth.build_authorize_url(
    redirect_uri="https://client.example.com/callback",
    state="state-123",
    response_mode="webhook",
    scope="meta query",
)
```

## Business Client

```python
client = HDHiveClient("https://hdhive.com", "app_secret").with_access_token("user-access-token")
quota = client.get_quota()
```

## Refresh Retry Helper

```python
response, updated_tokens = request_with_refresh_retry(
    tokens,
    lambda access_token: client.with_access_token(access_token).get_quota(),
    lambda refresh_token: oauth.refresh_token(refresh_token),
)
```

这个 helper 只会在业务请求返回 `OPENAPI_REFRESH_REQUIRED` 时 refresh 一次；如果 refresh 抛出 `OPENAPI_REAUTH_REQUIRED`，就应该把用户送回 OAuth 授权。

## Webhook Signature Verification

```python
result = verify_webhook_signature(
    raw_secret="raw-webhook-secret",
    signature_header="t=1716055200,v1=<hex>",
    code="authorization-code",
    state="oauth-state",
    client_id="app_client",
)
```

## Verification

```bash
python -m py_compile hdhive_openapi.py
python -m unittest -v test_hdhive_openapi.py
```
