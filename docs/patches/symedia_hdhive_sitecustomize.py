"""Runtime hooks for the local Symedia container.

This file is copied into site-packages as sitecustomize.py so it runs inside
the normal Symedia process, where PyArmor-protected modules can be imported.
"""

from __future__ import annotations

import importlib
import inspect
import re
import traceback
from typing import Any

try:
    from fastapi import Request
except Exception:  # pragma: no cover - FastAPI may not be imported yet.
    Request = object


def _allow_debug_request(request) -> bool:
    return request.headers.get("x-yinfox-inspect") == "1"


def _describe_module(module_name: str) -> dict:
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:
        return {
            "module": module_name,
            "import_error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc(limit=5),
        }

    try:
        names = [name for name in getattr(module, "__dict__", {}).keys() if not name.startswith("__")]
    except Exception as exc:
        return {
            "module": module_name,
            "dict_error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc(limit=5),
        }
    callables = []
    class_members = {}
    objects = {}
    for name in names:
        try:
            obj = getattr(module, name)
        except Exception as exc:
            callables.append({"name": name, "get_error": f"{type(exc).__name__}: {exc}"})
            continue
        if inspect.isfunction(obj) or inspect.ismethod(obj) or inspect.isclass(obj):
            try:
                signature = str(inspect.signature(obj))
            except Exception as exc:
                signature = f"<signature error {type(exc).__name__}: {exc}>"
            callables.append({"name": name, "type": type(obj).__name__, "signature": signature})
            if inspect.isclass(obj):
                members = []
                try:
                    member_names = [
                        member_name
                        for member_name in getattr(obj, "__dict__", {}).keys()
                        if not member_name.startswith("__")
                    ]
                except Exception as exc:
                    class_members[name] = [{"dict_error": f"{type(exc).__name__}: {exc}"}]
                    continue
                for member_name in member_names:
                    try:
                        member = getattr(obj, member_name)
                    except Exception as exc:
                        members.append({"name": member_name, "get_error": f"{type(exc).__name__}: {exc}"})
                        continue
                    if inspect.isfunction(member) or inspect.ismethod(member):
                        try:
                            member_signature = str(inspect.signature(member))
                        except Exception as exc:
                            member_signature = f"<signature error {type(exc).__name__}: {exc}>"
                        members.append(
                            {
                                "name": member_name,
                                "type": type(member).__name__,
                                "signature": member_signature,
                            }
                        )
                    else:
                        members.append({"name": member_name, "type": type(member).__name__})
                class_members[name] = members
        else:
            obj_type = type(obj).__name__
            obj_info = {"type": obj_type}
            if name in {"config_helper", "settings", "checkin_scheduler", "hdhive_checkin_scheduler"}:
                try:
                    member_names = [
                        member_name
                        for member_name in getattr(obj, "__dict__", {}).keys()
                        if not member_name.startswith("__")
                    ]
                except Exception as exc:
                    member_names = [f"<dict error {type(exc).__name__}: {exc}>"]
                obj_info["dict_keys"] = member_names[:120]
                obj_members = []
                for member_name in member_names[:120]:
                    if member_name.startswith("<"):
                        continue
                    try:
                        member = getattr(obj, member_name)
                    except Exception as exc:
                        obj_members.append({"name": member_name, "get_error": f"{type(exc).__name__}: {exc}"})
                        continue
                    if inspect.isfunction(member) or inspect.ismethod(member):
                        try:
                            member_signature = str(inspect.signature(member))
                        except Exception as exc:
                            member_signature = f"<signature error {type(exc).__name__}: {exc}>"
                        obj_members.append(
                            {
                                "name": member_name,
                                "type": type(member).__name__,
                                "signature": member_signature,
                            }
                        )
                    else:
                        obj_members.append({"name": member_name, "type": type(member).__name__})
                obj_info["members"] = obj_members
                type_members = []
                try:
                    type_member_names = [
                        member_name
                        for member_name in getattr(type(obj), "__dict__", {}).keys()
                        if not member_name.startswith("__")
                    ]
                except Exception as exc:
                    type_member_names = [f"<type dict error {type(exc).__name__}: {exc}>"]
                for member_name in type_member_names[:120]:
                    if member_name.startswith("<"):
                        type_members.append({"name": member_name})
                        continue
                    try:
                        member = getattr(obj, member_name)
                    except Exception as exc:
                        type_members.append({"name": member_name, "get_error": f"{type(exc).__name__}: {exc}"})
                        continue
                    if inspect.isfunction(member) or inspect.ismethod(member):
                        try:
                            member_signature = str(inspect.signature(member))
                        except Exception as exc:
                            member_signature = f"<signature error {type(exc).__name__}: {exc}>"
                        type_members.append(
                            {
                                "name": member_name,
                                "type": type(member).__name__,
                                "signature": member_signature,
                            }
                        )
                    else:
                        type_members.append({"name": member_name, "type": type(member).__name__})
                obj_info["type_members"] = type_members
                if name == "config_helper":
                    config = getattr(obj, "config", None)
                    if isinstance(config, dict):
                        obj_info["config_keys"] = sorted(str(key) for key in config.keys())
                        obj_info["config_nested_keys"] = {
                            str(key): sorted(str(nested_key) for nested_key in value.keys())
                            for key, value in config.items()
                            if isinstance(value, dict)
                        }
            objects[name] = obj_info
    return {
        "module": module_name,
        "names": names,
        "callables": callables,
        "class_members": class_members,
        "objects": objects,
    }


def _describe_route(route) -> dict:
    endpoint = getattr(route, "endpoint", None)
    try:
        signature = str(inspect.signature(endpoint)) if endpoint is not None else None
    except Exception as exc:
        signature = f"<signature error {type(exc).__name__}: {exc}>"
    dependant = getattr(route, "dependant", None)
    dependencies = []
    for dependency in getattr(dependant, "dependencies", []) or []:
        call = getattr(dependency, "call", None)
        dependencies.append(
            {
                "name": getattr(dependency, "name", None),
                "call_module": getattr(call, "__module__", None),
                "call_qualname": getattr(call, "__qualname__", None),
            }
        )
    global_keys = []
    global_details = {}
    closure = []
    endpoint_module = getattr(endpoint, "__module__", "") if endpoint is not None else ""
    if endpoint is not None and (
        "hdhive" in endpoint_module.lower()
        or "discover" in endpoint_module.lower()
        or "telegramsearch" in endpoint_module.lower()
    ):
        try:
            globals_dict = getattr(endpoint, "__globals__", {})
            global_keys = [
                key
                for key in globals_dict.keys()
                if not key.startswith("__")
            ][:160]
            interesting = {
                "request_proxy",
                "fetch_proxy_status",
                "get_hdhive_config",
                "parse_proxy_json_response",
                "_save_hdhive_config",
                "hdhive_handler",
                "transfer_to_cloud",
                "telegram_searcher",
                "helper115",
                "load_playback_resolve",
                "load_search_resources",
                "load_hdhive_status",
            }
            for key in sorted(interesting & set(globals_dict.keys())):
                value = globals_dict[key]
                detail = {"type": type(value).__name__, "module": getattr(value, "__module__", None)}
                if inspect.isfunction(value) or inspect.ismethod(value) or inspect.isclass(value):
                    try:
                        detail["signature"] = str(inspect.signature(value))
                    except Exception as exc:
                        detail["signature"] = f"<signature error {type(exc).__name__}: {exc}>"
                try:
                    value_keys = [
                        item_key
                        for item_key in getattr(value, "__dict__", {}).keys()
                        if not item_key.startswith("__")
                    ][:80]
                except Exception as exc:
                    value_keys = [f"<dict error {type(exc).__name__}: {exc}>"]
                detail["dict_keys"] = value_keys
                global_details[key] = detail
        except Exception as exc:
            global_keys = [f"<globals error {type(exc).__name__}: {exc}>"]
        try:
            cells = getattr(endpoint, "__closure__", None) or []
            for cell in cells:
                try:
                    value = cell.cell_contents
                    closure.append({"type": type(value).__name__, "module": getattr(value, "__module__", None)})
                except Exception as exc:
                    closure.append({"error": f"{type(exc).__name__}: {exc}"})
        except Exception as exc:
            closure = [{"error": f"{type(exc).__name__}: {exc}"}]
    return {
        "path": getattr(route, "path", None),
        "name": getattr(route, "name", None),
        "methods": sorted(getattr(route, "methods", []) or []),
        "endpoint": getattr(endpoint, "__name__", None),
        "endpoint_module": endpoint_module,
        "endpoint_qualname": getattr(endpoint, "__qualname__", None),
        "endpoint_signature": signature,
        "dependencies": dependencies,
        "endpoint_global_keys": global_keys,
        "endpoint_global_details": global_details,
        "endpoint_closure": closure,
    }


async def _inspect_handler(request: Request):
    from fastapi.responses import JSONResponse

    if not _allow_debug_request(request):
        return JSONResponse({"success": False, "message": "forbidden"}, status_code=403)

    modules = [
        "Symedia.api.apiv1",
        "Symedia.api.router.discover",
        "Symedia.api.router.telegramsearch",
        "Symedia.api.router.plugins.hdhive",
        "Symedia.apps.telegramsearch.CloudTransfer",
        "Symedia.apps.telegramsubscribe.HdhiveResolver",
        "Symedia.plugins.Hdhive",
        "Symedia.utils.hdhive_handler",
        "Symedia.api.services.discover.playback",
        "Symedia.api.services.discover.playback_services.share",
    ]
    routes = [_describe_route(route) for route in getattr(request.app, "routes", [])]
    return JSONResponse(
        {
            "success": True,
            "routes": routes,
            "modules": [_describe_module(module_name) for module_name in modules],
        }
    )


def _extract_resource_url(payload: dict[str, Any]) -> str:
    for key in ("resource_url", "url", "share_url", "link", "href"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    slug = payload.get("slug") or payload.get("resource_slug")
    if isinstance(slug, str) and slug.strip():
        cloud_type = payload.get("cloud_type") or payload.get("pan") or "115"
        return f"https://re0.me/resource/{cloud_type}/{slug.strip()}"
    return ""


def _extract_resource_slug(resource_url: str) -> str:
    value = resource_url.strip().rstrip("/")
    if not value:
        return ""
    return value.rsplit("/", 1)[-1]


def _looks_like_share_url(value: str) -> bool:
    lower = value.lower()
    if lower.startswith(("ed2k://", "magnet:?")):
        return True
    return (
        lower.startswith("http://")
        or lower.startswith("https://")
    ) and (
        "115.com" in lower
        or "115cdn.com" in lower
        or "anxia.com" in lower
        or (
            "hdhive.com/resource/" not in lower
            and "re0.me/resource/" not in lower
            and "re0.me/user/" not in lower
        )
    )


def _find_share_url(value: Any) -> str:
    preferred_keys = (
        "share_url",
        "shareUrl",
        "full_url",
        "fullUrl",
        "url",
        "link",
        "share_link",
        "shareLink",
        "resource_link",
        "resourceLink",
    )
    if isinstance(value, dict):
        for key in preferred_keys:
            item = value.get(key)
            if isinstance(item, str) and _looks_like_share_url(item):
                return item.strip()
        for item in value.values():
            found = _find_share_url(item)
            if found:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _find_share_url(item)
            if found:
                return found
    elif isinstance(value, str) and _looks_like_share_url(value):
        return value.strip()
    return ""


def _coerce_unlock_points(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return abs(int(value))
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return abs(int(float(text)))
    except Exception:
        pass
    patterns = (
        r"(?:解锁积分|实际积分|扣除积分|消耗积分|花费积分)\s*[:：=]?\s*(-?\d+)",
        r"(?:扣除|消耗|花费|使用)\s*(-?\d+)\s*积分",
        r"(?:actual[_\s-]*unlock[_\s-]*points?|unlock[_\s-]*points?|points?[_\s-]*cost|deducted[_\s-]*points?|consumed[_\s-]*points?|spent[_\s-]*points?|credits?[_\s-]*used)\s*[:：=]?\s*(-?\d+)",
        r"(-?\d+)\s*(?:积分|points?)",
    )
    for pattern in patterns:
        matched = re.search(pattern, text, flags=re.I)
        if matched:
            try:
                return abs(int(matched.group(1)))
            except Exception:
                continue
    return None


def _extract_unlock_points(value: Any, depth: int = 0) -> int | None:
    if depth > 10:
        return None
    preferred_keys = {
        "actual_unlock_points",
        "actualunlockpoints",
        "unlock_points",
        "unlockpoints",
        "unlock_point",
        "unlockpoint",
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
        "score_cost",
        "scorecost",
        "cost",
        "points",
        "point",
        "score",
        "jifen",
    }
    if isinstance(value, dict):
        for key, item in value.items():
            key_text = str(key or "").strip()
            key_norm = re.sub(r"[^a-z0-9_]+", "", key_text.lower())
            if key_norm in preferred_keys or re.search(
                r"(unlock.*points?|points?.*(?:cost|used)|deduct|consume|spent|积分|扣除|消耗|花费)",
                key_text,
                flags=re.I,
            ):
                parsed = _coerce_unlock_points(item)
                if parsed is not None:
                    return parsed
        for key in ("message", "description", "detail", "error"):
            if key not in value:
                continue
            parsed = _coerce_unlock_points(value.get(key))
            if parsed is not None:
                return parsed
        for item in value.values():
            if isinstance(item, (dict, list, tuple)):
                parsed = _extract_unlock_points(item, depth + 1)
                if parsed is not None:
                    return parsed
        if value.get("already_owned") is True or value.get("alreadyOwned") is True:
            return 0
        message = " ".join(
            str(value.get(key) or "")
            for key in ("message", "description", "detail")
        )
        if re.search(r"(?:免费资源|无需积分|已拥有)", message):
            return 0
        return None
    if isinstance(value, (list, tuple)):
        for item in value:
            parsed = _extract_unlock_points(item, depth + 1)
            if parsed is not None:
                return parsed
    return None


def _build_hdhive_resolve_success(resource_url: str, share_url: str, raw: Any) -> dict[str, Any]:
    unlock_points = _extract_unlock_points(raw)
    data = {
        "share_url": share_url,
        "url": share_url,
        "resource_url": resource_url,
        "raw": _mask_hdhive_raw(raw),
    }
    if unlock_points is not None:
        data["unlock_points"] = unlock_points
    result = {"success": True, "data": data}
    if unlock_points is not None:
        result["unlock_points"] = unlock_points
    return result


def _mask_hdhive_raw(value: Any) -> Any:
    sensitive_keys = {
        "api_key",
        "access_token",
        "authorization",
        "cookie",
        "password",
        "proxy_secret",
        "proxy_server_secret",
        "proxy_user_key",
        "refresh_token",
        "token",
    }
    if isinstance(value, dict):
        masked = {}
        for key, item in value.items():
            if str(key).lower() in sensitive_keys:
                masked[key] = "***"
            else:
                masked[key] = _mask_hdhive_raw(item)
        return masked
    if isinstance(value, list):
        return [_mask_hdhive_raw(item) for item in value]
    return value


def _get_hdhive_proxy_functions(app) -> dict[str, Any]:
    required = {"get_hdhive_config", "parse_proxy_json_response", "request_proxy"}
    for route in getattr(app, "routes", []):
        endpoint = getattr(route, "endpoint", None)
        if getattr(endpoint, "__module__", "") != "Symedia.api.router.plugins.hdhive":
            continue
        try:
            globals_dict = getattr(endpoint, "__globals__", {})
        except Exception:
            continue
        if required.issubset(globals_dict.keys()):
            return {name: globals_dict[name] for name in required}
    return {}


def _read_config_value(config: Any, key: str, default: Any = None) -> Any:
    if isinstance(config, dict):
        return config.get(key, default)
    return getattr(config, key, default)


def _read_item_value(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def _find_hdhive_account(config: Any, userid: str | None) -> Any:
    accounts = _read_config_value(config, "hdhive_accounts", []) or []
    if not isinstance(accounts, list):
        return None
    wanted = str(userid or "").strip()
    for account in accounts:
        account_userid = str(_read_item_value(account, "userid", "") or "").strip()
        account_id = str(_read_item_value(account, "id", "") or "").strip()
        if wanted and wanted not in {account_userid, account_id}:
            continue
        if _read_item_value(account, "proxy_user_key"):
            return account
    for account in accounts:
        if _read_item_value(account, "proxy_user_key"):
            return account
    return None


def _make_hdhive_config_model(config: Any) -> Any:
    try:
        from Symedia.core.config.schemas.HdhiveConfig import HdhiveConfig
    except Exception:
        return None
    if isinstance(config, HdhiveConfig):
        return config
    if isinstance(config, dict):
        try:
            return HdhiveConfig(**config)
        except Exception:
            return None
    for dumper in ("model_dump", "dict"):
        try:
            method = getattr(config, dumper, None)
            if callable(method):
                return HdhiveConfig(**method())
        except Exception:
            continue
    return None


def _build_signed_hdhive_client(config: Any) -> tuple[Any | None, str]:
    try:
        from Symedia.plugins.Hdhive import HDHiveOpenClient, settings
    except Exception as exc:
        return None, f"Symedia HDHive client unavailable: {type(exc).__name__}: {exc}"

    userid = (
        _read_config_value(config, "hdhive_resource_account_id")
        or _read_config_value(config, "hdhive_userid")
        or ""
    )
    account = _find_hdhive_account(config, str(userid or ""))
    proxy_user_key = str(_read_item_value(account, "proxy_user_key", "") or "").strip()
    if not proxy_user_key:
        return None, "Symedia HDHive OpenAPI account is missing proxy_user_key"

    proxy_secret = str(getattr(settings, "HDHIVE_PROXY_SERVER_SECRET", "") or "").strip()
    if not proxy_secret:
        return None, "Symedia HDHive proxy server secret is missing"

    base_url = str(getattr(settings, "HDHIVE_BASEURL", "") or "").strip()
    if not base_url:
        base_url = str(_read_config_value(config, "hdhive_base_url", "") or "").strip()
    if not base_url:
        return None, "Symedia HDHive proxy base url is missing"

    effective_userid = str(
        userid
        or _read_item_value(account, "userid", "")
        or _read_item_value(account, "id", "")
        or ""
    ).strip()
    if not effective_userid:
        return None, "Symedia HDHive OpenAPI account userid is missing"

    try:
        unlock_rate = int(_read_config_value(config, "hdhive_unlock_rate_limit_per_minute", 3) or 3)
    except Exception:
        unlock_rate = 3
    try:
        return (
            HDHiveOpenClient(
                base_url=base_url,
                userid=effective_userid,
                proxy_user_key=proxy_user_key,
                proxy_secret=proxy_secret,
                unlock_rate_limit_per_minute=unlock_rate,
            ),
            "",
        )
    except Exception as exc:
        return None, f"build Symedia HDHive signed client failed: {type(exc).__name__}: {exc}"


def _load_hdhive_open_client() -> Any:
    try:
        from Symedia.plugins.Hdhive import HDHiveOpenClient

        return HDHiveOpenClient
    except Exception:
        from Symedia.utils.hdhive_open.client import HDHiveOpenClient

        return HDHiveOpenClient


def _unlock_hdhive_with_client(
    client: Any,
    *,
    resource_url: str,
    highest_score: int | None,
    force_unlock_official: bool,
) -> dict[str, Any]:
    if "/resource/" in resource_url:
        # Signed proxy clients currently implement unlock_by_resource_url() by
        # calling get_share() first.  The per-user proxy returns 404 for a
        # resource that has not been unlocked yet, so that helper aborts before
        # it ever reaches /resources/unlock.  Cached resources therefore work
        # while every new resource fails.  Send the protected unlock request
        # directly and keep the configured point/official limits in its body.
        signed_proxy = bool(
            str(getattr(client, "proxy_user_key", "") or "").strip()
            and str(getattr(client, "proxy_secret", "") or "").strip()
        )
        request_method = getattr(client, "_request", None)
        if signed_proxy and callable(request_method):
            slug = _extract_resource_slug(resource_url)
            unlock_body: dict[str, Any] = {"slug": slug}
            if highest_score is not None:
                unlock_body["max_score"] = highest_score
            if force_unlock_official:
                unlock_body["force_unlock_official"] = True
            raw_unlock = request_method("POST", "/resources/unlock", json=unlock_body)
            direct_share_url = _find_share_url(raw_unlock)
            direct_protocol = str(direct_share_url or "").strip().lower()
            if (
                direct_protocol.startswith(("ed2k://", "magnet:?"))
                and _extract_unlock_points(raw_unlock) is None
            ):
                # Some proxy versions return an ed2k/magnet URL immediately but
                # omit billing metadata from the unlock response.  The owned
                # share lookup still contains the resource score, so retain it
                # alongside the direct result for stable unlock_points output.
                get_share = getattr(client, "get_share", None)
                if callable(get_share):
                    result = {"unlock": raw_unlock}
                    try:
                        result["share"] = get_share(slug)
                    except Exception as exc:
                        result["share_lookup_error"] = f"{type(exc).__name__}: {exc}"
                    return result
            if direct_share_url or (
                isinstance(raw_unlock, dict) and raw_unlock.get("success") is False
            ):
                return raw_unlock

            # The signed per-user proxy may acknowledge a successful unlock
            # without forwarding the share URL in the POST response.  Once the
            # resource is unlocked, first query the now-owned share.  Some
            # proxy versions only return metadata there, so retry the idempotent
            # unlock helper once to obtain the already-owned resource URL.
            result = {"unlock": raw_unlock}
            get_share = getattr(client, "get_share", None)
            if callable(get_share):
                try:
                    raw_share = get_share(slug)
                    result["share"] = raw_share
                    if _find_share_url(raw_share):
                        return result
                except Exception as exc:
                    result["share_lookup_error"] = f"{type(exc).__name__}: {exc}"

            unlock_resource = getattr(client, "unlock_resource", None)
            if callable(unlock_resource):
                result["unlock_retry"] = unlock_resource(slug)
            else:
                result["unlock_retry"] = request_method("POST", "/resources/unlock", json=unlock_body)
            return result
        return client.unlock_by_resource_url(
            resource_url,
            max_score=highest_score,
            force_unlock_official=force_unlock_official,
        )
    return client.unlock_resource(_extract_resource_slug(resource_url))


def _resolve_hdhive_share_with_handler(resource_url: str) -> dict[str, Any] | None:
    try:
        from Symedia.utils.hdhive_handler import HdhiveHandler
    except Exception as exc:
        return {
            "success": False,
            "message": f"Symedia HdhiveHandler unavailable: {type(exc).__name__}: {exc}",
            "raw": {"mode": "symedia_hdhive_handler"},
        }

    try:
        share_url, points, error = HdhiveHandler().process_hdhive_url(resource_url)
    except Exception as exc:
        return {
            "success": False,
            "message": f"{type(exc).__name__}: {exc}",
            "raw": {"mode": "symedia_hdhive_handler"},
        }
    if share_url:
        return _build_hdhive_resolve_success(
            resource_url,
            share_url,
            {
                "mode": "symedia_hdhive_handler",
                "points": points,
            },
        )
    if error:
        return {
            "success": False,
            "message": str(error),
            "raw": {
                "mode": "symedia_hdhive_handler",
                "points": points,
            },
        }
    return None


def _hdhive_precheck_score(
    resource_url: str,
    highest_score: int | None,
    *,
    proxy_functions: dict[str, Any] | None = None,
    request_method: Any = None,
) -> tuple[int | None, dict[str, Any] | None]:
    """解锁前本地预检积分。返回 (score, block_response)。

    任何通道（handler / 签名客户端 / OpenAPI / proxy）在真正 unlock 前都先过这里：
    查到积分且超过 highest_score 就直接拒绝，不再依赖影巢服务端认 max_score。
    查不到积分返回 (None, None)，由调用方按 hdhive_refuse_when_score_unknown 决定放行或拒绝。
    """
    if highest_score is None:
        return None, None
    raw_check = None
    try:
        if proxy_functions:
            raw_check = _proxy_json_request(
                proxy_functions, "POST", "/api/open/check/resource", {"url": resource_url}
            )
        elif callable(request_method):
            try:
                raw_check = request_method("POST", "/check/resource", json={"url": resource_url})
            except Exception:
                raw_check = request_method("POST", "/api/open/check/resource", json={"url": resource_url})
    except Exception:
        return None, None
    website = ""
    try:
        _data = raw_check.get("data") if isinstance(raw_check, dict) else None
        if isinstance(_data, dict):
            website = str(_data.get("website") or "")
    except Exception:
        website = ""
    # website=unknown 时 default_unlock_points 恒为 0，是"没查到"而非"免费"，按未知处理
    if website == "unknown":
        print(
            f"[HDHIVE-PRECHECK] url={resource_url} website=unknown 视为查不到积分 "
            f"raw={str(_mask_hdhive_raw(raw_check))[:200]}",
            flush=True,
        )
        return None, None
    score = _extract_score(raw_check)
    print(
        f"[HDHIVE-PRECHECK] url={resource_url} website={website or '-'} score={score} cap={highest_score}",
        flush=True,
    )
    if score is not None and score > highest_score:
        return score, {
            "success": False,
            "message": f"resource score {score} exceeds max_score {highest_score}",
            "check": _mask_hdhive_raw(raw_check),
        }
    return score, None


def _resolve_hdhive_share_sync(
    payload: dict[str, Any],
    proxy_functions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from Symedia.plugins.Hdhive import config_helper

    resource_url = _extract_resource_url(payload)
    if not resource_url:
        return {"success": False, "message": "missing resource_url"}

    config = config_helper.get("hdhive_config", {}) or {}
    api_key = str(_read_config_value(config, "hdhive_api_key", "") or "").strip()

    def _as_int(value: Any, default: int) -> int:
        try:
            return int(value)
        except Exception:
            return default

    unlock_rate = _as_int(_read_config_value(config, "hdhive_unlock_rate_limit_per_minute"), 3)
    highest_score = payload.get("max_score", _read_config_value(config, "hdhive_highest_score"))
    try:
        highest_score = int(highest_score) if highest_score not in (None, "") else None
    except Exception:
        highest_score = None
    # 服务端强制封顶：hdhive_max_score_cap > 0 时，无论客户端是否传 max_score，
    # 生效上限都不超过该值（客户端传了更小的就取更小）。
    max_score_cap = _as_int(_read_config_value(config, "hdhive_max_score_cap", 0), 0)
    if max_score_cap > 0:
        highest_score = min(highest_score, max_score_cap) if highest_score is not None else max_score_cap
    force_unlock_official = bool(
        payload.get("force_unlock_official", _read_config_value(config, "hdhive_only_official", False))
    )

    userid = (
        _read_config_value(config, "hdhive_resource_account_id")
        or _read_config_value(config, "hdhive_userid")
        or None
    )
    signed_client, signed_client_message = _build_signed_hdhive_client(config)
    if not api_key and not userid and signed_client is None:
        return {"success": False, "message": "missing hdhive authorization"}
    # 解锁前本地预检：任何通道都先查积分，超过封顶直接拒绝；
    # 查不到积分时按 hdhive_refuse_when_score_unknown（默认 False）决定放行或拒绝。
    if highest_score is not None:
        signed_request = getattr(signed_client, "_request", None) if signed_client is not None else None
        precheck_score, precheck_block = _hdhive_precheck_score(
            resource_url,
            highest_score,
            proxy_functions=proxy_functions,
            request_method=signed_request,
        )
        if precheck_block is not None:
            return precheck_block
        if precheck_score is None and bool(
            _read_config_value(config, "hdhive_refuse_when_score_unknown", False)
        ):
            return {
                "success": False,
                "message": "无法获取资源积分，按 hdhive_refuse_when_score_unknown 策略拒绝解锁",
            }
    if signed_client is None and not api_key:
        handler_result = _resolve_hdhive_share_with_handler(resource_url)
        if handler_result and handler_result.get("success"):
            return handler_result
        return {
            "success": False,
            "message": str(
                (handler_result or {}).get("message")
                or signed_client_message
                or "Symedia HDHive resolver unavailable"
            ),
            "raw": _mask_hdhive_raw(
                {
                    "handler": handler_result,
                    "signed_client_message": signed_client_message,
                }
            ),
        }

    try:
        if signed_client is not None:
            raw = _unlock_hdhive_with_client(
                signed_client,
                resource_url=resource_url,
                highest_score=highest_score,
                force_unlock_official=force_unlock_official,
            )
        elif api_key:
            HDHiveOpenClient = _load_hdhive_open_client()
            client = HDHiveOpenClient(
                api_key=api_key,
                unlock_rate_limit_per_minute=unlock_rate,
                userid=userid,
            )
            raw = _unlock_hdhive_with_client(
                client,
                resource_url=resource_url,
                highest_score=highest_score,
                force_unlock_official=force_unlock_official,
            )
        else:
            raw = _resolve_hdhive_share_via_proxy(
                resource_url=resource_url,
                highest_score=highest_score,
                force_unlock_official=force_unlock_official,
                proxy_functions=proxy_functions or {},
                userid=str(userid or "").strip(),
            )
    except Exception as exc:
        return {
            "success": False,
            "message": f"{type(exc).__name__}: {exc}",
            "raw": _mask_hdhive_raw(
                {
                    "mode": "signed_openapi" if signed_client is not None else "legacy_openapi",
                    "resource_url": resource_url,
                    "proxy_message": signed_client_message,
                }
            ),
        }
    if isinstance(raw, dict) and raw.get("success") is False and raw.get("message"):
        return {"success": False, "message": raw.get("message"), "raw": _mask_hdhive_raw(raw)}
    share_url = _find_share_url(raw)
    if not share_url:
        return {
            "success": False,
            "message": "unlock succeeded but share url was not found",
            "raw": _mask_hdhive_raw(raw),
        }
    return _build_hdhive_resolve_success(resource_url, share_url, raw)


def _proxy_json_request(
    proxy_functions: dict[str, Any],
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    get_hdhive_config = proxy_functions.get("get_hdhive_config")
    parse_proxy_json_response = proxy_functions.get("parse_proxy_json_response")
    request_proxy = proxy_functions.get("request_proxy")
    if not (get_hdhive_config and parse_proxy_json_response and request_proxy):
        raise RuntimeError("missing Symedia HDHive proxy functions")
    cfg = get_hdhive_config()
    errors = []
    for candidate_path in _proxy_path_candidates(path):
        try:
            kwargs = {}
            if body is not None:
                kwargs["json"] = body
            response = request_proxy(cfg, method, candidate_path, **kwargs)
            return parse_proxy_json_response(response)
        except Exception as exc:
            errors.append(f"{candidate_path}: {type(exc).__name__}: {exc}")
    raise RuntimeError("; ".join(errors[-4:]))


def _proxy_path_candidates(path: str) -> list[str]:
    value = (path or "").strip()
    if not value:
        return [value]
    candidates: list[str] = []

    def add(item: str) -> None:
        if item not in candidates:
            candidates.append(item)

    no_slash = value.lstrip("/")
    if no_slash.startswith("api/"):
        add(f"/{no_slash}")
        add(no_slash)
    else:
        add(no_slash)
        add(f"/{no_slash}")
    if no_slash.startswith("api/open/"):
        short = no_slash[len("api/open/") :]
        add(short)
        add(f"/{short}")
    else:
        add(f"api/open/{no_slash}")
        add(f"/api/open/{no_slash}")
    return candidates


def _extract_score(value: Any) -> int | None:
    if isinstance(value, dict):
        for key in ("unlock_points", "points", "score", "cost", "need_points", "default_unlock_points"):
            item = value.get(key)
            if isinstance(item, (int, float)):
                return int(item)
            if isinstance(item, str) and item.isdigit():
                return int(item)
        for item in value.values():
            found = _extract_score(item)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _extract_score(item)
            if found is not None:
                return found
    return None


def _resolve_hdhive_share_via_proxy(
    *,
    resource_url: str,
    highest_score: int | None,
    force_unlock_official: bool,
    proxy_functions: dict[str, Any],
    userid: str,
) -> dict[str, Any]:
    raw_check = None
    slug = _extract_resource_slug(resource_url)
    if not slug:
        return {"success": False, "message": "missing resource slug", "check": raw_check}
    if userid:
        raw_check = _proxy_json_request(
            proxy_functions,
            "GET",
            f"/api/v1/open/{userid}/shares/{slug}",
            None,
        )
        checked_share_url = _find_share_url(raw_check)
        if checked_share_url:
            return {"check": raw_check, "unlock": {"url": checked_share_url}}
        score = _extract_score(raw_check)
        if highest_score is not None and score is not None and score > highest_score:
            return {
                "success": False,
                "message": f"resource score {score} exceeds max_score {highest_score}",
                "check": raw_check,
            }
    elif "/resource/" in resource_url:
        raw_check = _proxy_json_request(
            proxy_functions,
            "POST",
            "/api/open/check/resource",
            {"url": resource_url},
        )
    unlock_body = {"slug": slug}
    if highest_score is not None:
        unlock_body["max_score"] = highest_score
    if force_unlock_official:
        unlock_body["force_unlock_official"] = True
    unlock_path = f"/api/v1/open/{userid}/resources/unlock" if userid else "/api/open/resources/unlock"
    raw_unlock = _proxy_json_request(
        proxy_functions,
        "POST",
        unlock_path,
        unlock_body,
    )
    result = {"check": raw_check, "unlock": raw_unlock}
    if userid and not _find_share_url(raw_unlock):
        # Some per-user proxies only return an acknowledgement from unlock.
        # Query the now-owned share again to obtain the actual cloud URL.
        result["post_unlock_check"] = _proxy_json_request(
            proxy_functions,
            "GET",
            f"/api/v1/open/{userid}/shares/{slug}",
            None,
        )
    return result


async def _resolve_hdhive_share_handler(request: Request):
    from fastapi.responses import JSONResponse
    from starlette.concurrency import run_in_threadpool

    auth = request.headers.get("authorization") or ""
    if not auth.lower().startswith("bearer "):
        return JSONResponse({"success": False, "message": "not authenticated"}, status_code=401)
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    try:
        proxy_functions = _get_hdhive_proxy_functions(request.app)
        result = await run_in_threadpool(_resolve_hdhive_share_sync, payload, proxy_functions)
    except Exception as exc:
        return JSONResponse(
            {
                "success": False,
                "message": f"{type(exc).__name__}: {exc}",
                "traceback": traceback.format_exc(limit=8),
            },
            status_code=502,
        )
    status_code = 200 if result.get("success") else 400
    return JSONResponse(result, status_code=status_code)


def _install_routes(app) -> None:
    if getattr(app.state, "_yinfox_hdhive_debug_installed", False):
        return
    try:
        from fastapi import Depends
        from Symedia.apps.auth import verify_token

        dependencies = [Depends(verify_token)]
    except Exception:
        dependencies = []
    for path in (
        "/api/v1/discover/hdhive/share/resolve",
        "/api/v1/discover/share/resolve",
        "/api/v1/plugin/hdhive/share/resolve",
        "/api/v1/plugin/hdhive/resolve",
    ):
        app.add_api_route(
            path,
            _resolve_hdhive_share_handler,
            methods=["POST"],
            dependencies=dependencies,
            include_in_schema=False,
        )
    app.state._yinfox_hdhive_debug_installed = True


def _patch_fastapi() -> None:
    try:
        from fastapi import FastAPI
    except Exception:
        return

    original_init = FastAPI.__init__
    if getattr(original_init, "_yinfox_hdhive_debug_wrapped", False):
        return

    def patched_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        try:
            _install_routes(self)
        except Exception:
            pass

    patched_init._yinfox_hdhive_debug_wrapped = True
    FastAPI.__init__ = patched_init


_patch_fastapi()
