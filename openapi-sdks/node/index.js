import crypto from 'node:crypto';

export class HDHiveOpenAPIError extends Error {
  constructor(code, message, description = '', status = 0, body = {}) {
    super(description || message || code);
    this.name = 'HDHiveOpenAPIError';
    this.code = code;
    this.message = message;
    this.description = description;
    this.status = status;
    this.body = body;
  }
}

export class HDHiveOAuthClient {
  constructor({ baseURL, clientID, appSecret, fetchImpl, timeoutMs = 30000 } = {}) {
    if (!baseURL) throw new Error('baseURL is required');
    if (!clientID) throw new Error('clientID is required');
    if (!appSecret) throw new Error('appSecret is required');
    this.baseURL = String(baseURL).replace(/\/+$/, '');
    this.clientID = String(clientID).trim();
    this.appSecret = String(appSecret).trim();
    this.fetch = fetchImpl || globalThis.fetch;
    this.timeoutMs = timeoutMs;
    if (!this.fetch) throw new Error('fetch is required. Use Node.js >= 18 or pass fetchImpl.');
  }

  buildAuthorizeURL({ redirectURI, state, responseMode, scope }) {
    const url = new URL('/openapi/authorize', this.baseURL);
    url.searchParams.set('client_id', this.clientID);
    url.searchParams.set('redirect_uri', String(redirectURI || '').trim());
    if (String(state || '').trim()) url.searchParams.set('state', String(state).trim());
    if (String(responseMode || '').trim()) url.searchParams.set('response_mode', String(responseMode).trim());
    if (String(scope || '').trim()) url.searchParams.set('scope', String(scope).trim());
    return url.toString();
  }

  exchangeAuthorizationCode({ code, redirectURI }) {
    return this.#tokenRequest('/api/public/openapi/oauth/token', {
      grant_type: 'authorization_code',
      code: String(code || '').trim(),
      redirect_uri: String(redirectURI || '').trim(),
    });
  }

  refreshToken({ refreshToken }) {
    return this.#tokenRequest('/api/public/openapi/oauth/refresh', {
      refresh_token: String(refreshToken || '').trim(),
    });
  }

  async revokeRefreshToken({ refreshToken }) {
    await this.#request('POST', '/api/public/openapi/oauth/revoke', {
      refresh_token: String(refreshToken || '').trim(),
    });
  }

  async #tokenRequest(path, body) {
    const response = await this.#request('POST', path, body);
    return normalizeTokenSet(response.data || {});
  }

  #request(method, path, body) {
    return requestJSON({
      fetchImpl: this.fetch,
      timeoutMs: this.timeoutMs,
      baseURL: this.baseURL,
      path,
      method,
      apiKey: this.appSecret,
      accessToken: '',
      body,
    });
  }
}

export class HDHiveClient {
  constructor({ baseURL, apiKey, accessToken, fetchImpl, timeoutMs = 30000 } = {}) {
    if (!baseURL) throw new Error('baseURL is required');
    if (!apiKey) throw new Error('apiKey is required');
    this.baseURL = String(baseURL).replace(/\/+$/, '');
    this.apiKey = String(apiKey).trim();
    this.accessToken = String(accessToken || '').trim();
    this.fetch = fetchImpl || globalThis.fetch;
    this.timeoutMs = timeoutMs;
    if (!this.fetch) throw new Error('fetch is required. Use Node.js >= 18 or pass fetchImpl.');
  }

  withAccessToken(token) {
    this.accessToken = String(token || '').trim();
    return this;
  }

  ping() {
    return this.request('GET', '/api/open/ping');
  }

  getQuota() {
    return this.request('GET', '/api/open/quota');
  }

  getUsage() {
    return this.request('GET', '/api/open/usage');
  }

  getUsageToday() {
    return this.request('GET', '/api/open/usage/today');
  }

  queryResources(mediaType, tmdbID) {
    return this.request('GET', `/api/open/resources/${encodeURIComponent(mediaType)}/${encodeURIComponent(tmdbID)}`);
  }

  unlockResource(slug) {
    return this.request('POST', '/api/open/resources/unlock', { slug });
  }

  checkResource(resourceURL) {
    return this.request('POST', '/api/open/check/resource', { url: resourceURL });
  }

  getMe() {
    return this.request('GET', '/api/open/me');
  }

  getVipEntitlements() {
    return this.request('GET', '/api/open/vip/entitlements');
  }

  getWeeklyFreeQuota() {
    return this.request('GET', '/api/open/vip/weekly-free-quota');
  }

  checkin() {
    return this.request('POST', '/api/open/checkin');
  }

  listShares() {
    return this.request('GET', '/api/open/shares');
  }

  getShareDetail(slug) {
    return this.request('GET', `/api/open/shares/${encodeURIComponent(slug)}`);
  }

  createShare(payload) {
    return this.request('POST', '/api/open/shares', payload);
  }

  updateShare(slug, payload) {
    return this.request('PATCH', `/api/open/shares/${encodeURIComponent(slug)}`, payload);
  }

  deleteShare(slug) {
    return this.request('DELETE', `/api/open/shares/${encodeURIComponent(slug)}`);
  }

  request(method, path, body) {
    return requestJSON({
      fetchImpl: this.fetch,
      timeoutMs: this.timeoutMs,
      baseURL: this.baseURL,
      path,
      method,
      apiKey: this.apiKey,
      accessToken: this.accessToken,
      body,
    });
  }
}

export async function requestWithRefreshRetry({ tokens, request, refresh }) {
  try {
    const response = await request(tokens.accessToken);
    return { response, tokens };
  } catch (error) {
    if (!(error instanceof HDHiveOpenAPIError) || error.code !== 'OPENAPI_REFRESH_REQUIRED' || !tokens?.refreshToken) {
      throw error;
    }
  }

  const updatedTokens = normalizeTokenSet(await refresh(tokens.refreshToken));
  const response = await request(updatedTokens.accessToken);
  return { response, tokens: updatedTokens };
}

export function verifyWebhookSignature({ rawSecret, signatureHeader, code, state, clientID }) {
  const { timestamp, signature } = parseSignatureHeader(signatureHeader);
  const secretHash = crypto.createHash('sha256').update(String(rawSecret || '').trim()).digest('hex');
  const expectedSignature = crypto
    .createHmac('sha256', secretHash)
    .update(`${timestamp}.${String(code || '').trim()}.${String(state || '').trim()}.${String(clientID || '').trim()}`)
    .digest('hex');
  return {
    valid: crypto.timingSafeEqual(Buffer.from(expectedSignature.toLowerCase()), Buffer.from(String(signature).toLowerCase())),
    timestamp,
    expectedSignature,
    actualSignature: signature,
  };
}

function parseSignatureHeader(signatureHeader) {
  let timestamp = 0;
  let signature = '';
  for (const piece of String(signatureHeader || '').split(',')) {
    const [rawKey, rawValue] = piece.split('=');
    const key = String(rawKey || '').trim();
    const value = String(rawValue || '').trim();
    if (key === 't') timestamp = Number.parseInt(value, 10);
    if (key === 'v1') signature = value;
  }
  if (!timestamp || !signature) {
    throw new Error('signature header must contain t=<unix>,v1=<hex>');
  }
  return { timestamp, signature };
}

function normalizeTokenSet(data = {}) {
  return {
    accessToken: String(data.access_token ?? data.accessToken ?? ''),
    refreshToken: String(data.refresh_token ?? data.refreshToken ?? ''),
    tokenType: String(data.token_type ?? data.tokenType ?? 'Bearer'),
    expiresIn: Number(data.expires_in ?? data.expiresIn ?? 0),
    refreshExpiresIn: Number(data.refresh_expires_in ?? data.refreshExpiresIn ?? 0),
    scope: String(data.scope ?? ''),
    scopes: Array.isArray(data.scopes) ? data.scopes.map((item) => String(item)) : [],
  };
}

async function requestJSON({ fetchImpl, timeoutMs, baseURL, path, method, apiKey, accessToken, body }) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const headers = {
      'X-API-Key': apiKey,
      Accept: 'application/json',
    };
    if (accessToken) headers.Authorization = `Bearer ${accessToken}`;
    if (body !== undefined) headers['Content-Type'] = 'application/json';

    const response = await fetchImpl(`${baseURL}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
    });

    const text = await response.text();
    const data = text ? JSON.parse(text) : { success: response.ok };
    if (!response.ok || (data?.success === false && data?.code)) {
      throw new HDHiveOpenAPIError(
        String(data?.code ?? response.status),
        String(data?.message ?? response.statusText),
        String(data?.description ?? ''),
        response.status,
        data,
      );
    }
    return data;
  } finally {
    clearTimeout(timer);
  }
}
