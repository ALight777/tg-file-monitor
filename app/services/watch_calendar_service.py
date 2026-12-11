"""Watch calendar view builder, subscription loader, and Emby episode state service.

Extracted from ``app/app.py`` while preserving full symbol compatibility via
re-exports in ``app/app.py``.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed


def _app():
    mod = sys.modules.get("app.app")
    if mod is None:
        import app.app as mod
    return mod


def _watch_calendar_month(raw_month: str = "") -> dict:
    today = datetime.date.today()
    text = str(raw_month or "").strip()
    match = re.fullmatch(r"(\d{4})-(\d{1,2})", text)
    if match:
        try:
            year = int(match.group(1))
            month = int(match.group(2))
            first_day = datetime.date(year, month, 1)
        except Exception:
            first_day = today.replace(day=1)
    else:
        first_day = today.replace(day=1)

    if first_day.month == 12:
        next_first = datetime.date(first_day.year + 1, 1, 1)
    else:
        next_first = datetime.date(first_day.year, first_day.month + 1, 1)
    if first_day.month == 1:
        prev_first = datetime.date(first_day.year - 1, 12, 1)
    else:
        prev_first = datetime.date(first_day.year, first_day.month - 1, 1)

    last_day = next_first - datetime.timedelta(days=1)
    grid_start = first_day - datetime.timedelta(days=first_day.weekday())
    grid_end = last_day + datetime.timedelta(days=6 - last_day.weekday())
    return {
        "key": first_day.strftime("%Y-%m"),
        "label": f"{first_day.year}年{first_day.month}月",
        "first": first_day,
        "last": last_day,
        "grid_start": grid_start,
        "grid_end": grid_end,
        "previous": prev_first.strftime("%Y-%m"),
        "next": next_first.strftime("%Y-%m"),
        "today": today,
    }


def _watch_calendar_subscription_items(drama_cfg: dict) -> tuple[list, str]:
    runtime = _app()._resolve_moviepilot_sync_runtime(drama_cfg or {})
    if not runtime.get("enabled"):
        return [], "MoviePilot 同步未启用"
    base_url = str(runtime.get("base_url") or "").strip().rstrip("/")
    api_token = str(runtime.get("api_token") or "").strip()
    if not base_url or not api_token:
        return [], "MoviePilot 地址或 API Token 未配置"
    try:
        response = _app()._requests_get(
            f"{base_url}/api/v1/subscribe/list",
            params={"token": api_token},
            timeout=int(runtime.get("timeout") or 15),
            proxy_scope="service",
        )
    except Exception as exc:
        return [], f"MoviePilot 订阅列表请求失败：{type(exc).__name__}"
    status = int(getattr(response, "status_code", 0) or 0)
    try:
        payload = response.json()
    except Exception:
        payload = None
    if status >= 400:
        detail = ""
        if isinstance(payload, dict):
            detail = str(payload.get("detail") or payload.get("message") or "").strip()
        return [], f"MoviePilot 订阅列表请求失败：HTTP {status}{(' ' + detail) if detail else ''}"
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict) and isinstance(payload.get("data"), list):
        items = payload.get("data") or []
    else:
        return [], "MoviePilot 订阅列表响应格式异常"
    return [item for item in items if isinstance(item, dict)], ""


def _watch_calendar_local_titles() -> list:
    """本机追剧名单标题（追剧总名单 drama_library.json 的有效条目）。"""
    data = _app().drama_library.load_library(_app().DRAMA_LIBRARY_FILE)
    fallback_titles = []
    seen = set()
    for item in _app().drama_library.active_items(data):
        title = str(item.get('title') or "").strip()
        norm = _app()._normalize_title_for_match(title)
        if title and norm and norm not in seen:
            seen.add(norm)
            fallback_titles.append(title)
            if len(fallback_titles) >= 160:
                break
    return fallback_titles


def _watch_calendar_local_subscription_items(drama_cfg: dict, titles: list) -> tuple[list, str]:
    tmdb_api_key = str(drama_cfg.get("tmdb_api_key") or os.environ.get("TMDB_API_KEY") or "").strip()
    language = str(drama_cfg.get("tmdb_language") or "zh-CN").strip() or "zh-CN"
    if not tmdb_api_key:
        return [], "TMDB API Key 未配置"

    def _resolve_title(title: str) -> list:
        ids = _app()._tmdb_search_ids(tmdb_api_key, title, "", "tv", language=language)
        if not ids:
            return []
        detail = _app()._tmdb_fetch_tv_detail(tmdb_api_key, str(ids[0]), language=language)
        if not isinstance(detail, dict):
            return []
        seasons = [
            season for season in (detail.get("seasons") or [])
            if isinstance(season, dict) and _watch_calendar_int(season.get("season_number")) > 0
        ]
        if not seasons:
            return []
        seasons.sort(key=lambda item: _watch_calendar_int(item.get("season_number")))
        latest = seasons[-1]
        season_number = _watch_calendar_int(latest.get("season_number"), 1)
        poster_path = str(latest.get("poster_path") or detail.get("poster_path") or "").strip()
        first_air_date = str(detail.get("first_air_date") or "").strip()
        return [{
            "id": f"local:{ids[0]}:{season_number}",
            "name": str(detail.get("name") or title).strip() or title,
            "type": "电视剧",
            "tmdbid": ids[0],
            "season": season_number,
            "year": first_air_date[:4],
            "poster": f"https://image.tmdb.org/t/p/w342{poster_path}" if poster_path else "",
            "total_episode": max(0, _watch_calendar_int(latest.get("episode_count"))),
            "completed_episode": 0,
            "lack_episode": None,
            "_library_known": False,
            "_local_title": title,
        }]

    resolved = []
    if titles:
        with ThreadPoolExecutor(max_workers=min(8, len(titles))) as executor:
            futures = [executor.submit(_resolve_title, title) for title in titles]
            for future in as_completed(futures):
                try:
                    resolved.extend(future.result())
                except Exception:
                    continue
    if not resolved:
        return [], "本机追剧白名单未匹配到 TMDB 电视剧"
    return resolved, ""


def _drama_emby_library_states(config: dict, items: list, *, force_refresh=False) -> dict:
    emby_cfg = (config.get('drama_calendar') or {}).get('emby_gap_fill') or {}
    base_url = str(emby_cfg.get('base_url') or '').strip().rstrip('/')
    api_key = str(emby_cfg.get('api_key') or '').strip()
    unknown = {'state': 'unknown', 'label': 'Emby 未配置', 'episodes': [], 'count': 0}
    if not base_url or not api_key:
        return {_app().drama_subscriptions.library_key(item): dict(unknown) for item in items}
    signature = hashlib.sha256(json.dumps([base_url, api_key, emby_cfg.get('user_id'), emby_cfg.get('path_prefixes') or '']).encode()).hexdigest()
    results, pending = {}, []
    for item in items:
        key = _app().drama_subscriptions.library_key(item)
        # 不含 total_episode：它只是展示用，海报异步回填后会变化，参与键会导致缓存反复失效、角标永远「查询中」。
        cache_key = ('emby-library', signature, key)
        cached = None if force_refresh else _app()._cache_get(_app()._DRAMA_SUBSCRIPTIONS_CACHE, _app()._DRAMA_SUBSCRIPTIONS_CACHE_LOCK, cache_key, 60)
        if cached is not None:
            results[key] = cached
        else:
            pending.append((item, key, cache_key))
    if not pending:
        return results
    user_id = ''
    if emby_cfg.get('user_id'):
        user_id, error = _app()._emby_resolve_user_id(base_url, api_key, emby_cfg['user_id'], timeout=12)
        if not user_id:
            results.update({key: {**unknown, 'label': 'Emby 暂时无法连接'} for _, key, _ in pending})
            return results

    def fetch(entry):
        item, key, cache_key = entry
        status = _app().drama_subscriptions.emby_library_status(
            _app()._emby_request_json, base_url, api_key, user_id, item,
            path_prefixes=_app()._parse_emby_path_prefixes(emby_cfg.get('path_prefixes')))
        if status['state'] != 'unknown':
            _app()._cache_set(_app()._DRAMA_SUBSCRIPTIONS_CACHE, _app()._DRAMA_SUBSCRIPTIONS_CACHE_LOCK, cache_key, status, max_items=1024)
        return key, status

    with ThreadPoolExecutor(max_workers=min(6, len(pending))) as executor:
        results.update(executor.map(fetch, pending))
    return results


def _watch_calendar_emby_episode_map(config: dict, subscriptions: list) -> dict:
    drama_cfg = config.get("drama_calendar") if isinstance(config.get("drama_calendar"), dict) else {}
    emby_cfg = drama_cfg.get("emby_gap_fill") if isinstance(drama_cfg.get("emby_gap_fill"), dict) else {}
    base_url = str(emby_cfg.get("base_url") or "").strip().rstrip("/")
    api_key = str(emby_cfg.get("api_key") or "").strip()
    if not base_url or not api_key or not subscriptions:
        return {}
    user_id, _ = _app()._emby_resolve_user_id(base_url, api_key, emby_cfg.get("user_id") or "", timeout=12)
    if not user_id:
        return {}
    library_ids = _app()._parse_emby_library_ids(emby_cfg.get("library_ids") or emby_cfg.get("gap_fill_library_ids") or "")
    path_prefixes = _app()._parse_emby_path_prefixes(emby_cfg.get("path_prefixes"))
    series_items, _ = _app()._emby_fetch_series_items(base_url, api_key, user_id, library_ids, 0)
    if not series_items:
        return {}

    wanted_tmdb_ids = {_app().drama_subscriptions.tmdb_id(item) for item in subscriptions}
    wanted_titles = {
        _app()._normalize_title_for_match(item.get("_local_title") or item.get("name") or "")
        for item in subscriptions
    }
    matched_series = []
    for series in series_items:
        if not isinstance(series, dict):
            continue
        provider_ids = series.get("ProviderIds") if isinstance(series.get("ProviderIds"), dict) else {}
        tmdb_id = _watch_calendar_int(provider_ids.get("Tmdb") or provider_ids.get("TMDB"))
        title_norm = _app()._normalize_title_for_match(series.get("Name") or "")
        if (tmdb_id and tmdb_id in wanted_tmdb_ids) or (title_norm and title_norm in wanted_titles):
            matched_series.append(series)

    def _fetch_series(series: dict) -> dict:
        series_id = str(series.get("Id") or "").strip()
        if not series_id:
            return {}
        episodes, _ = _app()._emby_fetch_episode_items(base_url, api_key, user_id, series_id)
        episodes = _app()._emby_filter_items_by_path_prefixes(episodes, path_prefixes)
        provider_ids = series.get("ProviderIds") if isinstance(series.get("ProviderIds"), dict) else {}
        tmdb_id = _watch_calendar_int(provider_ids.get("Tmdb") or provider_ids.get("TMDB"))
        title_norm = _app()._normalize_title_for_match(series.get("Name") or "")
        grouped = {}
        for episode in episodes:
            if not isinstance(episode, dict):
                continue
            if episode.get("IsMissing") is True or str(episode.get("LocationType") or "").strip().lower() in ("virtual", "missing"):
                continue
            season = _watch_calendar_int(episode.get("ParentIndexNumber"))
            number = _watch_calendar_int(episode.get("IndexNumber"))
            if season > 0 and number > 0:
                grouped.setdefault(season, set()).add(number)
        result = {}
        for season, numbers in grouped.items():
            if tmdb_id:
                result[("tmdb", tmdb_id, season)] = sorted(numbers)
            if title_norm:
                result[("title", title_norm, season)] = sorted(numbers)
        return result

    episode_map = {}
    if matched_series:
        with ThreadPoolExecutor(max_workers=min(6, len(matched_series))) as executor:
            futures = [executor.submit(_fetch_series, series) for series in matched_series]
            for future in as_completed(futures):
                try:
                    episode_map.update(future.result())
                except Exception:
                    continue
    return episode_map


def _watch_calendar_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return int(default)


def _watch_calendar_episode_numbers(value) -> list:
    numbers = []

    def _walk(node):
        if isinstance(node, dict):
            for key, item in node.items():
                if str(item or "").strip() == "100":
                    num = _watch_calendar_int(key)
                    if num > 0:
                        numbers.append(num)
                elif isinstance(item, (dict, list, tuple, set)):
                    _walk(item)
        elif isinstance(node, (list, tuple, set)):
            for item in node:
                _walk(item)
        elif isinstance(node, (int, float)) and not isinstance(node, bool):
            num = _watch_calendar_int(node)
            if num > 0:
                numbers.append(num)
        elif isinstance(node, str):
            for raw in re.findall(r"\d+", node):
                num = _watch_calendar_int(raw)
                if num > 0:
                    numbers.append(num)

    _walk(value)
    return sorted(set(numbers))


def _watch_calendar_relative_time(raw_value) -> str:
    text = str(raw_value or "").strip()
    if not text:
        return ""
    parsed = None
    for candidate in (text, text.replace("Z", "+00:00")):
        try:
            parsed = datetime.datetime.fromisoformat(candidate)
            break
        except Exception:
            continue
    if parsed is None:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                parsed = datetime.datetime.strptime(text[:19], fmt)
                break
            except Exception:
                continue
    if parsed is None:
        return text[:16]
    if parsed.tzinfo is not None:
        now = datetime.datetime.now(parsed.tzinfo)
    else:
        now = datetime.datetime.now()
    seconds = max(0, int((now - parsed).total_seconds()))
    if seconds < 60:
        return "刚刚"
    if seconds < 3600:
        return f"{seconds // 60}分钟前"
    if seconds < 86400:
        return f"{seconds // 3600}小时前"
    days = seconds // 86400
    if days < 30:
        return f"{days}天前"
    return parsed.strftime("%Y-%m-%d")


def _watch_calendar_episode_label(numbers: list) -> str:
    values = sorted(set(_watch_calendar_int(value) for value in (numbers or []) if _watch_calendar_int(value) > 0))
    if not values:
        return ""
    ranges = []
    start = previous = values[0]
    for value in values[1:]:
        if value == previous + 1:
            previous = value
            continue
        ranges.append(str(start) if start == previous else f"{start}-{previous}")
        start = previous = value
    ranges.append(str(start) if start == previous else f"{start}-{previous}")
    return "第" + ", ".join(ranges) + "集"


def _watch_calendar_library_meta(subscribe: dict, episode_numbers: list) -> dict:
    total = max(0, _watch_calendar_int(subscribe.get("total_episode")))
    completed = max(0, _watch_calendar_int(subscribe.get("completed_episode")))
    if subscribe.get("lack_episode") is not None and total > 0:
        library_count = max(0, min(total, total - max(0, _watch_calendar_int(subscribe.get("lack_episode")))))
    else:
        library_count = min(total, completed) if total > 0 else completed

    best_version = subscribe.get("best_version") in (True, 1, "1", "true", "True", "on")
    explicit_numbers = _watch_calendar_episode_numbers(subscribe.get("_library_episode_numbers"))
    if '_library_episode_numbers' in subscribe:
        library_numbers = explicit_numbers
        library_count = len(explicit_numbers)
    elif best_version:
        library_numbers = _watch_calendar_episode_numbers(subscribe.get("episode_priority"))
    else:
        library_numbers = _watch_calendar_episode_numbers(subscribe.get("note"))

    if subscribe.get("_library_known") is False:
        return {
            "state": "unknown",
            "library_episode": 0,
            "lack_episode": 0,
            "total_episode": total,
            "updated_text": "",
        }

    target_numbers = [number for number in episode_numbers if number > 0]
    if not target_numbers or library_count <= 0:
        state = "none"
    else:
        if library_numbers:
            matched = len([number for number in target_numbers if number in library_numbers])
        else:
            matched = len([number for number in target_numbers if number <= library_count])
        state = "complete" if matched == len(target_numbers) else "partial" if matched > 0 else "none"
    return {
        "state": state,
        "library_episode": library_count,
        "lack_episode": max(0, total - library_count) if total > 0 else max(0, _watch_calendar_int(subscribe.get("lack_episode"))),
        "total_episode": total,
        "updated_text": 'Emby 实时核对' if subscribe.get('_library_source') == 'emby' else _watch_calendar_relative_time(subscribe.get("last_update")),
    }


def _watch_calendar_build_event(subscribe: dict, season_detail: dict, episodes: list, date_key: str) -> dict:
    episode_numbers = sorted({
        _watch_calendar_int(episode.get("episode_number"))
        for episode in episodes
        if isinstance(episode, dict) and _watch_calendar_int(episode.get("episode_number")) > 0
    })
    library = _watch_calendar_library_meta(subscribe, episode_numbers)
    episode_titles = [str(episode.get("name") or "").strip() for episode in episodes if isinstance(episode, dict)]
    episode_titles = [title for title in episode_titles if title]
    poster = str(subscribe.get("poster") or "").strip()
    if not poster:
        poster_path = str(season_detail.get("poster_path") or "").strip()
        if poster_path:
            poster = f"https://image.tmdb.org/t/p/w342{poster_path}"
    runtime = next(
        (_watch_calendar_int(episode.get("runtime")) for episode in episodes if isinstance(episode, dict) and _watch_calendar_int(episode.get("runtime")) > 0),
        0,
    )
    return {
        "id": str(subscribe.get("id") or ""),
        "date": date_key,
        "title": str(subscribe.get("name") or "未命名剧集").strip(),
        "year": str(subscribe.get("year") or "").strip(),
        "poster": poster,
        "season": max(1, _watch_calendar_int(subscribe.get("season"), 1)),
        "episode_numbers": episode_numbers,
        "episode_label": _watch_calendar_episode_label(episode_numbers),
        "episode_title": episode_titles[0] if len(episode_titles) == 1 else " / ".join(episode_titles[:3]),
        "runtime": runtime,
        **library,
    }


def _build_watch_calendar_view(config: dict, raw_month: str = "", *, force_refresh: bool = False) -> dict:
    month = _watch_calendar_month(raw_month)
    drama_cfg = config.get("drama_calendar") if isinstance(config.get("drama_calendar"), dict) else {}
    runtime = _app()._resolve_moviepilot_sync_runtime(drama_cfg)
    local_titles = _app()._watch_calendar_local_titles()
    moviepilot_ready = bool(runtime.get("enabled") and runtime.get("base_url") and runtime.get("api_token"))
    tmdb_api_key = str(drama_cfg.get("tmdb_api_key") or os.environ.get("TMDB_API_KEY") or "").strip()
    language = str(drama_cfg.get("tmdb_language") or "zh-CN").strip() or "zh-CN"
    config_sig = hashlib.sha1(
        f"{runtime.get('base_url')}|{runtime.get('api_token')}|{tmdb_api_key}|{language}|{json.dumps(drama_cfg.get('emby_gap_fill') or {}, sort_keys=True)}|{'|'.join(local_titles)}".encode("utf-8", errors="ignore")
    ).hexdigest()[:16]
    cache_key = (month["key"], config_sig)
    if not force_refresh:
        cached = _app()._cache_get(_app()._WATCH_CALENDAR_CACHE, _app()._WATCH_CALENDAR_CACHE_LOCK, cache_key, 60)
        if isinstance(cached, dict):
            return cached

    base_result = {
        "success": False,
        "configured": bool(tmdb_api_key),
        "source": "",
        "source_label": "",
        "month": month["key"],
        "month_label": month["label"],
        "previous_month": month["previous"],
        "next_month": month["next"],
        "today": month["today"].isoformat(),
        "weekdays": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"],
        "days": [],
        "summary": {"subscriptions": 0, "events": 0, "in_library": 0, "upcoming": 0},
        "error": "",
    }
    if not tmdb_api_key:
        base_result["error"] = "请先在追剧配置中心配置 TMDB API Key。"
        return base_result

    subscriptions = []
    error = ""

    def _enrich_local_subscriptions(items: list) -> list:
        if not items:
            return items
        base_result["source"] = "local"
        base_result["source_label"] = "本机追剧白名单"
        return items

    if moviepilot_ready:
        subscriptions, error = _app()._watch_calendar_subscription_items(drama_cfg)
        if subscriptions:
            base_result["source"] = "moviepilot"
            base_result["source_label"] = "MoviePilot 订阅"
    if not subscriptions and local_titles:
        subscriptions, local_error = _app()._watch_calendar_local_subscription_items(drama_cfg, local_titles)
        error = local_error or error
        if subscriptions:
            subscriptions = _enrich_local_subscriptions(subscriptions)
    if not subscriptions:
        source_sig_payload = {
            "source": drama_cfg.get("source"),
            "home_url": drama_cfg.get("home_url"),
            "post_url": drama_cfg.get("post_url"),
            "whitelist": drama_cfg.get("calendar_whitelist_keywords"),
            "blacklist": drama_cfg.get("calendar_blacklist_keywords"),
            "exclude_short_drama": drama_cfg.get("exclude_short_drama"),
        }
        source_sig = hashlib.sha1(
            json.dumps(source_sig_payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8", errors="ignore")
        ).hexdigest()[:16]
        source_cache_key = ("watch-calendar-source-titles", source_sig)
        refreshed_titles = None if force_refresh else _app()._cache_get(
            _app()._WATCH_CALENDAR_CACHE,
            _app()._WATCH_CALENDAR_CACHE_LOCK,
            source_cache_key,
            30 * 60,
        )
        source_error = ""
        if not isinstance(refreshed_titles, list):
            try:
                source_ok, source_map, source_error = _app()._run_drama_calendar_source_map(drama_cfg)
            except Exception as exc:
                source_ok, source_map, source_error = False, {}, f"{type(exc).__name__}: {exc}"
            refreshed_titles = (source_map or {}).get("calendar") if source_ok and isinstance(source_map, dict) else []
            if isinstance(refreshed_titles, list) and refreshed_titles:
                _app()._cache_set(
                    _app()._WATCH_CALENDAR_CACHE,
                    _app()._WATCH_CALENDAR_CACHE_LOCK,
                    source_cache_key,
                    refreshed_titles,
                    max_items=_app()._WATCH_CALENDAR_CACHE_MAX_ITEMS,
                )
        refreshed_titles = [str(title or "").strip() for title in (refreshed_titles or []) if str(title or "").strip()]
        if refreshed_titles:
            subscriptions, local_error = _app()._watch_calendar_local_subscription_items(drama_cfg, refreshed_titles[:160])
            error = local_error or error
            if subscriptions:
                subscriptions = _enrich_local_subscriptions(subscriptions)
                base_result["source_label"] = base_result["source_label"].replace("本机追剧白名单", "本机追剧源")
        elif source_error:
            error = str(source_error)
    if not subscriptions:
        if not local_titles and not moviepilot_ready:
            error = "未配置 MoviePilot，且本机追剧白名单为空。"
        base_result["error"] = error or "没有可用于生成日历的电视剧订阅。"
        return base_result
    tv_subscriptions = []
    seen_subscriptions = set()
    for item in subscriptions:
        if not _app()._is_moviepilot_tv_type(item.get("type")):
            continue
        tmdb_id = _app().drama_subscriptions.tmdb_id(item)
        season = _watch_calendar_int(item.get("season"), 1)
        sub_id = str(item.get("id") or f"{tmdb_id}:{season}")
        if tmdb_id <= 0 or season <= 0 or sub_id in seen_subscriptions:
            continue
        seen_subscriptions.add(sub_id)
        tv_subscriptions.append(item)
        if len(tv_subscriptions) >= 160:
            break

    emby_cfg = drama_cfg.get('emby_gap_fill') or {}
    if tv_subscriptions and emby_cfg.get('base_url') and emby_cfg.get('api_key'):
        cards = _app().drama_subscriptions.subscription_cards(tv_subscriptions)
        library_states = _app()._drama_emby_library_states(config, cards, force_refresh=force_refresh)
        for item in tv_subscriptions:
            key = _app().drama_subscriptions.library_key({'media_type': 'tv', 'tmdb_id': _app().drama_subscriptions.tmdb_id(item), 'season': item.get('season', 1)})
            status = library_states.get(key) or {'state': 'unknown', 'episodes': []}
            item['_library_known'] = status['state'] != 'unknown'
            item['_library_episode_numbers'] = status['episodes']
            item['_library_source'] = 'emby'
        base_result['source_label'] += ' + Emby'
    else:
        for item in tv_subscriptions:
            item['_library_known'] = False

    events_by_date = {}

    def _fetch_subscription_events(subscribe: dict) -> list:
        tmdb_id = _app().drama_subscriptions.tmdb_id(subscribe)
        season = max(1, _watch_calendar_int(subscribe.get("season"), 1))
        season_detail = _app()._tmdb_fetch_tv_season_detail(tmdb_api_key, str(tmdb_id), season, language=language)
        if not isinstance(season_detail, dict):
            return []
        grouped = {}
        for episode in season_detail.get("episodes") or []:
            if not isinstance(episode, dict):
                continue
            date_key = str(episode.get("air_date") or "").strip()
            air_date = _app()._parse_tmdb_date(date_key)
            if air_date is None or air_date < month["grid_start"] or air_date > month["grid_end"]:
                continue
            grouped.setdefault(date_key, []).append(episode)
        return [
            _watch_calendar_build_event(subscribe, season_detail, episodes, date_key)
            for date_key, episodes in grouped.items()
        ]

    if tv_subscriptions:
        with ThreadPoolExecutor(max_workers=min(8, len(tv_subscriptions))) as executor:
            futures = [executor.submit(_fetch_subscription_events, item) for item in tv_subscriptions]
            for future in as_completed(futures):
                try:
                    events = future.result()
                except Exception:
                    events = []
                for event in events:
                    events_by_date.setdefault(event["date"], []).append(event)

    days = []
    cursor = month["grid_start"]
    total_events = 0
    in_library = 0
    upcoming = 0
    while cursor <= month["grid_end"]:
        date_key = cursor.isoformat()
        events = sorted(events_by_date.get(date_key) or [], key=lambda item: (item.get("title") or "", item.get("episode_numbers") or []))
        total_events += len(events)
        in_library += sum(1 for event in events if event.get("state") == "complete")
        if cursor >= month["today"]:
            upcoming += len(events)
        days.append({
            "date": date_key,
            "day": cursor.day,
            "in_month": cursor.month == month["first"].month,
            "is_today": cursor == month["today"],
            "weekday": cursor.weekday(),
            "events": events,
        })
        cursor += datetime.timedelta(days=1)

    base_result.update({
        "success": True,
        "days": days,
        "summary": {
            "subscriptions": len(tv_subscriptions),
            "events": total_events,
            "in_library": in_library,
            "upcoming": upcoming,
        },
    })
    _app()._cache_set(
        _app()._WATCH_CALENDAR_CACHE,
        _app()._WATCH_CALENDAR_CACHE_LOCK,
        cache_key,
        base_result,
        max_items=_app()._WATCH_CALENDAR_CACHE_MAX_ITEMS,
    )
    return base_result
