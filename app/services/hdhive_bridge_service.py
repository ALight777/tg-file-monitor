"""HDHive OpenAPI, Relay Server/Client, and Symedia Bridge service.

Extracted from ``app/app.py`` while preserving full symbol compatibility via
re-exports in ``app/app.py``.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import secrets
import sys
import time
from typing import Callable, Optional, Tuple
from urllib.parse import quote, urlsplit

import requests
from flask import request, url_for


def _app():
    mod = sys.modules.get("app.app")
    if mod is None:
        import app.app as mod
    return mod


def _reserve_hdhive_open_api_slot(
    url: str,
    api_key: str,
    *,
    now_ts: Optional[float] = None,
    window_seconds: int = _app()._HDHIVE_OPEN_API_RATE_LIMIT_WINDOW_SECONDS,
    max_requests: int = _app()._HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS,
) -> float:
    return _app()._hdhive_openapi.reserve_hdhive_open_api_slot(
        url,
        api_key,
        now_ts=now_ts,
        window_seconds=window_seconds,
        max_requests=max_requests,
        cache=_app()._HDHIVE_OPEN_API_RATE_LIMIT_CACHE,
        lock=_app()._HDHIVE_OPEN_API_RATE_LIMIT_LOCK,
    )


def _wait_for_hdhive_open_api_slot(url: str, api_key: str, *, max_requests: Optional[int] = None) -> None:
    cap = (
        _app()._normalize_self_service_open_api_rate_limit_per_minute(max_requests, default=_app()._HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS)
        if max_requests is not None else
        _app()._HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS
    )
    cap = max(1, min(cap, _app()._HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS))
    _app()._hdhive_openapi.wait_for_hdhive_open_api_slot(
        url,
        api_key,
        max_requests=cap,
        window_seconds=_app()._HDHIVE_OPEN_API_RATE_LIMIT_WINDOW_SECONDS,
        cache=_app()._HDHIVE_OPEN_API_RATE_LIMIT_CACHE,
        lock=_app()._HDHIVE_OPEN_API_RATE_LIMIT_LOCK,
    )


def _hdhive_open_api_backoff_key(url: str, api_key: str) -> Tuple[str, str]:
    return _app()._hdhive_openapi.hdhive_open_api_backoff_key(url, api_key)


def _get_hdhive_open_api_backoff_seconds(url: str, api_key: str, *, now_ts: Optional[float] = None) -> int:
    return _app()._hdhive_openapi.get_hdhive_open_api_backoff_seconds(
        url,
        api_key,
        now_ts=now_ts,
        cache=_app()._HDHIVE_OPEN_API_BACKOFF_CACHE,
        lock=_app()._HDHIVE_OPEN_API_BACKOFF_LOCK,
    )


def _set_hdhive_open_api_backoff(url: str, api_key: str, seconds: int) -> None:
    _app()._hdhive_openapi.set_hdhive_open_api_backoff(
        url,
        api_key,
        seconds,
        max_seconds=_app()._HDHIVE_OPEN_API_BACKOFF_MAX_SECONDS,
        cache=_app()._HDHIVE_OPEN_API_BACKOFF_CACHE,
        lock=_app()._HDHIVE_OPEN_API_BACKOFF_LOCK,
    )


def _parse_retry_after_seconds(value, default_seconds: int = 20) -> int:
    return _app()._hdhive_openapi.parse_retry_after_seconds(value, default_seconds=default_seconds)


def _open_api_resource_query_negative_cacheable(resp: dict) -> bool:
    if not isinstance(resp, dict):
        return False
    if resp.get("success") is True:
        return False
    code = str(resp.get("code") or "").strip().lower()
    # Cache deterministic business errors only; skip network/429 transient failures.
    return code in ("400", "404", "not_found", "bad_request", "invalid_argument")


def _describe_hdhive_open_api_failure(resp: dict) -> str:
    if not isinstance(resp, dict):
        return "原因: Open API 返回异常响应"
    code = str(resp.get("code") or "").strip()
    try:
        status = int(resp.get("status") or 0)
    except Exception:
        status = 0
    message = str(resp.get("description") or resp.get("message") or "").strip()
    compact = re.sub(r"\s+", " ", message)[:120]
    msg_lower = compact.lower()
    suffix = f"（{compact}）" if compact else (f"（code={code}）" if code else "")

    if code in {"MISSING_API_KEY", "INVALID_API_KEY", "DISABLED_API_KEY", "EXPIRED_API_KEY"}:
        return f"原因: Open API 应用 Secret 无效或不可用{suffix}"
    if code == "OPENAPI_USER_REQUIRED":
        return f"原因: Open API 需要用户 OAuth 授权 Token{suffix}"
    if code in {"INVALID_OPENAPI_USER_TOKEN", "OPENAPI_REAUTH_REQUIRED", "USER_NOT_FOUND"}:
        return f"原因: Open API 用户授权已失效，需要重新授权{suffix}"
    if code == "OPENAPI_REFRESH_REQUIRED":
        return f"原因: Open API Access Token 已过期且自动刷新失败{suffix}"
    if code in {"SCOPE_NOT_ALLOWED", "USER_SCOPE_NOT_ALLOWED", "RELAY_SCOPE_DENIED"}:
        return f"原因: Open API 授权 scope 不足{suffix}"
    if code == "VIP_REQUIRED":
        return f"原因: Open API 当前用户权限不足{suffix}"
    if code == "429" or status == 429 or code in _app()._HDHIVE_OPEN_API_RATE_LIMIT_CODES or "rate limit" in msg_lower or "冷却" in compact or "过于频繁" in compact:
        return f"原因: Open API 风控/冷却{suffix}"
    if code == "NETWORK_ERROR":
        return f"原因: Open API 网络异常{suffix}"
    if "cloudflare" in msg_lower or "attention required" in msg_lower:
        return f"原因: HDHive 被风控/Cloudflare 拦截{suffix}"
    if code.startswith("5"):
        return f"原因: HDHive 服务异常{suffix}"
    if _open_api_resource_query_negative_cacheable(resp):
        return f"原因: Open API 参数无效或资源不存在{suffix}"
    return f"原因: Open API 查询失败{suffix}"


def _hdhive_open_api_failure_is_transient(resp: dict) -> bool:
    if not isinstance(resp, dict):
        return False
    code = str(resp.get("code") or "").strip()
    try:
        status = int(resp.get("status") or 0)
    except Exception:
        status = 0
    message = str(resp.get("description") or resp.get("message") or "").strip()
    lower_message = message.lower()
    return (
        code == "429"
        or status == 429
        or code in _app()._HDHIVE_OPEN_API_RATE_LIMIT_CODES
        or code == "NETWORK_ERROR"
        or code.startswith("5")
        or "rate limit" in lower_message
        or "冷却" in message
        or "过于频繁" in message
        or "cloudflare" in lower_message
        or "attention required" in lower_message
    )


def _dedupe_detail_lines(lines: list, max_items: int = 4) -> list:
    deduped = []
    seen = set()
    for item in lines or []:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        deduped.append(text)
        if len(deduped) >= max_items:
            break
    return deduped


def _get_hdhive_open_api_tokens(config_obj: Optional[dict] = None) -> tuple[str, str]:
    cfg = config_obj if isinstance(config_obj, dict) else _app().load_config()
    return (
        str((cfg or {}).get("hdhive_open_api_access_token") or "").strip(),
        str((cfg or {}).get("hdhive_open_api_refresh_token") or "").strip(),
    )


def _persist_hdhive_open_api_tokens(access_token: str = "", refresh_token: str = "") -> None:
    access_token = str(access_token or "").strip()
    refresh_token = str(refresh_token or "").strip()
    if not access_token and not refresh_token:
        return
    with _app()._HDHIVE_OPEN_API_TOKEN_LOCK:
        cfg = _app().load_config()
        changed = False
        if access_token and access_token != str(cfg.get("hdhive_open_api_access_token") or ""):
            cfg["hdhive_open_api_access_token"] = access_token
            changed = True
        if refresh_token and refresh_token != str(cfg.get("hdhive_open_api_refresh_token") or ""):
            cfg["hdhive_open_api_refresh_token"] = refresh_token
            changed = True
        if changed:
            _app().save_config(cfg)


def _hdhive_open_api_base_from_url(url: str) -> str:
    return _app()._hdhive_openapi.hdhive_open_api_base_from_url(url, default_base="https://re0.me")


def _extract_hdhive_open_api_token_pair(resp: dict, old_refresh_token: str = "") -> tuple[str, str]:
    return _app()._hdhive_openapi.extract_hdhive_open_api_token_pair(resp, old_refresh_token)


_HDHIVE_OPEN_API_META_PATHS = _app()._hdhive_openapi.HDHIVE_OPEN_API_META_PATHS


def _hdhive_open_api_requires_user_token(url: str) -> bool:
    return _app()._hdhive_openapi.hdhive_open_api_requires_user_token(url)


def _hdhive_open_api_missing_secret_response() -> dict:
    return _app()._hdhive_openapi.hdhive_open_api_missing_secret_response()


def _hdhive_open_api_user_required_response() -> dict:
    return _app()._hdhive_openapi.hdhive_open_api_user_required_response()


def _hdhive_open_api_refresh_access_token(
    base_url: str,
    api_key: str,
    refresh_token: str,
    *,
    timeout: int = 20,
) -> dict:
    return _app()._hdhive_openapi.hdhive_open_api_refresh_access_token(
        base_url,
        api_key,
        refresh_token,
        timeout=timeout,
        request_fn=_app()._requests_request,
    )


def _hdhive_open_api_request(
    method: str,
    url: str,
    api_key: str,
    json_body: dict = None,
    timeout: int = 20,
    *,
    local_rate_limit_per_minute: Optional[int] = None,
    access_token: Optional[str] = None,
    refresh_token: Optional[str] = None,
    token_updater: Optional[Callable[[str, str], None]] = None,
) -> dict:
    local_cap = _app()._normalize_self_service_open_api_rate_limit_per_minute(
        local_rate_limit_per_minute,
        default=_app()._HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS,
    )
    local_cap = max(1, min(local_cap, _app()._HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS))
    return _app()._hdhive_openapi.hdhive_open_api_request(
        method,
        url,
        api_key,
        json_body=json_body,
        timeout=timeout,
        access_token=access_token,
        refresh_token=refresh_token,
        token_updater=token_updater,
        get_tokens_fn=_get_hdhive_open_api_tokens,
        persist_tokens_fn=_persist_hdhive_open_api_tokens,
        refresh_fn=_hdhive_open_api_refresh_access_token,
        request_fn=_app()._requests_request,
        max_requests=local_cap,
        window_seconds=_app()._HDHIVE_OPEN_API_RATE_LIMIT_WINDOW_SECONDS,
        rate_limit_cache=_app()._HDHIVE_OPEN_API_RATE_LIMIT_CACHE,
        rate_limit_lock=_app()._HDHIVE_OPEN_API_RATE_LIMIT_LOCK,
        backoff_cache=_app()._HDHIVE_OPEN_API_BACKOFF_CACHE,
        backoff_lock=_app()._HDHIVE_OPEN_API_BACKOFF_LOCK,
        backoff_max_seconds=_app()._HDHIVE_OPEN_API_BACKOFF_MAX_SECONDS,
        rate_limit_codes=_app()._HDHIVE_OPEN_API_RATE_LIMIT_CODES,
        default_base_url="https://re0.me",
    )


def _normalize_hdhive_open_api_resource_query(media_type: str, tmdb_id: str) -> tuple[str, str]:
    mt = str(media_type or "").strip().lower()
    tid = str(tmdb_id or "").strip()
    if ":" in tid:
        maybe_mt, maybe_tid = tid.split(":", 1)
        maybe_mt = maybe_mt.strip().lower()
        maybe_tid = maybe_tid.strip()
        if maybe_mt in ("movie", "tv") and maybe_tid:
            if mt not in ("movie", "tv"):
                mt = maybe_mt
            tid = maybe_tid
    return mt, tid


def _hdhive_open_api_resources(
    base_url: str,
    api_key: str,
    media_type: str,
    tmdb_id: str,
    *,
    local_rate_limit_per_minute: Optional[int] = None,
    access_token: Optional[str] = None,
    refresh_token: Optional[str] = None,
    token_updater: Optional[Callable[[str, str], None]] = None,
) -> dict:
    normalized_media_type, normalized_tmdb_id = _normalize_hdhive_open_api_resource_query(media_type, tmdb_id)
    if normalized_media_type not in ("movie", "tv") or not re.fullmatch(r"\d+", normalized_tmdb_id or ""):
        return {
            "success": False,
            "code": "400",
            "message": "Open API 资源查询参数无效，已跳过请求",
            "local_validation": True,
        }
    resolved_access_token, resolved_refresh_token = _get_hdhive_open_api_tokens()
    if access_token is None:
        access_token = resolved_access_token
    if refresh_token is None:
        refresh_token = resolved_refresh_token
    cache_key = (
        str(base_url or "").rstrip("/").lower(),
        normalized_media_type,
        normalized_tmdb_id,
        hashlib.sha256(str(access_token or "").encode("utf-8")).hexdigest()[:16] if access_token else "",
    )
    cached = _app()._cache_get(
        _app()._OPEN_API_RESOURCES_CACHE,
        _app()._OPEN_API_RESOURCES_CACHE_LOCK,
        cache_key,
        _app().OPEN_API_RESOURCES_CACHE_TTL_SECONDS,
    )
    if isinstance(cached, dict):
        return cached
    cached_negative = _app()._cache_get(
        _app()._OPEN_API_RESOURCES_NEGATIVE_CACHE,
        _app()._OPEN_API_RESOURCES_NEGATIVE_CACHE_LOCK,
        cache_key,
        _app().OPEN_API_RESOURCES_NEGATIVE_CACHE_TTL_SECONDS,
    )
    if isinstance(cached_negative, dict):
        return cached_negative
    api_base = base_url.rstrip("/") + "/api/open"
    url = f"{api_base}/resources/{normalized_media_type}/{normalized_tmdb_id}"
    resp = _app()._hdhive_open_api_request(
        "GET",
        url,
        api_key,
        local_rate_limit_per_minute=local_rate_limit_per_minute,
        access_token=access_token,
        refresh_token=refresh_token,
        token_updater=token_updater,
    )
    if isinstance(resp, dict) and resp.get("success") is True:
        data = resp.get("data")
        if isinstance(data, list) and data:
            _app()._cache_set(
                _app()._OPEN_API_RESOURCES_CACHE,
                _app()._OPEN_API_RESOURCES_CACHE_LOCK,
                cache_key,
                resp,
                max_items=_app()._OPEN_API_RESOURCES_CACHE_MAX_ITEMS,
            )
    elif _open_api_resource_query_negative_cacheable(resp):
        _app()._cache_set(
            _app()._OPEN_API_RESOURCES_NEGATIVE_CACHE,
            _app()._OPEN_API_RESOURCES_NEGATIVE_CACHE_LOCK,
            cache_key,
            resp,
            max_items=_app()._OPEN_API_RESOURCES_NEGATIVE_CACHE_MAX_ITEMS,
        )
    return resp


def _hdhive_open_api_ping(
    base_url: str,
    api_key: str,
    *,
    local_rate_limit_per_minute: Optional[int] = None,
    access_token: Optional[str] = None,
    refresh_token: Optional[str] = None,
    token_updater: Optional[Callable[[str, str], None]] = None,
) -> dict:
    api_base = base_url.rstrip("/") + "/api/open"
    url = f"{api_base}/ping"
    return _app()._hdhive_open_api_request(
        "GET",
        url,
        api_key,
        local_rate_limit_per_minute=local_rate_limit_per_minute,
        access_token=access_token,
        refresh_token=refresh_token,
        token_updater=token_updater,
    )


def _hdhive_open_api_unlock(
    base_url: str,
    api_key: str,
    slug: str,
    *,
    local_rate_limit_per_minute: Optional[int] = None,
    access_token: Optional[str] = None,
    refresh_token: Optional[str] = None,
    token_updater: Optional[Callable[[str, str], None]] = None,
    max_score: int = 0,
) -> dict:
    api_base = base_url.rstrip("/") + "/api/open"
    url = f"{api_base}/resources/unlock"
    clean_slug = _app()._normalize_hdhive_test_slug(slug)
    unlock_body = {"slug": clean_slug}
    if max_score and int(max_score) > 0:
        unlock_body["max_score"] = int(max_score)
    return _app()._hdhive_unlock_response_once(
        base_url,
        clean_slug,
        lambda: _app()._hdhive_open_api_request(
            "POST",
            url,
            api_key,
            json_body=unlock_body,
            local_rate_limit_per_minute=local_rate_limit_per_minute,
            access_token=access_token,
            refresh_token=refresh_token,
            token_updater=token_updater,
        ),
    )


def _hdhive_open_api_check_resource(
    base_url: str,
    api_key: str,
    resource_url: str,
    *,
    local_rate_limit_per_minute: Optional[int] = None,
    access_token: Optional[str] = None,
    refresh_token: Optional[str] = None,
    token_updater: Optional[Callable[[str, str], None]] = None,
) -> dict:
    target_url = str(resource_url or "").strip()
    if not target_url:
        return {"success": False, "code": "400", "message": "Open API 资源解析参数无效，缺少资源链接", "local_validation": True}
    api_base = base_url.rstrip("/") + "/api/open"
    url = f"{api_base}/check/resource"
    return _app()._hdhive_open_api_request(
        "POST",
        url,
        api_key,
        json_body={"url": target_url},
        local_rate_limit_per_minute=local_rate_limit_per_minute,
        access_token=access_token,
        refresh_token=refresh_token,
        token_updater=token_updater,
    )


def _hdhive_open_api_exchange_authorization_code(
    base_url: str,
    api_key: str,
    code: str,
    redirect_uri: str,
    *,
    timeout: int = 20,
) -> dict:
    base = str(base_url or "").strip().rstrip("/")
    secret = str(api_key or "").strip()
    auth_code = str(code or "").strip()
    callback = str(redirect_uri or "").strip()
    if not base:
        return {"success": False, "code": "OPENAPI_RELAY_CONFIG_ERROR", "message": "HDHive base_url 为空"}
    if not secret:
        return {"success": False, "code": "OPENAPI_RELAY_CONFIG_ERROR", "message": "Open API 应用 Secret 为空"}
    if not auth_code or not callback:
        return {"success": False, "code": "OPENAPI_RELAY_OAUTH_ERROR", "message": "授权 code 或 redirect_uri 缺失"}
    headers = {
        "X-API-Key": secret,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    try:
        resp = _app()._requests_request(
            "POST",
            f"{base}/api/public/openapi/oauth/token",
            headers=headers,
            json={
                "grant_type": "authorization_code",
                "code": auth_code,
                "redirect_uri": callback,
            },
            timeout=timeout,
            proxy_scope="service",
        )
    except Exception as e:
        return {"success": False, "code": "NETWORK_ERROR", "message": f"{type(e).__name__}: {e}"}
    status_code = int(getattr(resp, "status_code", 0) or 0)
    try:
        data = resp.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        if status_code >= 400 and "status" not in data:
            data = dict(data)
            data["status"] = status_code
        return data
    try:
        raw_text = (resp.text or "").strip()
    except Exception:
        raw_text = ""
    compact_text = re.sub(r"\s+", " ", raw_text)[:240] or "Invalid JSON response"
    return {"success": False, "code": str(status_code), "message": compact_text}


def _hdhive_open_api_revoke_refresh_token(
    base_url: str,
    api_key: str,
    refresh_token: str,
    *,
    timeout: int = 20,
) -> dict:
    base = str(base_url or "").strip().rstrip("/")
    secret = str(api_key or "").strip()
    token = str(refresh_token or "").strip()
    if not base or not secret or not token:
        return {"success": False, "code": "OPENAPI_RELAY_CONFIG_ERROR", "message": "Open API 撤销参数缺失"}
    headers = {
        "X-API-Key": secret,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    try:
        resp = _app()._requests_request(
            "POST",
            f"{base}/api/public/openapi/oauth/revoke",
            headers=headers,
            json={"refresh_token": token},
            timeout=timeout,
            proxy_scope="service",
        )
    except Exception as e:
        return {"success": False, "code": "NETWORK_ERROR", "message": f"{type(e).__name__}: {e}"}
    status_code = int(getattr(resp, "status_code", 0) or 0)
    try:
        data = resp.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        if status_code >= 400 and "status" not in data:
            data = dict(data)
            data["status"] = status_code
        return data
    return {"success": status_code < 400, "code": str(status_code), "message": "Refresh Token 已撤销" if status_code < 400 else "撤销响应异常"}


def _hdhive_open_api_relay_time_label(ts_value: Optional[float] = None) -> str:
    try:
        ts_num = float(ts_value if ts_value is not None else time.time())
    except Exception:
        ts_num = time.time()
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts_num))


def _hdhive_open_api_relay_token_hash(token: str) -> str:
    return hashlib.sha256(str(token or "").strip().encode("utf-8")).hexdigest()


def _normalize_hdhive_open_api_relay_scope(raw_scope: str) -> str:
    allowed = {"query", "unlock"}
    tokens = []
    seen = set()
    for item in re.split(r"[\s,;，；]+", str(raw_scope or "").strip()):
        token = item.strip().lower()
        if token not in allowed or token in seen:
            continue
        seen.add(token)
        tokens.append(token)
    if not tokens:
        tokens = ["query", "unlock"]
    return " ".join(tokens)


def _normalize_hdhive_open_api_relay_state(data: dict) -> dict:
    now_ts = time.time()
    raw_pending = data.get("pending") if isinstance(data, dict) and isinstance(data.get("pending"), dict) else {}
    pending = {}
    for raw_state, raw_info in raw_pending.items():
        state_token = str(raw_state or "").strip()
        if not state_token or not isinstance(raw_info, dict):
            continue
        try:
            created_at_ts = float(raw_info.get("created_at_ts") or raw_info.get("created_ts") or 0)
        except Exception:
            created_at_ts = 0
        if created_at_ts > 0 and (now_ts - created_at_ts) > _app()._HDHIVE_OPEN_API_RELAY_PENDING_TTL_SECONDS:
            continue
        pending[state_token] = {
            "label": re.sub(r"\s+", " ", str(raw_info.get("label") or "未命名客户端")).strip()[:120] or "未命名客户端",
            "scope": _normalize_hdhive_open_api_relay_scope(raw_info.get("scope") or "query unlock"),
            "redirect_uri": str(raw_info.get("redirect_uri") or "").strip(),
            "created_at": str(raw_info.get("created_at") or _hdhive_open_api_relay_time_label(created_at_ts or now_ts)).strip(),
            "created_at_ts": created_at_ts or now_ts,
        }
    pending = dict(list(pending.items())[-_app()._HDHIVE_OPEN_API_RELAY_MAX_PENDING:])

    raw_clients = data.get("clients") if isinstance(data, dict) and isinstance(data.get("clients"), list) else []
    clients = []
    seen_hashes = set()
    for raw_client in raw_clients:
        if not isinstance(raw_client, dict):
            continue
        token_hash = str(raw_client.get("token_hash") or "").strip()
        if not token_hash or token_hash in seen_hashes:
            continue
        seen_hashes.add(token_hash)
        access_token = str(raw_client.get("access_token") or "").strip()
        refresh_token = str(raw_client.get("refresh_token") or "").strip()
        if not access_token and not refresh_token:
            continue
        try:
            created_at_ts = float(raw_client.get("created_at_ts") or 0)
        except Exception:
            created_at_ts = 0
        clients.append({
            "token_hash": token_hash,
            "label": re.sub(r"\s+", " ", str(raw_client.get("label") or "未命名客户端")).strip()[:120] or "未命名客户端",
            "access_token": access_token,
            "refresh_token": refresh_token,
            "scope": _normalize_hdhive_open_api_relay_scope(raw_client.get("scope") or "query unlock"),
            "created_at": str(raw_client.get("created_at") or _hdhive_open_api_relay_time_label(created_at_ts or now_ts)).strip(),
            "created_at_ts": created_at_ts or now_ts,
            "last_used_at": str(raw_client.get("last_used_at") or "").strip(),
            "last_refresh_at": str(raw_client.get("last_refresh_at") or "").strip(),
            "revoked": bool(raw_client.get("revoked")),
        })
    clients = clients[-_app()._HDHIVE_OPEN_API_RELAY_MAX_CLIENTS:]
    return {
        "pending": pending,
        "clients": clients,
        "updated_at": float(data.get("updated_at") or 0) if isinstance(data, dict) else 0,
    }


def _load_hdhive_open_api_relay_state() -> dict:
    default = {"pending": {}, "clients": [], "updated_at": 0}
    try:
        if not os.path.exists(_app().HDHIVE_OPEN_API_RELAY_STATE_FILE):
            return default
        with open(_app().HDHIVE_OPEN_API_RELAY_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return default
        return _normalize_hdhive_open_api_relay_state(data)
    except Exception:
        return default


def _save_hdhive_open_api_relay_state(data: dict) -> None:
    payload = _normalize_hdhive_open_api_relay_state(data if isinstance(data, dict) else {})
    payload["updated_at"] = time.time()
    _app()._atomic_write_json(_app().HDHIVE_OPEN_API_RELAY_STATE_FILE, payload, indent=2)


def _hdhive_open_api_relay_public_base_url(config_obj: Optional[dict] = None) -> str:
    cfg = config_obj if isinstance(config_obj, dict) else _app().load_config()
    configured = str((cfg or {}).get("hdhive_open_api_relay_public_base_url") or "").strip().rstrip("/")
    if configured:
        return configured
    try:
        return request.url_root.rstrip("/")
    except Exception:
        return ""


def _hdhive_open_api_relay_callback_url(config_obj: Optional[dict] = None) -> str:
    base = _hdhive_open_api_relay_public_base_url(config_obj)
    if not base:
        return ""
    return base.rstrip("/") + url_for("api_hdhive_open_api_relay_oauth_callback")


def _hdhive_open_api_relay_server_enabled(config_obj: Optional[dict] = None) -> bool:
    cfg = config_obj if isinstance(config_obj, dict) else _app().load_config()
    return _app()._parse_config_bool((cfg or {}).get("hdhive_open_api_relay_server_enabled"), default=False)


def _hdhive_open_api_relay_client_config(config_obj: Optional[dict] = None) -> dict:
    cfg = config_obj if isinstance(config_obj, dict) else _app().load_config()
    enabled = _app()._parse_config_bool((cfg or {}).get("hdhive_open_api_relay_enabled"), default=False)
    base_url = str((cfg or {}).get("hdhive_open_api_relay_base_url") or "").strip().rstrip("/")
    token = str((cfg or {}).get("hdhive_open_api_relay_token") or "").strip()
    return {
        "enabled": enabled,
        "base_url": base_url,
        "token": token,
        "ready": bool(enabled and base_url and token),
    }


def _hdhive_open_api_relay_status_interval_minutes(config_obj: Optional[dict] = None) -> int:
    cfg = config_obj if isinstance(config_obj, dict) else _app().load_config()
    return _app()._normalize_hdhive_open_api_relay_status_interval_minutes(
        (cfg or {}).get("hdhive_open_api_relay_status_interval_minutes")
    )


def _hdhive_open_api_relay_status_cache_key(token_hash: str, base_url: str, api_key: str) -> tuple:
    secret_hash = hashlib.sha256(str(api_key or "").strip().encode("utf-8")).hexdigest()[:16] if api_key else ""
    return (
        str(token_hash or "").strip(),
        str(base_url or "").strip().rstrip("/").lower(),
        secret_hash,
    )


def _get_hdhive_open_api_relay_cached_status(cache_key: tuple, interval_minutes: int) -> Optional[dict]:
    ttl_seconds = max(1, int(interval_minutes or _app().HDHIVE_OPEN_API_RELAY_STATUS_INTERVAL_DEFAULT_MINUTES)) * 60
    now_ts = time.time()
    with _app()._HDHIVE_OPEN_API_RELAY_STATUS_CACHE_LOCK:
        cached = _app()._HDHIVE_OPEN_API_RELAY_STATUS_CACHE.get(cache_key)
        if not isinstance(cached, dict):
            return None
        checked_at_ts = float(cached.get("checked_at_ts") or 0)
        if checked_at_ts <= 0 or (now_ts - checked_at_ts) >= ttl_seconds:
            _app()._HDHIVE_OPEN_API_RELAY_STATUS_CACHE.pop(cache_key, None)
            return None
        response = copy.deepcopy(cached.get("response"))
    if not isinstance(response, dict):
        return None
    response["cached"] = True
    response["cache_age_seconds"] = int(max(0, now_ts - checked_at_ts))
    response["cache_ttl_seconds"] = ttl_seconds
    return response


def _set_hdhive_open_api_relay_cached_status(cache_key: tuple, response: dict) -> None:
    if not isinstance(response, dict) or response.get("success") is not True:
        return
    with _app()._HDHIVE_OPEN_API_RELAY_STATUS_CACHE_LOCK:
        _app()._HDHIVE_OPEN_API_RELAY_STATUS_CACHE[cache_key] = {
            "checked_at_ts": time.time(),
            "response": copy.deepcopy(response),
        }


def _clear_hdhive_open_api_relay_status_cache(token_hash: str = "") -> None:
    token_hash = str(token_hash or "").strip()
    with _app()._HDHIVE_OPEN_API_RELAY_STATUS_CACHE_LOCK:
        if not token_hash:
            _app()._HDHIVE_OPEN_API_RELAY_STATUS_CACHE.clear()
            return
        for key in list(_app()._HDHIVE_OPEN_API_RELAY_STATUS_CACHE.keys()):
            if isinstance(key, tuple) and key and key[0] == token_hash:
                _app()._HDHIVE_OPEN_API_RELAY_STATUS_CACHE.pop(key, None)


def _hdhive_symedia_bridge_relay_time_label(ts_value: Optional[float] = None) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts_value or time.time()))


def _hdhive_symedia_bridge_relay_token_hash(token: str) -> str:
    raw = "hdhive_symedia_relay|" + str(token or "").strip()
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _normalize_hdhive_symedia_bridge_relay_scope(raw_scope: str) -> str:
    allowed = ("query", "resolve", "transfer")
    tokens = re.split(r"[\s,;，；]+", str(raw_scope or "").strip().lower())
    selected = []
    for token in tokens:
        if token in allowed and token not in selected:
            selected.append(token)
    if not selected:
        selected = ["query", "resolve"]
    return " ".join(selected)


def _normalize_hdhive_symedia_bridge_relay_state(data: dict) -> dict:
    raw_clients = data.get("clients") if isinstance(data, dict) and isinstance(data.get("clients"), list) else []
    clients = []
    now_ts = time.time()
    for raw_client in raw_clients:
        if not isinstance(raw_client, dict):
            continue
        token_hash = str(raw_client.get("token_hash") or "").strip()
        if not token_hash:
            continue
        try:
            created_at_ts = float(raw_client.get("created_at_ts") or 0)
        except Exception:
            created_at_ts = 0
        clients.append({
            "token_hash": token_hash,
            "label": str(raw_client.get("label") or "未命名客户端").strip()[:120] or "未命名客户端",
            "scope": _normalize_hdhive_symedia_bridge_relay_scope(raw_client.get("scope") or "query resolve"),
            "created_at": str(raw_client.get("created_at") or _hdhive_symedia_bridge_relay_time_label(created_at_ts or now_ts)).strip(),
            "created_at_ts": created_at_ts or now_ts,
            "last_used_at": str(raw_client.get("last_used_at") or "").strip(),
            "revoked": bool(raw_client.get("revoked")),
        })
    clients = clients[-_app()._HDHIVE_SYMEDIA_BRIDGE_RELAY_MAX_CLIENTS:]
    return {"clients": clients}


def _load_hdhive_symedia_bridge_relay_state() -> dict:
    try:
        if not os.path.exists(_app().HDHIVE_SYMEDIA_BRIDGE_RELAY_STATE_FILE):
            return {"clients": []}
        with open(_app().HDHIVE_SYMEDIA_BRIDGE_RELAY_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}
    return _normalize_hdhive_symedia_bridge_relay_state(data if isinstance(data, dict) else {})


def _save_hdhive_symedia_bridge_relay_state(data: dict) -> None:
    payload = _normalize_hdhive_symedia_bridge_relay_state(data if isinstance(data, dict) else {})
    os.makedirs(os.path.dirname(_app().HDHIVE_SYMEDIA_BRIDGE_RELAY_STATE_FILE) or ".", exist_ok=True)
    _app()._atomic_write_json(_app().HDHIVE_SYMEDIA_BRIDGE_RELAY_STATE_FILE, payload, indent=2)


def _hdhive_symedia_bridge_relay_server_enabled(config_obj: Optional[dict] = None) -> bool:
    cfg = config_obj if isinstance(config_obj, dict) else _app().load_config()
    return _app()._parse_config_bool((cfg or {}).get("hdhive_symedia_bridge_relay_server_enabled"), default=False)


def _hdhive_symedia_bridge_relay_public_base_url(config_obj: Optional[dict] = None) -> str:
    cfg = config_obj if isinstance(config_obj, dict) else _app().load_config()
    configured = str((cfg or {}).get("hdhive_symedia_bridge_relay_public_base_url") or "").strip().rstrip("/")
    if configured:
        return configured
    try:
        return request.url_root.rstrip("/")
    except RuntimeError:
        return ""


def _normalize_hdhive_symedia_bridge_relay_base_url(raw_base_url: str) -> str:
    return _app()._hdhive_openapi.normalize_hdhive_symedia_bridge_relay_base_url(raw_base_url)


def _hdhive_symedia_bridge_relay_client_config(config_obj: Optional[dict] = None) -> dict:
    cfg = config_obj if isinstance(config_obj, dict) else _app().load_config()
    enabled = _app()._parse_config_bool(
        (cfg or {}).get("hdhive_symedia_bridge_relay_enabled", (cfg or {}).get("relay_enabled")),
        default=False,
    )
    base_url = str(
        (cfg or {}).get("hdhive_symedia_bridge_relay_base_url")
        or (cfg or {}).get("relay_base_url")
        or ""
    ).strip().rstrip("/")
    token = str(
        (cfg or {}).get("hdhive_symedia_bridge_relay_token")
        or (cfg or {}).get("relay_token")
        or ""
    ).strip()
    return {
        "enabled": enabled,
        "base_url": base_url,
        "api_base": _normalize_hdhive_symedia_bridge_relay_base_url(base_url),
        "token": token,
        "ready": bool(enabled and base_url and token),
    }


def _hdhive_symedia_bridge_relay_extract_token() -> str:
    auth_header = str(request.headers.get("Authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    header_token = str(request.headers.get("X-Symedia-Relay-Token") or request.headers.get("X-Relay-Token") or "").strip()
    if header_token:
        return header_token
    return str(request.args.get("token") or "").strip()


def _hdhive_symedia_bridge_relay_find_client(token: str, *, update_last_used: bool = True) -> tuple[str, Optional[dict]]:
    token_text = str(token or "").strip()
    if not token_text:
        return "", None
    token_hash = _hdhive_symedia_bridge_relay_token_hash(token_text)
    with _app()._HDHIVE_SYMEDIA_BRIDGE_RELAY_LOCK:
        data = _load_hdhive_symedia_bridge_relay_state()
        found = None
        for client in data.get("clients") or []:
            stored_hash = str(client.get("token_hash") or "").strip()
            if stored_hash and secrets.compare_digest(stored_hash, token_hash) and not bool(client.get("revoked")):
                found = copy.deepcopy(client)
                if update_last_used:
                    client["last_used_at"] = _hdhive_symedia_bridge_relay_time_label()
                    _save_hdhive_symedia_bridge_relay_state(data)
                break
    return token_hash, found


def _hdhive_symedia_bridge_relay_has_scope(client: dict, required_scope: str) -> bool:
    required = str(required_scope or "").strip().lower()
    if not required:
        return True
    scopes = set(re.split(r"[\s,;，；]+", str((client or {}).get("scope") or "")))
    return required in scopes


def _hdhive_symedia_bridge_relay_mark_client_revoked(token_hash: str) -> bool:
    token_hash = str(token_hash or "").strip()
    if not token_hash:
        return False
    with _app()._HDHIVE_SYMEDIA_BRIDGE_RELAY_LOCK:
        data = _load_hdhive_symedia_bridge_relay_state()
        changed = False
        for client in data.get("clients") or []:
            if str(client.get("token_hash") or "").strip() != token_hash:
                continue
            client["revoked"] = True
            changed = True
            break
        if changed:
            _save_hdhive_symedia_bridge_relay_state(data)
        return changed


def _create_hdhive_symedia_bridge_relay_client(label: str = "", scope: str = "query resolve") -> dict:
    relay_token = "hsr_" + secrets.token_urlsafe(32)
    token_hash = _hdhive_symedia_bridge_relay_token_hash(relay_token)
    now_ts = time.time()
    client_entry = {
        "token_hash": token_hash,
        "label": re.sub(r"\s+", " ", str(label or "").strip())[:120] or "未命名客户端",
        "scope": _normalize_hdhive_symedia_bridge_relay_scope(scope),
        "created_at": _hdhive_symedia_bridge_relay_time_label(now_ts),
        "created_at_ts": now_ts,
        "last_used_at": "",
        "revoked": False,
    }
    with _app()._HDHIVE_SYMEDIA_BRIDGE_RELAY_LOCK:
        data = _load_hdhive_symedia_bridge_relay_state()
        clients = data.get("clients") if isinstance(data.get("clients"), list) else []
        clients.append(client_entry)
        data["clients"] = clients
        _save_hdhive_symedia_bridge_relay_state(data)
    result = copy.deepcopy(client_entry)
    result["token"] = relay_token
    return result


def _get_hdhive_symedia_bridge_relay_stats() -> dict:
    with _app()._HDHIVE_SYMEDIA_BRIDGE_RELAY_LOCK:
        data = _load_hdhive_symedia_bridge_relay_state()
    clients = data.get("clients") if isinstance(data.get("clients"), list) else []
    active_clients = [client for client in clients if not bool(client.get("revoked"))]
    ordered_clients = sorted(
        clients,
        key=lambda item: float((item or {}).get("created_at_ts") or 0),
        reverse=True,
    )
    return {
        "client_count": len(active_clients),
        "revoked_count": len(clients) - len(active_clients),
        "clients": copy.deepcopy(ordered_clients),
        "recent_clients": copy.deepcopy(active_clients[-5:][::-1]),
    }


def _normalize_symedia_bridge_cloud_type(raw) -> str:
    value = str(raw or "").strip().lower()
    aliases = {
        "115": "channel_115",
        "115网盘": "channel_115",
        "115云盘": "channel_115",
        "channel115": "channel_115",
        "channel_115": "channel_115",
        "123": "channel_123",
        "123pan": "channel_123",
        "123网盘": "channel_123",
        "channel123": "channel_123",
        "channel_123": "channel_123",
    }
    return aliases.get(value, value or "channel_115")


def _normalize_symedia_bridge_transfer_mode(raw, *, parent_id: str = "") -> str:
    value = str(raw or "").strip().lower()
    aliases = {
        "local": "local_115",
        "local115": "local_115",
        "local_115": "local_115",
        "project": "local_115",
        "project_115": "local_115",
        "self": "local_115",
        "self_115": "local_115",
        "本项目115": "local_115",
        "symedia": "symedia",
        "symedia_115": "symedia",
        "remote": "symedia",
    }
    if not value:
        return "symedia" if str(parent_id or "").strip() else "local_115"
    return aliases.get(value, "local_115")


def _symedia_bridge_storage_from_cloud_type(raw) -> str:
    cloud_type = _normalize_symedia_bridge_cloud_type(raw)
    if cloud_type == "channel_115":
        return "115"
    if cloud_type == "channel_123":
        return "123"
    return ""


def _symedia_bridge_api_base(raw_base_url: str) -> str:
    base = str(raw_base_url or "").strip().rstrip("/")
    if not base:
        return ""
    if base.endswith("/api/v1"):
        return base
    return base + "/api/v1"


def _symedia_bridge_client_config(config_obj: Optional[dict] = None) -> dict:
    # Keep this flow aligned with docs/hdhive-symedia-bridge-mechanism.md.
    cfg = config_obj if isinstance(config_obj, dict) else _app().load_config()
    direct_enabled = _app()._parse_config_bool(
        (cfg or {}).get("hdhive_symedia_bridge_enabled", (cfg or {}).get("enabled")),
        default=False,
    )
    relay = _hdhive_symedia_bridge_relay_client_config(cfg)
    relay_enabled = bool(relay.get("enabled"))
    enabled = bool(direct_enabled or relay_enabled)
    base_url = str((cfg or {}).get("hdhive_symedia_bridge_base_url") or (cfg or {}).get("base_url") or "").strip().rstrip("/")
    username = str((cfg or {}).get("hdhive_symedia_bridge_username") or (cfg or {}).get("username") or "").strip()
    password = str((cfg or {}).get("hdhive_symedia_bridge_password") or (cfg or {}).get("password") or "").strip()
    cloud_type = _normalize_symedia_bridge_cloud_type(
        (cfg or {}).get("hdhive_symedia_bridge_cloud_type")
        or (cfg or {}).get("cloud_type")
        or "channel_115"
    )
    parent_id = str((cfg or {}).get("hdhive_symedia_bridge_115_parent_id") or (cfg or {}).get("parent_id") or "").strip()
    parent_name = str((cfg or {}).get("hdhive_symedia_bridge_115_parent_name") or (cfg or {}).get("parent_name") or "").strip()
    transfer_mode = _normalize_symedia_bridge_transfer_mode(
        (cfg or {}).get("hdhive_symedia_bridge_transfer_mode") or (cfg or {}).get("transfer_mode"),
        parent_id=parent_id,
    )
    share_resolve_path = str(
        (cfg or {}).get("hdhive_symedia_bridge_share_resolve_path")
        or (cfg or {}).get("share_resolve_path")
        or ""
    ).strip()
    direct_auth_ready = bool(direct_enabled and base_url and username and password)
    relay_ready = bool(relay.get("ready"))
    auth_ready = bool(direct_auth_ready or relay_ready)
    transfer_ready = bool(
        auth_ready
        and cloud_type == "channel_115"
        and (transfer_mode == "local_115" or parent_id)
    )
    return {
        "enabled": enabled,
        "direct_enabled": direct_enabled,
        "base_url": base_url,
        "api_base": _symedia_bridge_api_base(base_url),
        "username": username,
        "password": password,
        "direct_auth_ready": direct_auth_ready,
        "relay_enabled": relay_enabled,
        "relay_base_url": relay.get("base_url") or "",
        "relay_api_base": relay.get("api_base") or "",
        "relay_token": relay.get("token") or "",
        "relay_ready": relay_ready,
        "cloud_type": cloud_type,
        "storage": _symedia_bridge_storage_from_cloud_type(cloud_type),
        "transfer_mode": transfer_mode,
        "share_resolve_path": share_resolve_path,
        "parent_id": parent_id,
        "parent_name": parent_name,
        "auth_ready": auth_ready,
        "transfer_ready": transfer_ready,
        "ready": auth_ready,
    }


def _build_hdhive_symedia_bridge_payload(config_obj: Optional[dict] = None) -> dict:
    bridge = _symedia_bridge_client_config(config_obj)
    return {
        "hdhive_symedia_bridge_enabled": bool(bridge.get("enabled")),
        "hdhive_symedia_bridge_base_url": bridge.get("base_url") or "",
        "hdhive_symedia_bridge_username": bridge.get("username") or "",
        "hdhive_symedia_bridge_password": bridge.get("password") or "",
        "hdhive_symedia_bridge_relay_enabled": bool(bridge.get("relay_enabled")),
        "hdhive_symedia_bridge_relay_base_url": bridge.get("relay_base_url") or "",
        "hdhive_symedia_bridge_relay_token": bridge.get("relay_token") or "",
        "hdhive_symedia_bridge_cloud_type": bridge.get("cloud_type") or "channel_115",
        "hdhive_symedia_bridge_transfer_mode": bridge.get("transfer_mode") or "local_115",
        "hdhive_symedia_bridge_share_resolve_path": bridge.get("share_resolve_path") or "",
        "hdhive_symedia_bridge_115_parent_id": bridge.get("parent_id") or "",
        "hdhive_symedia_bridge_115_parent_name": bridge.get("parent_name") or "",
    }


def _build_hdhive_symedia_bridge_direct_payload(config_obj: Optional[dict] = None) -> dict:
    bridge = _symedia_bridge_client_config(config_obj)
    return {
        "hdhive_symedia_bridge_enabled": bool(bridge.get("enabled")),
        "hdhive_symedia_bridge_base_url": bridge.get("base_url") or "",
        "hdhive_symedia_bridge_username": bridge.get("username") or "",
        "hdhive_symedia_bridge_password": bridge.get("password") or "",
        "hdhive_symedia_bridge_relay_enabled": False,
        "hdhive_symedia_bridge_relay_base_url": "",
        "hdhive_symedia_bridge_relay_token": "",
        "hdhive_symedia_bridge_cloud_type": bridge.get("cloud_type") or "channel_115",
        "hdhive_symedia_bridge_transfer_mode": bridge.get("transfer_mode") or "local_115",
        "hdhive_symedia_bridge_share_resolve_path": bridge.get("share_resolve_path") or "",
        "hdhive_symedia_bridge_115_parent_id": bridge.get("parent_id") or "",
        "hdhive_symedia_bridge_115_parent_name": bridge.get("parent_name") or "",
    }


def _symedia_bridge_token_cache_key(cfg: dict) -> str:
    raw = "|".join([
        str((cfg or {}).get("api_base") or ""),
        str((cfg or {}).get("username") or ""),
        str((cfg or {}).get("password") or ""),
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _symedia_bridge_login(cfg: dict, *, force: bool = False, timeout: int = 15) -> tuple[str, str]:
    bridge = _symedia_bridge_client_config(cfg)
    if not bridge.get("direct_auth_ready"):
        return "", "Symedia 桥接未配置地址、账号或密码"
    cache_key = _symedia_bridge_token_cache_key(bridge)
    now_ts = time.time()
    if not force:
        with _app()._HDHIVE_SYMEDIA_BRIDGE_TOKEN_LOCK:
            cached = _app()._HDHIVE_SYMEDIA_BRIDGE_TOKEN_CACHE.get(cache_key)
            if isinstance(cached, dict):
                token = str(cached.get("token") or "").strip()
                try:
                    created_at = float(cached.get("created_at") or 0)
                except Exception:
                    created_at = 0
                if token and (now_ts - created_at) < _app()._HDHIVE_SYMEDIA_BRIDGE_TOKEN_TTL_SECONDS:
                    return token, ""

    try:
        resp = _app()._requests_request(
            "POST",
            f"{bridge.get('api_base')}/login/access-token",
            headers={"Accept": "application/json"},
            data={
                "username": bridge.get("username") or "",
                "password": bridge.get("password") or "",
            },
            timeout=timeout,
            proxy_scope="service",
        )
    except Exception as e:
        return "", f"Symedia 登录异常: {type(e).__name__}: {e}"

    status_code = int(getattr(resp, "status_code", 0) or 0)
    try:
        data = resp.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        token = str(data.get("access_token") or data.get("accessToken") or "").strip()
        if token:
            with _app()._HDHIVE_SYMEDIA_BRIDGE_TOKEN_LOCK:
                _app()._HDHIVE_SYMEDIA_BRIDGE_TOKEN_CACHE[cache_key] = {
                    "token": token,
                    "created_at": now_ts,
                }
            return token, ""
        msg = str(data.get("message") or data.get("detail") or data.get("error") or "").strip()
        return "", f"Symedia 登录失败: {msg or status_code or '未返回 Token'}"
    try:
        raw_text = re.sub(r"\s+", " ", (resp.text or "").strip())[:160]
    except Exception:
        raw_text = ""
    return "", f"Symedia 登录响应异常: {status_code} {raw_text}".strip()


_HDHIVE_SYMEDIA_BRIDGE_RELAY_RETRY_DELAYS = (0.8,)


def _is_hdhive_symedia_bridge_relay_retryable_request(method: str, route_path: str) -> bool:
    method_upper = str(method or "GET").upper()
    path = "/" + str(route_path or "").lstrip("/")
    if method_upper in ("GET", "HEAD", "OPTIONS"):
        return True
    return path.startswith(("/discover/", "/plugin/hdhive/", "/check/resource"))


def _is_hdhive_symedia_bridge_relay_retryable_exception(exc: Exception) -> bool:
    raw = f"{type(exc).__name__}: {exc}".lower()
    if any(marker in raw for marker in (
        "certificate_verify_failed",
        "self signed certificate",
        "hostname",
        "doesn't match",
        "does not match",
    )):
        return False
    if isinstance(exc, requests.exceptions.SSLError):
        return True
    if isinstance(exc, requests.exceptions.ConnectionError):
        return any(marker in raw for marker in (
            "unexpected_eof",
            "unexpected eof",
            "connection reset",
            "connection aborted",
            "remote end closed",
            "broken pipe",
            "max retries exceeded",
            "temporarily unavailable",
        ))
    return False


def _hdhive_symedia_bridge_relay_network_error_response(exc: Exception, *, attempts: int) -> dict:
    raw = f"{type(exc).__name__}: {exc}"
    raw_lower = raw.lower()
    if any(marker in raw_lower for marker in ("certificate_verify_failed", "self signed certificate")):
        message = "Symedia 授权网关请求异常: 证书校验失败，请检查网关域名证书链、HTTPS 反代配置或系统 CA。"
    elif "unexpected_eof" in raw_lower or "unexpected eof" in raw_lower:
        message = "Symedia 授权网关请求异常: TLS 连接被提前关闭，请检查网关/反代 HTTPS、代理或防火墙。"
    elif isinstance(exc, requests.exceptions.Timeout):
        message = "Symedia 授权网关请求超时，请检查网关网络连通性或代理。"
    else:
        message = "Symedia 授权网关请求异常: 网络连接失败，请检查网关地址、代理或防火墙。"
    if attempts > 1:
        message = message.rstrip("。") + f"，已重试 {attempts - 1} 次仍失败。"
    return {
        "success": False,
        "code": "NETWORK_ERROR",
        "message": message,
        "detail": raw[:800],
        "attempts": attempts,
    }


def _hdhive_symedia_bridge_relay_client_request(
    relay_base_url: str,
    relay_token: str,
    method: str,
    path: str,
    *,
    json_body: Optional[dict] = None,
    params: Optional[dict] = None,
    timeout: int = 20,
) -> dict:
    base = _normalize_hdhive_symedia_bridge_relay_base_url(relay_base_url)
    token = str(relay_token or "").strip()
    route_path = "/" + str(path or "").lstrip("/")
    method_upper = str(method or "GET").upper()
    start_ts = time.time()
    if not base or not token:
        result = {"success": False, "code": "SYMEDIA_RELAY_NOT_CONFIGURED", "message": "Symedia 授权网关地址或 Token 缺失"}
        _app()._log_relay_bridge_client_call(
            "symedia",
            method_upper,
            route_path,
            start_ts,
            0,
            success=False,
            relay_base_url=base or relay_base_url,
            relay_token=token,
            message="客户端配置缺失",
            code=result.get("code"),
        )
        return result
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    if method_upper in ("POST", "PATCH", "PUT"):
        headers["Content-Type"] = "application/json"
    retryable_request = _is_hdhive_symedia_bridge_relay_retryable_request(method_upper, route_path)
    for attempt_index, delay_seconds in enumerate(_HDHIVE_SYMEDIA_BRIDGE_RELAY_RETRY_DELAYS + (0,)):
        try:
            resp = _app()._requests_request(
                method_upper,
                f"{base}{route_path}",
                headers=headers,
                json=json_body,
                params=params,
                timeout=timeout,
                proxy_scope="service",
            )
            break
        except Exception as e:
            attempts = attempt_index + 1
            can_retry = (
                retryable_request
                and delay_seconds > 0
                and _is_hdhive_symedia_bridge_relay_retryable_exception(e)
            )
            if can_retry:
                _app().time.sleep(delay_seconds)
                continue
            result = _hdhive_symedia_bridge_relay_network_error_response(e, attempts=attempts)
            _app()._log_relay_bridge_client_call(
                "symedia",
                method_upper,
                route_path,
                start_ts,
                599,
                success=False,
                relay_base_url=base,
                relay_token=token,
                message="客户端请求异常",
                code=result.get("code"),
                err=result.get("detail") or result.get("message"),
                attempts=attempts,
            )
            return result
    status_code = int(getattr(resp, "status_code", 0) or 0)
    try:
        data = resp.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        if status_code >= 400 and "status" not in data:
            data = dict(data)
            data["status"] = status_code
        log_fields = {"code": data.get("code") or ""}
        lowered_path = route_path.lower()
        if any(marker in lowered_path for marker in ("/share/resolve", "/resolve", "/transfer")):
            log_fields.update(_app()._relay_bridge_unlock_log_fields(data, body=json_body or {}))
        _app()._log_relay_bridge_client_call(
            "symedia",
            method_upper,
            route_path,
            start_ts,
            status_code,
            success=data.get("success") is True,
            relay_base_url=base,
            relay_token=token,
            message="客户端调用",
            **log_fields,
        )
        return data
    try:
        raw_text = (resp.text or "").strip()
    except Exception:
        raw_text = ""
    compact_text = re.sub(r"\s+", " ", raw_text)[:240] or "Invalid JSON response"
    result = {"success": False, "code": str(status_code), "message": compact_text}
    _app()._log_relay_bridge_client_call(
        "symedia",
        method_upper,
        route_path,
        start_ts,
        status_code,
        success=False,
        relay_base_url=base,
        relay_token=token,
        message="客户端响应异常",
        code=result.get("code"),
        err=compact_text,
    )
    return result


def _symedia_bridge_request(
    cfg: dict,
    method: str,
    path: str,
    *,
    json_body: Optional[dict] = None,
    params: Optional[dict] = None,
    timeout: int = 20,
) -> dict:
    bridge = _symedia_bridge_client_config(cfg)
    if bridge.get("relay_ready") and not bridge.get("direct_auth_ready"):
        return _app()._hdhive_symedia_bridge_relay_client_request(
            bridge.get("relay_base_url") or "",
            bridge.get("relay_token") or "",
            method,
            path,
            json_body=json_body,
            params=params,
            timeout=timeout,
        )
    if not bridge.get("direct_auth_ready"):
        return {"success": False, "code": "SYMEDIA_BRIDGE_NOT_CONFIGURED", "message": "Symedia 桥接未配置地址、账号或密码"}

    route_path = "/" + str(path or "").lstrip("/")
    method_upper = str(method or "GET").upper()
    last_login_error = ""
    for attempt in range(2):
        token, login_error = _symedia_bridge_login(bridge, force=attempt > 0, timeout=timeout)
        last_login_error = login_error
        if not token:
            break
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }
        if method_upper in ("POST", "PATCH", "PUT"):
            headers["Content-Type"] = "application/json"
        try:
            resp = _app()._requests_request(
                method_upper,
                f"{bridge.get('api_base')}{route_path}",
                headers=headers,
                json=json_body,
                params=params,
                timeout=timeout,
                proxy_scope="service",
            )
        except Exception as e:
            return {"success": False, "code": "NETWORK_ERROR", "message": f"Symedia 请求异常: {type(e).__name__}: {e}"}

        status_code = int(getattr(resp, "status_code", 0) or 0)
        if status_code == 401 and attempt == 0:
            with _app()._HDHIVE_SYMEDIA_BRIDGE_TOKEN_LOCK:
                _app()._HDHIVE_SYMEDIA_BRIDGE_TOKEN_CACHE.pop(_symedia_bridge_token_cache_key(bridge), None)
            continue
        try:
            data = resp.json()
        except Exception:
            data = None
        if isinstance(data, dict):
            if status_code >= 400 and "status" not in data:
                data = dict(data)
                data["status"] = status_code
            return data
        try:
            raw_text = re.sub(r"\s+", " ", (resp.text or "").strip())[:240]
        except Exception:
            raw_text = ""
        return {"success": False, "code": str(status_code), "message": raw_text or "Symedia 响应不是 JSON"}

    return {"success": False, "code": "SYMEDIA_LOGIN_FAILED", "message": last_login_error or "Symedia 登录失败"}


def _is_hdhive_resource_url(url: str) -> bool:
    text = str(url or "").strip()
    if not text.startswith(("http://", "https://")):
        return False
    try:
        parsed = urlsplit(text)
    except Exception:
        return False
    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").strip("/")
    return _is_hdhive_host(host) and path.startswith("resource/")


def _is_hdhive_host(host: str) -> bool:
    """Return whether *host* is the current RE0 or a legacy HDHive host."""
    return _app()._hdhive_openapi.is_hdhive_host(host)


def _symedia_bridge_storage_from_url(url: str) -> str:
    try:
        path = (urlsplit(str(url or "")).path or "").strip("/")
    except Exception:
        path = ""
    parts = [part for part in path.split("/") if part]
    if len(parts) >= 2 and parts[0].lower() == "resource":
        pan_type = parts[1].lower()
        if pan_type in ("115", "channel_115"):
            return "115"
        if pan_type in ("123", "123pan", "channel_123"):
            return "123"
    return ""


def _resource_is_symedia_bridge_item(item: dict) -> bool:
    if not isinstance(item, dict):
        return False
    provider = str(item.get("provider") or item.get("_provider") or "").strip().lower()
    source = str(item.get("_source") or item.get("source_provider") or "").strip().lower()
    return provider == "symedia" or source == "symedia_hdhive" or bool(item.get("_symedia_bridge"))


def _symedia_bridge_resource_url_for_item(item: dict, *, base_url: str = "https://re0.me") -> str:
    if not isinstance(item, dict):
        return ""
    for key in ("resource_url", "full_url", "url"):
        value = item.get(key)
        if isinstance(value, str) and value.startswith(("http://", "https://")):
            return value.strip()
    slug = str(item.get("slug") or item.get("resource_slug") or "").strip()
    if not slug:
        return ""
    pan_type = str(item.get("pan_type") or item.get("cloud_type") or "115").strip().lower()
    if pan_type in ("channel_115", "115网盘", "115云盘"):
        pan_type = "115"
    elif pan_type in ("channel_123", "123pan", "123网盘"):
        pan_type = "123"
    elif pan_type not in ("115", "123"):
        pan_type = "115"
    normalized_base = str(base_url or 'https://re0.me').strip().rstrip('/')
    return f"{normalized_base}/resource/{pan_type}/{slug}"


def _symedia_bridge_normalize_resource_item(item: dict, *, base_url: str = "https://re0.me") -> dict:
    normalized = dict(item or {})
    resource_url = _symedia_bridge_resource_url_for_item(normalized, base_url=base_url)
    if resource_url:
        normalized["resource_url"] = resource_url
        normalized["url"] = resource_url
        normalized["full_url"] = resource_url
        normalized["hdhive_url"] = resource_url
    storage = _symedia_bridge_storage_from_url(resource_url) or _symedia_bridge_storage_from_cloud_type(normalized.get("cloud_type") or normalized.get("pan_type"))
    if storage:
        normalized["storage_type"] = storage
        normalized["cloud_type"] = storage
        tags = normalized.get("tags") if isinstance(normalized.get("tags"), list) else []
        normalized["tags"] = list(dict.fromkeys([*tags, storage, "Symedia桥接"]))
    normalized["provider"] = "symedia"
    normalized["_provider"] = "symedia"
    normalized["_source"] = "symedia_hdhive"
    normalized["_symedia_bridge"] = True
    if "already_owned" not in normalized and "is_unlocked" in normalized:
        normalized["already_owned"] = bool(normalized.get("is_unlocked"))
    return normalized


def _symedia_bridge_search_resources(
    cfg: dict,
    media_type: str,
    tmdb_id: str,
    *,
    title: str = "",
    year: str = "",
    max_results: int = 20,
    base_url: str = "https://re0.me",
) -> dict:
    bridge = _symedia_bridge_client_config(cfg)
    if not bridge.get("auth_ready"):
        return {"success": False, "code": "SYMEDIA_BRIDGE_NOT_CONFIGURED", "message": "Symedia 桥接未配置地址、账号或密码"}
    normalized_media_type, normalized_tmdb_id = _normalize_hdhive_open_api_resource_query(media_type, tmdb_id)
    if normalized_media_type not in ("movie", "tv") or not re.fullmatch(r"\d+", normalized_tmdb_id or ""):
        return {"success": False, "code": "400", "message": "Symedia 桥接资源查询参数无效，已跳过请求", "local_validation": True}

    body = {
        "title": str(title or "").strip(),
        "media_type": normalized_media_type,
        "cloud_type": bridge.get("cloud_type") or "channel_115",
        "tmdb_id": int(normalized_tmdb_id),
        "target": "hdhive",
    }
    if year:
        body["year"] = str(year or "").strip()
    resp = _app()._symedia_bridge_request(
        bridge,
        "POST",
        "/discover/search_resources",
        json_body=body,
        timeout=25,
    )
    if not isinstance(resp, dict):
        return {"success": False, "code": "SYMEDIA_INVALID_RESPONSE", "message": "Symedia 返回异常"}
    if resp.get("success") is False and (resp.get("code") or resp.get("status")):
        return resp
    bucket = resp.get("hdhive") if isinstance(resp.get("hdhive"), dict) else {}
    if not bucket and isinstance(resp.get("data"), dict):
        bucket = resp.get("data", {}).get("hdhive") if isinstance(resp.get("data", {}).get("hdhive"), dict) else {}
    if isinstance(resp.get("data"), list):
        items = resp.get("data")
    else:
        items = bucket.get("items") if isinstance(bucket, dict) else None
    if not isinstance(items, list):
        items = []
    normalized_items = [
        _symedia_bridge_normalize_resource_item(item, base_url=base_url)
        for item in items
        if isinstance(item, dict)
    ]
    try:
        limit = max(1, min(int(max_results or 20), 80))
    except Exception:
        limit = 20
    message = str((bucket or {}).get("message") or resp.get("message") or "").strip()
    return {
        "success": True,
        "data": normalized_items[:limit],
        "message": message,
        "raw": resp,
    }


def _test_hdhive_symedia_bridge_api(config_obj: Optional[dict] = None) -> dict:
    cfg = config_obj if isinstance(config_obj, dict) else _app().load_config()
    bridge = _symedia_bridge_client_config(cfg)
    if not bridge.get("ready"):
        return {
            "success": False,
            "status": "missing",
            "code": "SYMEDIA_BRIDGE_NOT_CONFIGURED",
            "message": "未配置 Symedia 桥接或外部授权网关",
        }

    using_relay = bool(bridge.get("relay_ready") and not bridge.get("direct_auth_ready"))
    label = "外部 Symedia 授权网关" if using_relay else "Symedia 直连桥接"
    details = [f"mode={'relay' if using_relay else 'direct'}"]

    if using_relay:
        status_resp = _app()._hdhive_symedia_bridge_relay_client_request(
            bridge.get("relay_base_url") or "",
            bridge.get("relay_token") or "",
            "GET",
            "/status",
            timeout=15,
        )
        if not (isinstance(status_resp, dict) and status_resp.get("success") is True):
            msg = _symedia_bridge_response_message(status_resp, "授权网关状态检测失败")
            code = str((status_resp or {}).get("code") or (status_resp or {}).get("status") or "SYMEDIA_RELAY_STATUS_FAILED")
            return {
                "success": False,
                "status": "invalid",
                "code": code,
                "message": f"{label}不可用：{msg}",
                "details": details,
            }
        details.append("relay_status:ok")
        capabilities = status_resp.get("capabilities") if isinstance(status_resp.get("capabilities"), list) else []
        if capabilities:
            details.append("scope=" + ",".join([str(item) for item in capabilities if item]))
    else:
        token, login_error = _symedia_bridge_login(cfg, force=True, timeout=15)
        if not token:
            return {
                "success": False,
                "status": "invalid",
                "code": "SYMEDIA_LOGIN_FAILED",
                "message": f"{label}不可用：{login_error or '登录失败'}",
                "details": details,
            }
        details.append("symedia_login:ok")

    base_url = str((cfg or {}).get("hdhive_base_url") or "https://re0.me").strip().rstrip("/") or "https://re0.me"
    query_resp = _app()._symedia_bridge_search_resources(
        cfg,
        "movie",
        "550",
        title="搏击俱乐部",
        year="1999",
        max_results=1,
        base_url=base_url,
    )
    if isinstance(query_resp, dict) and query_resp.get("success") is True:
        items = query_resp.get("data") if isinstance(query_resp.get("data"), list) else []
        details.append(f"query:ok items={len(items)}")
        if bridge.get("storage"):
            details.append(f"storage={bridge.get('storage')}")
        return {
            "success": True,
            "status": "ok",
            "provider": "symedia_bridge",
            "message": f"{label}可用，已成功调用桥接查询接口；可用于 API 查询/后续解析解锁",
            "details": details,
        }

    msg = _symedia_bridge_response_message(query_resp, "桥接查询接口调用失败")
    code = str((query_resp or {}).get("code") or (query_resp or {}).get("status") or "SYMEDIA_QUERY_FAILED")
    return {
        "success": False,
        "status": "invalid",
        "code": code,
        "message": f"{label}不可用：{msg}",
        "details": details,
    }


def _symedia_bridge_normalize_api_path(raw_path: str) -> str:
    text = str(raw_path or "").strip()
    if not text:
        return ""
    if text.startswith(("http://", "https://")):
        try:
            text = urlsplit(text).path or ""
        except Exception:
            text = ""
    if text.startswith("/api/v1/"):
        text = text[len("/api/v1"):]
    elif text == "/api/v1":
        text = ""
    return "/" + text.lstrip("/") if text else ""


def _symedia_bridge_share_resolve_paths(bridge: dict) -> list:
    configured = _symedia_bridge_normalize_api_path((bridge or {}).get("share_resolve_path") or "")
    paths = [
        configured,
        "/discover/hdhive/share/resolve",
        "/discover/share/resolve",
        "/plugin/hdhive/share/resolve",
        "/plugin/hdhive/resolve",
    ]
    result = []
    for path in paths:
        if path and path not in result:
            result.append(path)
    return result


def _symedia_bridge_extract_115_share_url(node) -> str:
    preferred_keys = (
        "full_url",
        "share_url",
        "shareUrl",
        "share_link",
        "shareLink",
        "cloud_link",
        "cloudLink",
        "base_link",
        "baseLink",
        "url",
        "link",
    )
    found = []

    def _maybe_add(value):
        text = str(value or "").strip()
        if text and _app()._is_115_url(text) and text not in found:
            found.append(text)

    def _walk(value):
        if len(found) >= 5:
            return
        if isinstance(value, dict):
            for key in preferred_keys:
                if key in value:
                    _maybe_add(value.get(key))
            for child in value.values():
                _walk(child)
                if found:
                    return
        elif isinstance(value, (list, tuple, set)):
            for child in value:
                _walk(child)
                if found:
                    return
        elif isinstance(value, str):
            _maybe_add(value)

    _walk(node)
    return found[0] if found else ""


def _symedia_bridge_response_message(resp: dict, fallback: str = "") -> str:
    if not isinstance(resp, dict):
        return fallback
    for key in ("message", "detail", "error", "description"):
        value = resp.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    data = resp.get("data")
    if isinstance(data, dict):
        for key in ("message", "detail", "error", "description"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return fallback


def _symedia_bridge_payload_title(payload: dict) -> str:
    if not isinstance(payload, dict):
        return ""
    title = _app()._transfer_log_pick_title(
        payload.get("title"),
        payload.get("request_title"),
        payload.get("movie_title"),
        payload.get("media_title"),
        payload.get("name"),
        payload.get("content"),
        payload.get("query"),
    )
    return _app()._relay_bridge_compact_title_text(title) if _app()._relay_bridge_is_title_value(title) else ""


def _symedia_bridge_add_title_fields(body: dict, payload: dict) -> None:
    if not isinstance(body, dict):
        return
    title = _symedia_bridge_payload_title(payload)
    if not title:
        return
    body.setdefault("title", title)
    body.setdefault("request_title", title)
    body.setdefault("content", title)


def _symedia_bridge_resolve_115_share_url(real_url: str, payload: dict, *, return_points: bool = False):
    def _ret(ok: bool, note: str, points: Optional[int] = None):
        return (ok, note, points) if return_points else (ok, note)

    bridge = _symedia_bridge_client_config(payload)
    if not bridge.get("auth_ready"):
        return _ret(False, "symedia_share_resolve_not_configured")
    target_url = str(real_url or "").strip()
    if _app()._is_115_url(target_url):
        return _ret(True, target_url)
    if not _is_hdhive_resource_url(target_url):
        return _ret(False, "not_hdhive_resource_url")
    storage = _symedia_bridge_storage_from_url(target_url) or bridge.get("storage") or ""
    if storage != "115":
        return _ret(False, "not_115_url")

    slug = _app()._normalize_hdhive_test_slug(target_url)
    body = {
        "url": target_url,
        "resource_url": target_url,
        "share_url": target_url,
        "source_type": "hdhive",
        "cloud_type": bridge.get("cloud_type") or "channel_115",
        "target": "hdhive",
    }
    if slug:
        body["slug"] = slug
    _symedia_bridge_add_title_fields(body, payload)
    # 积分封顶透传：payload 里带 max_score 就发给 Symedia 由补丁预检拦截；
    # allow_uncapped 用于自助解析豁免中转服务端封顶。
    _max_score = _app()._normalize_hdhive_auto_unlock_max_points(payload.get("max_score", 0))
    if _max_score > 0:
        body["max_score"] = _max_score
    if payload.get("allow_uncapped"):
        body["allow_uncapped"] = True

    tried = []
    last_message = ""
    resolve_timeout = 55 if bridge.get("relay_ready") and not bridge.get("direct_auth_ready") else 35
    for path in _symedia_bridge_share_resolve_paths(bridge):
        tried.append(path)
        resp = _app()._symedia_bridge_request(
            bridge,
            "POST",
            path,
            json_body=body,
            timeout=resolve_timeout,
        )
        if not isinstance(resp, dict):
            last_message = "响应不是 JSON"
            break
        status_value = str(resp.get("status") or resp.get("status_code") or resp.get("code") or "").strip()
        if status_value in ("404", "405"):
            continue
        data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
        resolved_url = _app()._build_hdhive_full_url(data) or _symedia_bridge_extract_115_share_url(resp)
        if resolved_url:
            return _ret(True, resolved_url, _app()._hdhive_open_api_extract_unlock_points(resp))
        last_message = _symedia_bridge_response_message(resp, status_value or "未返回 115 分享链接")
        break

    if last_message:
        return _ret(False, f"symedia_share_resolve_failed:{last_message}")
    suffix = f" 已尝试: {', '.join(tried)}" if tried else ""
    return _ret(False, f"symedia_share_resolve_unavailable:Symedia 未提供 115 分享链接解析接口，无法完成 115 分享链接解析。{suffix}".strip())


def _unpack_symedia_bridge_resolve_result(result) -> tuple[bool, str, Optional[int]]:
    if isinstance(result, (list, tuple)):
        ok = bool(result[0]) if len(result) >= 1 else False
        note = str(result[1] if len(result) >= 2 else "")
        points = result[2] if len(result) >= 3 else None
        return ok, note, _app()._coerce_hdhive_unlock_points(points)
    return False, "", None


def _symedia_bridge_resolve_115_share_response(real_url: str, payload: dict) -> dict:
    clean_slug = _app()._normalize_hdhive_test_slug(real_url)

    def _resolve() -> dict:
        ok, note, unlock_points = _unpack_symedia_bridge_resolve_result(
            _app()._symedia_bridge_resolve_115_share_url(real_url, payload, return_points=True)
        )
        if ok:
            data = {
                "full_url": note,
                "url": note,
                "slug": clean_slug,
            }
            if unlock_points is not None:
                data["unlock_points"] = unlock_points
            return {
                "success": True,
                "message": "Symedia 桥接解析成功",
                "data": data,
            }
        code = "SYMEDIA_SHARE_RESOLVE_FAILED"
        if str(note or "").startswith("symedia_share_resolve_unavailable:"):
            code = "SYMEDIA_SHARE_RESOLVE_UNAVAILABLE"
        elif str(note or "") == "not_115_url":
            code = "NOT_115_URL"
        elif str(note or "") == "symedia_share_resolve_not_configured":
            code = "SYMEDIA_BRIDGE_NOT_CONFIGURED"
        return {
            "success": False,
            "code": code,
            "message": str(note or "Symedia 桥接解析失败").strip(),
        }

    if clean_slug and _is_hdhive_resource_url(real_url):
        base_url = str((payload or {}).get("hdhive_base_url") or "https://re0.me").strip() or "https://re0.me"
        return _app()._hdhive_unlock_response_once(base_url, clean_slug, _resolve)
    return _resolve()


def _hdhive_resolve_115_via_configured_open_api(
    config_obj: dict,
    target_url: str = "",
    *,
    slug: str = "",
    local_rate_limit_per_minute: Optional[int] = None,
) -> dict:
    cfg = config_obj if isinstance(config_obj, dict) else {}
    clean_slug = _app()._normalize_hdhive_test_slug(slug or target_url)
    base_url = str((cfg or {}).get("hdhive_base_url") or "https://re0.me").strip() or "https://re0.me"
    if not clean_slug:
        return {"success": False, "code": "400", "message": "HDHive OpenAPI 解析参数无效，缺少资源 slug", "local_validation": True}

    relay = _hdhive_open_api_relay_client_config(cfg)
    open_api_key = str((cfg or {}).get("hdhive_open_api_key") or "").strip()
    access_token, refresh_token = _get_hdhive_open_api_tokens(cfg)
    try:
        if relay.get("ready"):
            resp = _app()._hdhive_open_api_relay_unlock(
                relay.get("base_url") or "",
                relay.get("token") or "",
                clean_slug,
            )
            source_label = "HDHive OpenAPI 中转"
        elif open_api_key and (access_token or refresh_token):
            resp = _app()._hdhive_open_api_unlock(
                base_url,
                open_api_key,
                clean_slug,
                local_rate_limit_per_minute=local_rate_limit_per_minute,
                access_token=access_token,
                refresh_token=refresh_token,
            )
            source_label = "HDHive OpenAPI OAuth"
        else:
            return {"success": False, "code": "OPENAPI_NOT_CONFIGURED", "message": "未配置 HDHive OpenAPI 中转或 OAuth Token"}
    except Exception as e:
        return {"success": False, "code": "NETWORK_ERROR", "message": f"HDHive OpenAPI 解锁异常: {type(e).__name__}: {e}"}

    if isinstance(resp, dict) and resp.get("success") is True:
        data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
        full_url = _app()._build_hdhive_full_url(data) or _symedia_bridge_extract_115_share_url(resp)
        if full_url and _app()._is_115_url(full_url):
            result_data = dict(data)
            result_data["full_url"] = full_url
            result_data["url"] = full_url
            result_data["slug"] = str(result_data.get("slug") or clean_slug).strip()
            return {"success": True, "message": f"{source_label} 解锁成功", "data": result_data}
        if full_url:
            return {"success": False, "code": "NOT_115_URL", "message": f"{source_label} 返回的链接不是 115"}
        return {"success": False, "code": "OPENAPI_NO_LINK", "message": f"{source_label} 已解锁但未返回可转存链接"}

    resp = resp if isinstance(resp, dict) else {"success": False, "message": "HDHive OpenAPI 响应异常"}
    result = dict(resp)
    if not str(result.get("message") or "").strip():
        result["message"] = "HDHive OpenAPI 解锁失败"
    return result


def _hdhive_transfer_note_allows_resolution_retry(note: str) -> bool:
    text = str(note or "").strip()
    if not text:
        return False
    if text == "not_115_url":
        return True
    retry_prefixes = (
        "symedia_share_resolve_unavailable:",
        "symedia_share_resolve_failed:",
    )
    return any(text.startswith(prefix) for prefix in retry_prefixes)


def _symedia_bridge_transfer_url(real_url: str, payload: dict, *, return_link: bool = False):
    def _ret(ok: bool, note: str, link: str = ""):
        return (ok, note, link) if return_link else (ok, note)

    bridge = _symedia_bridge_client_config(payload)
    if not bridge.get("enabled"):
        return _ret(False, "symedia_not_configured")
    if not bridge.get("auth_ready"):
        return _ret(False, "symedia_missing_config")
    target_url = str(real_url or "").strip()
    if not _is_hdhive_resource_url(target_url):
        return _ret(False, "not_hdhive_resource_url")
    storage = _symedia_bridge_storage_from_url(target_url) or bridge.get("storage") or ""
    if storage != "115":
        return _ret(False, "not_115_url")

    if bridge.get("transfer_mode") == "local_115":
        if not _app()._get_115_cookie(payload) or not _app()._get_115_target_cid(payload):
            return _ret(False, "missing_115_config")
        resolved_ok, resolved_note = _app()._symedia_bridge_resolve_115_share_url(target_url, payload)
        if not resolved_ok:
            return _ret(False, resolved_note)
        ok, note = _app()._try_local_115_share_transfer(resolved_note, payload)
        return _ret(ok, note, resolved_note)

    if not bridge.get("parent_id"):
        return _ret(False, "symedia_missing_parent_id")

    transfer_title = _symedia_bridge_payload_title(payload)
    transfer_body = {
        "cloud_type": bridge.get("cloud_type") or "channel_115",
        "parent_id": bridge.get("parent_id") or "",
        "url": target_url,
    }
    if transfer_title:
        transfer_body["title"] = transfer_title
        transfer_body["request_title"] = transfer_title

    resp = _app()._symedia_bridge_request(
        bridge,
        "POST",
        "/telegramsearch/transfer",
        json_body=transfer_body,
        timeout=35,
    )
    if not isinstance(resp, dict):
        return _ret(False, "symedia_transfer_invalid_response", target_url)
    success_value = resp.get("success")
    code_value = str(resp.get("code") if resp.get("code") is not None else "").strip().lower()
    status_value = str(resp.get("status") or "").strip().lower()
    if success_value is True or code_value in ("0", "ok", "success") or status_value in ("success", "ok"):
        return _ret(True, "transfer_ok", target_url)
    msg = str(resp.get("message") or resp.get("detail") or resp.get("error") or "").strip()
    if not msg and isinstance(resp.get("data"), dict):
        msg = str(resp.get("data", {}).get("message") or resp.get("data", {}).get("detail") or "").strip()
    return _ret(False, f"symedia_transfer_failed:{msg or code_value or status_value or 'unknown'}", target_url)


def _hdhive_open_api_relay_extract_token() -> str:
    auth_header = str(request.headers.get("Authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    header_token = str(request.headers.get("X-Relay-Token") or "").strip()
    if header_token:
        return header_token
    return str(request.args.get("token") or "").strip()


def _hdhive_open_api_relay_find_client(token: str, *, update_last_used: bool = True) -> tuple[str, Optional[dict]]:
    token_text = str(token or "").strip()
    if not token_text:
        return "", None
    token_hash = _hdhive_open_api_relay_token_hash(token_text)
    with _app()._HDHIVE_OPEN_API_RELAY_LOCK:
        data = _load_hdhive_open_api_relay_state()
        found = None
        for client in data.get("clients") or []:
            stored_hash = str(client.get("token_hash") or "").strip()
            if stored_hash and secrets.compare_digest(stored_hash, token_hash) and not bool(client.get("revoked")):
                found = copy.deepcopy(client)
                if update_last_used:
                    client["last_used_at"] = _hdhive_open_api_relay_time_label()
                    _save_hdhive_open_api_relay_state(data)
                break
    return token_hash, found


def _hdhive_open_api_relay_update_client_tokens(token_hash: str, access_token: str, refresh_token: str) -> None:
    token_hash = str(token_hash or "").strip()
    if not token_hash or (not access_token and not refresh_token):
        return
    with _app()._HDHIVE_OPEN_API_RELAY_LOCK:
        data = _load_hdhive_open_api_relay_state()
        changed = False
        for client in data.get("clients") or []:
            if str(client.get("token_hash") or "").strip() != token_hash:
                continue
            if access_token:
                client["access_token"] = str(access_token or "").strip()
                changed = True
            if refresh_token:
                client["refresh_token"] = str(refresh_token or "").strip()
                changed = True
            if changed:
                client["last_refresh_at"] = _hdhive_open_api_relay_time_label()
            break
        if changed:
            _save_hdhive_open_api_relay_state(data)
            _clear_hdhive_open_api_relay_status_cache(token_hash)


def _hdhive_open_api_relay_mark_client_revoked(token_hash: str) -> bool:
    token_hash = str(token_hash or "").strip()
    if not token_hash:
        return False
    with _app()._HDHIVE_OPEN_API_RELAY_LOCK:
        data = _load_hdhive_open_api_relay_state()
        changed = False
        for client in data.get("clients") or []:
            if str(client.get("token_hash") or "").strip() != token_hash:
                continue
            client["revoked"] = True
            changed = True
            break
        if changed:
            _save_hdhive_open_api_relay_state(data)
            _clear_hdhive_open_api_relay_status_cache(token_hash)
        return changed


def _hdhive_open_api_relay_has_scope(client: dict, required_scope: str) -> bool:
    required = str(required_scope or "").strip().lower()
    if not required:
        return True
    scopes = set(re.split(r"[\s,;，；]+", str((client or {}).get("scope") or "")))
    return required in scopes


def _hdhive_open_api_relay_status_code(resp: dict) -> int:
    if not isinstance(resp, dict):
        return 502
    try:
        status = int(resp.get("status") or 0)
    except Exception:
        status = 0
    if 400 <= status <= 599:
        return status
    code = str(resp.get("code") or "").upper()
    if code in ("401", "MISSING_API_KEY", "INVALID_API_KEY", "OPENAPI_REAUTH_REQUIRED", "OPENAPI_REFRESH_REQUIRED"):
        return 401
    if code in ("403", "INSUFFICIENT_SCOPE", "OPENAPI_SCOPE_REQUIRED"):
        return 403
    if code in ("400", "OPENAPI_RELAY_CONFIG_ERROR", "OPENAPI_RELAY_OAUTH_ERROR"):
        return 400
    if code in ("404",):
        return 404
    if code in ("429",) or code in _app()._HDHIVE_OPEN_API_RATE_LIMIT_CODES:
        return 429
    return 200 if resp.get("success") is True else 502


def _normalize_hdhive_open_api_relay_base_url(raw_base_url: str) -> str:
    return _app()._hdhive_openapi.normalize_hdhive_open_api_relay_base_url(raw_base_url)


def _hdhive_open_api_relay_client_request(
    relay_base_url: str,
    relay_token: str,
    method: str,
    path: str,
    *,
    json_body: Optional[dict] = None,
    timeout: int = 20,
) -> dict:
    base = _normalize_hdhive_open_api_relay_base_url(relay_base_url)
    token = str(relay_token or "").strip()
    route_path = "/" + str(path or "").lstrip("/")
    method_upper = str(method or "GET").upper()
    start_ts = time.time()
    if not base or not token:
        result = {"success": False, "code": "OPENAPI_RELAY_NOT_CONFIGURED", "message": "Open API 中转站地址或 Token 缺失"}
        _app()._log_relay_bridge_client_call(
            "openapi",
            method_upper,
            route_path,
            start_ts,
            0,
            success=False,
            relay_base_url=base or relay_base_url,
            relay_token=token,
            message="客户端配置缺失",
            code=result.get("code"),
        )
        return result
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    if method_upper in ("POST", "PATCH"):
        headers["Content-Type"] = "application/json"
    try:
        resp = _app()._requests_request(
            method_upper,
            f"{base}{route_path}",
            headers=headers,
            json=json_body,
            timeout=timeout,
            proxy_scope="service",
        )
    except Exception as e:
        result = {"success": False, "code": "NETWORK_ERROR", "message": f"{type(e).__name__}: {e}"}
        _app()._log_relay_bridge_client_call(
            "openapi",
            method_upper,
            route_path,
            start_ts,
            599,
            success=False,
            relay_base_url=base,
            relay_token=token,
            message="客户端请求异常",
            code=result.get("code"),
            err=result.get("message"),
        )
        return result
    status_code = int(getattr(resp, "status_code", 0) or 0)
    try:
        data = resp.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        if status_code >= 400 and "status" not in data:
            data = dict(data)
            data["status"] = status_code
        log_fields = {"code": data.get("code") or ""}
        lowered_path = route_path.lower()
        if any(marker in lowered_path for marker in ("/unlock", "/check/resource", "/resolve")):
            log_fields.update(_app()._relay_bridge_unlock_log_fields(data, body=json_body or {}))
        _app()._log_relay_bridge_client_call(
            "openapi",
            method_upper,
            route_path,
            start_ts,
            status_code,
            success=data.get("success") is True,
            relay_base_url=base,
            relay_token=token,
            message="客户端调用",
            **log_fields,
        )
        return data
    try:
        raw_text = (resp.text or "").strip()
    except Exception:
        raw_text = ""
    compact_text = re.sub(r"\s+", " ", raw_text)[:240] or "Invalid JSON response"
    result = {"success": False, "code": str(status_code), "message": compact_text}
    _app()._log_relay_bridge_client_call(
        "openapi",
        method_upper,
        route_path,
        start_ts,
        status_code,
        success=False,
        relay_base_url=base,
        relay_token=token,
        message="客户端响应异常",
        code=result.get("code"),
        err=compact_text,
    )
    return result


def _hdhive_open_api_relay_resources(
    relay_base_url: str,
    relay_token: str,
    media_type: str,
    tmdb_id: str,
    *,
    timeout: int = 20,
) -> dict:
    normalized_media_type, normalized_tmdb_id = _normalize_hdhive_open_api_resource_query(media_type, tmdb_id)
    if normalized_media_type not in ("movie", "tv") or not re.fullmatch(r"\d+", normalized_tmdb_id or ""):
        return {
            "success": False,
            "code": "400",
            "message": "Open API 中转资源查询参数无效，已跳过请求",
            "local_validation": True,
        }
    return _app()._hdhive_open_api_relay_client_request(
        relay_base_url,
        relay_token,
        "GET",
        f"/resources/{quote(normalized_media_type, safe='')}/{quote(normalized_tmdb_id, safe='')}",
        timeout=timeout,
    )


def _hdhive_open_api_relay_unlock(
    relay_base_url: str,
    relay_token: str,
    slug: str,
    *,
    timeout: int = 20,
    allow_uncapped: bool = False,
) -> dict:
    clean_slug = _app()._normalize_hdhive_test_slug(slug)
    if not clean_slug:
        return {"success": False, "code": "400", "message": "Open API 中转解锁参数无效，缺少资源 slug", "local_validation": True}
    body = {"slug": clean_slug}
    if allow_uncapped:
        # 自助解析专用：显式声明豁免中转服务端积分封顶（hdhive_open_api_relay_max_score_cap）。
        body["allow_uncapped"] = True
    return _app()._hdhive_unlock_response_once(
        relay_base_url,
        clean_slug,
        lambda: _app()._hdhive_open_api_relay_client_request(
            relay_base_url,
            relay_token,
            "POST",
            "/unlock",
            json_body=body,
            timeout=timeout,
        ),
    )


def _hdhive_open_api_relay_status(
    relay_base_url: str,
    relay_token: str,
    *,
    timeout: int = 20,
) -> dict:
    return _app()._hdhive_open_api_relay_client_request(
        relay_base_url,
        relay_token,
        "GET",
        "/status",
        timeout=timeout,
    )


def _get_hdhive_open_api_relay_stats() -> dict:
    with _app()._HDHIVE_OPEN_API_RELAY_LOCK:
        data = _load_hdhive_open_api_relay_state()
    clients = data.get("clients") if isinstance(data.get("clients"), list) else []
    active_clients = [client for client in clients if not bool(client.get("revoked"))]
    return {
        "pending_count": len(data.get("pending") or {}),
        "client_count": len(active_clients),
        "revoked_count": len(clients) - len(active_clients),
        "recent_clients": copy.deepcopy(active_clients[-5:][::-1]),
    }
