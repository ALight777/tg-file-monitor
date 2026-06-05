from __future__ import annotations

import hashlib
import hmac
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Optional


@dataclass
class TokenSet:
    access_token: str
    refresh_token: str
    token_type: str = "Bearer"
    expires_in: int = 0
    refresh_expires_in: int = 0
    scope: str = ""
    scopes: Optional[list[str]] = None


class HDHiveOpenAPIError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        description: str = "",
        status: int = 0,
        body: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(description or message or code)
        self.code = code
        self.message = message
        self.description = description
        self.status = status
        self.body = body or {}


class HDHiveOAuthClient:
    def __init__(self, base_url: str, client_id: str, app_secret: str, timeout: int = 30) -> None:
        self.base_url = base_url.rstrip("/")
        self.client_id = client_id.strip()
        self.app_secret = app_secret.strip()
        self.timeout = timeout

    def build_authorize_url(self, redirect_uri: str, state: str, response_mode: str, scope: str) -> str:
        query = {
            "client_id": self.client_id,
            "redirect_uri": redirect_uri.strip(),
        }
        if state.strip():
            query["state"] = state.strip()
        if response_mode.strip():
            query["response_mode"] = response_mode.strip()
        if scope.strip():
            query["scope"] = scope.strip()
        return f"{self.base_url}/openapi/authorize?{urllib.parse.urlencode(query)}"

    def exchange_authorization_code(self, code: str, redirect_uri: str) -> TokenSet:
        response = self._request_json(
            "POST",
            "/api/public/openapi/oauth/token",
            {
                "grant_type": "authorization_code",
                "code": code.strip(),
                "redirect_uri": redirect_uri.strip(),
            },
        )
        return _token_from_data(response.get("data", {}))

    def refresh_token(self, refresh_token: str) -> TokenSet:
        response = self._request_json(
            "POST",
            "/api/public/openapi/oauth/refresh",
            {"refresh_token": refresh_token.strip()},
        )
        return _token_from_data(response.get("data", {}))

    def revoke_refresh_token(self, refresh_token: str) -> dict[str, Any]:
        return self._request_json(
            "POST",
            "/api/public/openapi/oauth/revoke",
            {"refresh_token": refresh_token.strip()},
        )

    def _request_json(self, method: str, path: str, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        return _request_json(
            base_url=self.base_url,
            path=path,
            method=method,
            api_key=self.app_secret,
            access_token="",
            timeout=self.timeout,
            body=body,
        )


class HDHiveClient:
    def __init__(self, base_url: str, api_key: str, access_token: str = "", timeout: int = 30) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key.strip()
        self.access_token = access_token.strip()
        self.timeout = timeout

    def with_access_token(self, token: str) -> "HDHiveClient":
        self.access_token = token.strip()
        return self

    def ping(self) -> dict[str, Any]:
        return self._request("GET", "/api/open/ping")

    def get_quota(self) -> dict[str, Any]:
        return self._request("GET", "/api/open/quota")

    def get_usage(self) -> dict[str, Any]:
        return self._request("GET", "/api/open/usage")

    def get_usage_today(self) -> dict[str, Any]:
        return self._request("GET", "/api/open/usage/today")

    def query_resources(self, media_type: str, tmdb_id: str) -> dict[str, Any]:
        path = "/api/open/resources/{}/{}".format(
            urllib.parse.quote(media_type, safe=""),
            urllib.parse.quote(tmdb_id, safe=""),
        )
        return self._request("GET", path)

    def unlock_resource(self, slug: str) -> dict[str, Any]:
        return self._request("POST", "/api/open/resources/unlock", {"slug": slug})

    def check_resource(self, resource_url: str) -> dict[str, Any]:
        return self._request("POST", "/api/open/check/resource", {"url": resource_url})

    def get_me(self) -> dict[str, Any]:
        return self._request("GET", "/api/open/me")

    def get_vip_entitlements(self) -> dict[str, Any]:
        return self._request("GET", "/api/open/vip/entitlements")

    def get_weekly_free_quota(self) -> dict[str, Any]:
        return self._request("GET", "/api/open/vip/weekly-free-quota")

    def checkin(self) -> dict[str, Any]:
        return self._request("POST", "/api/open/checkin")

    def list_shares(self) -> dict[str, Any]:
        return self._request("GET", "/api/open/shares")

    def get_share_detail(self, slug: str) -> dict[str, Any]:
        return self._request("GET", f"/api/open/shares/{urllib.parse.quote(slug, safe='')}")

    def create_share(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/api/open/shares", payload)

    def update_share(self, slug: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("PATCH", f"/api/open/shares/{urllib.parse.quote(slug, safe='')}", payload)

    def delete_share(self, slug: str) -> dict[str, Any]:
        return self._request("DELETE", f"/api/open/shares/{urllib.parse.quote(slug, safe='')}")

    def _request(self, method: str, path: str, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        return _request_json(
            base_url=self.base_url,
            path=path,
            method=method,
            api_key=self.api_key,
            access_token=self.access_token,
            timeout=self.timeout,
            body=body,
        )


def request_with_refresh_retry(
    tokens: TokenSet,
    request: Callable[[str], dict[str, Any]],
    refresh: Callable[[str], TokenSet],
) -> tuple[dict[str, Any], TokenSet]:
    try:
        return request(tokens.access_token), tokens
    except HDHiveOpenAPIError as exc:
        if exc.code != "OPENAPI_REFRESH_REQUIRED" or not tokens.refresh_token:
            raise

    updated_tokens = refresh(tokens.refresh_token)
    return request(updated_tokens.access_token), updated_tokens


def verify_webhook_signature(
    raw_secret: str,
    signature_header: str,
    code: str,
    state: str,
    client_id: str,
) -> dict[str, Any]:
    timestamp, actual_signature = _parse_signature_header(signature_header)
    secret_hash = hashlib.sha256(raw_secret.strip().encode("utf-8")).hexdigest()
    payload = f"{timestamp}.{code.strip()}.{state.strip()}.{client_id.strip()}".encode("utf-8")
    expected_signature = hmac.new(secret_hash.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return {
        "valid": hmac.compare_digest(expected_signature.lower(), actual_signature.lower()),
        "timestamp": timestamp,
        "expected_signature": expected_signature,
        "actual_signature": actual_signature,
    }


def _request_json(
    *,
    base_url: str,
    path: str,
    method: str,
    api_key: str,
    access_token: str,
    timeout: int,
    body: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    if not base_url:
        raise ValueError("base_url is required")
    if not api_key:
        raise ValueError("api_key is required")

    payload = None
    headers = {
        "X-API-Key": api_key,
        "Accept": "application/json",
    }
    if access_token.strip():
        headers["Authorization"] = f"Bearer {access_token.strip()}"
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    request = urllib.request.Request(
        base_url.rstrip("/") + path,
        data=payload,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8") or "{}"
            data = json.loads(raw)
            _raise_for_failure(data, response.status)
            return data
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            data = json.loads(raw or "{}")
        except json.JSONDecodeError as error:
            raise HDHiveOpenAPIError(str(exc.code), exc.reason, raw, exc.code, {"raw": raw}) from error
        raise HDHiveOpenAPIError(
            str(data.get("code", exc.code)),
            str(data.get("message", exc.reason)),
            str(data.get("description", "")),
            exc.code,
            data,
        ) from exc


def _raise_for_failure(data: dict[str, Any], status: int) -> None:
    if status >= 400 or (data.get("success") is False and data.get("code")):
        raise HDHiveOpenAPIError(
            str(data.get("code", status)),
            str(data.get("message", "")),
            str(data.get("description", "")),
            status,
            data,
        )


def _token_from_data(data: Any) -> TokenSet:
    if not isinstance(data, dict):
        return TokenSet(access_token="", refresh_token="")
    scopes = data.get("scopes")
    return TokenSet(
        access_token=str(data.get("access_token", "")),
        refresh_token=str(data.get("refresh_token", "")),
        token_type=str(data.get("token_type", "Bearer")),
        expires_in=int(data.get("expires_in", 0) or 0),
        refresh_expires_in=int(data.get("refresh_expires_in", 0) or 0),
        scope=str(data.get("scope", "")),
        scopes=[str(item) for item in scopes] if isinstance(scopes, list) else None,
    )


def _parse_signature_header(signature_header: str) -> tuple[int, str]:
    timestamp = 0
    signature = ""
    for part in signature_header.split(","):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key == "t":
            timestamp = int(value)
        elif key == "v1":
            signature = value
    if timestamp == 0 or not signature:
        raise ValueError("signature header must contain t=<unix>,v1=<hex>")
    return timestamp, signature
