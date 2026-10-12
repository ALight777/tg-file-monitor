import unittest
from unittest.mock import patch

import app.app as app_module  # noqa: F401  (确保模块已加载)

from app.app import (
    _emby_missing_marker_fields_state,
    _run_emby_gap_fill_once,
)


class EmbyGapFillMarkerSupportTestCase(unittest.TestCase):
    """新版 Emby（4.9+）不再返回 IsMissing/LocationType 字段时的提示与状态判定。"""

    def _build_base_config(self):
        return {
            "hdhive_auto_unlock_points_threshold": 0,
            "drama_calendar": {
                "tmdb_api_key": "",
                "emby_gap_fill": {
                    "enabled": True,
                    "base_url": "http://127.0.0.1:8096",
                    "api_key": "emby-key",
                    "user_id": "",
                    "library_ids": "",
                    "only_aired": True,
                    "max_series": 20,
                    "max_missing_requests": 1,
                    "request_cooldown_hours": 24,
                    "auto_sync_interval_minutes": 360,
                    "auto_sync_cron_expr": "",
                    "notify_user_ids": "",
                },
            },
        }

    def _runtime(self):
        return {
            "enabled": True,
            "targets": ["@emby_bot"],
            "notify_targets": ["@emby_bot"],
            "effective_targets": ["@emby_bot"],
            "max_results": 5,
            "hdhive_api_key": "open-api-key",
            "use_open_api": True,
            "allow_open_api_direct": True,
            "storage_mode": "115",
            "base_url": "https://hdhive.com",
            "tmdb_api_key": "",
        }

    def _run_once(
        self,
        config,
        fetched_items,
        *,
        bulk_error="Episode 索引读取失败",
        bulk_results=None,
        verify_items=None,
    ):
        series_items = [{"Id": "series-1", "Name": "示例剧", "ProductionYear": 2026}]
        if verify_items is None:
            verify_items = fetched_items
        with patch("app.app._get_self_service_runtime", return_value=self._runtime()), \
             patch("app.app._emby_resolve_user_id", return_value=("user-1", "")), \
             patch("app.app._emby_fetch_series_items", return_value=(series_items, "")), \
             patch("app.app._emby_fetch_missing_episode_items", return_value=(fetched_items, "")), \
             patch("app.app._emby_fetch_episode_items", return_value=(verify_items, "")), \
             patch(
                 "app.app._emby_fetch_episode_index_bulk",
                 return_value=(bulk_results if bulk_results is not None else {}, bulk_error),
             ), \
             patch("app.app._load_emby_gap_fill_state_data", return_value={"requested": {}, "last_run": {}}), \
             patch("app.app._save_emby_gap_fill_state_data"), \
             patch("app.app._append_emby_gap_fill_log"), \
             patch("app.app._enqueue_message"), \
             patch("app.app._set_self_service_result"), \
             patch("app.app._run_self_service_request"):
            return _run_emby_gap_fill_once(config, trigger="scheduler")

    def test_marker_field_state_detects_absent_and_present_fields(self):
        episode_without_markers = {
            "Name": "第 1 集",
            "ParentIndexNumber": 1,
            "IndexNumber": 1,
            "SeriesName": "示例剧",
        }
        self.assertIs(_emby_missing_marker_fields_state([episode_without_markers]), False)
        self.assertIs(_emby_missing_marker_fields_state([{"IsMissing": None}]), True)
        self.assertIs(_emby_missing_marker_fields_state([{"LocationType": None}]), True)
        self.assertIs(_emby_missing_marker_fields_state([{"IsMissing": True}]), True)
        self.assertIsNone(_emby_missing_marker_fields_state([]))
        self.assertIsNone(_emby_missing_marker_fields_state([{}]))
        self.assertIsNone(_emby_missing_marker_fields_state(None))

    def test_strict_mode_without_marker_fields_warns_and_explains(self):
        config = self._build_base_config()
        config["drama_calendar"]["emby_gap_fill"]["strict_missing_markers_only"] = True
        fetched_items = [
            {"Name": "第 1 集", "ParentIndexNumber": 1, "IndexNumber": 1, "PremiereDate": "2026-01-01T00:00:00Z"},
            {"Name": "第 3 集", "ParentIndexNumber": 1, "IndexNumber": 3, "PremiereDate": "2026-01-02T00:00:00Z"},
        ]

        result = self._run_once(config, fetched_items)

        self.assertIs(result.get("missing_markers_supported"), False)
        self.assertEqual(result.get("status"), "warning")
        self.assertEqual(result.get("summary", {}).get("missing"), 0)
        message = str(result.get("message") or "")
        self.assertIn("严格模式", message)
        self.assertIn("不会发现任何缺集", message)

    def test_zero_result_without_markers_emits_hint(self):
        config = self._build_base_config()
        fetched_items = [
            {"Name": "第 1 集", "ParentIndexNumber": 1, "IndexNumber": 1, "PremiereDate": "2026-01-01T00:00:00Z"},
            {"Name": "第 2 集", "ParentIndexNumber": 1, "IndexNumber": 2, "PremiereDate": "2026-01-02T00:00:00Z"},
        ]

        result = self._run_once(config, fetched_items)

        self.assertIs(result.get("missing_markers_supported"), False)
        self.assertEqual(result.get("status"), "warning")
        message = str(result.get("message") or "")
        self.assertIn("未返回缺失剧集标记", message)

    def test_markers_present_keeps_success_without_warning(self):
        config = self._build_base_config()
        fetched_items = [
            {
                "IsMissing": True,
                "LocationType": "virtual",
                "ParentIndexNumber": 1,
                "IndexNumber": 2,
                "PremiereDate": "2026-01-02T00:00:00Z",
            },
        ]

        result = self._run_once(
            config,
            fetched_items,
            bulk_error="",
            bulk_results={"series-1": fetched_items},
        )

        self.assertIs(result.get("missing_markers_supported"), True)
        self.assertEqual(result.get("summary", {}).get("missing"), 1)
        message = str(result.get("message") or "")
        self.assertNotIn("严格模式", message)
        self.assertNotIn("Episode 索引读取失败", message)
        self.assertNotIn("未返回缺失剧集标记", message)

    def test_index_read_failure_is_surfaced_in_message(self):
        config = self._build_base_config()
        fetched_items = [
            {
                "IsMissing": True,
                "LocationType": "virtual",
                "ParentIndexNumber": 1,
                "IndexNumber": 4,
                "PremiereDate": "2026-01-04T00:00:00Z",
            },
        ]

        result = self._run_once(config, fetched_items, bulk_error="Episode 索引查询超时")

        message = str(result.get("message") or "")
        self.assertIn("Episode 索引读取失败", message)
        self.assertIn("Episode 索引查询超时", message)
        # 回退逐剧仍扫到了缺集，结果可用，不降级
        self.assertEqual(result.get("summary", {}).get("missing"), 1)
        self.assertEqual(result.get("status"), "success")

    def test_index_read_failure_with_empty_result_warns(self):
        config = self._build_base_config()
        fetched_items = [
            {
                "IsMissing": True,
                "LocationType": "virtual",
                "ParentIndexNumber": 9,
                "IndexNumber": 1,
                "PremiereDate": "2030-01-01T00:00:00Z",
            },
        ]

        result = self._run_once(config, fetched_items, bulk_error="Episode 索引查询超时")

        self.assertEqual(result.get("summary", {}).get("missing"), 0)
        self.assertEqual(result.get("status"), "warning")
        self.assertIn("Episode 索引读取失败", str(result.get("message") or ""))


if __name__ == "__main__":
    unittest.main()
