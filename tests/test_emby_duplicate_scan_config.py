import unittest
from unittest.mock import patch
from werkzeug.datastructures import MultiDict

import app.app as app_module


class EmbyDuplicateScanConfigTestCase(unittest.TestCase):
    def test_normalize_emby_gap_fill_scan_limits_default_unlimited(self):
        cfg = app_module._normalize_emby_gap_fill_config({})
        self.assertEqual(cfg.get("duplicate_scan_max_items"), 0)
        self.assertEqual(cfg.get("duplicate_scan_max_scan_seconds"), 0)
        self.assertEqual(cfg.get("duplicate_scan_max_enrich_items"), 0)
        self.assertEqual(cfg.get("duplicate_scan_enrich_timeout_seconds"), 0)

    def test_normalize_emby_gap_fill_scan_limits_clamp(self):
        cfg = app_module._normalize_emby_gap_fill_config({
            "duplicate_scan_max_items": "99999999",
            "duplicate_scan_max_scan_seconds": "-1",
            "duplicate_scan_max_enrich_items": "2500",
            "duplicate_scan_enrich_timeout_seconds": "99999999",
        })
        self.assertEqual(cfg.get("duplicate_scan_max_items"), 300000)
        self.assertEqual(cfg.get("duplicate_scan_max_scan_seconds"), 0)
        self.assertEqual(cfg.get("duplicate_scan_max_enrich_items"), 2500)
        self.assertEqual(cfg.get("duplicate_scan_enrich_timeout_seconds"), 3600)

    def test_emby_gap_form_saves_duplicate_scan_limits(self):
        form = MultiDict({
            "drama_emby_duplicate_scan_max_items": "5000",
            "drama_emby_duplicate_scan_max_scan_seconds": "600",
            "drama_emby_duplicate_scan_max_enrich_items": "1200",
            "drama_emby_duplicate_scan_enrich_timeout_seconds": "1200",
        })
        with app_module.app.test_request_context("/emby", method="POST", data=form):
            cfg = app_module._emby_gap_cfg_from_form({})

        self.assertEqual(cfg.get("duplicate_scan_max_items"), 5000)
        self.assertEqual(cfg.get("duplicate_scan_max_scan_seconds"), 600)
        self.assertEqual(cfg.get("duplicate_scan_max_enrich_items"), 1200)
        self.assertEqual(cfg.get("duplicate_scan_enrich_timeout_seconds"), 1200)

    def test_emby_settings_form_preserves_gap_fill_options(self):
        form = MultiDict({
            "drama_emby_base_url": "http://emby",
            "drama_emby_api_key": "key",
            "drama_emby_user_id": "user",
            "drama_emby_library_ids": "lib1",
        })
        base = {
            "enabled": True,
            "resource_provider": "hdhive",
            "ignore_list": "Skip Me",
            "notify_user_ids": "42",
            "only_aired": False,
            "max_series": 99,
            "max_missing_requests": 7,
            "request_cooldown_hours": 3,
            "series_workers": 4,
            "auto_sync_interval_minutes": 120,
            "auto_sync_cron_expr": "15 */6 * * *",
        }
        with app_module.app.test_request_context("/emby", method="POST", data=form):
            cfg = app_module._emby_gap_cfg_from_form(base)

        self.assertEqual(cfg.get("base_url"), "http://emby")
        self.assertTrue(cfg.get("enabled"))
        self.assertEqual(cfg.get("resource_provider"), "hdhive")
        self.assertEqual(cfg.get("ignore_list"), "Skip Me")
        self.assertEqual(cfg.get("auto_sync_interval_minutes"), 120)
        self.assertEqual(cfg.get("max_missing_requests"), 7)

    def test_emby_gap_config_falls_back_removed_providers_to_self_service(self):
        for legacy_provider in ("pansou", "all"):
            cfg = app_module._normalize_emby_gap_fill_config({"resource_provider": legacy_provider})
            self.assertEqual(cfg.get("resource_provider"), "self_service")

    def test_gap_fill_form_preserves_emby_connection_options(self):
        form = MultiDict([
            ("drama_emby_gap_fill_library_scope_present", "1"),
            ("drama_emby_gap_fill_library_id", "lib-tv-1"),
            ("drama_emby_gap_fill_library_id", "lib-tv-2"),
            ("drama_emby_gap_fill_enabled", "on"),
            ("drama_emby_resource_provider", "hdhive"),
            ("drama_emby_ignore_list", "Skip Me"),
            ("drama_emby_notify_user_ids", "42"),
            ("drama_emby_max_series", "30"),
            ("drama_emby_series_workers", "5"),
            ("drama_emby_max_missing_requests", "6"),
            ("drama_emby_request_cooldown_hours", "2"),
            ("drama_emby_auto_sync_interval_minutes", "90"),
        ])
        base = {
            "base_url": "http://emby",
            "api_key": "key",
            "user_id": "user",
            "library_ids": "lib1",
            "duplicate_scan_max_items": 5000,
        }
        with app_module.app.test_request_context("/emby", method="POST", data=form):
            cfg = app_module._emby_gap_fill_cfg_from_form(base)

        self.assertEqual(cfg.get("base_url"), "http://emby")
        self.assertEqual(cfg.get("api_key"), "key")
        self.assertEqual(cfg.get("library_ids"), "lib1")
        self.assertEqual(cfg.get("gap_fill_library_ids"), "lib-tv-1,lib-tv-2")
        self.assertEqual(cfg.get("duplicate_scan_max_items"), 5000)
        self.assertTrue(cfg.get("enabled"))
        self.assertEqual(cfg.get("resource_provider"), "hdhive")
        self.assertEqual(cfg.get("max_series"), 30)

    def test_gap_fill_library_scope_migrates_from_global_scope(self):
        inherited = app_module._normalize_emby_gap_fill_config({"library_ids": "lib1,lib2"})
        explicit_all = app_module._normalize_emby_gap_fill_config({
            "library_ids": "lib1,lib2",
            "gap_fill_library_ids": "",
        })

        self.assertEqual(inherited.get("gap_fill_library_ids"), "lib1,lib2")
        self.assertEqual(explicit_all.get("gap_fill_library_ids"), "")

    def test_gap_fill_form_preserves_library_scope_when_library_list_unavailable(self):
        with app_module.app.test_request_context("/emby", method="POST", data={
            "drama_emby_gap_fill_enabled": "on",
        }):
            cfg = app_module._emby_gap_fill_cfg_from_form({
                "gap_fill_library_ids": "lib-tv-1",
            })

        self.assertEqual(cfg.get("gap_fill_library_ids"), "lib-tv-1")

    def test_role_localization_uses_separate_config_with_legacy_fallback(self):
        legacy_gap_cfg = {
            "role_localization_ai_base_url": "https://legacy.example/v1",
            "role_localization_ai_api_key": "legacy-key",
            "role_localization_ai_model": "legacy-model",
            "role_localization_max_items": "80",
        }

        cfg = app_module._normalize_emby_role_localization_config(None, legacy_gap_cfg)

        self.assertEqual(cfg.get("ai_base_url"), "https://legacy.example/v1")
        self.assertEqual(cfg.get("ai_api_key"), "legacy-key")
        self.assertEqual(cfg.get("ai_model"), "legacy-model")
        self.assertEqual(cfg.get("max_items"), 80)
        self.assertEqual(cfg.get("item_delay_ms"), 200)
        self.assertEqual(cfg.get("ai_timeout_seconds"), 30)
        self.assertEqual(cfg.get("ai_retry_times"), 3)
        self.assertEqual(cfg.get("mode"), "incremental")
        self.assertFalse(cfg.get("auto_enabled"))
        self.assertEqual(cfg.get("auto_interval_minutes"), 5)

    def test_role_localization_default_max_items_is_unlimited(self):
        cfg = app_module._normalize_emby_role_localization_config(None)

        self.assertEqual(cfg.get("max_items"), 0)

    def test_role_localization_zero_max_items_means_all(self):
        self.assertEqual(
            app_module._normalize_emby_role_localization_config({"max_items": "0"}).get("max_items"),
            0,
        )

        form = MultiDict({
            "drama_emby_role_localization_max_items": "0",
            "drama_emby_role_ai_base_url": "https://ai.example/v1",
            "drama_emby_role_ai_api_key": "ai-key",
            "drama_emby_role_ai_model": "ai-model",
            "drama_emby_role_ai_timeout_seconds": "60",
            "drama_emby_role_ai_retry_times": "5",
            "drama_emby_role_item_delay_ms": "350",
            "drama_emby_role_english_strategy": "ai_transliterate",
            "drama_emby_role_prefix_mode": "none",
            "drama_emby_role_auto_enabled": "on",
            "drama_emby_role_auto_interval_minutes": "8",
            "drama_emby_role_auto_recent_limit": "40",
            "drama_emby_role_auto_excluded_library_id": ["libX", "libY"],
        })
        with app_module.app.test_request_context("/emby", method="POST", data=form):
            cfg = app_module._emby_role_localization_cfg_from_form({}, {})

        self.assertEqual(cfg.get("max_items"), 0)
        self.assertEqual(cfg.get("mode"), "incremental")
        self.assertEqual(cfg.get("item_delay_ms"), 350)
        self.assertEqual(cfg.get("ai_timeout_seconds"), 60)
        self.assertEqual(cfg.get("ai_retry_times"), 5)
        self.assertEqual(cfg.get("english_role_strategy"), "ai_transliterate")
        self.assertEqual(cfg.get("role_prefix_mode"), "none")
        self.assertTrue(cfg.get("auto_enabled"))
        self.assertEqual(cfg.get("auto_interval_minutes"), 8)
        self.assertEqual(cfg.get("auto_recent_limit"), 40)
        self.assertEqual(cfg.get("auto_excluded_library_ids"), "libX,libY")

    def test_role_localization_timeout_retry_clamp(self):
        cfg = app_module._normalize_emby_role_localization_config({
            "ai_timeout_seconds": "999",
            "ai_retry_times": "-1",
        })
        self.assertEqual(cfg.get("ai_timeout_seconds"), 180)
        self.assertEqual(cfg.get("ai_retry_times"), 0)

        form = MultiDict({
            "drama_emby_role_ai_timeout_seconds": "1",
            "drama_emby_role_ai_retry_times": "99",
        })
        with app_module.app.test_request_context("/emby", method="POST", data=form):
            cfg_from_form = app_module._emby_role_localization_cfg_from_form({}, {})
        self.assertEqual(cfg_from_form.get("ai_timeout_seconds"), 5)
        self.assertEqual(cfg_from_form.get("ai_retry_times"), 8)

    def test_role_localization_run_form_mode_is_not_saved_setting(self):
        form = MultiDict({
            "action": "run_emby_role_localization",
            "role_library_id": "lib1",
            "role_localization_run_mode": "full",
        })

        self.assertFalse(app_module._form_has_emby_role_localization_settings(form))
        self.assertEqual(app_module._normalize_emby_role_localization_mode(form.get("role_localization_run_mode")), "full")
        with app_module.app.test_request_context("/emby", method="POST", data=form):
            cfg = app_module._emby_role_localization_cfg_from_form({"mode": "full"}, {})

        self.assertEqual(cfg.get("mode"), "incremental")

    def test_role_localization_mode_controls_cjk_candidates(self):
        item = {
            "People": [
                {"Type": "Actor", "Name": "A", "Role": "Stone"},
                {"Type": "Actor", "Name": "B", "Role": "林黛玉"},
                {"Type": "Actor", "Name": "C", "Role": "饰 贾宝玉"},
                {"Type": "Director", "Name": "D", "Role": "导演"},
            ]
        }

        incremental = app_module._emby_item_role_candidates(item)
        full = app_module._emby_item_role_candidates(item, mode="full")

        self.assertEqual([v["role"] for v in incremental], ["Stone"])
        self.assertEqual([v["role"] for v in full], ["Stone", "林黛玉"])

    def test_fetch_role_localization_items_zero_limit_reads_all_pages(self):
        calls = []

        def fake_request_json(base_url, api_key, path, params=None, timeout=30):
            calls.append((path, dict(params or {})))
            start = int((params or {}).get("StartIndex") or 0)
            limit = int((params or {}).get("Limit") or 100)
            total = 205
            items = [{"Id": f"item-{idx}"} for idx in range(start, min(start + limit, total))]
            return True, {"Items": items, "TotalRecordCount": total}, ""

        with patch.object(app_module, "_emby_request_json", side_effect=fake_request_json):
            items, err = app_module._emby_fetch_role_localization_items(
                "http://emby",
                "key",
                "user",
                [],
                0,
            )

        self.assertEqual(err, "")
        self.assertEqual(len(items), 205)
        self.assertEqual([path for path, _ in calls], ["/Items", "/Items", "/Items"])
        self.assertEqual([call.get("Limit") for _, call in calls], ["100", "100", "100"])
        self.assertEqual([call.get("StartIndex") for _, call in calls], ["0", "100", "200"])

    def test_fetch_recent_role_localization_items_sorts_and_deduplicates(self):
        paths = []

        def fake_request_json(base_url, api_key, path, params=None, timeout=30):
            paths.append(path)
            parent_id = (params or {}).get("ParentId") or ""
            if parent_id == "lib2":
                return True, {"Items": [
                    {"Id": "b", "Name": "B", "DateCreated": "2026-05-02T00:00:00Z"},
                    {"Id": "a", "Name": "A duplicate", "DateCreated": "2026-05-01T00:00:00Z"},
                ]}, ""
            return True, {"Items": [
                {"Id": "a", "Name": "A", "DateCreated": "2026-05-01T00:00:00Z"},
                {"Id": "c", "Name": "C", "DateCreated": "2026-05-03T00:00:00Z"},
            ]}, ""

        with patch.object(app_module, "_emby_request_json", side_effect=fake_request_json):
            items, err = app_module._emby_fetch_recent_role_localization_items(
                "http://emby",
                "key",
                "user",
                ["lib1", "lib2"],
                30,
            )

        self.assertEqual(err, "")
        self.assertEqual([item["Id"] for item in items], ["c", "b", "a"])
        self.assertEqual(paths, ["/Items", "/Items"])

    def test_emby_settings_form_does_not_store_role_config_in_gap_fill(self):
        form = MultiDict({
            "drama_emby_role_localization_max_items": "60",
            "drama_emby_role_ai_base_url": "https://ai.example/v1",
            "drama_emby_role_ai_api_key": "ai-key",
            "drama_emby_role_ai_model": "ai-model",
        })
        with app_module.app.test_request_context("/emby", method="POST", data=form):
            gap_cfg = app_module._emby_gap_cfg_from_form({
                "role_localization_ai_base_url": "https://legacy.example/v1",
                "role_localization_ai_api_key": "legacy-key",
                "role_localization_ai_model": "legacy-model",
                "role_localization_max_items": "80",
            })
            role_cfg = app_module._emby_role_localization_cfg_from_form({}, {})

        self.assertNotIn("role_localization_ai_base_url", gap_cfg)
        self.assertNotIn("role_localization_ai_api_key", gap_cfg)
        self.assertNotIn("role_localization_ai_model", gap_cfg)
        self.assertNotIn("role_localization_max_items", gap_cfg)
        self.assertEqual(role_cfg.get("ai_base_url"), "https://ai.example/v1")
        self.assertEqual(role_cfg.get("ai_api_key"), "ai-key")
        self.assertEqual(role_cfg.get("ai_model"), "ai-model")
        self.assertEqual(role_cfg.get("ai_timeout_seconds"), 30)
        self.assertEqual(role_cfg.get("ai_retry_times"), 3)
        self.assertEqual(role_cfg.get("max_items"), 60)

    def test_running_scan_with_dead_thread_is_not_considered_active(self):
        state = {
            "status": "running",
            "pid": app_module.os.getpid(),
            "updated_at": app_module.time.time(),
        }
        with patch.object(app_module, "_EMBY_DUPLICATE_SCAN_THREAD", None):
            self.assertFalse(app_module._emby_duplicate_scan_thread_alive_for_state(state))

    def test_duplicate_year_filter_builds_emby_request_params(self):
        self.assertEqual(
            app_module._emby_year_filter_request_params({"mode": "exact", "year": "2026"}),
            {"Years": "2026"},
        )
        self.assertEqual(
            app_module._emby_year_filter_request_params({"mode": "range", "year_from": "2025", "year_to": "2026"}),
            {"Years": "2025,2026"},
        )
        self.assertEqual(
            app_module._emby_year_filter_request_params({"mode": "exclude", "exclude_years": ["2026"]}),
            {},
        )

    def test_duplicate_year_filter_uses_premiere_date_fallback(self):
        items = [
            {"Id": "ep-2026", "PremiereDate": "2026-01-02T00:00:00Z"},
            {"Id": "ep-2025", "PremiereDate": "2025-12-31T00:00:00Z"},
        ]
        filtered = app_module._filter_emby_items_by_year(items, {"mode": "exact", "year": "2026"})
        self.assertEqual([item.get("Id") for item in filtered], ["ep-2026"])

    def test_tv_duplicate_scan_does_not_push_year_filter_to_emby(self):
        calls = []

        def fake_fetch_media_items(base_url, api_key, user_id, library_ids, limit_total=0, max_scan_seconds=0, year_filter=None, cancel_cb=None):
            calls.append((list(library_ids or []), year_filter))
            return [], ""

        with patch.object(app_module, "_normalize_emby_gap_fill_config", return_value={"base_url": "http://emby", "api_key": "key", "user_id": "u"}), \
             patch.object(app_module, "_emby_resolve_user_id", return_value=("u", "")), \
             patch.object(app_module, "_emby_fetch_library_items", return_value=([{"id": "tv1", "type": "tvshows", "name": "TV"}], "")), \
             patch.object(app_module, "_emby_fetch_media_items_for_dedupe", side_effect=fake_fetch_media_items):
            app_module._build_emby_duplicate_scan_result(
                {"drama_calendar": {"emby_gap_fill": {}}},
                "duplicates",
                ["tv1"],
                {"mode": "exact", "year": "2025"},
            )

        self.assertEqual(calls, [(["tv1"], None)])


if __name__ == "__main__":
    unittest.main()
