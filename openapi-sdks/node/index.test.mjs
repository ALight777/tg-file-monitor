import test from 'node:test';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';

import {
  HDHiveOAuthClient,
  HDHiveOpenAPIError,
  requestWithRefreshRetry,
  verifyWebhookSignature,
} from './index.js';

test('buildAuthorizeURL includes response_mode and scope', () => {
  const client = new HDHiveOAuthClient({ baseURL: 'https://hdhive.com', clientID: 'app_client', appSecret: 'app_secret' });
  const url = client.buildAuthorizeURL({
    redirectURI: 'https://client.example.com/callback',
    state: 'state-123',
    responseMode: 'postmessage',
    scope: 'meta query',
  });
  assert.match(url, /client_id=app_client/);
  assert.match(url, /response_mode=postmessage/);
});

test('requestWithRefreshRetry refreshes once on OPENAPI_REFRESH_REQUIRED', async () => {
  let requestCalls = 0;
  let refreshCalls = 0;

  const result = await requestWithRefreshRetry({
    tokens: { accessToken: 'expired', refreshToken: 'refresh-1' },
    request: async (accessToken) => {
      requestCalls += 1;
      if (requestCalls === 1) {
        throw new HDHiveOpenAPIError('OPENAPI_REFRESH_REQUIRED', 'expired', 'refresh now', 401, { code: 'OPENAPI_REFRESH_REQUIRED' });
      }
      return { success: true, data: { pong: 'ok', accessToken } };
    },
    refresh: async () => {
      refreshCalls += 1;
      return { accessToken: 'fresh', refreshToken: 'refresh-2', tokenType: 'Bearer' };
    },
  });

  assert.equal(requestCalls, 2);
  assert.equal(refreshCalls, 1);
  assert.equal(result.tokens.accessToken, 'fresh');
  assert.equal(result.response.data.pong, 'ok');
});

test('requestWithRefreshRetry surfaces OPENAPI_REAUTH_REQUIRED from refresh', async () => {
  await assert.rejects(
    requestWithRefreshRetry({
      tokens: { accessToken: 'expired', refreshToken: 'refresh-1' },
      request: async () => {
        throw new HDHiveOpenAPIError('OPENAPI_REFRESH_REQUIRED', 'expired', 'refresh now', 401, { code: 'OPENAPI_REFRESH_REQUIRED' });
      },
      refresh: async () => {
        throw new HDHiveOpenAPIError('OPENAPI_REAUTH_REQUIRED', 'reauthorize', 'login again', 401, { code: 'OPENAPI_REAUTH_REQUIRED' });
      },
    }),
    (error) => error instanceof HDHiveOpenAPIError && error.code === 'OPENAPI_REAUTH_REQUIRED',
  );
});

test('verifyWebhookSignature accepts a valid signature', () => {
  const secretHash = crypto.createHash('sha256').update('webhook-secret').digest('hex');
  const signature = crypto
    .createHmac('sha256', secretHash)
    .update('1716055200.oauth-code.demo-state.app_client')
    .digest('hex');

  const result = verifyWebhookSignature({
    rawSecret: 'webhook-secret',
    signatureHeader: `t=1716055200,v1=${signature}`,
    code: 'oauth-code',
    state: 'demo-state',
    clientID: 'app_client',
  });
  assert.equal(result.valid, true);
});
