from __future__ import annotations

import re
import threading
import time
from typing import Any, Callable, Optional, Tuple
from urllib.parse import urlsplit


HDHIVE_OPEN_API_META_PATHS = frozenset({
    "/api/open/ping",
    "/api/open/quota",
    "/api/open/usage",
    "/api/open/usage/today",
})

HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS = 10
HDHIVE_OPEN_API_RATE_LIMIT_WINDOW_SECONDS = 60
HDHIVE_OPEN_API_BACKOFF_MAX_SECONDS = 300
HDHIVE_OPEN_API_RATE_LIMIT_CODES = frozenset({"429", "RATE_LIMITED", "TOO_MANY_REQUESTS", "OPENAPI_RATE_LIMITED"})

_DEFAULT_RATE_LIMIT_CACHE: dict[tuple[str, str], list[float]] = {}
_DEFAULT_RATE_LIMIT_LOCK = threading.Lock()
_DEFAULT_BACKOFF_CACHE: dict[tuple[str, str], float] = {}
_DEFAULT_BACKOFF_LOCK = threading.Lock()


def coerce_hdhive_unlock_points(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, int):
            return abs(value)
        if isinstance(value, float):
            return abs(int(value))
    except Exception:
        pass
    text = str(value).strip()
    if not text:
        return None
    try:
        return abs(int(text))
    except Exception:
        pass
    try:
        return abs(int(float(text)))
    except Exception:
        pass
    m = re.search(r"(\d+)\s*积分", text)
    if not m:
        m = re.search(r"(\d+)", text)
    if not m:
        return None
    try:
        return int(m.group(1))
    except Exception:
        return None


def hdhive_open_api_extract_unlock_points(data: Any) -> Optional[int]:
    point_keys = {
        "unlock_points",
        "unlockpoints",
        "unlock_point",
        "unlockpoint",
        "points",
        "point",
        "score",
        "cost",
        "need_points",
        "needpoints",
        "points_cost",
        "pointscost",
        "point_cost",
        "pointcost",
        "deducted_points",
        "deductedpoints",
        "consumed_points",
        "consumedpoints",
        "spent_points",
        "spentpoints",
        "credits_used",
        "creditsused",
        "credit_cost",
        "creditcost",
        "jifen",
    }
    text_keys = {"message", "description", "__error", "detail", "error"}

    def _extract(value: Any, depth: int = 0) -> Optional[int]:
        if depth > 8:
            return None
        if isinstance(value, dict):
            for key, item in value.items():
                key_text = str(key or "").strip()
                key_norm = re.sub(r"[^a-z0-9_]+", "", key_text.lower())
                if key_norm in point_keys or re.search(
                    r"(unlock.*points?|points?|积分|score|cost|credits?|jifen|deduct|consume|spent|扣除|消耗|花费)",
                    key_text,
                    flags=re.I,
                ):
                    parsed = coerce_hdhive_unlock_points(item)
                    if parsed is not None:
                        return parsed
            for key in text_keys:
                if key not in value:
                    continue
                text_value = str(value.get(key) or "")
                if not re.search(r"(积分|points?|point|score|cost|credits?|jifen|扣除|消耗|花费)", text_value, flags=re.I):
                    continue
                parsed = coerce_hdhive_unlock_points(text_value)
                if parsed is not None:
                    return parsed
            for item in value.values():
                if isinstance(item, (dict, list, tuple)):
                    parsed = _extract(item, depth + 1)
                    if parsed is not None:
                        return parsed
        elif isinstance(value, (list, tuple)):
            for item in value:
                parsed = _extract(item, depth + 1)
                if parsed is not None:
                    return parsed
        return None

    return _extract(data)


def normalize_hdhive_auto_unlock_max_points(raw: Any, default: int = 0) -> int:
    try:
        value = int(raw if raw not in (None, "") else default)
    except Exception:
        value = int(default or 0)
    return max(0, min(value, 100000))


def is_hdhive_host(
    host: str,
    *,
    canonical_domain: str = "re0.me",
    legacy_domain: str = "hdhive.com",
) -> bool:
    normalized = str(host or "").lower().rstrip(".")
    if ":" in normalized and not normalized.startswith("["):
        normalized = normalized.split(":", 1)[0]
    return bool(
        normalized == canonical_domain
        or normalized.endswith(f".{canonical_domain}")
        or normalized == legacy_domain
        or normalized.endswith(f".{legacy_domain}")
        or re.search(r"(?:^|\.)hdhive\.[a-z]{2,}$", normalized)
    )


def is_generic_hdhive_title(value: Any) -> bool:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return False
    lowered = text.lower().strip(" -_|")
    if lowered in {
        "hdhive",
        "hd hive",
        "hdhive.com",
        "www.hdhive.com",
        "re0",
        "re0.me",
        "www.re0.me",
        "影巢",
    }:
        return True
    if "attention required" in lowered and "cloudflare" in lowered:
        return True
    if lowered in {"just a moment", "just a moment...", "please wait", "cloudflare"}:
        return True
    return False


def build_hdhive_full_url(data: dict) -> str:
    if not isinstance(data, dict):
        return ""
    access_code = data.get("access_code") or data.get("accessCode")

    def _normalize(value: Any) -> str:
        text = str(value or "").strip()
        lowered = text.lower()
        if lowered.startswith(("ed2k://", "magnet:?")):
            return text
        if not lowered.startswith(("http://", "https://")):
            return ""
        if isinstance(access_code, str) and access_code and access_code not in text:
            sep = "&" if "?" in text else "?"
            return f"{text}{sep}password={access_code}"
        return text

    for key in ("full_url", "share_url", "shareUrl", "base_link", "baseLink", "url", "link"):
        resolved = _normalize(data.get(key))
        if resolved:
            return resolved

    resource_url = str(data.get("resource_url") or "").strip()
    if resource_url.startswith(("http://", "https://")):
        return resource_url
    return ""


def normalize_hdhive_open_api_relay_base_url(raw_base_url: str) -> str:
    base = str(raw_base_url or "").strip().rstrip("/")
    if not base:
        return ""
    suffix = "/api/hdhive/relay"
    if base.endswith(suffix):
        return base
    return base + suffix


def normalize_hdhive_symedia_bridge_relay_base_url(raw_base_url: str) -> str:
    base = str(raw_base_url or "").strip().rstrip("/")
    if not base:
        return ""
    suffix = "/api/hdhive/symedia-relay"
    if base.endswith(suffix):
        return base
    return base + suffix


def hdhive_open_api_backoff_key(url: str, api_key: str) -> Tuple[str, str]:
    token = str(api_key or "").strip()
    base = str(url or "").strip().lower()
    if "/api/open" in base:
        base = base.split("/api/open", 1)[0]
    return base, token


def reserve_hdhive_open_api_slot(
    url: str,
    api_key: str,
    *,
    now_ts: Optional[float] = None,
    window_seconds: int = HDHIVE_OPEN_API_RATE_LIMIT_WINDOW_SECONDS,
    max_requests: int = HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS,
    cache: Optional[dict] = None,
    lock: Optional[threading.Lock] = None,
) -> float:
    token = str(api_key or "").strip()
    if not token:
        return 0.0
    base = str(url or "").strip().lower()
    if "/api/open" in base:
        base = base.split("/api/open", 1)[0]
    key = (base, token)
    now = float(now_ts) if now_ts is not None else time.monotonic()
    window = max(1, int(window_seconds or 60))
    cap = max(1, int(max_requests or 3))
    cutoff = now - window
    target_cache = cache if cache is not None else _DEFAULT_RATE_LIMIT_CACHE
    target_lock = lock if lock is not None else _DEFAULT_RATE_LIMIT_LOCK

    with target_lock:
        history = target_cache.get(key, [])
        history = [ts for ts in history if ts >= cutoff]
        if len(history) < cap:
            history.append(now)
            target_cache[key] = history
            return 0.0
        oldest = min(history) if history else now
        target_cache[key] = history
        return max(0.0, window - (now - oldest))


def wait_for_hdhive_open_api_slot(
    url: str,
    api_key: str,
    *,
    max_requests: int = HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS,
    window_seconds: int = HDHIVE_OPEN_API_RATE_LIMIT_WINDOW_SECONDS,
    cache: Optional[dict] = None,
    lock: Optional[threading.Lock] = None,
) -> None:
    while True:
        wait_seconds = reserve_hdhive_open_api_slot(
            url,
            api_key,
            window_seconds=window_seconds,
            max_requests=max_requests,
            cache=cache,
            lock=lock,
        )
        if wait_seconds <= 0:
            return
        time.sleep(min(60.0, wait_seconds + 0.05))


def get_hdhive_open_api_backoff_seconds(
    url: str,
    api_key: str,
    *,
    now_ts: Optional[float] = None,
    cache: Optional[dict] = None,
    lock: Optional[threading.Lock] = None,
) -> int:
    key = hdhive_open_api_backoff_key(url, api_key)
    if not key[1]:
        return 0
    now = float(now_ts) if now_ts is not None else time.time()
    target_cache = cache if cache is not None else _DEFAULT_BACKOFF_CACHE
    target_lock = lock if lock is not None else _DEFAULT_BACKOFF_LOCK
    with target_lock:
        until_ts = float(target_cache.get(key) or 0)
        if until_ts <= now:
            target_cache.pop(key, None)
            return 0
        return int(max(1, round(until_ts - now)))


def set_hdhive_open_api_backoff(
    url: str,
    api_key: str,
    seconds: int,
    *,
    max_seconds: int = HDHIVE_OPEN_API_BACKOFF_MAX_SECONDS,
    cache: Optional[dict] = None,
    lock: Optional[threading.Lock] = None,
) -> None:
    key = hdhive_open_api_backoff_key(url, api_key)
    if not key[1]:
        return
    wait_seconds = max(1, min(int(seconds or 0), max_seconds))
    target_cache = cache if cache is not None else _DEFAULT_BACKOFF_CACHE
    target_lock = lock if lock is not None else _DEFAULT_BACKOFF_LOCK
    with target_lock:
        current_until = float(target_cache.get(key) or 0)
        new_until = max(current_until, time.time() + wait_seconds)
        target_cache[key] = new_until


def parse_retry_after_seconds(value: Any, default_seconds: int = 20) -> int:
    text = str(value or "").strip()
    if not text:
        return int(default_seconds)
    try:
        retry_after = int(float(text))
    except Exception:
        retry_after = int(default_seconds)
    return max(1, min(retry_after, 300))


def hdhive_open_api_base_from_url(url: str, *, default_base: str = "https://re0.me") -> str:
    try:
        parsed = urlsplit(str(url or "").strip())
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    except Exception:
        pass
    return default_base


def extract_hdhive_open_api_token_pair(resp: dict, old_refresh_token: str = "") -> Tuple[str, str]:
    data = resp.get("data") if isinstance(resp, dict) else None
    if not isinstance(data, dict):
        data = resp if isinstance(resp, dict) else {}
    access_token = str(data.get("access_token") or data.get("accessToken") or "").strip()
    refresh_token = str(data.get("refresh_token") or data.get("refreshToken") or old_refresh_token or "").strip()
    return access_token, refresh_token


def hdhive_open_api_requires_user_token(url: str) -> bool:
    try:
        path = urlsplit(str(url or "").strip()).path.rstrip("/")
    except Exception:
        path = ""
    if not path:
        return True
    return path not in HDHIVE_OPEN_API_META_PATHS


def hdhive_open_api_missing_secret_response() -> dict:
    return {
        "success": False,
        "code": "MISSING_API_KEY",
        "status": 401,
        "message": "Open API 应用 Secret 为空",
    }


def hdhive_open_api_user_required_response() -> dict:
    return {
        "success": False,
        "code": "OPENAPI_USER_REQUIRED",
        "status": 401,
        "message": "Open API 非 meta 接口需要用户 OAuth 授权 Token，请先完成授权。",
    }


def hdhive_open_api_refresh_access_token(
    base_url: str,
    api_key: str,
    refresh_token: str,
    *,
    timeout: int = 20,
    request_fn: Callable[..., Any],
) -> dict:
    base = str(base_url or "").strip().rstrip("/")
    token = str(refresh_token or "").strip()
    if not base:
        return {"success": False, "code": "OPENAPI_REAUTH_REQUIRED", "message": "Open API base_url 为空"}
    if not api_key:
        return {"success": False, "code": "OPENAPI_REAUTH_REQUIRED", "message": "Open API 应用 Secret 为空"}
    if not token:
        return {"success": False, "code": "OPENAPI_REAUTH_REQUIRED", "message": "Open API Refresh Token 为空"}
    headers = {
        "X-API-Key": api_key,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    try:
        resp = request_fn(
            "POST",
            f"{base}/api/public/openapi/oauth/refresh",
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
    try:
        raw_text = (resp.text or "").strip()
    except Exception:
        raw_text = ""
    compact_text = re.sub(r"\s+", " ", raw_text)[:240] or "Invalid JSON response"
    return {"success": False, "code": str(status_code), "message": compact_text}


def hdhive_open_api_request(
    method: str,
    url: str,
    api_key: str,
    json_body: Optional[dict] = None,
    timeout: int = 20,
    *,
    access_token: Optional[str] = None,
    refresh_token: Optional[str] = None,
    token_updater: Optional[Callable[[str, str], None]] = None,
    get_tokens_fn: Callable[[], Tuple[str, str]],
    persist_tokens_fn: Callable[[str, str], None],
    refresh_fn: Optional[Callable[..., dict]] = None,
    request_fn: Callable[..., Any],
    max_requests: int = HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS,
    window_seconds: int = HDHIVE_OPEN_API_RATE_LIMIT_WINDOW_SECONDS,
    rate_limit_cache: Optional[dict] = None,
    rate_limit_lock: Optional[threading.Lock] = None,
    backoff_cache: Optional[dict] = None,
    backoff_lock: Optional[threading.Lock] = None,
    backoff_max_seconds: int = HDHIVE_OPEN_API_BACKOFF_MAX_SECONDS,
    rate_limit_codes: Any = HDHIVE_OPEN_API_RATE_LIMIT_CODES,
    default_base_url: str = "https://re0.me",
) -> dict:
    if access_token is None or refresh_token is None:
        configured_access_token, configured_refresh_token = get_tokens_fn()
        if access_token is None:
            access_token = configured_access_token
        if refresh_token is None:
            refresh_token = configured_refresh_token
    api_key = str(api_key or "").strip()
    access_token = str(access_token or "").strip()
    refresh_token = str(refresh_token or "").strip()
    if not api_key:
        return hdhive_open_api_missing_secret_response()

    do_refresh = refresh_fn or (
        lambda b, k, rt, timeout=20: hdhive_open_api_refresh_access_token(
            b, k, rt, timeout=timeout, request_fn=request_fn
        )
    )
    requires_user_token = hdhive_open_api_requires_user_token(url)
    refreshed_once = False
    if requires_user_token and not access_token:
        if not refresh_token:
            return hdhive_open_api_user_required_response()
        refresh_resp = do_refresh(
            hdhive_open_api_base_from_url(url, default_base=default_base_url),
            api_key,
            refresh_token,
            timeout=timeout,
        )
        if isinstance(refresh_resp, dict) and refresh_resp.get("success") is True:
            new_access_token, new_refresh_token = extract_hdhive_open_api_token_pair(refresh_resp, refresh_token)
            if new_access_token:
                access_token = new_access_token
                refresh_token = new_refresh_token or refresh_token
                refreshed_once = True
                updater = token_updater or persist_tokens_fn
                try:
                    updater(access_token, refresh_token)
                except Exception:
                    pass
        if not access_token:
            return refresh_resp if isinstance(refresh_resp, dict) else hdhive_open_api_user_required_response()

    headers = {
        "X-API-Key": api_key,
        "Accept": "application/json",
    }
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    if method.upper() in ("POST", "PATCH"):
        headers["Content-Type"] = "application/json"

    backoff_seconds = get_hdhive_open_api_backoff_seconds(
        url,
        api_key,
        cache=backoff_cache,
        lock=backoff_lock,
    )
    if backoff_seconds > 0:
        return {"success": False, "code": "429", "message": f"Open API 冷却中，请 {backoff_seconds} 秒后重试"}

    max_attempts = 3 if refresh_token else 2
    for attempt in range(max_attempts):
        wait_for_hdhive_open_api_slot(
            url,
            api_key,
            max_requests=max_requests,
            window_seconds=window_seconds,
            cache=rate_limit_cache,
            lock=rate_limit_lock,
        )
        try:
            resp = request_fn(method, url, headers=dict(headers), json=json_body, timeout=timeout, proxy_scope="service")
        except Exception as e:
            return {"success": False, "code": "NETWORK_ERROR", "message": f"{type(e).__name__}: {e}"}

        status_code = int(getattr(resp, "status_code", 0) or 0)
        if status_code == 429:
            try:
                rate_data = resp.json()
            except Exception:
                rate_data = None
            retry_after = parse_retry_after_seconds(
                ((rate_data or {}).get("retry_after_seconds") if isinstance(rate_data, dict) else None)
                or (getattr(resp, "headers", {}) or {}).get("Retry-After"),
                default_seconds=20,
            )
            set_hdhive_open_api_backoff(
                url,
                api_key,
                retry_after,
                max_seconds=backoff_max_seconds,
                cache=backoff_cache,
                lock=backoff_lock,
            )
            if attempt < (max_attempts - 1):
                time.sleep(retry_after)
                continue
            return {"success": False, "code": "429", "message": f"Open API 请求过于频繁，请 {retry_after} 秒后重试"}

        try:
            data = resp.json()
        except Exception:
            data = None
        if isinstance(data, dict):
            if status_code >= 400 and "status" not in data:
                data = dict(data)
                data["status"] = status_code
            code = str(data.get("code") or "").strip()
            try:
                data_status = int(data.get("status") or 0)
            except Exception:
                data_status = 0
            if code == "429" or code in rate_limit_codes or data_status == 429:
                retry_after = parse_retry_after_seconds(
                    data.get("retry_after_seconds") or (getattr(resp, "headers", {}) or {}).get("Retry-After"),
                    default_seconds=20,
                )
                set_hdhive_open_api_backoff(
                    url,
                    api_key,
                    retry_after,
                    max_seconds=backoff_max_seconds,
                    cache=backoff_cache,
                    lock=backoff_lock,
                )
                if attempt < (max_attempts - 1):
                    time.sleep(retry_after)
                    continue
                return {"success": False, "code": code or "429", "status": 429, "message": f"Open API 请求过于频繁，请 {retry_after} 秒后重试"}
            if code == "OPENAPI_REFRESH_REQUIRED" and refresh_token and not refreshed_once:
                refreshed_once = True
                refresh_resp = do_refresh(
                    hdhive_open_api_base_from_url(url, default_base=default_base_url),
                    api_key,
                    refresh_token,
                    timeout=timeout,
                )
                if isinstance(refresh_resp, dict) and refresh_resp.get("success") is True:
                    new_access_token, new_refresh_token = extract_hdhive_open_api_token_pair(refresh_resp, refresh_token)
                    if new_access_token:
                        access_token = new_access_token
                        refresh_token = new_refresh_token or refresh_token
                        headers["Authorization"] = f"Bearer {access_token}"
                        updater = token_updater or persist_tokens_fn
                        try:
                            updater(access_token, refresh_token)
                        except Exception:
                            pass
                        continue
                return refresh_resp if isinstance(refresh_resp, dict) else data
            return data

        try:
            raw_text = (resp.text or "").strip()
        except Exception:
            raw_text = ""
        compact_text = re.sub(r"\s+", " ", raw_text)[:240]
        if "Attention Required!" in compact_text and "Cloudflare" in compact_text:
            compact_text = "Cloudflare challenge blocked request"
        if not compact_text:
            compact_text = "Invalid JSON response"
        return {"success": False, "code": str(status_code), "message": compact_text}

    return {"success": False, "code": "429", "message": "Open API 请求过于频繁，请稍后重试"}
