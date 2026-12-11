"""Huangguo short-drama and AI category crawl & download service."""

from __future__ import annotations

import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

# Episode URLs embed the site's host, and the site rotates throwaway hosts
# regularly (19 distinct hosts seen in one state file).  The download-state
# keys must therefore ignore the host entirely, otherwise every host change
# turns into a full re-download of episodes that were already fetched.
_VIDEO_PATH_RE = re.compile(r"/video/\d+(?:/ep-\d+)?/?", re.IGNORECASE)


def _huangguo_download_key(url) -> str:
    """Host-independent identity for a Huangguo episode URL.

    Returns the ``/video/<id>[/ep-N]/`` path (lowercased) when the URL is a
    video page; otherwise the raw URL as a last-resort fallback.
    """
    raw = str(url or "").strip()
    match = _VIDEO_PATH_RE.search(raw)
    if match:
        return match.group(0).strip("/").lower()
    return raw


def _normalize_downloaded_keys(downloaded: dict) -> tuple:
    """Merge legacy host-qualified keys into host-independent ones.

    Returns (normalized_dict, changed).  When two legacy keys collapse into
    the same identity the record whose path exists on disk wins; otherwise
    the newer ``finished_at`` timestamp wins.
    """
    normalized = {}
    changed = False
    for raw_key, record in (downloaded or {}).items():
        key = _huangguo_download_key(raw_key)
        if key != raw_key:
            changed = True
        existing = normalized.get(key)
        if existing is None:
            normalized[key] = record
            continue
        changed = True
        keep_old = _record_prefer(existing, record)
        normalized[key] = keep_old
    return normalized, changed


def _record_prefer(a, b):
    """Pick the better of two records sharing a normalized key."""
    def _exists(rec):
        try:
            path = str((rec or {}).get("path") or "")
            return bool(path) and os.path.exists(path)
        except (OSError, TypeError):
            return False

    a_ok, b_ok = _exists(a), _exists(b)
    if a_ok != b_ok:
        return a if a_ok else b
    a_ts = str((a or {}).get("finished_at") or "")
    b_ts = str((b or {}).get("finished_at") or "")
    return a if a_ts >= b_ts else b


def _emby_episode_file_state(app_mod, emby_inventory: dict, episode) -> tuple:
    """Check whether the Emby library file for an episode actually exists.

    Returns ("exists", path) / ("gone", path) / ("unknown", "").
    "unknown" means the inventory carries no path for this episode.
    """
    if not isinstance(emby_inventory, dict):
        return "unknown", ""
    title = str(getattr(episode, "series_title", "") or getattr(episode, "title", "") or "").strip()
    title_key = app_mod._normalize_title_for_match(title) if title else ""
    entry = (emby_inventory.get("titles") or {}).get(title_key) if title_key else None
    if not isinstance(entry, dict):
        return "unknown", ""
    try:
        number = max(1, int(getattr(episode, "episode_number", 0) or 0))
    except (TypeError, ValueError):
        number = 1
    path = ""
    paths = entry.get("episode_paths")
    if isinstance(paths, dict):
        path = str(paths.get(number) or "")
    if not path:
        path = str(entry.get("movie_path") or "")
    if not path:
        return "unknown", ""
    try:
        return ("exists" if os.path.exists(path) else "gone"), path
    except OSError:
        return "unknown", ""


def _parse_int_default(value, default: int) -> int:
    try:
        return int(value if value is not None else default)
    except (TypeError, ValueError):
        return default


def _fetch_category_series(
    app_mod,
    config: dict,
    category_url: str,
    source_label: str,
    *,
    headers: dict,
    timeout: int,
    max_pages: int,
    max_series: int,
    stop_after: int,
    known_series_lookup,
    log_file: str | None,
    pages_fetched: int,
    errors: list[str],
) -> tuple[dict, int, bool]:
    unlimited_pages = max_pages <= 0
    unlimited_series = max_series <= 0
    series_by_id = {}
    known_streak = 0
    stopped_early = False
    page_iter = None if unlimited_pages else iter(app_mod.iter_page_urls(category_url, max_pages))
    next_page_url = category_url if unlimited_pages else None
    page_guard = 0
    unlimited_page_hard_cap = 2000

    while True:
        if unlimited_pages:
            page_guard += 1
            if page_guard > unlimited_page_hard_cap or not next_page_url:
                break
            page_url = next_page_url
        else:
            try:
                page_url = next(page_iter)
            except StopIteration:
                break

        page_series = []
        page_text = ""
        try:
            response = app_mod._requests_get(
                page_url,
                config=config,
                proxy_scope="downloader",
                headers=headers,
                timeout=timeout,
            )
            status = int(getattr(response, "status_code", 0) or 0)
            if status >= 400:
                if unlimited_pages and page_guard > 1:
                    break
                error = f"栏目请求失败：HTTP {status}"
                errors.append(f"{source_label}: {error}")
                app_mod._append_huangguo_short_drama_log(
                    "ERROR",
                    f"{source_label}栏目请求失败",
                    file_path=log_file,
                    page_url=page_url,
                    status=status,
                )
                break
            page_text = str(getattr(response, "text", "") or "")
            page_series = app_mod.parse_category_page(page_text, page_url)
            pages_fetched += 1
            for series in page_series:
                if series.series_id not in series_by_id:
                    series_by_id[series.series_id] = series
                if stop_after > 0:
                    is_known = False
                    try:
                        is_known = bool(known_series_lookup(series, category_url))
                    except Exception:
                        is_known = False
                    known_streak = known_streak + 1 if is_known else 0
                    if known_streak >= stop_after:
                        break
                if not unlimited_series and len(series_by_id) >= max_series:
                    break
            app_mod._append_huangguo_short_drama_log(
                "INFO",
                f"{source_label}分页抓取进度",
                file_path=log_file,
                page=pages_fetched,
                page_url=page_url,
                page_series=len(page_series),
                series_total=len(series_by_id),
            )
            if stop_after > 0 and known_streak >= stop_after:
                stopped_early = True
                break
            if not unlimited_series and len(series_by_id) >= max_series:
                break
        except Exception as exc:
            error = f"栏目抓取失败：{type(exc).__name__}: {exc}"
            errors.append(f"{source_label}: {error}")
            app_mod._append_huangguo_short_drama_log(
                "ERROR",
                f"{source_label}栏目抓取失败",
                file_path=log_file,
                page_url=page_url,
                err=f"{type(exc).__name__}: {exc}",
            )
            break

        if unlimited_pages:
            if not page_series:
                break
            follow = app_mod.parse_next_page(page_text, page_url)
            if not follow or follow == page_url:
                break
            next_page_url = follow

    if stopped_early:
        app_mod._append_huangguo_short_drama_log(
            "INFO",
            f"{source_label}增量早停",
            file_path=log_file,
            reason=f"连续 {stop_after} 部均为已下载/库中已有",
            pages=pages_fetched,
            series=len(series_by_id),
        )
    return series_by_id, pages_fetched, stopped_early


def _fetch_series_details_concurrent(
    app_mod,
    config: dict,
    detail_todo: list,
    category_url: str,
    source_label: str,
    *,
    headers: dict,
    timeout: int,
    detail_workers: int,
    log_file: str | None,
) -> list:
    detail_total = len(detail_todo)
    detail_tls = threading.local()

    def _fetch_series_detail(series):
        session = getattr(detail_tls, "session", None)
        if session is None:
            session = requests.Session()
            detail_tls.session = session
        response = app_mod._requests_get(
            series.detail_url,
            config=config,
            proxy_scope="downloader",
            session=session,
            headers={**headers, "Referer": category_url},
            timeout=timeout,
        )
        status = int(getattr(response, "status_code", 0) or 0)
        if status >= 400:
            return ("http_error", series, status)
        detail_text = str(getattr(response, "text", "") or "")
        cover_url = app_mod.parse_detail_cover_url(detail_text, series.detail_url, series.title)
        episodes_for_series = app_mod.parse_detail_episodes(
            detail_text,
            series.detail_url,
            series,
            cover_url=cover_url,
            category_url=category_url,
        )
        return ("ok", series, episodes_for_series)

    detail_results = {}
    detail_scanned = 0
    detail_progress_lock = threading.Lock()
    if detail_total and detail_workers <= 1:
        for index, series in enumerate(detail_todo):
            try:
                detail_results[index] = _fetch_series_detail(series)
            except Exception as exc:
                detail_results[index] = ("exception", series, exc)
            detail_scanned += 1
            if detail_scanned == 1 or detail_scanned % 50 == 0 or detail_scanned == detail_total:
                app_mod._append_huangguo_short_drama_log(
                    "INFO",
                    f"{source_label}详情抓取进度",
                    file_path=log_file,
                    scanned=detail_scanned,
                    total=detail_total,
                    episodes=sum(len(item[2]) for item in detail_results.values() if item[0] == "ok"),
                )
    elif detail_total:
        with ThreadPoolExecutor(max_workers=detail_workers) as executor:
            future_map = {
                executor.submit(_fetch_series_detail, series): index
                for index, series in enumerate(detail_todo)
            }
            for future in as_completed(future_map):
                index = future_map[future]
                series = detail_todo[index]
                try:
                    detail_results[index] = future.result()
                except Exception as exc:
                    detail_results[index] = ("exception", series, exc)
                with detail_progress_lock:
                    detail_scanned += 1
                    scanned_now = detail_scanned
                if scanned_now == 1 or scanned_now % 50 == 0 or scanned_now == detail_total:
                    app_mod._append_huangguo_short_drama_log(
                        "INFO",
                        f"{source_label}详情抓取进度",
                        file_path=log_file,
                        scanned=scanned_now,
                        total=detail_total,
                        episodes=sum(len(item[2]) for item in detail_results.values() if item[0] == "ok"),
                    )

    source_episodes = []
    for index in range(detail_total):
        kind, series, payload = detail_results.get(index, ("exception", detail_todo[index], "no result"))
        if kind == "ok":
            source_episodes.extend(payload)
        elif kind == "http_error":
            app_mod._append_huangguo_short_drama_log(
                "WARN",
                f"{source_label}详情请求失败",
                file_path=log_file,
                series_id=series.series_id,
                status=payload,
                url=series.detail_url,
            )
        else:
            app_mod._append_huangguo_short_drama_log(
                "WARN",
                f"{source_label}详情抓取失败",
                file_path=log_file,
                series_id=series.series_id,
                url=series.detail_url,
                err=f"{type(payload).__name__}: {payload}" if isinstance(payload, Exception) else str(payload),
            )
    return source_episodes


def fetch_huangguo_short_drama_episodes(
    app_mod,
    config: dict,
    cfg: dict,
    *,
    log_file: str | None = None,
    task_label: str = "黄果短剧",
    known_series_lookup=None,
) -> tuple[list, int, int, str]:
    category_urls = app_mod._normalize_huangguo_category_urls(
        cfg.get("category_urls") or [cfg.get("category_url")]
    )
    timeout = max(5, int(cfg.get("request_timeout_seconds") or 25))
    max_pages = _parse_int_default(cfg.get("max_pages"), 1)
    max_series = _parse_int_default(cfg.get("max_series"), 20)
    unlimited_series = max_series <= 0
    stop_after = _parse_int_default(cfg.get("incremental_stop_after"), 20)
    if not bool(cfg.get("incremental_only")) or stop_after <= 0 or known_series_lookup is None:
        stop_after = 0

    app_mod._append_huangguo_short_drama_log(
        "INFO",
        f"{task_label}多栏目抓取开始",
        file_path=log_file,
        category_urls=",".join(category_urls),
        max_pages=max_pages,
        max_series=max_series,
        incremental_stop_after=stop_after,
    )
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/122 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    pages_fetched = 0
    series_count = 0
    errors: list[str] = []
    episodes_by_category: list[list] = []
    detail_workers = max(1, min(16, _parse_int_default(cfg.get("detail_fetch_workers"), 8) or 8))

    for category_url in category_urls:
        source_label = app_mod._huangguo_category_label(category_url, task_label)
        app_mod._append_huangguo_short_drama_log(
            "INFO",
            f"{source_label}栏目抓取开始",
            file_path=log_file,
            category_url=category_url,
            max_pages=max_pages,
            max_series=max_series,
        )
        series_by_id, pages_fetched, _stopped_early = _fetch_category_series(
            app_mod,
            config,
            category_url,
            source_label,
            headers=headers,
            timeout=timeout,
            max_pages=max_pages,
            max_series=max_series,
            stop_after=stop_after,
            known_series_lookup=known_series_lookup,
            log_file=log_file,
            pages_fetched=pages_fetched,
            errors=errors,
        )
        series_slice = list(series_by_id.values())
        if not unlimited_series:
            series_slice = series_slice[:max_series]

        complete_skipped = 0
        detail_todo = []
        for series in series_slice:
            if stop_after > 0:
                try:
                    if known_series_lookup(series, category_url):
                        complete_skipped += 1
                        continue
                except Exception:
                    pass
            detail_todo.append(series)

        source_episodes = _fetch_series_details_concurrent(
            app_mod,
            config,
            detail_todo,
            category_url,
            source_label,
            headers=headers,
            timeout=timeout,
            detail_workers=detail_workers,
            log_file=log_file,
        )
        series_count += len(series_by_id)
        episodes_by_category.append(source_episodes)
        app_mod._append_huangguo_short_drama_log(
            "INFO",
            f"{source_label}栏目抓取完成",
            file_path=log_file,
            pages=pages_fetched,
            series=len(series_by_id),
            episodes=len(source_episodes),
            complete_skipped=complete_skipped,
        )

    episodes = []
    for index in range(max((len(items) for items in episodes_by_category), default=0)):
        for items in episodes_by_category:
            if index < len(items):
                episodes.append(items[index])
    app_mod._append_huangguo_short_drama_log(
        "INFO",
        f"{task_label}多栏目抓取完成",
        file_path=log_file,
        pages=pages_fetched,
        series=series_count,
        episodes=len(episodes),
    )
    fetch_err = "; ".join(errors[:3]) if errors and not episodes else ""
    return episodes, pages_fetched, series_count, fetch_err


def _build_local_series_stats(downloaded: dict) -> dict:
    local_series_stats: dict[str, dict] = {}
    for record in downloaded.values():
        if not isinstance(record, dict):
            continue
        record_series_id = str(record.get("series_id") or "").strip()
        if not record_series_id:
            continue
        stats = local_series_stats.setdefault(record_series_id, {"max_episode": 0, "has_file": False})
        episode_number = max(0, _parse_int_default(record.get("episode_number"), 0))
        record_path = str(record.get("path") or "")
        if record_path and os.path.exists(record_path):
            stats["has_file"] = True
            stats["max_episode"] = max(stats["max_episode"], episode_number or 1)
    return local_series_stats


def _series_emby_max_episode(app_mod, emby_titles: dict, series) -> int:
    if not emby_titles:
        return 0
    title = str(getattr(series, "title", "") or "").strip()
    if not title:
        return 0
    entry = emby_titles.get(app_mod._normalize_title_for_match(title))
    if not isinstance(entry, dict):
        return 0
    if entry.get("movie"):
        return 1
    episodes = entry.get("episodes") or set()
    try:
        return max((int(number) for number in episodes), default=0)
    except (TypeError, ValueError):
        return 0


def _huangguo_prepare_episode_directory(
    app_mod,
    runtime_cfg: dict,
    path_signature,
    config_key: str,
    log_file: str,
    task_label: str,
    episode,
    work_lock=None,
):
    if work_lock is not None:
        with work_lock:
            runtime_cfg, path_signature = app_mod._refresh_huangguo_runtime_paths(
                runtime_cfg,
                config_key,
                log_file=log_file,
                task_label=task_label,
                previous_paths=path_signature,
            )
    else:
        runtime_cfg, path_signature = app_mod._refresh_huangguo_runtime_paths(
            runtime_cfg,
            config_key,
            log_file=log_file,
            task_label=task_label,
            previous_paths=path_signature,
        )
    root_save_path = app_mod._resolve_huangguo_episode_save_path(runtime_cfg, episode)
    series_save_path = app_mod._resolve_huangguo_series_save_path(root_save_path, episode)
    os.makedirs(series_save_path, exist_ok=True)
    if config_key == "huangguo_short_drama" and app_mod._huangguo_category_key(
        getattr(episode, "category_url", "")
    ) in ("", "duanju"):
        app_mod._ensure_huangguo_tvshow_nfo(
            series_save_path,
            str(getattr(episode, "series_title", "") or getattr(episode, "title", "") or "黄果短剧"),
            root_save_path=root_save_path,
        )
    return runtime_cfg, path_signature, series_save_path


def _huangguo_sync_missing_marker(app_mod, series_save_path: str, *, remove: bool) -> None:
    try:
        missing_marker = app_mod._huangguo_video_missing_marker_path(series_save_path)
        if remove:
            if os.path.exists(missing_marker):
                os.remove(missing_marker)
        else:
            with open(missing_marker, "a", encoding="utf-8"):
                pass
    except OSError:
        pass


def _huangguo_plan_candidates(
    app_mod,
    *,
    config: dict,
    cfg: dict,
    config_key: str,
    task_label: str,
    log_file: str,
    episodes: list,
    discovered: int,
    emby_inventory: dict,
    state: dict,
    downloaded: dict,
    refresh_state_if_newer,
) -> dict:
    max_episodes = _parse_int_default(cfg.get("max_episodes"), 20)
    candidates = []
    skipped = 0
    covers_downloaded = covers_failed = 0
    emby_skipped = 0
    cover_attempted: set[str] = set()
    download_lock_paths: dict[str, str] = {}
    force_redownload_urls: set[str] = set()
    successful_series_ids: set[str] = set()
    series_candidate_counts: dict[str, int] = {}
    failed_series_ids: set[str] = set()
    runtime_cfg = cfg
    path_signature = None

    for episode in episodes:
        refresh_state_if_newer()
        emby_presence = app_mod._huangguo_emby_presence(emby_inventory, episode)
        if emby_presence == "present":
            recorded = downloaded.get(_huangguo_download_key(getattr(episode, "url", "")))
            recorded_path = str((recorded or {}).get("path") or "")
            recorded_missing = bool(recorded_path and not os.path.exists(recorded_path))
            if recorded_missing:
                emby_file_state, emby_file_path = _emby_episode_file_state(
                    app_mod, emby_inventory, episode
                )
                if emby_file_state == "exists":
                    successful_series_ids.add(str(getattr(episode, "series_id", "") or "").strip())
                    skipped += 1
                    emby_skipped += 1
                    app_mod._append_huangguo_short_drama_log(
                        "INFO",
                        f"{task_label}条目已跳过",
                        file_path=log_file,
                        title=getattr(episode, "title", ""),
                        reason="Emby 库文件在位（本地记录文件已流转清理）",
                        path=emby_file_path,
                    )
                    continue
            else:
                successful_series_ids.add(str(getattr(episode, "series_id", "") or "").strip())
                skipped += 1
                emby_skipped += 1
                app_mod._append_huangguo_short_drama_log(
                    "INFO",
                    f"{task_label}条目已跳过",
                    file_path=log_file,
                    title=getattr(episode, "title", ""),
                    reason="Emby 库已存在",
                )
                continue
            app_mod._append_huangguo_short_drama_log(
                "INFO",
                f"{task_label}记录待补齐",
                file_path=log_file,
                title=getattr(episode, "title", ""),
                reason="Emby 条目残留但库文件已缺失，重新下载",
                path=recorded_path,
            )

        runtime_cfg, path_signature, series_save_path = _huangguo_prepare_episode_directory(
            app_mod,
            runtime_cfg,
            path_signature,
            config_key,
            log_file,
            task_label,
            episode,
        )

        series_id = str(getattr(episode, "series_id", "") or "").strip()
        lock_path = app_mod._huangguo_download_lock_path(series_save_path)
        try:
            with open(lock_path, "a", encoding="utf-8"):
                pass
            download_lock_paths[lock_path] = series_id
        except OSError:
            pass

        if series_id not in cover_attempted:
            cover_attempted.add(series_id)
            cover_record = state.get("covers", {}).get(series_id) if isinstance(state.get("covers"), dict) else None
            cover_before = bool(
                (isinstance(cover_record, dict) and os.path.isfile(str(cover_record.get("path") or "")))
                or os.path.isfile(os.path.join(series_save_path, "poster.jpg"))
            )
            cover_ok, cover_result = app_mod._download_huangguo_series_cover(
                config, episode, series_save_path, state
            )
            if cover_ok:
                if not cover_before:
                    covers_downloaded += 1
                app_mod._append_huangguo_short_drama_log(
                    "INFO", f"{task_label}海报已保存", file_path=log_file, series_id=series_id, path=cover_result
                )
            else:
                covers_failed += 1
                app_mod._append_huangguo_short_drama_log(
                    "WARN", f"{task_label}海报下载失败", file_path=log_file, series_id=series_id, err=cover_result
                )

        record = downloaded.get(_huangguo_download_key(episode.url))
        if isinstance(record, dict) and record.get("path"):
            episode_category_key = app_mod._huangguo_category_key(getattr(episode, "category_url", ""))
            if episode_category_key:
                record["category_key"] = episode_category_key
                record["category_url"] = str(getattr(episode, "category_url", "") or "")
            recorded_path = str(record.get("path"))
            recorded_exists = os.path.exists(recorded_path)
            if recorded_exists:
                is_ai_duanju = config_key == "huangguo_short_drama" and app_mod._huangguo_category_key(
                    getattr(episode, "category_url", "")
                ) in ("", "duanju")
                migrated_path = app_mod._rename_huangguo_download_if_needed(
                    recorded_path,
                    series_save_path,
                    episode,
                    strip_site_id=True,
                    include_episode=is_ai_duanju,
                )
                if migrated_path and migrated_path != recorded_path:
                    record["path"] = migrated_path
                    record["renamed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    recorded_exists = os.path.exists(migrated_path)
            if recorded_exists:
                _huangguo_sync_missing_marker(app_mod, series_save_path, remove=True)
                successful_series_ids.add(series_id)
                skipped += 1
                app_mod._append_huangguo_short_drama_log(
                    "INFO",
                    f"{task_label}条目已跳过",
                    file_path=log_file,
                    title=getattr(episode, "title", ""),
                    reason=(
                        "本地已有下载，Emby 尚未索引，等待文件同步"
                        if emby_presence == "missing"
                        else (
                            "已下载记录（Emby 未配置或查询失败）"
                            if emby_presence == "unknown"
                            else "Emby 库已存在"
                        )
                    ),
                    path=record.get("path") or "",
                )
                continue
            if isinstance(record, dict) and record.get("path") and not recorded_exists:
                record["path_missing"] = True
                record["last_checked_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                app_mod._append_huangguo_short_drama_log(
                    "INFO",
                    f"{task_label}记录待补齐",
                    file_path=log_file,
                    title=getattr(episode, "title", ""),
                    reason="本地文件不存在，Emby 未找到该资源" if emby_presence == "missing" else "本地文件不存在",
                    path=record.get("path") or "",
                )

        candidates.append(episode)
        series_candidate_counts[series_id] = series_candidate_counts.get(series_id, 0) + 1
        app_mod._set_huangguo_progress(
            config_key,
            phase="preparing",
            queued=len(candidates),
            discovered=discovered,
            skipped=skipped,
            current_title=getattr(episode, "title", "") or "",
        )
        app_mod._append_huangguo_short_drama_log(
            "INFO",
            f"{task_label}条目加入下载队列",
            file_path=log_file,
            title=getattr(episode, "title", ""),
            episode_url=getattr(episode, "url", ""),
        )
        if max_episodes > 0 and len(candidates) >= max_episodes:
            break

    app_mod._append_huangguo_short_drama_log(
        "INFO",
        f"{task_label}差异比对完成",
        file_path=log_file,
        checked=skipped + len(candidates),
        emby_existing=emby_skipped,
        missing=len(candidates),
        download_limit=max_episodes,
    )
    return {
        "candidates": candidates,
        "skipped": skipped,
        "covers_downloaded": covers_downloaded,
        "covers_failed": covers_failed,
        "emby_skipped": emby_skipped,
        "download_lock_paths": download_lock_paths,
        "force_redownload_urls": force_redownload_urls,
        "successful_series_ids": successful_series_ids,
        "series_candidate_counts": series_candidate_counts,
        "failed_series_ids": failed_series_ids,
        "runtime_cfg": runtime_cfg,
        "path_signature": path_signature,
    }


def _huangguo_download_with_retries(
    app_mod,
    *,
    worker_downloader,
    cfg: dict,
    config_key: str,
    task_label: str,
    log_file: str,
    proxy,
    episode,
    series_save_path: str,
    current_index: int,
    total_candidates: int,
    force_redownload_urls: set,
):
    progress_callback = app_mod._huangguo_progress_callback(config_key)
    progress_log_state = {"milestone": -1}
    lock_path = app_mod._huangguo_download_lock_path(series_save_path)

    def on_progress(payload):
        if app_mod._get_huangguo_download_control(config_key) == "stopped":
            raise app_mod._HuangguoDownloadAbort()
        try:
            progress_callback(payload)
        except Exception:
            pass
        try:
            os.utime(lock_path, None)
        except OSError:
            pass
        if not isinstance(payload, dict) or str(payload.get("status") or "").lower() != "downloading":
            return
        raw_percent = str(payload.get("_percent_str") or "").replace("%", "").strip()
        try:
            percent = max(0.0, min(100.0, float(raw_percent)))
        except (TypeError, ValueError):
            return
        milestone = int(percent // 10) * 10
        if milestone <= progress_log_state["milestone"] or milestone <= 0:
            return
        progress_log_state["milestone"] = milestone
        app_mod._append_huangguo_short_drama_log(
            "INFO",
            f"{task_label}下载进度",
            file_path=log_file,
            index=current_index,
            total=total_candidates,
            title=getattr(episode, "title", ""),
            percent=f"{percent:.1f}%",
            downloaded_bytes=payload.get("downloaded_bytes") or 0,
            total_bytes=payload.get("total_bytes") or payload.get("total_bytes_estimate") or 0,
            speed=str(payload.get("_speed_str") or "").strip(),
            eta=str(payload.get("_eta_str") or "").strip(),
        )

    app_mod._append_huangguo_short_drama_log(
        "INFO",
        f"{task_label}开始下载",
        file_path=log_file,
        index=current_index,
        total=total_candidates,
        title=getattr(episode, "title", ""),
    )
    result_path = ""
    last_error = ""
    aborted = False
    retry_count = int(cfg.get("retry_count") or 0)
    for attempt in range(retry_count + 1):
        progress_log_state["milestone"] = -1
        app_mod._append_huangguo_short_drama_log(
            "INFO",
            f"{task_label}下载尝试",
            file_path=log_file,
            index=current_index,
            total=total_candidates,
            attempt=attempt + 1,
            attempts=retry_count + 1,
            title=getattr(episode, "title", ""),
        )
        try:
            is_ai_duanju = config_key == "huangguo_short_drama" and app_mod._huangguo_category_key(
                getattr(episode, "category_url", "")
            ) in ("", "duanju")
            download_url = episode.url
            try:
                stream_url = app_mod.resolve_playback_stream_url(episode.url, proxy=proxy or "")
            except Exception:
                stream_url = ""
            if stream_url:
                download_url = stream_url
                app_mod._append_huangguo_short_drama_log(
                    "INFO",
                    f"{task_label}解析播放地址",
                    file_path=log_file,
                    index=current_index,
                    total=total_candidates,
                    title=getattr(episode, "title", ""),
                    url=episode.url,
                )
            result_path = worker_downloader.download_video(
                download_url,
                series_save_path,
                proxy=proxy,
                quality_mode_override=cfg.get("quality_mode"),
                outtmpl_override=app_mod._huangguo_output_template(
                    series_save_path,
                    episode,
                    strip_site_id=True,
                    include_episode=is_ai_duanju,
                ),
                progress_callback=on_progress,
                force_overwrite=episode.url in force_redownload_urls,
                concurrent_fragments_override=cfg.get("concurrent_fragments"),
                http_headers={
                    "Referer": episode.url,
                    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/122 Safari/537.36",
                },
            ) or ""
            if result_path and os.path.exists(result_path):
                break
            last_error = worker_downloader.get_last_error() or "下载器未返回文件"
        except app_mod._HuangguoDownloadAbort:
            aborted = True
            last_error = "已手动停止"
            break
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
        if attempt < retry_count:
            time.sleep(min(5, attempt + 1))
    return result_path, last_error, aborted


def _huangguo_execute_candidates(
    app_mod,
    *,
    config: dict,
    cfg: dict,
    config_key: str,
    task_label: str,
    log_file: str,
    target_state_file: str,
    state: dict,
    downloaded: dict,
    emby_inventory: dict,
    refresh_state_if_newer,
    plan: dict,
) -> dict:
    candidates = plan["candidates"]
    skipped = plan["skipped"]
    emby_skipped = plan["emby_skipped"]
    force_redownload_urls = plan["force_redownload_urls"]
    successful_series_ids = plan["successful_series_ids"]
    series_candidate_counts = plan["series_candidate_counts"]
    failed_series_ids = plan["failed_series_ids"]
    runtime_cfg = plan["runtime_cfg"]
    path_signature = plan["path_signature"]

    proxy = app_mod._build_proxy_url_from_config(config, "downloader")
    success = failed = 0
    app_mod._set_huangguo_progress(
        config_key,
        phase="downloading" if candidates else "completed",
        total=len(candidates),
        processed=0,
        completed=0,
        skipped=skipped,
        failed=0,
        current_index=0,
        current_title="",
        current_percent=0.0,
        downloaded_bytes=0,
        total_bytes=0,
        speed="",
        eta="",
    )
    processed = 0
    download_workers = max(1, min(4, _parse_int_default(cfg.get("download_workers"), 2) or 2))
    work_lock = threading.Lock()
    download_tls = threading.local()
    last_failed_error = ""
    cancelled = 0

    def _worker_downloader():
        inst = getattr(download_tls, "instance", None)
        if inst is None:
            from downloader_module import Downloader as _thread_downloader_cls
            inst = _thread_downloader_cls()
            download_tls.instance = inst
        return inst

    def _mark_series_candidate_done(episode) -> None:
        current_series_id = str(getattr(episode, "series_id", "") or "").strip()
        if current_series_id in series_candidate_counts:
            series_candidate_counts[current_series_id] = max(
                0, series_candidate_counts[current_series_id] - 1
            )
            if (
                series_candidate_counts[current_series_id] == 0
                and current_series_id not in failed_series_ids
            ):
                successful_series_ids.add(current_series_id)

    def _process_candidate(current_index, episode):
        nonlocal processed, success, failed, skipped, emby_skipped, runtime_cfg, path_signature, last_failed_error, cancelled
        if app_mod._get_huangguo_download_control(config_key) == "stopped":
            with work_lock:
                cancelled += 1
            return
        while app_mod._get_huangguo_download_control(config_key) == "paused":
            app_mod._set_huangguo_progress(
                config_key,
                phase="paused",
                current_title=getattr(episode, "title", "") or "",
            )
            time.sleep(2)
        if app_mod._get_huangguo_download_control(config_key) == "stopped":
            with work_lock:
                cancelled += 1
            return

        with work_lock:
            refresh_state_if_newer()
            record = downloaded.get(_huangguo_download_key(episode.url))
            emby_presence = app_mod._huangguo_emby_presence(emby_inventory, episode)

        recorded_path = str((record or {}).get("path") or "")
        recorded_missing = bool(recorded_path and not os.path.exists(recorded_path))
        emby_skip_reason = "Emby 库已存在"
        if emby_presence == "present" and recorded_missing:
            emby_file_state, _emby_file_path = _emby_episode_file_state(
                app_mod, emby_inventory, episode
            )
            if emby_file_state == "exists":
                recorded_missing = False
                emby_skip_reason = "Emby 库文件在位（本地记录文件已流转清理）"

        if emby_presence == "present" and not recorded_missing:
            with work_lock:
                skipped += 1
                emby_skipped += 1
                _mark_series_candidate_done(episode)
                processed += 1
            app_mod._append_huangguo_short_drama_log(
                "INFO",
                f"{task_label}条目已跳过",
                file_path=log_file,
                title=getattr(episode, "title", ""),
                reason=emby_skip_reason,
            )
            app_mod._set_huangguo_progress(
                config_key,
                processed=processed,
                completed=success,
                skipped=skipped,
                failed=failed,
                current_index=current_index,
                current_percent=100.0,
            )
            return

        if (
            isinstance(record, dict)
            and record.get("path")
            and os.path.exists(str(record.get("path")))
            and emby_presence == "unknown"
        ):
            with work_lock:
                skipped += 1
                _mark_series_candidate_done(episode)
                processed += 1
            app_mod._append_huangguo_short_drama_log(
                "INFO",
                f"{task_label}条目已跳过",
                file_path=log_file,
                title=getattr(episode, "title", ""),
                reason="Emby 查询失败，保留本地已下载记录",
                path=record.get("path") or "",
            )
            app_mod._set_huangguo_progress(
                config_key,
                processed=processed,
                completed=success,
                skipped=skipped,
                failed=failed,
                current_index=current_index,
                current_percent=100.0,
            )
            return

        runtime_cfg, path_signature, series_save_path = _huangguo_prepare_episode_directory(
            app_mod,
            runtime_cfg,
            path_signature,
            config_key,
            log_file,
            task_label,
            episode,
            work_lock=work_lock,
        )

        app_mod._set_huangguo_progress(
            config_key,
            phase="downloading",
            total=len(candidates),
            processed=processed,
            completed=success,
            skipped=skipped,
            failed=failed,
            current_index=current_index,
            current_title=getattr(episode, "title", "") or "",
            current_percent=0.0,
            downloaded_bytes=0,
            total_bytes=0,
            speed="",
            eta="",
            last_error="",
            download_workers=download_workers,
        )
        result_path, last_error, aborted = _huangguo_download_with_retries(
            app_mod,
            worker_downloader=_worker_downloader(),
            cfg=cfg,
            config_key=config_key,
            task_label=task_label,
            log_file=log_file,
            proxy=proxy,
            episode=episode,
            series_save_path=series_save_path,
            current_index=current_index,
            total_candidates=len(candidates),
            force_redownload_urls=force_redownload_urls,
        )

        if result_path and os.path.exists(result_path):
            _huangguo_sync_missing_marker(app_mod, series_save_path, remove=True)
            with work_lock:
                downloaded[_huangguo_download_key(episode.url)] = {
                    "url": episode.url,
                    "path": os.path.abspath(result_path),
                    "title": episode.title,
                    "series_id": episode.series_id,
                    "episode_number": episode.episode_number,
                    "category_url": str(getattr(episode, "category_url", "") or ""),
                    "category_key": app_mod._huangguo_category_key(getattr(episode, "category_url", "")),
                    "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
                current_series_id = str(getattr(episode, "series_id", "") or "").strip()
                series_candidate_counts[current_series_id] = max(
                    0, series_candidate_counts.get(current_series_id, 1) - 1
                )
                if series_candidate_counts[current_series_id] == 0:
                    successful_series_ids.add(current_series_id)
                success += 1
                processed += 1
            app_mod._set_huangguo_progress(
                config_key,
                processed=processed,
                completed=success,
                skipped=skipped,
                failed=failed,
                current_index=current_index,
                current_percent=100.0,
                downloaded_bytes=0,
                total_bytes=0,
                speed="",
                eta="",
            )
            app_mod._append_huangguo_short_drama_log(
                "INFO", f"{task_label}下载完成", file_path=log_file, title=episode.title, path=result_path
            )
            with work_lock:
                app_mod._save_huangguo_short_drama_state(state, state_file=target_state_file)
        elif aborted:
            _huangguo_sync_missing_marker(app_mod, series_save_path, remove=False)
            with work_lock:
                cancelled += 1
                processed += 1
            app_mod._set_huangguo_progress(
                config_key,
                processed=processed,
                completed=success,
                skipped=skipped,
                failed=failed,
                current_index=current_index,
                current_percent=0.0,
                last_error="已手动停止",
            )
            app_mod._append_huangguo_short_drama_log(
                "INFO", f"{task_label}下载已停止", file_path=log_file, title=episode.title, url=episode.url
            )
        else:
            _huangguo_sync_missing_marker(app_mod, series_save_path, remove=False)
            with work_lock:
                failed_series_ids.add(str(getattr(episode, "series_id", "") or "").strip())
                failed += 1
                processed += 1
                last_failed_error = last_error or "下载失败"
            app_mod._set_huangguo_progress(
                config_key,
                processed=processed,
                completed=success,
                skipped=skipped,
                failed=failed,
                current_index=current_index,
                current_percent=0.0,
                last_error=last_error or "下载失败",
            )
            app_mod._append_huangguo_short_drama_log(
                "WARN",
                f"{task_label}下载失败",
                file_path=log_file,
                title=episode.title,
                url=episode.url,
                err=last_error,
            )

    if download_workers <= 1 or len(candidates) <= 1:
        for current_index, episode in enumerate(candidates, start=1):
            _process_candidate(current_index, episode)
    else:
        app_mod._append_huangguo_short_drama_log(
            "INFO",
            f"{task_label}并行下载已启用",
            file_path=log_file,
            workers=download_workers,
            total=len(candidates),
        )
        with ThreadPoolExecutor(max_workers=download_workers, thread_name_prefix="huangguo-dl") as executor:
            futures = [
                executor.submit(_process_candidate, current_index, episode)
                for current_index, episode in enumerate(candidates, start=1)
            ]
            for future in futures:
                try:
                    future.result()
                except Exception as exc:
                    app_mod._append_huangguo_short_drama_log(
                        "ERROR",
                        f"{task_label}下载工作线程异常",
                        file_path=log_file,
                        err=f"{type(exc).__name__}: {exc}",
                    )

    return {
        "success": success,
        "failed": failed,
        "skipped": skipped,
        "emby_skipped": emby_skipped,
        "processed": processed,
        "cancelled": cancelled,
        "last_failed_error": last_failed_error,
    }


def run_huangguo_short_drama_once(
    app_mod,
    config: dict,
    *,
    state_file: str | None = None,
    log_file: str | None = None,
    task_label: str = "黄果短剧",
    config_key: str = "huangguo_short_drama",
) -> dict:
    raw_cfg = (config or {}).get(config_key)
    cfg = (
        app_mod._normalize_huangguo_ai_huanlian_config(raw_cfg)
        if config_key == "huangguo_ai_huanlian"
        else app_mod._normalize_huangguo_ai_mogai_config(raw_cfg)
        if config_key == "huangguo_ai_mogai"
        else app_mod._normalize_huangguo_short_drama_config(raw_cfg)
    )
    progress_started_at = app_mod._format_scheduler_ts(time.time())
    app_mod._set_huangguo_download_control(config_key, "running")
    stale_markers_removed = app_mod._cleanup_stale_huangguo_markers(cfg)
    app_mod._set_huangguo_progress(
        config_key,
        phase="checking_emby",
        total=0,
        processed=0,
        completed=0,
        skipped=0,
        failed=0,
        current_index=0,
        current_title="",
        current_percent=0.0,
        downloaded_bytes=0,
        total_bytes=0,
        speed="",
        eta="",
        last_error="",
        started_at=progress_started_at,
        stale_markers_removed=stale_markers_removed,
    )
    app_mod._append_huangguo_short_drama_log(
        "INFO",
        f"{task_label}任务开始",
        file_path=log_file,
        category_urls=",".join(cfg.get("category_urls") or [cfg.get("category_url")]),
        columns=",".join(
            app_mod.HUANGGUO_CATEGORY_LABELS.get(key, key)
            for key in (cfg.get("enabled_categories") or app_mod.HUANGGUO_CATEGORY_KEYS)
        ),
        max_episodes=(cfg.get("max_episodes") if cfg.get("max_episodes") is not None else 20),
        incremental_only=bool(cfg.get("incremental_only")),
    )
    if stale_markers_removed:
        app_mod._append_huangguo_short_drama_log(
            "INFO",
            f"{task_label}清理残留下载标记",
            file_path=log_file,
            count=stale_markers_removed,
        )

    target_state_file = state_file or app_mod.HUANGGUO_SHORT_DRAMA_STATE_FILE
    state = app_mod._load_huangguo_short_drama_state(state_file=target_state_file)
    downloaded = state.setdefault("downloaded", {})
    # One-shot migration: older releases keyed records by the full URL,
    # which broke every time the site rotated hosts.
    downloaded, migrated = _normalize_downloaded_keys(downloaded)
    state["downloaded"] = downloaded
    if migrated:
        try:
            state["generation"] = max(0, _parse_int_default(state.get("generation"), 0)) + 1
        except Exception:
            state["generation"] = 1
        try:
            app_mod._save_huangguo_short_drama_state(state, state_file=target_state_file)
            app_mod._append_huangguo_short_drama_log(
                "INFO",
                f"{task_label}下载记录域名归一化迁移完成",
                file_path=log_file,
                entries=len(downloaded),
            )
        except Exception:
            pass
    state_generation = max(0, _parse_int_default(state.get("generation"), 0))

    def refresh_state_if_newer() -> bool:
        nonlocal state, downloaded, state_generation
        with app_mod._HUANGGUO_STATE_FILE_LOCK:
            latest = app_mod._load_huangguo_short_drama_state(state_file=target_state_file)
        latest_generation = max(0, _parse_int_default(latest.get("generation"), 0))
        if latest_generation <= state_generation:
            return False
        state = latest
        downloaded = state.setdefault("downloaded", {})
        state_generation = latest_generation
        return True

    app_mod._set_huangguo_progress(
        config_key,
        phase="checking_emby",
        current_title="正在读取黄果独立 Emby 媒体库",
    )
    emby_inventory = app_mod._huangguo_fetch_emby_inventory(
        config,
        cfg,
        None,
        log_file=log_file,
        task_label=task_label,
    )
    app_mod._set_huangguo_progress(
        config_key,
        phase="fetching",
        current_title="正在读取黄果目录",
    )
    local_series_stats = _build_local_series_stats(downloaded)
    emby_titles = emby_inventory.get("titles") or {}

    def known_series_lookup(series, category_url: str = "") -> bool:
        series_id = str(getattr(series, "series_id", "") or "").strip()
        stats = local_series_stats.get(series_id) or {}
        have_local = int(stats.get("max_episode") or 0) if stats.get("has_file") else 0
        have_emby = _series_emby_max_episode(app_mod, emby_titles, series)
        if app_mod._huangguo_category_key(category_url) not in ("", "duanju"):
            return max(have_local, have_emby) >= 1
        advertised = max(0, int(getattr(series, "latest_episode", 0) or 0))
        if advertised <= 0:
            return False
        return max(have_local, have_emby) >= advertised

    episodes, pages, series_count, fetch_err = app_mod._fetch_huangguo_short_drama_episodes(
        config,
        cfg,
        log_file=log_file,
        task_label=task_label,
        known_series_lookup=known_series_lookup,
    )
    app_mod._set_huangguo_progress(
        config_key,
        phase="comparing",
        discovered=len(episodes or []),
        current_title="正在与 Emby 独立媒体库做差异比对",
        current_percent=0.0,
    )
    if fetch_err:
        app_mod._append_huangguo_short_drama_log(
            "ERROR", f"{task_label}任务抓取失败", file_path=log_file, err=fetch_err
        )
        app_mod._set_huangguo_progress(config_key, phase="error", last_error=fetch_err, current_title="")
        return {
            "pages": pages,
            "series": series_count,
            "discovered": 0,
            "candidates": 0,
            "downloaded": 0,
            "skipped": 0,
            "failed": 1,
            "covers_downloaded": 0,
            "covers_failed": 0,
            "message": fetch_err,
        }

    discovered = len(episodes)
    app_mod._append_huangguo_short_drama_log(
        "INFO",
        f"{task_label}候选集统计",
        file_path=log_file,
        pages=pages,
        series=series_count,
        discovered=discovered,
    )
    app_mod._append_huangguo_short_drama_log(
        "INFO",
        f"{task_label}开始差异比对",
        file_path=log_file,
        huangguo_items=discovered,
        emby_media_items=emby_inventory.get("media_items", 0),
        emby_titles=len(emby_inventory.get("titles") or {}),
    )
    plan = _huangguo_plan_candidates(
        app_mod,
        config=config,
        cfg=cfg,
        config_key=config_key,
        task_label=task_label,
        log_file=log_file,
        episodes=episodes,
        discovered=discovered,
        emby_inventory=emby_inventory,
        state=state,
        downloaded=downloaded,
        refresh_state_if_newer=refresh_state_if_newer,
    )
    candidates = plan["candidates"]
    covers_downloaded = plan["covers_downloaded"]
    covers_failed = plan["covers_failed"]
    download_lock_paths = plan["download_lock_paths"]

    exec_stats = _huangguo_execute_candidates(
        app_mod,
        config=config,
        cfg=cfg,
        config_key=config_key,
        task_label=task_label,
        log_file=log_file,
        target_state_file=target_state_file,
        state=state,
        downloaded=downloaded,
        emby_inventory=emby_inventory,
        refresh_state_if_newer=refresh_state_if_newer,
        plan=plan,
    )
    success = exec_stats["success"]
    failed = exec_stats["failed"]
    skipped = exec_stats["skipped"]
    emby_skipped = exec_stats["emby_skipped"]
    processed = exec_stats["processed"]
    cancelled = exec_stats["cancelled"]
    last_failed_error = exec_stats["last_failed_error"]

    app_mod._save_huangguo_short_drama_state(state, state_file=target_state_file)
    for lock_path in download_lock_paths:
        try:
            if os.path.exists(lock_path):
                os.remove(lock_path)
        except OSError:
            pass

    was_stopped = app_mod._get_huangguo_download_control(config_key) == "stopped" and (
        cancelled > 0 or processed < len(candidates)
    )
    if was_stopped:
        app_mod._append_huangguo_short_drama_log(
            "WARN",
            f"{task_label}任务已手动停止",
            file_path=log_file,
            processed=processed,
            total=len(candidates),
            cancelled=cancelled,
        )

    result = {
        "pages": pages,
        "series": series_count,
        "discovered": discovered,
        "candidates": len(candidates),
        "downloaded": success,
        "skipped": skipped,
        "failed": failed,
        "cancelled": cancelled,
        "stopped": was_stopped,
        "covers_downloaded": covers_downloaded,
        "covers_failed": covers_failed,
        "emby_skipped": emby_skipped,
        "message": (
            f"抓取 {series_count} 部条目、发现 {discovered} 集，Emby 已有跳过 {emby_skipped}，"
            f"海报新增 {covers_downloaded}，本轮下载 {success}，跳过 {skipped}，失败 {failed}"
            + (f"，手动停止 {cancelled}" if cancelled else "")
        ),
    }
    log_result = dict(result)
    log_result["summary"] = log_result.pop("message", "")
    app_mod._append_huangguo_short_drama_log(
        "INFO" if not failed else "WARN", f"{task_label}任务完成", file_path=log_file, **log_result
    )
    app_mod._set_huangguo_progress(
        config_key,
        phase="stopped" if was_stopped else "completed",
        total=len(candidates),
        processed=processed,
        completed=success,
        skipped=skipped,
        failed=failed,
        current_index=len(candidates),
        current_title="",
        current_percent=100.0,
        downloaded_bytes=0,
        total_bytes=0,
        speed="",
        eta="",
        last_error="" if not failed else (last_failed_error or "下载失败"),
        stale_markers_removed=stale_markers_removed,
    )
    return result
