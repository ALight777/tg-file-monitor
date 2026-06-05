# HDHive OpenAPI Node SDK

## Requirements

Node.js 18+ with native `fetch`.

## OAuth Helpers

```js
const oauth = new HDHiveOAuthClient({
  baseURL: 'https://hdhive.com',
  clientID: 'app_client',
  appSecret: 'app_secret',
});

const authorizeURL = oauth.buildAuthorizeURL({
  redirectURI: 'https://client.example.com/callback',
  state: 'state-123',
  responseMode: 'postmessage',
  scope: 'meta query',
});
```

## Business Client

```js
const client = new HDHiveClient({
  baseURL: 'https://hdhive.com',
  apiKey: 'app_secret',
}).withAccessToken('user-access-token');

const quota = await client.getQuota();
```

## Refresh Retry Helper

```js
const result = await requestWithRefreshRetry({
  tokens,
  request: (accessToken) => client.withAccessToken(accessToken).getQuota(),
  refresh: (refreshToken) => oauth.refreshToken({ refreshToken }),
});
```

这个 helper 只会在业务请求返回 `OPENAPI_REFRESH_REQUIRED` 时 refresh 一次；如果 refresh 返回 `OPENAPI_REAUTH_REQUIRED`，就应该重新发起 OAuth 授权。

## Webhook Signature Verification

```js
const signature = verifyWebhookSignature({
  rawSecret: 'raw-webhook-secret',
  signatureHeader: 't=1716055200,v1=<hex>',
  code: 'authorization-code',
  state: 'oauth-state',
  clientID: 'app_client',
});
```

## Verification

```bash
node --check index.js
node --test index.test.mjs
```
