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

        def fake_fetch_media_items(base_url, api_key, user_id, library_ids, limit_total=0, max_scan_seconds=0, year_filter=None):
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
