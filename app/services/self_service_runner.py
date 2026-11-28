"""Self-service media request orchestration service (PanSou / Symedia / HDHive OpenAPI / Site)."""

from __future__ import annotations

import hashlib
import re
import time
from typing import Optional


class _SelfServiceContext:
    """Shared normalized request state and common helpers for self-service stages."""

    def __init__(self, app_mod, payload: dict) -> None:
        self.app_mod = app_mod
        self.payload = payload
        self.ts = time.strftime("%Y-%m-%d %H:%M:%S")
        self.request_id = (payload.get("request_id") or "").strip()
        self.query = payload.get("query", "")
        self.title = payload.get("title", "") or ""
        self.target_ids = payload.get("notify_targets") or payload.get("targets", [])
        max_results = int(payload.get("max_results", 5) or 5)
        self.max_results = max(1, min(max_results, 20))
        self.search_fetch_limit = max(self.max_results, 8)
        self.open_api_pick_limit = max(self.max_results, 8)
        self.base_url = payload.get("base_url", "") or "https://re0.me"
        self.request_type = payload.get("type", "")
        self.request_year = payload.get("year", "")
        self.request_note = payload.get("note", "")
        self.direct_url = (payload.get("hdhive_url", "") or "").strip()
        self.use_open_api = bool(payload.get("use_open_api"))
        self.resource_provider = app_mod._normalize_self_service_resource_provider(payload.get("resource_provider"))
        self.wants_hdhive_provider = self.resource_provider in ("hdhive", "all")
        self.wants_pansou_provider = self.resource_provider in ("pansou", "all")
        self.open_api_key = (payload.get("hdhive_open_api_key") or "").strip()
        self.open_api_access_token = str(payload.get("hdhive_open_api_access_token") or "").strip()
        self.open_api_refresh_token = str(payload.get("hdhive_open_api_refresh_token") or "").strip()
        self.open_api_relay_enabled = app_mod._parse_config_bool(
            payload.get("hdhive_open_api_relay_enabled"), default=False
        )
        self.open_api_relay_base_url = str(payload.get("hdhive_open_api_relay_base_url") or "").strip().rstrip("/")
        self.open_api_relay_token = str(payload.get("hdhive_open_api_relay_token") or "").strip()
        self.open_api_relay_ready = bool(
            self.open_api_relay_enabled and self.open_api_relay_base_url and self.open_api_relay_token
        )
        self.symedia_bridge_cfg = app_mod._symedia_bridge_client_config(payload)
        self.symedia_bridge_ready = bool(self.symedia_bridge_cfg.get("ready"))
        self.official_open_api_ready = bool(
            self.open_api_relay_ready
            or (self.open_api_key and (self.open_api_access_token or self.open_api_refresh_token))
        )
        self.open_api_direct_source_label = "Open API 中转直链" if self.open_api_relay_ready else "Open API 直链"
        self.open_api_search_source_label = "Open API 中转搜索" if self.open_api_relay_ready else "Open API 搜索"
        self.symedia_bridge_source_label = "Symedia 桥接搜索"
        self.symedia_bridge_direct_label = (
            "Symedia 解析 + 本项目 115"
            if self.symedia_bridge_cfg.get("transfer_mode") == "local_115"
            else "Symedia 桥接转存"
        )
        self.open_api_token_state = {
            "access": self.open_api_access_token,
            "refresh": self.open_api_refresh_token,
        }
        self.open_api_local_rate_limit = app_mod._normalize_self_service_open_api_rate_limit_per_minute(
            payload.get("open_api_local_rate_limit_per_minute"),
            default=app_mod._HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS,
        )
        self.open_api_no_site_fallback = bool(payload.get("open_api_no_site_fallback", True))
        self.tmdb_id_input = (payload.get("tmdb_id") or "").strip()
        self.unlock_threshold = int(payload.get("unlock_threshold", 0) or 0)
        self.allow_open_api_direct = bool(payload.get("open_api_direct_unlock", False))
        self.storage_mode = app_mod._normalize_self_service_storage_mode(payload.get("storage_mode", "any"))
        self.storage_label = app_mod._storage_mode_label(self.storage_mode)
        if self.storage_mode == "115":
            self.search_fetch_limit = max(self.max_results, 6)
            self.open_api_pick_limit = max(self.max_results, 5)
        dolby_preference = str(payload.get("dolby_preference", "any") or "any").lower()
        if dolby_preference not in ("any", "prefer", "exclude"):
            dolby_preference = "any"
        self.dolby_preference = dolby_preference
        self.dolby_label = app_mod._dolby_preference_label(dolby_preference)
        self.resolution_preference = app_mod._normalize_resolution_pref(payload.get("resolution", "") or "")
        self.resolution_label = app_mod._resolution_preference_label(self.resolution_preference)
        self.advanced_mode = bool(payload.get("advanced_mode"))
        self.explicit_seasons = app_mod._parse_season_input(payload.get("season"))
        self.requested_seasons = (
            self.explicit_seasons
            or app_mod._extract_season_candidates(self.title)
            or app_mod._extract_season_candidates(self.query)
        )
        self.season_strict = bool(self.explicit_seasons)
        self.season_label = app_mod._format_season_label(self.requested_seasons)
        self.title_for_search = app_mod._strip_season_tokens(self.title) if self.requested_seasons else self.title
        requester_account = app_mod._normalize_self_service_requester_account(
            payload.get("requester_account") or payload.get("emby_user_name") or ""
        )
        self.requester_account = requester_account
        self.requester_binding = {
            "account": requester_account,
            "name": str(payload.get("emby_user_name") or requester_account or "").strip(),
            "id": str(payload.get("emby_user_id") or "").strip(),
            "verified": bool(payload.get("emby_user_verified")),
        }
        self.requester_label = app_mod._format_self_service_emby_binding_label(self.requester_binding)
        self.result_extras_base = {
            "requester_account": requester_account,
            "emby_user_name": str(self.requester_binding.get("name") or requester_account or "").strip(),
            "emby_user_id": str(self.requester_binding.get("id") or "").strip(),
            "emby_user_verified": bool(self.requester_binding.get("verified")),
            "request_title": self.title,
            "request_year": self.request_year,
            "request_type": self.request_type,
            "request_season": str(payload.get("season") or "").strip(),
            "request_resolution": self.resolution_preference,
            "open_api_local_rate_limit_per_minute": self.open_api_local_rate_limit,
            "open_api_no_site_fallback": self.open_api_no_site_fallback,
            "open_api_relay_enabled": self.open_api_relay_ready,
            "symedia_bridge_enabled": self.symedia_bridge_ready,
            "resource_provider": self.resource_provider,
        }
        self.dolby_url_cache: dict = {}

        if not self.wants_hdhive_provider:
            self.use_open_api = False
        if self.use_open_api and self.direct_url and not self.allow_open_api_direct and not self.symedia_bridge_ready:
            self.use_open_api = False

    def remember_open_api_tokens(self, access_token: str, refresh_token: str) -> None:
        if access_token:
            self.open_api_token_state["access"] = str(access_token or "").strip()
        if refresh_token:
            self.open_api_token_state["refresh"] = str(refresh_token or "").strip()
        self.app_mod._persist_hdhive_open_api_tokens(access_token, refresh_token)

    def inject_requester_detail(self, detail_text: str) -> str:
        text = str(detail_text or "").strip()
        if not self.requester_label:
            return text
        prefix = f"Emby用户: {self.requester_label}"
        if not text:
            return prefix
        if text.startswith(prefix):
            return text
        return prefix + "\n" + text

    def record_result(self, success: bool, detail: str = "", resolved: bool = False) -> None:
        app_mod = self.app_mod
        if success:
            msg = "✅ 资源已入库，请等待3-5分钟后进入服务器观看。"
        elif resolved:
            msg = "⚠️ 已解析到资源链接，但入库失败。"
        else:
            msg = "❌ 资源未找到，请联系管理员。"
        if not detail:
            detail = app_mod._build_self_service_detail([
                f"片名: {self.title}" if self.title else "",
                f"年份: {self.request_year}" if self.request_year else "",
                f"杜比: {self.dolby_label}" if self.dolby_preference != "any" else "",
                f"季: {self.season_label}" if self.season_label else "",
                f"分辨率: {self.resolution_label}" if self.resolution_preference else "",
            ])
        detail = self.inject_requester_detail(detail)
        if self.request_id:
            status = "success" if success else ("partial" if resolved else "error")
            app_mod._set_self_service_result(
                self.request_id, status, msg, detail, extras=self.result_extras_base
            )
        app_mod._self_service_notify_result(self.target_ids, success, detail=detail, resolved=resolved)

    def try_interactive_fallback(self, reason: str = "") -> bool:
        if self.advanced_mode or not bool(self.payload.get("allow_interactive_fallback")):
            return False
        if not (self.use_open_api or self.wants_pansou_provider):
            return False
        fallback_payload = dict(self.payload)
        fallback_payload["advanced_mode"] = True
        fallback_payload["allow_interactive_fallback"] = False
        fallback_note = str(fallback_payload.get("note") or "").strip()
        reason_text = str(reason or "").strip()
        marker = f"interactive_fallback:{reason_text}" if reason_text else "interactive_fallback"
        fallback_payload["note"] = f"{fallback_note}; {marker}" if fallback_note else marker
        self.app_mod._append_self_service_log([
            f"[{self.ts}] [INFO] fallback_to_interactive query={self.query} reason={reason_text or '-'}"
        ])
        self.app_mod._run_self_service_request(fallback_payload)
        return True

    def call_open_api_resources(self, media_type_value: str, tmdb_id_value: str) -> dict:
        app_mod = self.app_mod
        if self.open_api_relay_ready:
            return app_mod._hdhive_open_api_relay_resources(
                self.open_api_relay_base_url,
                self.open_api_relay_token,
                media_type_value,
                tmdb_id_value,
            )
        return app_mod._hdhive_open_api_resources(
            self.base_url,
            self.open_api_key,
            media_type_value,
            tmdb_id_value,
            local_rate_limit_per_minute=self.open_api_local_rate_limit,
            access_token=self.open_api_token_state.get("access") or "",
            refresh_token=self.open_api_token_state.get("refresh") or "",
            token_updater=self.remember_open_api_tokens,
        )

    def call_open_api_unlock(self, slug_value: str) -> dict:
        app_mod = self.app_mod
        if self.open_api_relay_ready:
            return app_mod._hdhive_open_api_relay_unlock(
                self.open_api_relay_base_url,
                self.open_api_relay_token,
                slug_value,
                allow_uncapped=True,
            )
        return app_mod._hdhive_open_api_unlock(
            self.base_url,
            self.open_api_key,
            slug_value,
            local_rate_limit_per_minute=self.open_api_local_rate_limit,
            access_token=self.open_api_token_state.get("access") or "",
            refresh_token=self.open_api_token_state.get("refresh") or "",
            token_updater=self.remember_open_api_tokens,
        )

    def try_cached_unlocked_transfer(
        self,
        slug_value: str,
        *,
        item: Optional[dict] = None,
        source_label_text: str = "",
        source_key: str = "open_api_cached",
        source_detail: str = "自助观影缓存链接入库",
    ) -> bool:
        app_mod = self.app_mod
        clean_slug = app_mod._normalize_hdhive_test_slug(slug_value)
        if not clean_slug or self.storage_mode == "123":
            return False
        item_data = item if isinstance(item, dict) else {}
        if self.dolby_preference == "exclude" and item_data and app_mod._resource_is_dolby(item_data):
            return False
        hint_text = " ".join(
            part
            for part in (
                app_mod._resource_title(item_data) if item_data else "",
                self.title,
                self.query,
                self.season_label,
            )
            if str(part or "").strip()
        )
        cached_url = app_mod._get_hdhive_cached_unlocked_url(
            clean_slug,
            episode_hint_text=hint_text,
            requested_seasons=self.requested_seasons,
        )
        if not cached_url or not app_mod._match_storage_mode(cached_url, self.storage_mode):
            return False
        transfer_ok, transfer_note = app_mod._try_115_share_transfer(
            cached_url,
            self.payload,
            log_context={
                "title": self.title or (app_mod._resource_title(item_data) if item_data else ""),
                "content": app_mod._format_resource_line(item_data) if item_data else (self.title or cached_url),
                "source": source_key,
                "source_label": source_label_text or "Open API 缓存",
                "source_detail": source_detail,
                "request_id": self.request_id,
                "cloud": "115",
                "extra": {
                    "query": self.query,
                    "slug": clean_slug,
                    "storage_mode": self.storage_mode,
                    "cached": "1",
                },
            },
        )
        app_mod._append_self_service_log([
            f"[{self.ts}] [INFO] open_api cached_url transfer={transfer_ok} note={transfer_note} slug={clean_slug}"
        ])
        if not transfer_ok:
            return False
        detail = app_mod._build_self_service_detail([
            f"片名: {self.title}" if self.title else "",
            f"网盘: {self.storage_label}" if self.storage_label != "不限" else "",
            f"来源: {source_label_text or 'Open API 缓存'}",
            f"资源: {app_mod._format_resource_line(item_data)}" if item_data else "",
            f"链接: {cached_url}",
            f"入库: {transfer_note}" if transfer_note else "",
            "说明: 命中同 slug 已解锁链接，未重复请求 HDHive 解锁 API",
            f"杜比: {self.dolby_label}" if self.dolby_preference != "any" else "",
            f"分辨率: {self.resolution_label}" if self.resolution_preference else "",
        ], max_lines=10)
        self.record_result(True, detail=detail, resolved=True)
        return True

    def apply_dolby_preference_to_urls(self, urls: list) -> list:
        if self.dolby_preference == "any" or not urls:
            return urls
        detected = {
            u: self.app_mod._hdhive_url_is_dolby(u, self.base_url, cache=self.dolby_url_cache)
            for u in urls
        }
        if self.dolby_preference == "exclude":
            return [u for u in urls if detected.get(u) is not True]
        dolby_urls = [u for u in urls if detected.get(u) is True]
        unknown_urls = [u for u in urls if detected.get(u) is None]
        non_dolby_urls = [u for u in urls if detected.get(u) is False]
        return dolby_urls + unknown_urls + non_dolby_urls

    def fetch_pansou_resources(self) -> tuple[list, str]:
        if not self.wants_pansou_provider or self.direct_url:
            return [], ""
        if not bool(self.payload.get("pansou_enabled")):
            return [], "PanSou 未启用"
        app_mod = self.app_mod
        pansou_base_url = str(self.payload.get("pansou_base_url") or "").strip().rstrip("/")
        cloud_types = app_mod._pansou_cloud_types_for_storage(
            self.payload.get("pansou_cloud_types") or [], self.storage_mode
        )
        pansou_keyword = str(self.payload.get("pansou_query") or "").strip() or self.title_for_search or self.title or self.query
        return app_mod._pansou_search_resources(
            base_url=pansou_base_url,
            keyword=pansou_keyword,
            max_results=max(self.search_fetch_limit, self.max_results),
            auth_token=str(self.payload.get("pansou_auth_token") or "").strip(),
            cloud_types=cloud_types,
            source_type=str(self.payload.get("pansou_source_type") or "all").strip().lower(),
            plugins=self.payload.get("pansou_plugins") or [],
            channels=self.payload.get("pansou_channels") or [],
            filter_include=[],
            filter_exclude=["预告", "花絮"],
        )

    def fetch_symedia_bridge_resources(self) -> tuple[list, str]:
        if not self.symedia_bridge_ready or self.direct_url:
            return [], ""
        app_mod = self.app_mod
        media_type_value = app_mod._self_service_request_type_to_media_type(self.request_type)
        tmdb_pairs: list[tuple[str, str]] = []
        seen_pairs: set[tuple[str, str]] = set()

        def _add_pair(mt_value: str, tid_value: str) -> None:
            mt_norm, tid_norm = app_mod._normalize_hdhive_open_api_resource_query(mt_value, tid_value)
            if mt_norm not in ("movie", "tv") or not re.fullmatch(r"\d+", tid_norm or ""):
                return
            key = (mt_norm, tid_norm)
            if key not in seen_pairs:
                seen_pairs.add(key)
                tmdb_pairs.append(key)

        if self.tmdb_id_input:
            mt_norm, tid_norm = app_mod._normalize_hdhive_open_api_resource_query(media_type_value, self.tmdb_id_input)
            if mt_norm and tid_norm:
                _add_pair(mt_norm, tid_norm)
            elif media_type_value:
                _add_pair(media_type_value, self.tmdb_id_input)
            else:
                preferred = "tv" if self.requested_seasons else "movie"
                _add_pair(preferred, self.tmdb_id_input)
                _add_pair("tv" if preferred == "movie" else "movie", self.tmdb_id_input)
        else:
            tmdb_key = str(self.payload.get("tmdb_api_key") or "").strip()
            if not tmdb_key:
                return [], "Symedia 桥接需要 TMDB ID，当前未配置 TMDB API Key"
            tmdb_query_candidates = app_mod._build_tmdb_query_candidates(
                self.title_for_search, self.title, self.query, max_items=4
            )
            if not tmdb_query_candidates:
                return [], "Symedia 桥接缺少可搜索片名"
            search_languages = ("zh-CN", "en-US")
            if media_type_value:
                for q in tmdb_query_candidates:
                    found_ids = []
                    for lang in search_languages:
                        found_ids = app_mod._tmdb_search_ids(tmdb_key, q, self.request_year, media_type_value, language=lang)
                        if found_ids:
                            break
                    for tid in found_ids[:3]:
                        _add_pair(media_type_value, str(tid))
                    if tmdb_pairs:
                        break
            else:
                ordered_types = ("tv", "movie") if self.requested_seasons else ("movie", "tv")
                for q in tmdb_query_candidates:
                    any_found = False
                    for mt in ordered_types:
                        found_ids = []
                        for lang in search_languages:
                            found_ids = app_mod._tmdb_search_ids(tmdb_key, q, self.request_year, mt, language=lang)
                            if found_ids:
                                break
                        for tid in found_ids[:2]:
                            _add_pair(mt, str(tid))
                            any_found = True
                    if any_found:
                        break

        if not tmdb_pairs:
            return [], "Symedia 桥接未命中 TMDB ID"

        resources = []
        errors = []
        seen_urls = set()
        for mt, tid in tmdb_pairs[:3]:
            resp = app_mod._symedia_bridge_search_resources(
                self.symedia_bridge_cfg,
                mt,
                tid,
                title=self.title_for_search or self.title or self.query,
                year=self.request_year,
                max_results=max(self.search_fetch_limit, self.max_results),
                base_url=self.base_url,
            )
            if not isinstance(resp, dict) or not resp.get("success"):
                errors.append(str((resp or {}).get("message") or (resp or {}).get("description") or "Symedia 查询失败"))
                continue
            for item in resp.get("data") or []:
                if not isinstance(item, dict):
                    continue
                full_url = app_mod._build_hdhive_full_url(item)
                key = (
                    full_url
                    or str(item.get("slug") or "").strip()
                    or app_mod._normalize_title_for_match(app_mod._resource_title(item))
                )
                if not key or key in seen_urls:
                    continue
                seen_urls.add(key)
                resources.append(item)
            if resources:
                break

        return resources, "；".join(app_mod._dedupe_detail_lines(errors, max_items=3))

    def handle_direct_resources(self, resources: list, source_label_text: str, provider_key: str) -> bool:
        app_mod = self.app_mod
        resource_items = [dict(item) for item in (resources or []) if isinstance(item, dict)]
        if not resource_items:
            return False
        if self.requested_seasons:
            matched = []
            unknown = []
            for item in resource_items:
                season_res = app_mod._resource_match_seasons(item, self.requested_seasons)
                if season_res is True:
                    matched.append(item)
                elif season_res is None:
                    unknown.append(item)
            if matched:
                resource_items = matched
            elif self.season_strict and unknown:
                resource_items = unknown
            elif self.season_strict:
                return False
        if self.resolution_preference:
            matched = [item for item in resource_items if app_mod._resource_match_resolution(item, self.resolution_preference)]
            if matched:
                resource_items = matched

        if self.storage_mode in ("115", "115_123"):
            expanded_items = []
            expanded_seen = set()
            expand_count = 0
            for item in resource_items:
                item_provider = str(item.get("provider") or "").strip().lower()
                item_source = str(item.get("_source") or "").strip().lower()
                if provider_key != "pansou" and item_provider != "pansou" and item_source != "pansou":
                    continue
                full_url = app_mod._build_hdhive_full_url(item)
                if (
                    full_url
                    and full_url.startswith(("http://", "https://"))
                    and not app_mod._is_115_url(full_url)
                    and expand_count < 8
                ):
                    nested_urls = app_mod._resolve_pansou_nested_115_urls(
                        full_url, expected_title=app_mod._resource_title(item) or self.title or self.query
                    )
                    expand_count += 1
                    for nested_url in nested_urls:
                        if not app_mod._is_115_url(nested_url) or nested_url in expanded_seen:
                            continue
                        expanded_seen.add(nested_url)
                        copied = dict(item)
                        copied["url"] = nested_url
                        copied["full_url"] = nested_url
                        copied["storage_type"] = "115"
                        tags = copied.get("tags") if isinstance(copied.get("tags"), list) else []
                        copied["tags"] = list(dict.fromkeys([*tags, "115", "二级跳转"]))
                        desc = str(copied.get("description") or "").strip()
                        detail_note = f"详情页: {full_url}"
                        copied["description"] = "\n".join(part for part in (desc, detail_note) if part)
                        expanded_items.append(copied)
            if expanded_items:
                resource_items = expanded_items + resource_items
                app_mod._append_self_service_log([
                    f"[{self.ts}] [INFO] pansou nested 115 expanded query={self.query} expanded={len(expanded_items)} probed={expand_count}"
                ])

        if self.storage_mode != "any":
            filtered = []
            for item in resource_items:
                full_url = app_mod._build_hdhive_full_url(item)
                guess = app_mod._resource_guess_storage_mode(item)
                if full_url:
                    if app_mod._is_115_url(full_url):
                        guess = "115"
                    elif app_mod._is_123_url(full_url):
                        guess = "123"
                    elif app_mod._resource_is_symedia_bridge_item(item) and app_mod._is_hdhive_resource_url(full_url):
                        guess = app_mod._symedia_bridge_storage_from_url(full_url) or guess
                if guess and not app_mod._storage_guess_matches_mode(guess, self.storage_mode):
                    continue
                filtered.append(item)
            if filtered:
                resource_items = filtered

        if self.dolby_preference != "any":
            tagged = [(item, app_mod._resource_is_dolby(item)) for item in resource_items]
            if self.dolby_preference == "exclude":
                resource_items = [item for item, is_dolby in tagged if not is_dolby]
            else:
                resource_items = (
                    [item for item, is_dolby in tagged if is_dolby]
                    + [item for item, is_dolby in tagged if not is_dolby]
                )
        if not resource_items:
            return False

        if self.advanced_mode:
            interactive_resources, filtered_out, unknown_storage_count = app_mod._build_self_service_interactive_resources(
                resource_items,
                base_url=self.base_url,
                open_api_key=self.open_api_key,
                requested_seasons=self.requested_seasons,
                resolution_preference=self.resolution_preference,
                dolby_preference=self.dolby_preference,
                storage_mode=self.storage_mode,
                open_api_local_rate_limit_per_minute=self.open_api_local_rate_limit,
            )
            if not interactive_resources:
                return False
            manual_transfer_supported = bool(
                (app_mod._get_115_cookie(self.payload) and app_mod._get_115_target_cid(self.payload) and app_mod.Client115)
                or (self.symedia_bridge_ready and provider_key == "symedia")
            )
            manual_transfer_supported = bool(manual_transfer_supported and self.storage_mode != "123")
            detail = app_mod._build_self_service_detail([
                f"片名: {self.title}" if self.title else "",
                "模式: 高级交互",
                f"来源: {source_label_text}",
                f"网盘: {self.storage_label}" if self.storage_label != "不限" else "",
                f"候选资源: {len(interactive_resources)} 条",
                f"已过滤已知非目标网盘: {filtered_out} 条" if filtered_out else "",
                f"待判定网盘已过滤: {unknown_storage_count} 条" if unknown_storage_count and self.storage_mode != "any" else "",
                "说明: 已跳过自动优先级筛选与自动转存，请手动选择资源",
                "说明: 当前仅支持手动转存到 115" if not manual_transfer_supported else "",
            ], max_lines=10, max_line_len=220)
            detail = self.inject_requester_detail(detail)
            extras = {
                "advanced_mode": True,
                "resources": interactive_resources,
                "interactive_meta": {
                    "title": self.title,
                    "query": self.query,
                    "storage_mode": self.storage_mode,
                    "storage_label": self.storage_label,
                    "request_type": self.request_type,
                    "request_year": self.request_year,
                    "season_label": self.season_label,
                    "resolution_label": self.resolution_label,
                    "dolby_label": self.dolby_label,
                    "manual_transfer_supported": manual_transfer_supported,
                    "requester_label": self.requester_label,
                    "provider": provider_key,
                    "source_label": source_label_text,
                },
            }
            app_mod._set_self_service_result(
                self.request_id,
                "interactive",
                f"已找到 {len(interactive_resources)} 条候选资源，请手动选择转存。",
                detail,
                extras=extras,
            )
            ready_detail = app_mod._build_self_service_detail([
                f"Emby用户: {self.requester_label}" if self.requester_label else "",
                f"片名: {self.title}" if self.title else "",
                f"来源: {source_label_text}",
                f"网盘: {self.storage_label}" if self.storage_label != "不限" else "",
                f"候选资源: {len(interactive_resources)} 条",
                "说明: 请到页面手动选择转存",
            ])
            app_mod._self_service_notify_interactive_ready(self.target_ids, ready_detail)
            app_mod._append_self_service_log([
                f"[{self.ts}] [INFO] {provider_key} interactive ready query={self.query} resources={len(interactive_resources)}"
            ])
            return True

        sorted_items = app_mod._sort_hdhive_resources(resource_items, resolution_preference=self.resolution_preference)
        fallback_non115 = None
        filtered_count = 0
        for item in sorted_items[:max(self.search_fetch_limit, self.max_results)]:
            full_url = app_mod._build_hdhive_full_url(item)
            if not full_url:
                continue
            is_symedia_transferable = bool(
                app_mod._resource_is_symedia_bridge_item(item)
                and app_mod._is_hdhive_resource_url(full_url)
                and app_mod._storage_guess_matches_mode(
                    app_mod._symedia_bridge_storage_from_url(full_url) or app_mod._resource_guess_storage_mode(item),
                    self.storage_mode,
                )
            )
            if not app_mod._match_storage_mode(full_url, self.storage_mode) and not is_symedia_transferable:
                filtered_count += 1
                continue
            if self.storage_mode == "any" and not app_mod._is_115_url(full_url) and not is_symedia_transferable:
                if fallback_non115 is None:
                    fallback_non115 = (item, full_url)
                continue
            transfer_ok, transfer_note = app_mod._try_115_share_transfer(
                full_url,
                self.payload,
                log_context={
                    "title": app_mod._resource_title(item) or self.title,
                    "content": app_mod._format_resource_line(item) or self.title,
                    "source": provider_key,
                    "source_label": source_label_text,
                    "source_detail": "自助观影自动入库",
                    "request_id": self.request_id,
                    "cloud": "115",
                    "extra": {"query": self.query, "storage_mode": self.storage_mode},
                },
            )
            detail = app_mod._build_self_service_detail([
                f"片名: {self.title}" if self.title else "",
                f"网盘: {self.storage_label}" if self.storage_label != "不限" else "",
                f"来源: {source_label_text}",
                f"资源: {app_mod._format_resource_line(item)}",
                f"链接: {full_url}",
                f"入库: {transfer_note}" if transfer_note else "",
                f"杜比: {self.dolby_label}" if self.dolby_preference != "any" else "",
                f"分辨率: {self.resolution_label}" if self.resolution_preference else "",
            ])
            self.record_result(transfer_ok, detail=detail, resolved=bool(full_url))
            app_mod._append_self_service_log([
                f"[{self.ts}] [INFO] {provider_key} direct transfer={transfer_ok} note={transfer_note} filtered={filtered_count}"
            ])
            return True

        if fallback_non115:
            item, full_url = fallback_non115
            detail = app_mod._build_self_service_detail([
                f"片名: {self.title}" if self.title else "",
                f"网盘: {self.storage_label}" if self.storage_label != "不限" else "",
                f"来源: {source_label_text}",
                f"资源: {app_mod._format_resource_line(item)}",
                f"链接: {full_url}",
                "入库: 当前仅支持自动转存 115 链接",
            ])
            self.record_result(False, detail=detail, resolved=True)
            app_mod._append_self_service_log([f"[{self.ts}] [WARN] {provider_key} only non115 resource query={self.query}"])
            return True
        return False


def _filter_desc_label(ctx: _SelfServiceContext) -> str:
    filter_notes = []
    if ctx.storage_label != "不限":
        filter_notes.append(f"网盘={ctx.storage_label}")
    if ctx.season_label:
        filter_notes.append(f"季={ctx.season_label}")
    if ctx.resolution_label:
        filter_notes.append(f"分辨率={ctx.resolution_label}")
    if ctx.dolby_preference != "any":
        filter_notes.append(f"杜比={ctx.dolby_label}")
    return "、".join(filter_notes) if filter_notes else "当前筛选条件"


def _run_pansou_only_branch(ctx: _SelfServiceContext, pansou_resources: list, pansou_error: str) -> bool:
    app_mod = ctx.app_mod
    if ctx.resource_provider == "pansou":
        if ctx.handle_direct_resources(pansou_resources, "PanSou 搜索", "pansou"):
            return True
        if pansou_resources and ctx.try_interactive_fallback("pansou_candidates_not_auto_usable"):
            return True
        if pansou_resources and not pansou_error:
            pansou_error = f"PanSou 返回 {len(pansou_resources)} 条候选，但被{_filter_desc_label(ctx)}过滤"
        detail = app_mod._build_self_service_detail([
            f"片名: {ctx.title}" if ctx.title else "",
            f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
            "来源: PanSou 搜索",
            f"说明: {pansou_error}" if pansou_error else "说明: 未找到可用资源",
            f"杜比: {ctx.dolby_label}" if ctx.dolby_preference != "any" else "",
            f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
        ], max_lines=10)
        ctx.record_result(False, detail=detail, resolved=False)
        return True

    if ctx.advanced_mode and not ctx.use_open_api and pansou_resources and not ctx.wants_hdhive_provider:
        if ctx.handle_direct_resources(pansou_resources, "PanSou 搜索", "pansou"):
            return True
    if ctx.advanced_mode and not ctx.use_open_api and not ctx.wants_hdhive_provider:
        if ctx.handle_direct_resources(pansou_resources, "PanSou 搜索", "pansou"):
            return True
        fallback_lines = [
            f"片名: {ctx.title}" if ctx.title else "",
            "模式: 高级交互",
            f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
            "来源: PanSou 搜索",
            f"说明: {pansou_error}" if pansou_error else "说明: PanSou 未找到可展示候选",
        ]
        if ctx.wants_hdhive_provider:
            fallback_lines.append("说明: 影巢候选需要启用 OpenAPI / Symedia 桥接")
        detail = app_mod._build_self_service_detail(fallback_lines, max_lines=10)
        ctx.record_result(False, detail=detail, resolved=False)
        app_mod._append_self_service_log([
            f"[{ctx.ts}] [WARN] interactive all site mode no pansou resources query={ctx.query} error={pansou_error[:160] if pansou_error else '-'}"
        ])
        return True
    return False


def _run_symedia_direct_branch(ctx: _SelfServiceContext) -> bool:
    app_mod = ctx.app_mod
    slug = app_mod._normalize_hdhive_test_slug(ctx.direct_url)
    bridge_url = ctx.direct_url if ctx.direct_url.startswith(("http://", "https://")) else ""
    if not bridge_url and slug:
        bridge_url = app_mod._normalize_hdhive_url(slug, ctx.base_url)
    if bridge_url and not app_mod._is_hdhive_resource_url(bridge_url) and slug:
        bridge_url = app_mod._normalize_hdhive_url(slug, ctx.base_url)
    if not bridge_url or not app_mod._is_hdhive_resource_url(bridge_url):
        detail = app_mod._build_self_service_detail([
            f"片名: {ctx.title}" if ctx.title else "",
            f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
            f"来源: {ctx.symedia_bridge_direct_label}",
            "说明: 无法识别影巢资源链接",
        ])
        ctx.record_result(False, detail=detail, resolved=False)
        app_mod._append_self_service_log([f"[{ctx.ts}] [WARN] symedia direct invalid url={ctx.direct_url}"])
        return True

    bridge_storage = app_mod._symedia_bridge_storage_from_url(bridge_url) or ctx.symedia_bridge_cfg.get("storage") or ""
    if bridge_storage and not app_mod._storage_guess_matches_mode(bridge_storage, ctx.storage_mode):
        detail = app_mod._build_self_service_detail([
            f"片名: {ctx.title}" if ctx.title else "",
            f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
            f"来源: {ctx.symedia_bridge_direct_label}",
            "说明: 非目标网盘，已过滤",
            f"链接: {bridge_url}",
        ])
        ctx.record_result(False, detail=detail, resolved=False)
        app_mod._append_self_service_log([f"[{ctx.ts}] [WARN] symedia direct storage filtered url={bridge_url}"])
        return True

    transfer_ok, transfer_note = app_mod._try_115_share_transfer(
        bridge_url,
        ctx.payload,
        log_context={
            "title": ctx.title,
            "content": ctx.title or bridge_url,
            "source": "symedia_direct",
            "source_label": ctx.symedia_bridge_direct_label,
            "source_detail": "自助观影直链入库",
            "request_id": ctx.request_id,
            "cloud": "115",
            "extra": {"query": ctx.query, "storage_mode": ctx.storage_mode},
        },
    )
    if transfer_ok or not ctx.official_open_api_ready:
        detail = app_mod._build_self_service_detail([
            f"片名: {ctx.title}" if ctx.title else "",
            f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
            f"来源: {ctx.symedia_bridge_direct_label}",
            f"链接: {bridge_url}",
            f"入库: {transfer_note}" if transfer_note else "",
            f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
        ])
        ctx.record_result(transfer_ok, detail=detail, resolved=bool(bridge_url))
        app_mod._append_self_service_log([
            f"[{ctx.ts}] [INFO] symedia direct transfer={transfer_ok} note={transfer_note} url={bridge_url}"
        ])
        return True
    app_mod._append_self_service_log([
        f"[{ctx.ts}] [WARN] symedia direct failed, fallback official openapi url={bridge_url} note={transfer_note}"
    ])
    return False


def _run_open_api_direct_branch(ctx: _SelfServiceContext) -> None:
    app_mod = ctx.app_mod
    slug = app_mod._normalize_hdhive_test_slug(ctx.direct_url)
    if not slug:
        detail = app_mod._build_self_service_detail([
            f"片名: {ctx.title}" if ctx.title else "",
            f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
            "说明: 无法识别资源链接",
        ])
        ctx.record_result(False, detail=detail, resolved=False)
        app_mod._append_self_service_log([f"[{ctx.ts}] [WARN] open_api direct invalid slug url={ctx.direct_url}"])
        return

    if not ctx.allow_open_api_direct:
        detail = app_mod._build_self_service_detail([
            f"片名: {ctx.title}" if ctx.title else "",
            f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
            f"来源: {ctx.open_api_direct_source_label}",
            "说明: Open API 直链解锁已关闭，无法通过 slug 获取分享链接",
            f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
        ])
        ctx.record_result(False, detail=detail, resolved=False)
        app_mod._append_self_service_log([f"[{ctx.ts}] [WARN] open_api direct unlock disabled slug={slug}"])
        return

    direct_source_label = ctx.open_api_direct_source_label
    if ctx.try_cached_unlocked_transfer(
        slug,
        source_label_text=f"{direct_source_label}缓存",
        source_key="open_api_direct_cache",
        source_detail="自助观影 OpenAPI 直链缓存",
    ):
        return

    unlock_resp = ctx.call_open_api_unlock(slug)
    if not unlock_resp.get("success"):
        open_api_reason = app_mod._describe_hdhive_open_api_failure(unlock_resp)
        msg = str(unlock_resp.get("description") or unlock_resp.get("message") or "Open API 解锁失败")
        detail = app_mod._build_self_service_detail([
            f"片名: {ctx.title}" if ctx.title else "",
            f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
            f"来源: {ctx.open_api_direct_source_label}",
            open_api_reason,
            f"说明: {msg}",
            f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
        ], max_lines=10)
        ctx.record_result(False, detail=detail, resolved=False)
        app_mod._append_self_service_log([f"[{ctx.ts}] [WARN] open_api unlock failed slug={slug} msg={msg[:120]}"])
        return

    data = unlock_resp.get("data") if isinstance(unlock_resp, dict) else {}
    already_owned = bool(data.get("already_owned") or data.get("is_unlocked")) if isinstance(data, dict) else False
    full_url = app_mod._build_hdhive_full_url(data) if isinstance(data, dict) else ""
    is_dolby = app_mod._resource_is_dolby(data) if isinstance(data, dict) else False
    if ctx.dolby_preference == "exclude" and is_dolby:
        detail = app_mod._build_self_service_detail([
            f"片名: {ctx.title}" if ctx.title else "",
            f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
            f"来源: {direct_source_label}",
            "说明: 杜比资源已排除",
            f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
        ])
        ctx.record_result(False, detail=detail, resolved=False)
        app_mod._append_self_service_log([f"[{ctx.ts}] [WARN] open_api direct excluded dolby slug={slug}"])
        return
    if not full_url and isinstance(data, dict):
        full_url = app_mod._build_hdhive_full_url(data)
    if not full_url:
        detail = app_mod._build_self_service_detail([
            f"片名: {ctx.title}" if ctx.title else "",
            f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
            f"来源: {ctx.open_api_direct_source_label}",
            "说明: Open API 未返回可用链接",
            f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
        ])
        ctx.record_result(False, detail=detail, resolved=False)
        app_mod._append_self_service_log([
            f"[{ctx.ts}] [WARN] open_api direct no url slug={slug} already_owned={already_owned}"
        ])
        return
    if full_url and not app_mod._match_storage_mode(full_url, ctx.storage_mode):
        detail = app_mod._build_self_service_detail([
            f"片名: {ctx.title}" if ctx.title else "",
            f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
            f"来源: {direct_source_label}",
            "说明: 非目标网盘，已过滤",
            f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
        ])
        ctx.record_result(False, detail=detail, resolved=False)
        app_mod._append_self_service_log([f"[{ctx.ts}] [WARN] open_api non-115 filtered slug={slug}"])
        return

    app_mod._remember_hdhive_cached_unlocked_url(
        slug,
        full_url,
        requested_seasons=ctx.requested_seasons,
        title=app_mod._resource_title(data) if isinstance(data, dict) else ctx.title,
        episode_hint_text=" ".join(
            part
            for part in (
                app_mod._resource_title(data) if isinstance(data, dict) else "",
                ctx.title,
                ctx.query,
                ctx.season_label,
            )
            if part
        ),
        unlock_points=app_mod._hdhive_open_api_extract_unlock_points(unlock_resp),
        resolve_note=str(unlock_resp.get("message") or "Open API 解锁成功"),
    )
    transfer_ok, transfer_note = app_mod._try_115_share_transfer(
        full_url,
        ctx.payload,
        log_context={
            "title": ctx.title or (app_mod._resource_title(data) if isinstance(data, dict) else ""),
            "content": ctx.title or (app_mod._resource_title(data) if isinstance(data, dict) else "") or full_url,
            "source": "open_api_direct",
            "source_label": direct_source_label,
            "source_detail": "自助观影 OpenAPI 直链解锁",
            "request_id": ctx.request_id,
            "cloud": "115",
            "extra": {"query": ctx.query, "slug": slug, "storage_mode": ctx.storage_mode},
        },
    )
    detail = app_mod._build_self_service_detail([
        f"片名: {ctx.title}" if ctx.title else "",
        f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
        f"来源: {direct_source_label}",
        f"链接: {full_url}" if full_url else "",
        f"入库: {transfer_note}" if transfer_note else "",
        f"杜比: {ctx.dolby_label}" if ctx.dolby_preference != "any" else "",
        f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
    ])
    ctx.record_result(transfer_ok, detail=detail, resolved=bool(full_url))
    app_mod._append_self_service_log([
        f"[{ctx.ts}] [INFO] open_api direct transfer={transfer_ok} note={transfer_note} slug={slug}"
    ])


def _run_open_api_branch(ctx: _SelfServiceContext, pansou_resources: list) -> None:
    app_mod = ctx.app_mod
    if not ctx.symedia_bridge_ready and not ctx.official_open_api_ready:
        detail = app_mod._build_self_service_detail([
            f"片名: {ctx.title}" if ctx.title else "",
            f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
            "说明: Open API 应用 Secret + OAuth Token / 中转站 / Symedia 桥接配置缺失",
        ])
        ctx.record_result(False, detail=detail, resolved=False)
        app_mod._append_self_service_log([f"[{ctx.ts}] [WARN] open_api missing app secret/token relay or symedia bridge"])
        return

    if ctx.symedia_bridge_ready and ctx.direct_url:
        if _run_symedia_direct_branch(ctx):
            return

    if ctx.symedia_bridge_ready and not ctx.direct_url:
        symedia_resources, symedia_error = ctx.fetch_symedia_bridge_resources()
        app_mod._append_self_service_log([
            f"[{ctx.ts}] [INFO] symedia candidates query={ctx.query} resources={len(symedia_resources)} error={symedia_error[:160] if symedia_error else '-'}"
        ])
        symedia_handle_resources = symedia_resources
        symedia_handle_source_label = ctx.symedia_bridge_source_label
        if ctx.advanced_mode and symedia_resources and ctx.wants_pansou_provider and pansou_resources:
            symedia_handle_resources = list(symedia_resources or []) + list(pansou_resources or [])
            symedia_handle_source_label = f"{ctx.symedia_bridge_source_label} + PanSou 搜索"
        if ctx.handle_direct_resources(symedia_handle_resources, symedia_handle_source_label, "symedia"):
            return
        if symedia_resources and ctx.try_interactive_fallback("symedia_candidates_not_auto_usable"):
            return
        if not ctx.official_open_api_ready:
            if pansou_resources and ctx.wants_pansou_provider and ctx.handle_direct_resources(
                pansou_resources, "PanSou 搜索", "pansou"
            ):
                return
            if symedia_resources and not symedia_error:
                symedia_error = f"Symedia 返回 {len(symedia_resources)} 条候选，但被{_filter_desc_label(ctx)}过滤"
            detail = app_mod._build_self_service_detail([
                f"片名: {ctx.title}" if ctx.title else "",
                f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
                f"来源: {ctx.symedia_bridge_source_label}",
                f"说明: {symedia_error}" if symedia_error else "说明: 未找到可用资源",
                f"杜比: {ctx.dolby_label}" if ctx.dolby_preference != "any" else "",
                f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
            ], max_lines=10)
            ctx.record_result(False, detail=detail, resolved=False)
            return

    if ctx.direct_url:
        _run_open_api_direct_branch(ctx)
        return

    media_type = app_mod._self_service_request_type_to_media_type(ctx.request_type)
    query_terms = []
    for candidate in (ctx.title_for_search, ctx.title, ctx.query):
        text = str(candidate or "").strip()
        if text and text not in query_terms:
            query_terms.append(text)

    collected_resources: list[dict] = []
    seen_resource_keys: set[str] = set()

    def _append_open_api_resource(raw_item: dict, **meta) -> None:
        if not isinstance(raw_item, dict):
            return
        item = dict(raw_item)
        provider = str(meta.get("provider") or item.get("provider") or item.get("_provider") or "").strip().lower()
        source_marker = str(meta.get("_source") or item.get("_source") or "").strip().lower()
        is_pansou_item = provider == "pansou" or source_marker == "pansou"
        full_url = app_mod._build_hdhive_full_url(item)
        slug = ""
        if not is_pansou_item:
            slug = app_mod._normalize_hdhive_test_slug(
                item.get("slug") or item.get("resource_slug") or item.get("url") or item.get("full_url") or ""
            )
        elif item.get("slug"):
            slug = str(item.get("slug") or "").strip()
        if slug and not is_pansou_item:
            item["slug"] = slug
        key = (
            f"pansou:{full_url or str(item.get('url') or '').strip() or app_mod._normalize_title_for_match(app_mod._resource_title(item))}"
            if is_pansou_item
            else (
                slug
                or full_url
                or str(item.get("url") or "").strip()
                or app_mod._normalize_title_for_match(app_mod._resource_title(item))
            )
        )
        if not key or key in seen_resource_keys:
            return
        seen_resource_keys.add(key)
        if meta:
            item.update(meta)
        collected_resources.append(item)

    keyword_search_limit = max(ctx.max_results * 2, 8)
    keyword_probe_limit = min(max(ctx.max_results, 1), 2)
    if ctx.storage_mode == "115":
        keyword_search_limit = max(ctx.max_results + 1, 6)
    keyword_slugs: list[str] = []
    keyword_slug_count = 0
    tv_tmdb_ids: list[str] = []
    movie_tmdb_ids: list[str] = []
    tmdb_ids: list[str] = []
    tmdb_call_count = 0
    resource_query_success_count = 0
    resource_query_transient_error_count = 0
    resource_query_empty_success_count = 0
    resource_query_error_reasons: list[str] = []
    open_api_no_resource_diagnostics: list[str] = []
    search_cache_miss_hit = False

    open_api_cache_identity = (
        "relay:" + hashlib.sha256(f"{ctx.open_api_relay_base_url}|{ctx.open_api_relay_token}".encode("utf-8")).hexdigest()[:16]
        if ctx.open_api_relay_ready
        else "direct:" + hashlib.sha256(f"{ctx.open_api_key}|{ctx.open_api_token_state.get('access') or ''}".encode("utf-8")).hexdigest()[:16]
    )
    search_cache_key = (
        str(ctx.base_url or "").strip().rstrip("/").lower(),
        open_api_cache_identity,
        str(media_type or "").strip().lower(),
        str(ctx.request_type or "").strip().lower(),
        str(ctx.request_year or "").strip(),
        str(ctx.tmdb_id_input or "").strip(),
        tuple(int(s) for s in (ctx.requested_seasons or []) if int(s) > 0),
        str(ctx.resolution_preference or "").strip().lower(),
        str(ctx.dolby_preference or "").strip().lower(),
        str(ctx.storage_mode or "").strip().lower(),
        str(ctx.title_for_search or "").strip().lower(),
        str(ctx.title or "").strip().lower(),
        str(ctx.query or "").strip().lower(),
        bool(ctx.open_api_no_site_fallback),
        int(ctx.max_results or 5),
    )
    search_cache_entry = app_mod._self_service_open_api_search_cache_get(search_cache_key)
    if isinstance(search_cache_entry, dict):
        cached_resources = search_cache_entry.get("resources") if isinstance(search_cache_entry.get("resources"), list) else []
        for item in cached_resources:
            _append_open_api_resource(item)
        tmdb_ids = [str(x) for x in (search_cache_entry.get("tmdb_ids") or []) if str(x).strip()]
        tmdb_call_count = int(search_cache_entry.get("tmdb_calls") or 0)
        keyword_slug_count = max(0, int(search_cache_entry.get("keyword_slug_count") or 0))
        if not bool(search_cache_entry.get("hit")) and not collected_resources:
            search_cache_miss_hit = True
            cached_diagnostics = search_cache_entry.get("diagnostics")
            if isinstance(cached_diagnostics, list):
                open_api_no_resource_diagnostics = app_mod._dedupe_detail_lines(cached_diagnostics, max_items=4)
            if not open_api_no_resource_diagnostics:
                open_api_no_resource_diagnostics = ["原因: 命中最近一次无资源缓存（最多 5 分钟），稍后会重新查询"]
        app_mod._append_self_service_log([
            f"[{ctx.ts}] [INFO] open_api search_cache_hit query={ctx.query} hit={bool(search_cache_entry.get('hit'))} resources={len(collected_resources)} tmdb_ids={len(tmdb_ids)}"
        ])
    else:
        if ctx.tmdb_id_input:
            tmdb_ids = [ctx.tmdb_id_input]
        else:
            tmdb_key = (ctx.payload.get("tmdb_api_key") or "").strip()
            tmdb_query_candidates = app_mod._build_tmdb_query_candidates(
                ctx.title_for_search, ctx.title, ctx.query, max_items=4
            )
            if tmdb_key and tmdb_query_candidates:
                search_languages = ("zh-CN", "en-US")
                if media_type:
                    seen_tmdb_ids = set()
                    for q in tmdb_query_candidates:
                        for lang in search_languages:
                            ids = app_mod._tmdb_search_ids(tmdb_key, q, ctx.request_year, media_type, language=lang)
                            for tid in ids:
                                tid_text = str(tid)
                                if tid_text not in seen_tmdb_ids:
                                    seen_tmdb_ids.add(tid_text)
                                    tmdb_ids.append(tid_text)
                            if tmdb_ids:
                                break
                        if tmdb_ids:
                            break
                else:
                    seen_tv_ids = set()
                    seen_movie_ids = set()
                    for q in tmdb_query_candidates:
                        for lang in search_languages:
                            for tid in app_mod._tmdb_search_ids(tmdb_key, q, ctx.request_year, "tv", language=lang):
                                tid_text = str(tid)
                                if tid_text not in seen_tv_ids:
                                    seen_tv_ids.add(tid_text)
                                    tv_tmdb_ids.append(tid_text)
                            for tid in app_mod._tmdb_search_ids(tmdb_key, q, ctx.request_year, "movie", language=lang):
                                tid_text = str(tid)
                                if tid_text not in seen_movie_ids:
                                    seen_movie_ids.add(tid_text)
                                    movie_tmdb_ids.append(tid_text)
                        if tv_tmdb_ids or movie_tmdb_ids:
                            break
                    if ctx.requested_seasons:
                        tmdb_ids = tv_tmdb_ids + [x for x in movie_tmdb_ids if x not in tv_tmdb_ids]
                    else:
                        tmdb_ids = movie_tmdb_ids + [x for x in tv_tmdb_ids if x not in movie_tmdb_ids]
                    tmdb_ids = tmdb_ids[:20]

        tv_tmdb_set = set(tv_tmdb_ids)
        movie_tmdb_set = set(movie_tmdb_ids)
        for tid in tmdb_ids[:1]:
            if media_type:
                mt_candidates = [media_type]
            elif ctx.tmdb_id_input:
                mt_candidates = ["tv"] if ctx.requested_seasons else ["movie"]
            else:
                mt_candidates = []
                if tid in movie_tmdb_set:
                    mt_candidates.append("movie")
                if tid in tv_tmdb_set:
                    mt_candidates.append("tv")
                if not mt_candidates:
                    mt_candidates = ["tv"] if ctx.requested_seasons else ["movie"]
                elif ctx.requested_seasons:
                    mt_candidates = ["tv"] if "tv" in mt_candidates else [mt_candidates[0]]
                else:
                    mt_candidates = [mt_candidates[0]]
            for mt in mt_candidates:
                tmdb_call_count += 1
                try:
                    resp = ctx.call_open_api_resources(mt, tid)
                    resp = resp if isinstance(resp, dict) else {}
                    if not resp.get("success"):
                        resource_query_error_reasons.append(app_mod._describe_hdhive_open_api_failure(resp))
                        if not app_mod._open_api_resource_query_negative_cacheable(resp):
                            resource_query_transient_error_count += 1
                        continue
                    resource_query_success_count += 1
                    data = resp.get("data")
                    if isinstance(data, list) and data:
                        for item in data:
                            if isinstance(item, dict):
                                _append_open_api_resource(item, _tmdb_id=tid, _media_type=mt, _source="tmdb")
                    elif isinstance(data, list):
                        resource_query_empty_success_count += 1
                except Exception:
                    resource_query_error_reasons.append("原因: Open API 查询异常")
                    resource_query_transient_error_count += 1
                    continue
            if query_terms and collected_resources:
                try:
                    current_best_score = max(
                        app_mod._resource_query_match_score(item, query_terms) for item in collected_resources
                    )
                except Exception:
                    current_best_score = 0
                min_candidates_for_break = max(3, min(ctx.max_results, 4))
                if current_best_score >= 4 and len(collected_resources) >= min_candidates_for_break:
                    break
                if current_best_score >= 3 and len(collected_resources) >= (min_candidates_for_break + 2):
                    break

        best_tmdb_score = (
            max(app_mod._resource_query_match_score(item, query_terms) for item in collected_resources)
            if query_terms and collected_resources
            else 0
        )
        need_keyword_fallback = (not collected_resources) or best_tmdb_score < 3
        if need_keyword_fallback and ctx.open_api_no_site_fallback:
            app_mod._append_self_service_log([
                f"[{ctx.ts}] [INFO] open_api skip_keyword_fallback query={ctx.query} no_site_fallback=on score={best_tmdb_score} resources={len(collected_resources)}"
            ])
        elif need_keyword_fallback:
            seen_keyword_slugs = set()
            for term in query_terms[:2]:
                urls, _debug, _tmdb_urls, _tmdb_ids = app_mod._search_hdhive_resource_urls(
                    term,
                    max_results=keyword_search_limit,
                    base_url=ctx.base_url,
                    request_timeout=8,
                )
                for res_url in urls:
                    slug = app_mod._normalize_hdhive_test_slug(res_url)
                    if not slug or slug in seen_keyword_slugs:
                        continue
                    seen_keyword_slugs.add(slug)
                    keyword_slugs.append(slug)
                    if len(keyword_slugs) >= keyword_probe_limit:
                        break
                if len(keyword_slugs) >= keyword_probe_limit:
                    break
        keyword_slug_count = len(keyword_slugs)

    if not collected_resources and not open_api_no_resource_diagnostics:
        diagnostics = []
        if search_cache_miss_hit:
            diagnostics.append("原因: 命中最近一次无资源缓存（最多 5 分钟），稍后会重新查询")
        if not tmdb_ids and not ctx.tmdb_id_input:
            diagnostics.append("原因: TMDB 未命中，无法确定影片 ID")
        diagnostics.extend(app_mod._dedupe_detail_lines(resource_query_error_reasons, max_items=3))
        if resource_query_success_count > 0 and resource_query_empty_success_count >= resource_query_success_count:
            diagnostics.append("原因: Open API 查询成功，但当前返回 0 条资源")
        if keyword_slug_count:
            diagnostics.append(f"补充: 关键词搜索找到 {keyword_slug_count} 个候选 slug，但未形成可用资源")
        open_api_no_resource_diagnostics = app_mod._dedupe_detail_lines(diagnostics, max_items=5)

    if query_terms and collected_resources:
        scored_items = [
            (app_mod._resource_query_match_score(item, query_terms), idx, item)
            for idx, item in enumerate(collected_resources)
        ]
        if any(score > 0 for score, _idx, _item in scored_items):
            scored_items.sort(key=lambda x: (-x[0], x[1]))
            collected_resources = [item for _score, _idx, item in scored_items]

    collect_cap = max(ctx.open_api_pick_limit * 2, 12 if ctx.storage_mode == "115" else 16)
    if len(collected_resources) > collect_cap:
        collected_resources = collected_resources[:collect_cap]
    if search_cache_entry is None:
        can_cache_search_result = not (
            not collected_resources and resource_query_transient_error_count > 0 and resource_query_success_count == 0
        )
        if can_cache_search_result:
            app_mod._self_service_open_api_search_cache_set(
                search_cache_key,
                hit=bool(collected_resources),
                resources=collected_resources,
                tmdb_ids=tmdb_ids,
                tmdb_calls=tmdb_call_count,
                keyword_slug_count=keyword_slug_count,
                diagnostics=open_api_no_resource_diagnostics if not collected_resources else [],
            )
        else:
            app_mod._append_self_service_log([
                f"[{ctx.ts}] [INFO] open_api skip_search_miss_cache query={ctx.query} transient_errors={resource_query_transient_error_count}"
            ])

    before_count = len(collected_resources)
    for item in pansou_resources or []:
        _append_open_api_resource(item, _source="pansou", provider="pansou")
    appended_pansou_count = len(collected_resources) - before_count
    if appended_pansou_count:
        app_mod._append_self_service_log([
            f"[{ctx.ts}] [INFO] merged pansou candidates query={ctx.query} added={appended_pansou_count} total={len(collected_resources)}"
        ])
    app_mod._append_self_service_log([
        f"[{ctx.ts}] [INFO] open_api candidates query={ctx.query} keyword_slugs={keyword_slug_count} tmdb_ids={len(tmdb_ids)} tmdb_calls={tmdb_call_count} resources={len(collected_resources)}"
    ])

    if not collected_resources:
        app_mod._append_self_service_log([f"[{ctx.ts}] [WARN] open_api no resources query={ctx.query}"])
        if ctx.open_api_no_site_fallback:
            reason_text = (
                "说明: 未命中 TMDB ID，未发起 Open API 资源检索（已禁用站点回退）"
                if (not tmdb_ids and not ctx.tmdb_id_input)
                else "说明: Open API 未找到可用资源（已禁用站点回退）"
            )
            detail = app_mod._build_self_service_detail([
                f"片名: {ctx.title}" if ctx.title else "",
                f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
                reason_text,
                *open_api_no_resource_diagnostics,
                f"杜比: {ctx.dolby_label}" if ctx.dolby_preference != "any" else "",
                f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
            ], max_lines=10)
            ctx.record_result(False, detail=detail, resolved=False)
            app_mod._append_self_service_log([f"[{ctx.ts}] [INFO] open_api stop_without_site_fallback query={ctx.query}"])
            return
        fallback_payload = dict(ctx.payload)
        fallback_payload["use_open_api"] = False
        fallback_note = (ctx.request_note or "").strip()
        fallback_payload["note"] = f"{fallback_note}; open_api_fallback" if fallback_note else "open_api_fallback"
        app_mod._append_self_service_log([f"[{ctx.ts}] [INFO] open_api fallback_to_site query={ctx.query}"])
        app_mod._run_self_service_request(fallback_payload)
        return

    if ctx.advanced_mode:
        interactive_resources, filtered_out, unknown_storage_count = app_mod._build_self_service_interactive_resources(
            collected_resources,
            base_url=ctx.base_url,
            open_api_key=ctx.open_api_key,
            requested_seasons=ctx.requested_seasons,
            resolution_preference=ctx.resolution_preference,
            dolby_preference=ctx.dolby_preference,
            storage_mode=ctx.storage_mode,
            open_api_local_rate_limit_per_minute=ctx.open_api_local_rate_limit,
        )
        if not interactive_resources:
            filter_reason = "原因: 候选资源被网盘筛选过滤" if (filtered_out or unknown_storage_count) else ""
            detail = app_mod._build_self_service_detail([
                f"片名: {ctx.title}" if ctx.title else "",
                "模式: 高级交互",
                f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
                f"候选资源: {len(collected_resources)} 条" if collected_resources else "",
                f"已过滤已知非目标网盘: {filtered_out} 条" if filtered_out else "",
                f"待判定网盘已过滤: {unknown_storage_count} 条" if unknown_storage_count and ctx.storage_mode != "any" else "",
                filter_reason,
                "说明: 未找到可展示的候选资源",
            ], max_lines=10)
            ctx.record_result(False, detail=detail, resolved=False)
            app_mod._append_self_service_log([f"[{ctx.ts}] [WARN] interactive mode no resources query={ctx.query}"])
            return

        manual_transfer_supported = bool(
            (app_mod._get_115_cookie(ctx.payload) and app_mod._get_115_target_cid(ctx.payload) and app_mod.Client115)
            or (ctx.symedia_bridge_ready and any(app_mod._resource_is_symedia_bridge_item(item) for item in collected_resources))
        )
        manual_transfer_supported = bool(manual_transfer_supported and ctx.storage_mode != "123")
        detail = app_mod._build_self_service_detail([
            f"片名: {ctx.title}" if ctx.title else "",
            "模式: 高级交互",
            f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
            f"候选资源: {len(interactive_resources)} 条",
            f"已过滤已知非目标网盘: {filtered_out} 条" if filtered_out else "",
            f"待判定网盘已过滤: {unknown_storage_count} 条" if unknown_storage_count and ctx.storage_mode != "any" else "",
            "说明: 已跳过自动优先级筛选与自动转存，请手动选择资源",
            "说明: 当前仅支持手动转存到 115" if not manual_transfer_supported else "",
        ], max_lines=10, max_line_len=220)
        detail = ctx.inject_requester_detail(detail)
        extras = {
            "advanced_mode": True,
            "resources": interactive_resources,
            "interactive_meta": {
                "title": ctx.title,
                "query": ctx.query,
                "storage_mode": ctx.storage_mode,
                "storage_label": ctx.storage_label,
                "request_type": ctx.request_type,
                "request_year": ctx.request_year,
                "season_label": ctx.season_label,
                "resolution_label": ctx.resolution_label,
                "dolby_label": ctx.dolby_label,
                "manual_transfer_supported": manual_transfer_supported,
                "requester_label": ctx.requester_label,
            },
        }
        app_mod._set_self_service_result(
            ctx.request_id,
            "interactive",
            f"已找到 {len(interactive_resources)} 条候选资源，请手动选择转存。",
            detail,
            extras=extras,
        )
        ready_detail = app_mod._build_self_service_detail([
            f"Emby用户: {ctx.requester_label}" if ctx.requester_label else "",
            f"片名: {ctx.title}" if ctx.title else "",
            f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
            f"候选资源: {len(interactive_resources)} 条",
            "说明: 请到页面手动选择转存",
        ])
        app_mod._self_service_notify_interactive_ready(ctx.target_ids, ready_detail)
        app_mod._append_self_service_log([
            f"[{ctx.ts}] [INFO] interactive mode ready query={ctx.query} resources={len(interactive_resources)}"
        ])
        return

    if ctx.requested_seasons:
        season_matched = []
        season_unknown = []
        for item in collected_resources:
            season_res = app_mod._resource_match_seasons(item, ctx.requested_seasons)
            if season_res is True:
                season_matched.append(item)
            elif season_res is None:
                season_unknown.append(item)
        if season_matched:
            collected_resources = season_matched
        elif ctx.season_strict:
            if season_unknown:
                collected_resources = season_unknown
                app_mod._append_self_service_log([
                    f"[{ctx.ts}] [WARN] open_api strict season fallback_to_unknown query={ctx.query} season={ctx.season_label or ''} candidates={len(season_unknown)}"
                ])
            else:
                reason, hint = app_mod._build_season_miss_reason(ctx.requested_seasons, collected_resources)
                detail = app_mod._build_self_service_detail([
                    f"片名: {ctx.title}" if ctx.title else "",
                    f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
                    reason,
                    hint,
                    f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
                ])
                ctx.record_result(False, detail=detail, resolved=False)
                app_mod._append_self_service_log([
                    f"[{ctx.ts}] [WARN] open_api no season match query={ctx.query} season={ctx.season_label or ''}"
                ])
                return

    if ctx.resolution_preference:
        res_matched = [item for item in collected_resources if app_mod._resource_match_resolution(item, ctx.resolution_preference)]
        if res_matched:
            collected_resources = res_matched
    if ctx.storage_mode != "any" and collected_resources:
        storage_prefiltered = []
        storage_filtered_out = 0
        for item in collected_resources:
            guess = app_mod._resource_guess_storage_mode(item)
            if guess and not app_mod._storage_guess_matches_mode(guess, ctx.storage_mode):
                storage_filtered_out += 1
                continue
            storage_prefiltered.append(item)
        if storage_prefiltered:
            collected_resources = storage_prefiltered
        if storage_filtered_out:
            app_mod._append_self_service_log([
                f"[{ctx.ts}] [INFO] open_api prefilter storage query={ctx.query} filtered={storage_filtered_out} remain={len(collected_resources)}"
            ])

    candidate_pool = []
    resources_sorted = app_mod._sort_hdhive_resources(collected_resources, resolution_preference=ctx.resolution_preference)
    already_owned_count = affordable_count = over_threshold_count = unknown_points_count = 0
    for item in resources_sorted:
        guess = app_mod._resource_guess_storage_mode(item)
        if guess and not app_mod._storage_guess_matches_mode(guess, ctx.storage_mode):
            continue
        if item.get("is_unlocked") or item.get("already_owned"):
            already_owned_count += 1
            candidate_pool.append(item)
    for item in resources_sorted:
        if item in candidate_pool:
            continue
        guess = app_mod._resource_guess_storage_mode(item)
        if guess and not app_mod._storage_guess_matches_mode(guess, ctx.storage_mode):
            continue
        points = app_mod._resource_unlock_points(item)
        if points is None:
            unknown_points_count += 1
            continue
        if points <= ctx.unlock_threshold:
            affordable_count += 1
            candidate_pool.append(item)
        else:
            over_threshold_count += 1

    filtered_out_by_dolby = False
    if ctx.dolby_preference != "any" and candidate_pool:
        tagged = [(item, app_mod._resource_is_dolby(item)) for item in candidate_pool]
        if ctx.dolby_preference == "exclude":
            before_count = len(candidate_pool)
            candidate_pool = [item for item, is_dolby in tagged if not is_dolby]
            filtered_out_by_dolby = before_count > 0 and not candidate_pool
        else:
            candidate_pool = (
                [item for item, is_dolby in tagged if is_dolby]
                + [item for item, is_dolby in tagged if not is_dolby]
            )

    if not candidate_pool:
        if collected_resources and ctx.try_interactive_fallback("open_api_candidates_not_auto_usable"):
            return
        detail = app_mod._build_self_service_detail([
            f"片名: {ctx.title}" if ctx.title else "",
            f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
            "说明: 杜比资源已排除" if filtered_out_by_dolby else "说明: 无可用/可解锁资源",
            f"候选资源: {len(resources_sorted)} 条",
            f"已拥有: {already_owned_count} 条" if already_owned_count else "",
            f"可解锁(<=阈值{ctx.unlock_threshold}): {affordable_count} 条" if affordable_count else "",
            f"超过积分阈值: {over_threshold_count} 条" if over_threshold_count else "",
            f"积分未知: {unknown_points_count} 条" if unknown_points_count else "",
            f"杜比: {ctx.dolby_label}" if ctx.dolby_preference != "any" else "",
            f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
        ], max_lines=12)
        ctx.record_result(False, detail=detail, resolved=False)
        app_mod._append_self_service_log([f"[{ctx.ts}] [WARN] open_api no affordable resources query={ctx.query}"])
        return

    picked = None
    picked_slug = ""
    picked_resp = None
    picked_full_url = ""
    filtered_count = 0
    fallback_non115 = None
    unlock_failure_reasons = []
    for item in candidate_pool[:ctx.open_api_pick_limit]:
        slug = item.get("slug") or ""
        unlock_resp = None
        data = item if isinstance(item, dict) else {}
        full_url = app_mod._build_hdhive_full_url(data) if isinstance(data, dict) else ""
        if not slug and not full_url:
            continue
        if not full_url:
            if ctx.try_cached_unlocked_transfer(
                slug,
                item=item,
                source_label_text=f"{ctx.open_api_search_source_label}缓存",
                source_key="open_api_search_cache",
                source_detail="自助观影搜索缓存链接",
            ):
                return
            unlock_resp = ctx.call_open_api_unlock(slug)
            if not unlock_resp.get("success"):
                unlock_failure_reasons.append(app_mod._describe_hdhive_open_api_failure(unlock_resp))
                continue
            data = unlock_resp.get("data") if isinstance(unlock_resp, dict) else {}
            full_url = app_mod._build_hdhive_full_url(data) if isinstance(data, dict) else ""
        if full_url and not app_mod._match_storage_mode(full_url, ctx.storage_mode):
            filtered_count += 1
            continue
        if ctx.storage_mode == "any" and full_url and not app_mod._is_115_url(full_url):
            if fallback_non115 is None:
                fallback_non115 = (data, slug, unlock_resp, full_url)
            continue
        picked = data
        picked_slug = slug
        picked_resp = unlock_resp
        picked_full_url = full_url
        break

    if not picked and fallback_non115:
        picked, picked_slug, picked_resp, picked_full_url = fallback_non115

    if not picked:
        if candidate_pool and ctx.try_interactive_fallback("open_api_no_usable_resource"):
            return
        detail = app_mod._build_self_service_detail([
            f"片名: {ctx.title}" if ctx.title else "",
            f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
            "说明: 未找到可用资源或被过滤",
            f"候选资源: {len(candidate_pool)} 条",
            f"非目标网盘过滤: {filtered_count} 条" if filtered_count else "",
            *app_mod._dedupe_detail_lines(unlock_failure_reasons, max_items=3),
            f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
        ], max_lines=10)
        ctx.record_result(False, detail=detail, resolved=False)
        app_mod._append_self_service_log([
            f"[{ctx.ts}] [WARN] open_api no usable resources query={ctx.query} filtered={filtered_count}"
        ])
        return

    if picked_slug and picked_full_url:
        app_mod._remember_hdhive_cached_unlocked_url(
            picked_slug,
            picked_full_url,
            requested_seasons=ctx.requested_seasons or app_mod._extract_season_candidates(app_mod._resource_title(picked)),
            title=app_mod._resource_title(picked),
            episode_hint_text=" ".join(
                part for part in (app_mod._resource_title(picked), ctx.title, ctx.query, ctx.season_label) if part
            ),
            unlock_points=app_mod._hdhive_open_api_extract_unlock_points(picked_resp or picked),
            resolve_note=str((picked_resp or {}).get("message") or "Open API 解锁成功") if isinstance(picked_resp, dict) else "",
        )
    is_pansou = isinstance(picked, dict) and str(picked.get("provider") or "").lower() == "pansou"
    picked_source_label = "PanSou 搜索" if is_pansou else ctx.open_api_search_source_label
    transfer_ok, transfer_note = app_mod._try_115_share_transfer(
        picked_full_url,
        ctx.payload,
        log_context={
            "title": ctx.title or (app_mod._resource_title(picked) if isinstance(picked, dict) else ""),
            "content": app_mod._format_resource_line(picked) if picked else (ctx.title or picked_full_url),
            "source": "pansou" if is_pansou else "open_api_search",
            "source_label": picked_source_label,
            "source_detail": "自助观影搜索入库",
            "request_id": ctx.request_id,
            "cloud": "115",
            "extra": {"query": ctx.query, "slug": picked_slug, "storage_mode": ctx.storage_mode},
        },
    )
    detail = app_mod._build_self_service_detail([
        f"片名: {ctx.title}" if ctx.title else "",
        f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
        f"来源: {picked_source_label}",
        f"资源: {app_mod._format_resource_line(picked)}" if picked else "",
        f"链接: {picked_full_url}" if picked_full_url else "",
        f"入库: {transfer_note}" if transfer_note else "",
        f"杜比: {ctx.dolby_label}" if ctx.dolby_preference != "any" else "",
        f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
    ])
    ctx.record_result(transfer_ok, detail=detail, resolved=bool(picked_full_url))
    app_mod._append_self_service_log([
        f"[{ctx.ts}] [INFO] open_api success slug={picked_slug} transfer={transfer_ok} note={transfer_note}"
    ])


def _run_site_scrape_branch(ctx: _SelfServiceContext, pansou_resources: list) -> None:
    app_mod = ctx.app_mod
    candidates: list[str] = []
    debug_lines: list[str] = []
    used_query = ctx.query
    tmdb_urls: list[str] = []
    tmdb_ids: list[str] = []
    dolby_filtered_empty = False

    if ctx.direct_url:
        normalized = ctx.direct_url
        if not normalized.startswith("http"):
            normalized = app_mod._normalize_hdhive_url(normalized, ctx.base_url)
        if ctx.dolby_preference == "exclude":
            if app_mod._hdhive_url_is_dolby(normalized, ctx.base_url, cache=ctx.dolby_url_cache) is True:
                detail = app_mod._build_self_service_detail([
                    f"片名: {ctx.title}" if ctx.title else "",
                    f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
                    "说明: 杜比资源已排除",
                    f"杜比: {ctx.dolby_label}",
                    f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
                ])
                ctx.record_result(False, detail=detail, resolved=False)
                app_mod._append_self_service_log([f"[{ctx.ts}] [WARN] direct url excluded dolby"])
                return
        candidates = [normalized]
        used_query = ctx.query or ctx.title or ctx.direct_url
    else:
        query_candidates = [ctx.query] if ctx.query else []
        if ctx.title:
            combos = []
            if ctx.request_year:
                combos.append(f"{ctx.title} {ctx.request_year}")
            if ctx.request_type:
                combos.append(f"{ctx.title} {ctx.request_type}")
            combos.append(ctx.title)
            if ctx.requested_seasons and ctx.title_for_search and ctx.title_for_search != ctx.title:
                combos.insert(0, ctx.title_for_search)
                for season in reversed(ctx.requested_seasons[:5]):
                    combos.insert(0, f"{ctx.title_for_search} S{season:02d}")
                    combos.insert(0, f"{ctx.title_for_search} 第{season}季")
            for item in combos:
                if item and item not in query_candidates:
                    query_candidates.append(item)

        for q in query_candidates:
            candidates, debug_info, found_tmdb_urls, found_tmdb_ids = app_mod._search_hdhive_resource_urls(
                q,
                max_results=ctx.search_fetch_limit,
                base_url=ctx.base_url,
            )
            for item in found_tmdb_urls or []:
                if item not in tmdb_urls:
                    tmdb_urls.append(item)
            for item in found_tmdb_ids or []:
                if item not in tmdb_ids:
                    tmdb_ids.append(item)
            if debug_info:
                debug_lines.extend(debug_info[:8])
            if candidates:
                used_query = q
                break

        if not candidates:
            try:
                tmdb_key = (ctx.payload.get("tmdb_api_key") or "").strip()
            except Exception:
                tmdb_key = ""
            tmdb_ids = []
            if tmdb_key and ctx.title_for_search:
                if ctx.request_type == "电影":
                    tmdb_ids = app_mod._tmdb_search_ids(tmdb_key, ctx.title_for_search, ctx.request_year, "movie")
                elif ctx.request_type == "电视剧":
                    tmdb_ids = app_mod._tmdb_search_ids(tmdb_key, ctx.title_for_search, ctx.request_year, "tv")
                else:
                    tv_ids = app_mod._tmdb_search_ids(tmdb_key, ctx.title_for_search, ctx.request_year, "tv")
                    movie_ids = app_mod._tmdb_search_ids(tmdb_key, ctx.title_for_search, ctx.request_year, "movie")
                    tmdb_ids = app_mod._merge_tmdb_ids(tv_ids, movie_ids, limit=40)
            if tmdb_ids:
                headers = {
                    "User-Agent": "Mozilla/5.0",
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                    "Referer": f"{ctx.base_url}/",
                }
                tmdb_probe_limit = 5 if ctx.request_type in ("电影", "movie", "电视剧", "tv") else 12
                for tid in tmdb_ids[:tmdb_probe_limit]:
                    for prefix in ("movie", "tv"):
                        tmdb_url = f"{ctx.base_url}/tmdb/{prefix}/{tid}?_rsc={int(time.time() * 1000)}"
                        app_mod._fetch_hdhive_urls_from_url(
                            tmdb_url, headers, ctx.base_url, candidates, ctx.search_fetch_limit, debug_lines
                        )
                        if candidates:
                            used_query = f"tmdb:{prefix}:{tid}"
                            break
                    if candidates:
                        break

        if candidates:
            original_count = len(candidates)
            candidates = ctx.apply_dolby_preference_to_urls(candidates)
            if ctx.dolby_preference == "exclude" and original_count > 0 and not candidates:
                dolby_filtered_empty = True
        if candidates:
            candidates = app_mod._prioritize_hdhive_candidates(
                candidates,
                base_url=ctx.base_url,
                open_api_key=ctx.open_api_key,
                season=ctx.requested_seasons,
                season_strict=ctx.season_strict,
                resolution_preference=ctx.resolution_preference,
                max_items=ctx.max_results,
            )
        if candidates and ctx.advanced_mode and not ctx.use_open_api:
            site_resources = []
            base_title = ctx.title_for_search or ctx.title or ctx.query or "影巢资源"
            for idx, cand in enumerate(candidates[:max(ctx.search_fetch_limit, ctx.max_results)], start=1):
                item_title = base_title if len(candidates) == 1 else f"{base_title} #{idx}"
                item = app_mod._build_hdhive_site_resource_item(
                    str(cand or ""), base_url=ctx.base_url, title=item_title, index=idx
                )
                if item.get("slug"):
                    site_resources.append(item)
            handle_resources = site_resources
            handle_source_label = "影巢站点搜索"
            if ctx.wants_pansou_provider and pansou_resources:
                handle_resources = list(site_resources or []) + list(pansou_resources or [])
                handle_source_label = "影巢站点搜索 + PanSou 搜索"
            if ctx.handle_direct_resources(handle_resources, handle_source_label, "hdhive"):
                return
            detail = app_mod._build_self_service_detail([
                f"片名: {ctx.title}" if ctx.title else "",
                "模式: 高级交互",
                f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
                f"来源: {handle_source_label}",
                f"候选资源: {len(handle_resources)} 条" if handle_resources else "",
                "说明: 未找到可展示的候选资源",
                f"杜比: {ctx.dolby_label}" if ctx.dolby_preference != "any" else "",
                f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
            ], max_lines=10)
            ctx.record_result(False, detail=detail, resolved=False)
            app_mod._append_self_service_log([
                f"[{ctx.ts}] [WARN] hdhive site interactive no resources query={ctx.query} candidates={len(candidates)}"
            ])
            return

    if not candidates:
        if pansou_resources and ctx.handle_direct_resources(pansou_resources, "PanSou 搜索", "pansou"):
            return
        if ctx.season_strict and ctx.requested_seasons:
            reason, hint = app_mod._build_season_miss_reason(ctx.requested_seasons)
            if hint:
                reason = f"{reason}，{hint}"
        else:
            reason = "说明: 杜比资源已排除" if dolby_filtered_empty else "说明: 未找到可用资源"
        detail = app_mod._build_self_service_detail([
            f"片名: {ctx.title}" if ctx.title else "",
            f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
            reason,
            f"杜比: {ctx.dolby_label}" if ctx.dolby_preference != "any" else "",
            f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
        ])
        ctx.record_result(False, detail=detail, resolved=False)
        log_line = f"[{ctx.ts}] [WARN] no results for query={ctx.query}"
        if debug_lines:
            app_mod._append_self_service_log([log_line] + [f"[{ctx.ts}] [DEBUG] {line}" for line in debug_lines])
        else:
            app_mod._append_self_service_log([log_line])
        return

    primary = candidates[0]
    real_url = None
    note = ""
    candidate_notes: list[tuple[str, str]] = []
    fallback_non115 = None
    try:
        import telegram_monitor as tg_monitor
        tg_config = tg_monitor.load_config()
        if isinstance(tg_config, dict):
            tg_config["hdhive_base_url"] = ctx.base_url
            if not ctx.use_open_api:
                tg_config["hdhive_open_api_key"] = ""
                tg_config["hdhive_open_api_direct_unlock"] = False
        tg_monitor.current_config = tg_config
        for cand in candidates[:ctx.max_results]:
            resolved_url, resolved_note = tg_monitor._resolve_hdhive_115_url_with_note_sync(cand)
            if resolved_url and not app_mod._match_storage_mode(resolved_url, ctx.storage_mode):
                resolved_url = None
                if ctx.storage_mode != "any":
                    resolved_note = f"非 {ctx.storage_label} 网盘已过滤"
            if resolved_url and ctx.storage_mode == "any" and not app_mod._is_115_url(resolved_url):
                if fallback_non115 is None:
                    fallback_non115 = (cand, resolved_url, resolved_note or "仅解析到非115网盘")
                candidate_notes.append((cand, resolved_note or "非115网盘，继续查找115候选"))
                continue
            candidate_notes.append((cand, resolved_note))
            if resolved_url:
                primary = cand
                real_url = resolved_url
                note = resolved_note
                break

        if not real_url and (tmdb_urls or tmdb_ids):
            extra_candidates: list[str] = []
            headers = {
                "User-Agent": "Mozilla/5.0",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Referer": f"{ctx.base_url}/",
            }
            for tmdb_url in tmdb_urls[:10]:
                app_mod._fetch_hdhive_urls_from_url(
                    tmdb_url, headers, ctx.base_url, extra_candidates, ctx.search_fetch_limit, debug_lines
                )
            for key in tmdb_ids[:10]:
                try:
                    mt, tid = key.split(":", 1)
                except Exception:
                    continue
                tmdb_url = f"{ctx.base_url}/tmdb/{mt}/{tid}?_rsc={int(time.time() * 1000)}"
                app_mod._fetch_hdhive_urls_from_url(
                    tmdb_url, headers, ctx.base_url, extra_candidates, ctx.search_fetch_limit, debug_lines
                )
            if extra_candidates:
                extra_candidates = ctx.apply_dolby_preference_to_urls(extra_candidates)
            tried = {url for url, _ in candidate_notes}
            for cand in extra_candidates:
                if cand in tried:
                    continue
                resolved_url, resolved_note = tg_monitor._resolve_hdhive_115_url_with_note_sync(cand)
                if resolved_url and not app_mod._match_storage_mode(resolved_url, ctx.storage_mode):
                    resolved_url = None
                    if ctx.storage_mode != "any":
                        resolved_note = f"非 {ctx.storage_label} 网盘已过滤"
                if resolved_url and ctx.storage_mode == "any" and not app_mod._is_115_url(resolved_url):
                    if fallback_non115 is None:
                        fallback_non115 = (cand, resolved_url, resolved_note or "仅解析到非115网盘")
                    candidate_notes.append((cand, resolved_note or "非115网盘，继续查找115候选"))
                    continue
                candidate_notes.append((cand, resolved_note))
                if resolved_url:
                    primary = cand
                    real_url = resolved_url
                    note = resolved_note
                    break
        if not real_url and fallback_non115:
            primary, real_url, note = fallback_non115
    except Exception as exc:
        real_url = None
        note = f"解析异常: {exc}"
        candidate_notes.append((primary, note))

    if real_url:
        transfer_ok, transfer_note = app_mod._try_115_share_transfer(
            real_url,
            ctx.payload,
            log_context={
                "title": ctx.title or ctx.query,
                "content": ctx.title or ctx.query or primary or real_url,
                "source": "hdhive_site",
                "source_label": "影巢站点解析",
                "source_detail": "自助观影站点解析入库",
                "request_id": ctx.request_id,
                "cloud": "115",
                "extra": {"query": used_query, "primary": primary, "storage_mode": ctx.storage_mode},
            },
        )
    else:
        transfer_ok, transfer_note = False, "no_real_url"

    detail = app_mod._build_self_service_detail([
        f"片名: {ctx.title}" if ctx.title else "",
        f"网盘: {ctx.storage_label}" if ctx.storage_label != "不限" else "",
        f"链接: {real_url}" if real_url else "",
        f"说明: {note}" if note else "",
        f"入库: {transfer_note}" if transfer_note else "",
        f"杜比: {ctx.dolby_label}" if ctx.dolby_preference != "any" else "",
        f"分辨率: {ctx.resolution_label}" if ctx.resolution_preference else "",
    ])
    ctx.record_result(transfer_ok, detail=detail, resolved=bool(real_url))
    app_mod._append_self_service_log([
        f"[{ctx.ts}] [INFO] done query={used_query} primary={primary} ok={bool(real_url)} transfer={transfer_ok} note={transfer_note}"
    ])


def run_self_service_request(app_mod, payload: dict) -> None:
    ctx = _SelfServiceContext(app_mod, payload)
    app_mod._append_self_service_log([
        f"[{ctx.ts}] [INFO] submit query={ctx.query} requester={ctx.requester_label or '-'} targets={ctx.target_ids} open_api_relay={ctx.open_api_relay_ready} symedia_bridge={ctx.symedia_bridge_ready}"
    ])
    if not ctx.target_ids:
        app_mod._append_self_service_log([f"[{ctx.ts}] [WARN] no targets configured"])
        if ctx.request_id:
            detail = app_mod._build_self_service_detail([
                f"Emby用户: {ctx.requester_label}" if ctx.requester_label else "",
                f"片名: {ctx.title}" if ctx.title else "",
                f"年份: {ctx.request_year}" if ctx.request_year else "",
                "说明: 未配置通知用户",
            ])
            app_mod._set_self_service_result(ctx.request_id, "error", "未配置通知用户。", detail)
        return

    pansou_resources: list = []
    pansou_error = ""
    if ctx.wants_pansou_provider and not ctx.direct_url:
        pansou_resources, pansou_error = ctx.fetch_pansou_resources()
        app_mod._append_self_service_log([
            f"[{ctx.ts}] [INFO] pansou candidates query={ctx.query} resources={len(pansou_resources)} error={pansou_error[:160] if pansou_error else '-'}"
        ])
        if _run_pansou_only_branch(ctx, pansou_resources, pansou_error):
            return

    if ctx.use_open_api:
        _run_open_api_branch(ctx, pansou_resources)
        return

    _run_site_scrape_branch(ctx, pansou_resources)
