"""Auto-detect and repair split Emby TV series caused by missing Tvdb/Imdb IDs.

When 115 and Guangya (or multiple roots within the same Emby library) are
ingested at different times and TMDB later adds Tvdb/Imdb IDs, Emby computes
different ``PresentationUniqueKey`` values (priority: Tvdb > Imdb > Tmdb) and
stops grouping the folders together.  This service periodically scans TV
libraries, finds same-library groups that share the exact same TMDB ID but have
differing ``PresentationUniqueKey`` values, and triggers a metadata-only
refresh (preserving existing posters) on the entries missing Tvdb/Imdb IDs.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

_STATE_FILENAME = "emby_series_merge_state.json"
_PUK_LIB_HASH_RE = re.compile(r"-([0-9a-f]{32})$", re.IGNORECASE)
_RUN_LOCK = threading.Lock()

DEFAULT_CHECK_INTERVAL_HOURS = 24
DEFAULT_COOLDOWN_HOURS = 72
DEFAULT_MAX_REFRESHES_PER_RUN = 20
DEFAULT_REQUEST_GAP_SECONDS = 1.5


def _app():
    mod = sys.modules.get("app.app")
    if mod is None:
        import app.app as mod
    return mod


def _state_file_path() -> str:
    config_dir = getattr(_app(), "CONFIG_DIR", "config")
    return os.path.join(config_dir, _STATE_FILENAME)


def _load_state() -> dict:
    path = _state_file_path()
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_state(state: dict) -> None:
    try:
        config_dir = getattr(_app(), "CONFIG_DIR", "config")
        os.makedirs(config_dir, exist_ok=True)
        path = _state_file_path()
        writer = getattr(_app(), "_atomic_write_json", None)
        if callable(writer):
            writer(path, state, indent=2)
        else:
            tmp_path = f"{path}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, path)
    except Exception:
        pass


def _extract_provider_id(item: dict, key_name: str) -> str:
    pids = item.get("ProviderIds") if isinstance(item.get("ProviderIds"), dict) else {}
    target = key_name.lower()
    for k, v in pids.items():
        if str(k or "").strip().lower() == target:
            val = str(v or "").strip()
            if val:
                return val
    return ""


def _extract_library_hash(item: dict) -> str:
    puk = str(item.get("PresentationUniqueKey") or "").strip()
    if not puk:
        return ""
    m = _PUK_LIB_HASH_RE.search(puk)
    return m.group(1).lower() if m else ""


def find_same_library_split_series_targets(items: List[dict]) -> List[dict]:
    """Return metadata-refresh candidates for same-library same-TMDB split series.

    Cross-library splits (different trailing 32-hex library hashes in
    ``PresentationUniqueKey``) are intentionally ignored.  Only entries that
    are strictly missing a ``Tvdb`` or ``Imdb`` ID present on another sibling
    in the same ``(tmdb_id, library_hash)`` group are returned.
    """
    groups: Dict[Tuple[str, str], List[dict]] = {}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("Id") or "").strip()
        tmdb_id = _extract_provider_id(item, "tmdb")
        lib_hash = _extract_library_hash(item)
        puk = str(item.get("PresentationUniqueKey") or "").strip()
        if not (item_id and tmdb_id and lib_hash and puk):
            continue
        groups.setdefault((tmdb_id, lib_hash), []).append(item)

    candidates: List[dict] = []
    for (tmdb_id, lib_hash), group in groups.items():
        if len(group) < 2:
            continue
        puks = {str(it.get("PresentationUniqueKey") or "").strip() for it in group}
        if len(puks) < 2:
            continue

        has_any_tvdb = any(_extract_provider_id(it, "tvdb") for it in group)
        has_any_imdb = any(_extract_provider_id(it, "imdb") for it in group)

        if has_any_tvdb:
            missing_key = "tvdb"
            ref_id = next(_extract_provider_id(it, "tvdb") for it in group if _extract_provider_id(it, "tvdb"))
            to_refresh = [it for it in group if not _extract_provider_id(it, "tvdb")]
        elif has_any_imdb:
            missing_key = "imdb"
            ref_id = next(_extract_provider_id(it, "imdb") for it in group if _extract_provider_id(it, "imdb"))
            to_refresh = [it for it in group if not _extract_provider_id(it, "imdb")]
        else:
            continue

        for it in to_refresh:
            candidates.append(
                {
                    "id": str(it.get("Id") or "").strip(),
                    "name": str(it.get("Name") or "").strip(),
                    "tmdb_id": tmdb_id,
                    "library_hash": lib_hash,
                    "missing_key": missing_key,
                    "ref_id": ref_id,
                    "path": str(it.get("Path") or "").strip(),
                    "puk": str(it.get("PresentationUniqueKey") or "").strip(),
                }
            )
    return candidates


def _refresh_emby_item_metadata(base_url: str, api_key: str, item_id: str, timeout: int = 20) -> Tuple[bool, str]:
    base = str(base_url or "").strip().rstrip("/")
    token = str(api_key or "").strip()
    if not (base and token and item_id):
        return False, "参数不完整"

    candidate_paths = [f"/emby/Items/{item_id}/Refresh"]
    if base.lower().endswith("/emby"):
        candidate_paths = [f"/Items/{item_id}/Refresh", f"/emby/Items/{item_id}/Refresh"]
    else:
        candidate_paths.append(f"/Items/{item_id}/Refresh")

    params = {
        "api_key": token,
        "Recursive": "true",
        "MetadataRefreshMode": "FullRefresh",
        "ImageRefreshMode": "Default",
        "ReplaceAllMetadata": "true",
        "ReplaceAllImages": "false",
    }
    headers = {
        "Accept": "application/json",
        "X-Emby-Token": token,
        "User-Agent": "tg-file-monitor/emby-series-merge",
    }

    last_err = ""
    for idx, sub_path in enumerate(candidate_paths):
        url = f"{base}{sub_path}"
        try:
            resp = _app()._requests_post(
                url,
                params=params,
                headers=headers,
                data=b"",
                timeout=timeout,
                proxy_scope="service",
            )
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            break
        status = int(getattr(resp, "status_code", 0) or 0)
        if status == 404 and idx == 0 and len(candidate_paths) > 1:
            last_err = "HTTP 404"
            continue
        if status >= 400:
            return False, f"HTTP {status}"
        return True, ""
    return False, last_err or "刷新请求失败"


def _cfg_bool(raw_cfg: dict, key: str, default: bool) -> bool:
    if key not in raw_cfg:
        return default
    val = raw_cfg.get(key)
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    text = str(val or "").strip().lower()
    if text in ("0", "false", "no", "off"):
        return False
    if text in ("1", "true", "yes", "on"):
        return True
    return default


def _cfg_int(raw_cfg: dict, key: str, default: int, min_value: int = 1, max_value: int = 720) -> int:
    try:
        val = int(raw_cfg.get(key, default))
    except Exception:
        val = default
    return max(min_value, min(max_value, val))


def _auto_fix_emby_series_splits(
    drama_cfg: Optional[dict] = None,
    *,
    force: bool = False,
    dry_run: bool = False,
    now_ts: Optional[float] = None,
) -> dict:
    """Periodically scan Emby TV libraries and auto-refresh split series entries."""
    app_mod = _app()
    if drama_cfg is None:
        cfg = app_mod.load_config()
        drama_cfg = cfg.get("drama_calendar", {}) if isinstance(cfg, dict) else {}
    if not isinstance(drama_cfg, dict):
        drama_cfg = {}

    raw_gap_cfg = drama_cfg.get("emby_gap_fill") if isinstance(drama_cfg.get("emby_gap_fill"), dict) else {}
    if not _cfg_bool(raw_gap_cfg, "series_merge_auto_fix_enabled", True) and not force:
        return {"ok": True, "skipped": True, "reason": "disabled"}

    emby_cfg = app_mod._normalize_emby_gap_fill_config(raw_gap_cfg)
    base_url = str(emby_cfg.get("base_url") or "").strip()
    api_key = str(emby_cfg.get("api_key") or "").strip()
    if not (base_url and api_key):
        return {"ok": True, "skipped": True, "reason": "emby_unconfigured"}

    interval_hours = _cfg_int(raw_gap_cfg, "series_merge_check_interval_hours", DEFAULT_CHECK_INTERVAL_HOURS, 1, 720)
    cooldown_hours = _cfg_int(raw_gap_cfg, "series_merge_cooldown_hours", DEFAULT_COOLDOWN_HOURS, 1, 720)
    max_refreshes = _cfg_int(raw_gap_cfg, "series_merge_max_refreshes_per_run", DEFAULT_MAX_REFRESHES_PER_RUN, 1, 200)

    now = float(now_ts if now_ts is not None else time.time())
    state = _load_state()
    last_run_ts = float(state.get("last_run_ts") or 0.0)
    if not force and last_run_ts > 0 and (now - last_run_ts) < interval_hours * 3600:
        return {"ok": True, "skipped": True, "reason": "interval_not_reached"}

    if not _RUN_LOCK.acquire(blocking=False):
        return {"ok": True, "skipped": True, "reason": "already_running"}

    try:
        # 1. Fetch all TV series in one query.
        ok, payload, err = app_mod._emby_request_json(
            base_url,
            api_key,
            "/emby/Items",
            params={
                "Recursive": "true",
                "IncludeItemTypes": "Series",
                "Fields": "Path,ProviderIds,PresentationUniqueKey,ParentId",
            },
            timeout=30,
        )
        if not ok or not isinstance(payload, dict):
            msg = f"自动合并巡检拉取 Emby 剧集失败：{err or '未知错误'}"
            app_mod._append_emby_manage_log([app_mod._emby_manage_log_line("WARN", "series_merge", msg)])
            return {"ok": False, "error": msg}

        items = payload.get("Items") if isinstance(payload.get("Items"), list) else []
        candidates = find_same_library_split_series_targets(items)

        refreshed_map: Dict[str, float] = {}
        raw_map = state.get("refreshed_items") if isinstance(state.get("refreshed_items"), dict) else {}
        cooldown_seconds = cooldown_hours * 3600
        for item_id, ts in raw_map.items():
            try:
                ts_val = float(ts)
            except Exception:
                continue
            if (now - ts_val) < cooldown_seconds * 4:
                refreshed_map[str(item_id)] = ts_val

        eligible = []
        skipped_cooldown = 0
        for cand in candidates:
            last_ts = float(refreshed_map.get(cand["id"]) or 0.0)
            if not force and last_ts > 0 and (now - last_ts) < cooldown_seconds:
                skipped_cooldown += 1
                continue
            eligible.append(cand)

        refreshed: List[dict] = []
        failed: List[dict] = []
        if not dry_run:
            for idx, cand in enumerate(eligible[:max_refreshes]):
                if idx > 0:
                    time.sleep(DEFAULT_REQUEST_GAP_SECONDS)
                ok_ref, ref_err = _refresh_emby_item_metadata(base_url, api_key, cand["id"])
                if ok_ref:
                    refreshed.append(cand)
                    refreshed_map[cand["id"]] = now
                else:
                    failed.append({**cand, "error": ref_err})

        if not dry_run:
            state["last_run_ts"] = now
            state["last_detected"] = len(candidates)
            state["last_refreshed"] = len(refreshed)
            state["last_failed"] = len(failed)
            state["refreshed_items"] = refreshed_map
            _save_state(state)

        log_lines: List[str] = []
        if refreshed:
            names = "、".join(f"{c['name'] or c['id']}(缺{c['missing_key'].upper()})" for c in refreshed[:10])
            log_lines.append(
                app_mod._emby_manage_log_line(
                    "INFO",
                    "series_merge",
                    f"自动合并巡检已刷新 {len(refreshed)} 部拆分剧元数据（保留原海报）",
                    items=names,
                    detected=len(candidates),
                    cooldown_skipped=skipped_cooldown,
                )
            )
        if failed:
            err_summary = "; ".join(f"{c['name'] or c['id']}:{c['error']}" for c in failed[:5])
            log_lines.append(
                app_mod._emby_manage_log_line(
                    "WARN",
                    "series_merge",
                    f"自动合并巡检有 {len(failed)} 部剧刷新失败",
                    errors=err_summary,
                )
            )
        if log_lines:
            app_mod._append_emby_manage_log(log_lines)

        return {
            "ok": True,
            "detected": len(candidates),
            "eligible": len(eligible),
            "cooldown_skipped": skipped_cooldown,
            "refreshed": refreshed,
            "failed": failed,
            "dry_run": dry_run,
        }
    finally:
        _RUN_LOCK.release()


__all__ = [
    "find_same_library_split_series_targets",
    "_auto_fix_emby_series_splits",
]
