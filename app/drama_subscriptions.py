"""Read-only subscription cards and TMDB poster lookup."""

import re
from urllib.parse import urlsplit


def positive_int(value):
    try:
        return max(0, int(value))
    except (ValueError, TypeError):
        return 0


def media_type(value):
    value = str(value or "").strip().lower()
    if value in ("movie", "movies", "电影"):
        return "movie"
    if value in ("tv", "tvshow", "tv_show", "series", "电视剧"):
        return "tv"
    return ""


def tmdb_id(item):
    legacy_id = positive_int(item.get("tmdbid")) or positive_int(item.get("tmdb_id"))
    if legacy_id:
        return legacy_id
    source = str(item.get("media_source") or "").strip().lower()
    if source in ("tmdb", "themoviedb"):
        return positive_int(item.get("media_id"))
    return 0


def tmdb_poster(value):
    """Only return TMDB image URLs, never arbitrary upstream image hosts."""
    value = str(value or "").strip()
    if re.fullmatch(r"/[A-Za-z0-9_-]+\.(?:jpg|png|webp)", value, re.I):
        return f"https://image.tmdb.org/t/p/w342{value}"
    try:
        parsed = urlsplit(value)
    except ValueError:
        return ""
    if parsed.scheme not in ("http", "https") or parsed.netloc != "image.tmdb.org":
        return ""
    match = re.fullmatch(r"/t/p/(?:original|w\d+)(/[A-Za-z0-9_-]+\.(?:jpg|png|webp))", parsed.path, re.I)
    return f"https://image.tmdb.org/t/p/w342{match.group(1)}" if match else ""


def subscription_cards(items):
    cards = []
    seen = set()
    for item in items:
        kind = media_type(item.get("type"))
        title = str(item.get("name") or "").strip()
        if not kind or not title:
            continue
        media_id = tmdb_id(item)
        season = positive_int(item.get("season")) if kind == "tv" else 0
        year = str(item.get("year") or "").strip()
        key = (kind, str(media_id) if media_id else (title.casefold(), year), season)
        if key in seen:
            continue
        seen.add(key)
        cards.append({
            "title": title, "media_type": kind, "year": year, "season": season,
            "tmdb_id": media_id, "poster": tmdb_poster(item.get("poster")),
            "total_episode": positive_int(item.get("total_episode")),
            "tmdb_url": f"https://www.themoviedb.org/{kind}/{media_id}" if media_id else "",
        })
    return cards


def _norm(text):
    return re.sub(r"[\W_]+", "", str(text or "").casefold())


def library_key(item):
    key = f"{item.get('media_type', '')}:{positive_int(item.get('tmdb_id'))}:{positive_int(item.get('season'))}"
    if not positive_int(item.get('tmdb_id')):
        # 无 TMDB ID 的条目用标题区分，避免所有 tv:0:0 共用一个键串数据
        key += f":{_norm(item.get('title'))}"
    return key


def emby_library_status(request_json, base_url, api_key, user_id, item):
    """Read actual Emby items, preserving unknown on incomplete/failed responses.

    支持两种身份：TMDB ID 精确匹配；无 ID 时按标题匹配（Name/OriginalTitle 归一化相等）。
    电视剧 season=0 表示整剧聚合（跨季统计总集数）。
    """
    unknown = {"state": "unknown", "label": "Emby 状态未知", "episodes": [], "count": 0}
    kind = item.get('media_type')
    identity = positive_int(item.get('tmdb_id'))
    season = positive_int(item.get('season'))
    title = str(item.get('title') or '').strip()
    if kind not in ('movie', 'tv') or (not identity and not title):
        return {**unknown, "label": "Emby 待匹配"}

    def fetch_all(path, params):
        result, seen = [], set()
        for page in range(100):
            ok, payload, error = request_json(base_url, api_key, path,
                params={**params, 'StartIndex': str(page * 200), 'Limit': '200'}, timeout=15)
            if not ok or not isinstance(payload, dict) or not isinstance(payload.get('Items'), list):
                raise ValueError('Emby response incomplete')
            entries = payload['Items']
            if not entries:
                return result
            ids = {str(entry.get('Id')) for entry in entries}
            if not ids - seen:
                raise ValueError('Repeated Emby page')
            seen.update(ids)
            result.extend(entries)
            total = payload.get('TotalRecordCount')
            if isinstance(total, int) and len(result) >= total:
                return result
            if total is None and len(entries) < 200:
                return result
        raise ValueError('Emby pagination limit')

    def is_real(entry):
        return entry.get('IsMissing') not in (True, 'true', 'True', 1) and str(entry.get('LocationType') or '').lower() not in ('virtual', 'missing')

    emby_type = 'Movie' if kind == 'movie' else 'Series'
    try:
        if identity:
            candidates = fetch_all(f'/Users/{user_id}/Items' if user_id else '/Items', {
                'Recursive': 'true', 'IncludeItemTypes': emby_type,
                'AnyProviderIdEquals': f'tmdb.{identity}', 'Fields': 'ProviderIds,LocationType,IsMissing',
            })
            matches = [entry for entry in candidates
                       if positive_int((entry.get('ProviderIds') or {}).get('Tmdb') or (entry.get('ProviderIds') or {}).get('TMDB')) == identity
                       and entry.get('Type') == emby_type and is_real(entry)]
        else:
            candidates = fetch_all(f'/Users/{user_id}/Items' if user_id else '/Items', {
                'Recursive': 'true', 'IncludeItemTypes': emby_type,
                'SearchTerm': title, 'Fields': 'ProviderIds,LocationType,IsMissing',
            })
            title_norm = _norm(title)
            matches = [entry for entry in candidates
                       if entry.get('Type') == emby_type and is_real(entry)
                       and title_norm in {_norm(entry.get('Name')), _norm(entry.get('OriginalTitle'))}]
        if kind == 'movie':
            return {"state": 'complete' if matches else 'none', "label": 'Emby 已入库' if matches else 'Emby 未入库', "episodes": [], "count": int(bool(matches))}
        numbers = set()
        whole_series = not season
        for series in matches:
            params = {
                **({'UserId': user_id} if user_id else {}),
                'Fields': 'ParentIndexNumber,IndexNumber,IndexNumberEnd,LocationType,IsMissing',
            }
            if not whole_series:
                params['Season'] = str(season)
            episodes = fetch_all(f"/Shows/{series['Id']}/Episodes", params)
            for episode in episodes:
                start = positive_int(episode.get('IndexNumber'))
                end = positive_int(episode.get('IndexNumberEnd')) or start
                if not (is_real(episode) and start and start <= end <= start + 1000):
                    continue
                ep_season = positive_int(episode.get('ParentIndexNumber'))
                if whole_series:
                    if ep_season < 1:
                        continue
                    for n in range(start, end + 1):
                        numbers.add((ep_season, n))
                elif ep_season == season:
                    numbers.update(range(start, end + 1))
        total = 0 if whole_series else positive_int(item.get('total_episode'))
        complete = total > 0 and set(range(1, total + 1)).issubset(numbers)
        state = 'complete' if complete else 'partial' if numbers else 'none'
        if whole_series:
            label = f'Emby 已入库 {len(numbers)} 集' if numbers else 'Emby 未入库'
        else:
            label = f'Emby {len(numbers)}/{total} 集' if total else f'Emby 已入库 {len(numbers)} 集'
            if complete:
                label += ' · 已齐'
            if not numbers:
                label = 'Emby 未入库'
        return {"state": state, "label": label,
                "episodes": sorted(numbers) if not whole_series else sorted(f'S{s:02d}E{n:02d}' for s, n in numbers),
                "count": len(numbers), "total": total}
    except (ValueError, TypeError, KeyError, OSError):
        return unknown


def resolve_poster(request_get, api_key, language, *, title, kind="", tmdb_id=0, year=""):
    """Resolve only exact title matches when the subscription has no TMDB ID."""
    empty = {"poster": "", "tmdb_id": 0, "tmdb_url": "", "media_type": kind, "year": year}
    if not api_key:
        return {**empty, "message": "未配置 TMDB API Key"}
    params = {"api_key": api_key, "language": language}
    if kind in ("movie", "tv") and tmdb_id:
        path = f"{kind}/{tmdb_id}"
    else:
        path = f"search/{kind if kind in ('movie', 'tv') else 'multi'}"
        params["query"] = title
        params["include_adult"] = "false"
        if year and kind:
            params["year" if kind == "movie" else "first_air_date_year"] = year
    try:
        response = request_get(f"https://api.themoviedb.org/3/{path}", params=params,
                               timeout=10, proxy_scope="service")
        if response.status_code != 200:
            return {**empty, "message": "TMDB 暂时不可用"}
        data = response.json()
        if not isinstance(data, dict):
            return {**empty, "message": "TMDB 暂时不可用"}
        if path.startswith("search/"):
            normalize = lambda text: re.sub(r"[\W_]+", "", str(text or "").casefold())
            target = normalize(title)

            def _collect(items, check_year):
                found = []
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    item_kind = kind or media_type(item.get("media_type"))
                    if not item_kind:
                        continue
                    names = [item.get(k) for k in ("name", "original_name", "title", "original_title")]
                    if target not in [normalize(name) for name in names]:
                        continue
                    if check_year and year:
                        date = str(item.get("release_date") or item.get("first_air_date") or "")
                        if date[:4] != year:
                            continue
                    found.append((item, item_kind))
                return found

            results = data.get("results") or []
            matches = _collect(results, check_year=True)
            if not matches and year:
                # 名单年份常与 TMDB 差一年，年份过滤把结果全杀掉时放宽重试。
                matches = _collect(results, check_year=False)
            if not matches:
                return {**empty, "message": "暂无匹配海报"}
            if len(matches) > 1:
                # 同名多部时取热度最高者，避免一律不给海报。
                matches.sort(key=lambda pair: float(pair[0].get("popularity") or 0), reverse=True)
            data, kind = matches[0]
        tmdb_id = positive_int(data.get("id"))
        return {
            "poster": tmdb_poster(data.get("poster_path")), "tmdb_id": tmdb_id,
            "tmdb_url": f"https://www.themoviedb.org/{kind}/{tmdb_id}" if tmdb_id else "",
            "media_type": kind,
            "year": str(data.get("release_date") or data.get("first_air_date") or year)[:4],
        }
    except (ValueError, TypeError, AttributeError, OSError):
        return {**empty, "message": "海报暂时无法加载"}
