import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

import app.app as app_module


class SelfServiceSeasonFallbackTestCase(unittest.TestCase):
    def setUp(self):
        try:
            app_module._HDHIVE_OPEN_API_RATE_LIMIT_CACHE.clear()
        except Exception:
            pass
        try:
            app_module._SELF_SERVICE_OPEN_API_SEARCH_CACHE.clear()
        except Exception:
            pass
        try:
            app_module._OPEN_API_RESOURCES_CACHE.clear()
        except Exception:
            pass
        try:
            app_module._OPEN_API_RESOURCES_NEGATIVE_CACHE.clear()
        except Exception:
            pass
        try:
            app_module._HDHIVE_OPEN_API_BACKOFF_CACHE.clear()
        except Exception:
            pass
        try:
            app_module._HDHIVE_UNLOCK_RESULT_CACHE.clear()
        except Exception:
            pass
        try:
            app_module._HDHIVE_UNLOCK_INFLIGHT.clear()
        except Exception:
            pass

    def test_extract_season_candidates_supports_s_prefixed_range(self):
        result = app_module._extract_season_candidates("Slow Horses S01-S04 完结季")
        self.assertEqual(result, [1, 2, 3, 4])

    def test_extract_season_candidates_supports_full_total_seasons(self):
        result = app_module._extract_season_candidates("Slow Horses 全4季 4K")
        self.assertEqual(result, [1, 2, 3, 4])

    def test_extract_season_candidates_supports_plain_range_with_season_suffix(self):
        result = app_module._extract_season_candidates("Slow Horses 1-4季全")
        self.assertEqual(result, [1, 2, 3, 4])

    def test_resource_match_season_open_ended_pack_returns_unknown(self):
        item = {
            "title": "Slow Horses S01-S完结季",
            "season": 1,
        }
        result = app_module._resource_match_season(item, 3)
        self.assertIsNone(result)

    def test_resource_match_season_full_total_seasons_matches_requested(self):
        item = {
            "title": "Slow Horses 全4季 4K",
        }
        result = app_module._resource_match_season(item, 3)
        self.assertTrue(result)

    def test_open_api_rate_limit_allows_three_requests_per_minute(self):
        url = "https://hdhive.com/api/open/ping"
        api_key = "api-key"

        wait1 = app_module._reserve_hdhive_open_api_slot(url, api_key, now_ts=100.0)
        wait2 = app_module._reserve_hdhive_open_api_slot(url, api_key, now_ts=110.0)
        wait3 = app_module._reserve_hdhive_open_api_slot(url, api_key, now_ts=120.0)
        wait4 = app_module._reserve_hdhive_open_api_slot(url, api_key, now_ts=130.0)
        wait5 = app_module._reserve_hdhive_open_api_slot(url, api_key, now_ts=161.0)

        self.assertEqual(wait1, 0.0)
        self.assertEqual(wait2, 0.0)
        self.assertEqual(wait3, 0.0)
        self.assertGreater(wait4, 0.0)
        self.assertEqual(wait5, 0.0)

    def test_open_api_request_retries_once_when_429(self):
        too_many = Mock()
        too_many.status_code = 429
        too_many.headers = {"Retry-After": "2"}
        too_many.text = '{"success": false, "message": "too many requests"}'
        too_many.json.return_value = {"success": False, "code": "429", "message": "too many requests"}

        success = Mock()
        success.status_code = 200
        success.headers = {"Content-Type": "application/json"}
        success.text = '{"success": true}'
        success.json.return_value = {"success": True, "data": {"ok": True}}

        with patch("app.app._wait_for_hdhive_open_api_slot"), \
             patch("app.app.time.sleep") as sleep_mock, \
             patch("app.app._requests_request", side_effect=[too_many, success]) as req_mock:
            result = app_module._hdhive_open_api_request(
                "GET",
                "https://hdhive.com/api/open/ping",
                "api-key",
            )

        self.assertTrue(bool(result.get("success")))
        self.assertEqual(req_mock.call_count, 2)
        sleep_mock.assert_called_once_with(2)

    def test_prioritize_candidates_keeps_unknown_when_season_strict(self):
        candidates = [
            "ABCDEFGHIJKLMNOP",
            "QRSTUVWXYZABCDEF",
        ]

        result = app_module._prioritize_hdhive_candidates(
            candidates,
            base_url="https://hdhive.com",
            season=[1],
            season_strict=True,
            max_items=5,
        )

        self.assertEqual(result, candidates)

    def test_run_self_service_strict_season_unknown_fallback_continues(self):
        payload = {
            "request_id": "rid-season-fallback",
            "query": "诊疗中",
            "title": "诊疗中",
            "notify_targets": ["@tester"],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电视剧",
            "year": "",
            "note": "",
            "hdhive_url": "",
            "use_open_api": True,
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "tmdb_id": "12345",
            "unlock_threshold": 0,
            "open_api_direct_unlock": False,
            "storage_mode": "115",
            "dolby_preference": "any",
            "season": "S01",
            "resolution": "",
            "advanced_mode": False,
        }

        with patch("app.app._append_self_service_log"), \
             patch("app.app._hdhive_open_api_resources", return_value={
                 "success": True,
                 "data": [
                     {
                         "slug": "ABCDEFGHIJKLMNOP",
                         "title": "诊疗中",
                         "unlock_points": 0,
                     }
                 ],
             }), \
             patch("app.app._hdhive_open_api_unlock", return_value={
                 "success": True,
                 "data": {
                     "full_url": "https://115.com/s/demo?password=abcd",
                 },
             }), \
             patch("app.app._try_115_share_transfer", return_value=(True, "transfer_ok")), \
             patch("app.app._set_self_service_result") as set_result, \
             patch("app.app._self_service_notify_result"):
            app_module._run_self_service_request(payload)

        set_result.assert_called()
        rid, status, message, detail = set_result.call_args[0][:4]
        self.assertEqual(rid, "rid-season-fallback")
        self.assertEqual(status, "success")
        self.assertIn("资源已入库", message)
        self.assertIn("来源: Open API 搜索", detail)

    def test_run_self_service_can_fallback_to_interactive_candidates(self):
        payload = {
            "request_id": "rid-interactive-fallback",
            "query": "小敏家 电视剧",
            "title": "小敏家",
            "notify_targets": ["@tester"],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电视剧",
            "year": "",
            "note": "Emby 手动补缺 S01",
            "hdhive_url": "",
            "use_open_api": True,
            "resource_provider": "hdhive",
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "tmdb_id": "12345",
            "unlock_threshold": 0,
            "open_api_direct_unlock": False,
            "storage_mode": "115",
            "dolby_preference": "any",
            "season": "S01",
            "resolution": "",
            "advanced_mode": False,
            "allow_interactive_fallback": True,
        }

        with patch("app.app._append_self_service_log"), \
             patch("app.app._hdhive_open_api_resources", return_value={
                 "success": True,
                 "data": [
                     {
                         "slug": "ABCDEFGHIJKLMNOP",
                         "title": "小敏家",
                         "unlock_points": 99,
                         "full_url": "https://115.com/s/demo?password=abcd",
                     }
                 ],
             }) as resources, \
             patch("app.app._hdhive_open_api_unlock") as unlock, \
             patch("app.app._try_115_share_transfer") as transfer, \
             patch("app.app._set_self_service_result") as set_result, \
             patch("app.app._self_service_notify_interactive_ready") as notify_ready, \
             patch("app.app._self_service_notify_result"):
            app_module._run_self_service_request(payload)

        self.assertGreaterEqual(resources.call_count, 1)
        unlock.assert_not_called()
        transfer.assert_not_called()
        set_result.assert_called()
        rid, status, message, detail = set_result.call_args[0][:4]
        self.assertEqual(rid, "rid-interactive-fallback")
        self.assertEqual(status, "interactive")
        self.assertIn("候选资源", message)
        self.assertIn("模式: 高级交互", detail)
        notify_ready.assert_called_once()

    def test_run_self_service_strict_season_explicit_mismatch_still_fails(self):
        payload = {
            "request_id": "rid-season-mismatch",
            "query": "诊疗中",
            "title": "诊疗中",
            "notify_targets": ["@tester"],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电视剧",
            "year": "",
            "note": "",
            "hdhive_url": "",
            "use_open_api": True,
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "tmdb_id": "12345",
            "unlock_threshold": 0,
            "open_api_direct_unlock": False,
            "storage_mode": "115",
            "dolby_preference": "any",
            "season": "S01",
            "resolution": "",
            "advanced_mode": False,
        }

        with patch("app.app._append_self_service_log"), \
             patch("app.app._hdhive_open_api_resources", return_value={
                 "success": True,
                 "data": [
                     {
                         "slug": "ABCDEFGHIJKLMNOP",
                         "title": "诊疗中 第二季",
                         "season": 2,
                         "unlock_points": 0,
                     }
                 ],
             }), \
             patch("app.app._hdhive_open_api_unlock") as open_api_unlock, \
             patch("app.app._try_115_share_transfer") as transfer, \
             patch("app.app._set_self_service_result") as set_result, \
             patch("app.app._self_service_notify_result"):
            app_module._run_self_service_request(payload)

        set_result.assert_called()
        rid, status, _message, detail = set_result.call_args[0][:4]
        self.assertEqual(rid, "rid-season-mismatch")
        self.assertEqual(status, "error")
        self.assertIn("未找到所选季", detail)
        open_api_unlock.assert_not_called()
        transfer.assert_not_called()

    def test_run_self_service_strict_season_open_ended_pack_continues(self):
        payload = {
            "request_id": "rid-season-open-ended",
            "query": "Slow Horses",
            "title": "Slow Horses",
            "notify_targets": ["@tester"],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电视剧",
            "year": "",
            "note": "",
            "hdhive_url": "",
            "use_open_api": True,
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "tmdb_id": "84773",
            "unlock_threshold": 0,
            "open_api_direct_unlock": False,
            "storage_mode": "115",
            "dolby_preference": "any",
            "season": "S03",
            "resolution": "",
            "advanced_mode": False,
        }

        with patch("app.app._append_self_service_log"), \
             patch("app.app._hdhive_open_api_resources", return_value={
                 "success": True,
                 "data": [
                     {
                         "slug": "ABCDEFGHIJKLMNOP",
                         "title": "Slow Horses S01-S完结季",
                         "season": 1,
                         "unlock_points": 0,
                     }
                 ],
             }), \
             patch("app.app._hdhive_open_api_unlock", return_value={
                 "success": True,
                 "data": {
                     "full_url": "https://115.com/s/demo?password=abcd",
                 },
             }), \
             patch("app.app._try_115_share_transfer", return_value=(True, "transfer_ok")), \
             patch("app.app._set_self_service_result") as set_result, \
             patch("app.app._self_service_notify_result"):
            app_module._run_self_service_request(payload)

        set_result.assert_called()
        rid, status, message, detail = set_result.call_args[0][:4]
        self.assertEqual(rid, "rid-season-open-ended")
        self.assertEqual(status, "success")
        self.assertIn("资源已入库", message)
        self.assertIn("来源: Open API 搜索", detail)

    def test_run_self_service_open_api_direct_uses_unlock_to_get_link(self):
        payload = {
            "request_id": "rid-direct-owned",
            "query": "示例片名",
            "title": "示例片名",
            "notify_targets": ["@tester"],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电影",
            "year": "",
            "note": "",
            "hdhive_url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
            "use_open_api": True,
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "tmdb_id": "",
            "unlock_threshold": 0,
            "open_api_direct_unlock": True,
            "storage_mode": "115",
            "dolby_preference": "any",
            "season": "",
            "resolution": "",
            "advanced_mode": False,
        }

        with patch("app.app._append_self_service_log"), \
             patch("app.app._hdhive_open_api_unlock", return_value={
                 "success": True,
                 "data": {
                     "slug": "ABCDEFGHIJKLMNOP",
                     "already_owned": True,
                     "full_url": "https://115.com/s/demo?password=abcd",
                 },
             }) as open_api_unlock, \
             patch("app.app._get_hdhive_cached_unlocked_url", return_value=""), \
             patch("app.app._try_115_share_transfer", return_value=(True, "transfer_ok")), \
             patch("app.app._set_self_service_result") as set_result, \
             patch("app.app._self_service_notify_result"):
            app_module._run_self_service_request(payload)

        set_result.assert_called()
        rid, status, message, detail = set_result.call_args[0][:4]
        self.assertEqual(rid, "rid-direct-owned")
        self.assertEqual(status, "success")
        self.assertIn("资源已入库", message)
        self.assertIn("来源: Open API 直链", detail)
        open_api_unlock.assert_called_once()

    def test_run_self_service_open_api_direct_unlock_does_not_use_cookie_fallback_on_429(self):
        payload = {
            "request_id": "rid-direct-cookie-fallback",
            "query": "示例片名",
            "title": "示例片名",
            "notify_targets": ["@tester"],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电影",
            "year": "",
            "note": "",
            "hdhive_url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
            "use_open_api": True,
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "tmdb_id": "",
            "unlock_threshold": 0,
            "open_api_direct_unlock": True,
            "open_api_no_site_fallback": False,
            "storage_mode": "115",
            "dolby_preference": "any",
            "season": "",
            "resolution": "",
            "advanced_mode": False,
        }

        with patch("app.app._append_self_service_log"), \
             patch("app.app._hdhive_open_api_unlock", return_value={
                 "success": False,
                 "code": "429",
                 "message": "Open API 请求过于频繁，请稍后重试",
             }) as open_api_unlock, \
             patch("app.app._get_hdhive_cached_unlocked_url", return_value=""), \
             patch("telegram_monitor.load_config", return_value={}), \
             patch("telegram_monitor._resolve_hdhive_115_url_with_note_sync", return_value=("https://115.com/s/cookie?password=abcd", "自动解锁成功(0积分)")) as legacy_resolver, \
             patch("app.app._try_115_share_transfer", return_value=(True, "transfer_ok")), \
             patch("app.app._set_self_service_result") as set_result, \
             patch("app.app._self_service_notify_result"):
            app_module._run_self_service_request(payload)

        rid, status, message, detail = set_result.call_args[0][:4]
        self.assertEqual(rid, "rid-direct-cookie-fallback")
        self.assertEqual(status, "error")
        self.assertIn("资源未找到", message)
        self.assertIn("Open API", detail)
        self.assertNotIn("旧解析兜底成功", detail)
        open_api_unlock.assert_called_once()
        legacy_resolver.assert_not_called()

    def test_run_self_service_open_api_direct_reuses_cached_url_for_same_episode_marker(self):
        payload = {
            "request_id": "rid-direct-cache-hit",
            "query": "示例片名",
            "title": "示例片名",
            "notify_targets": ["@tester"],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电视剧",
            "year": "",
            "note": "",
            "hdhive_url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
            "use_open_api": True,
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "tmdb_id": "",
            "unlock_threshold": 0,
            "open_api_direct_unlock": True,
            "storage_mode": "115",
            "dolby_preference": "any",
            "season": "S01",
            "resolution": "",
            "advanced_mode": False,
        }

        with patch("app.app._append_self_service_log"), \
             patch("app.app._get_hdhive_cached_unlocked_url", return_value="https://115.com/s/cached?password=abcd") as cached_url, \
             patch("app.app._hdhive_open_api_unlock") as open_api_unlock, \
             patch("app.app._try_115_share_transfer", return_value=(True, "transfer_ok")) as transfer, \
             patch("app.app._set_self_service_result") as set_result, \
             patch("app.app._self_service_notify_result"):
            app_module._run_self_service_request(payload)

        set_result.assert_called()
        rid, status, message, detail = set_result.call_args[0][:4]
        self.assertEqual(rid, "rid-direct-cache-hit")
        self.assertEqual(status, "success")
        self.assertIn("资源已入库", message)
        self.assertIn("未重复请求 HDHive 解锁 API", detail)
        cached_url.assert_called_once()
        transfer.assert_called_once()
        self.assertEqual(transfer.call_args.args[0], "https://115.com/s/cached?password=abcd")
        open_api_unlock.assert_not_called()

    def test_run_self_service_open_api_unlocked_resource_skips_unlock(self):
        payload = {
            "request_id": "rid-unlocked-resource",
            "query": "示例片名",
            "title": "示例片名",
            "notify_targets": ["@tester"],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电影",
            "year": "",
            "note": "",
            "hdhive_url": "",
            "use_open_api": True,
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "tmdb_id": "12345",
            "unlock_threshold": 0,
            "open_api_direct_unlock": False,
            "storage_mode": "115",
            "dolby_preference": "any",
            "season": "",
            "resolution": "",
            "advanced_mode": False,
        }

        with patch("app.app._append_self_service_log"), \
             patch("app.app._hdhive_open_api_resources", return_value={
                 "success": True,
                 "data": [
                     {
                         "slug": "ABCDEFGHIJKLMNOP",
                         "title": "示例片名",
                         "is_unlocked": True,
                         "full_url": "https://115.com/s/demo?password=abcd",
                     }
                 ],
             }), \
             patch("app.app._hdhive_open_api_unlock") as open_api_unlock, \
             patch("app.app._try_115_share_transfer", return_value=(True, "transfer_ok")), \
             patch("app.app._set_self_service_result") as set_result, \
             patch("app.app._self_service_notify_result"):
            app_module._run_self_service_request(payload)

        set_result.assert_called()
        rid, status, message, detail = set_result.call_args[0][:4]
        self.assertEqual(rid, "rid-unlocked-resource")
        self.assertEqual(status, "success")
        self.assertIn("资源已入库", message)
        self.assertIn("来源: Open API 搜索", detail)
        open_api_unlock.assert_not_called()

    def test_run_self_service_open_api_search_ignores_cached_url_and_unlocks(self):
        payload = {
            "request_id": "rid-search-cache-hit",
            "query": "示例片名",
            "title": "示例片名",
            "notify_targets": ["@tester"],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电影",
            "year": "",
            "note": "",
            "hdhive_url": "",
            "use_open_api": True,
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "tmdb_id": "12345",
            "unlock_threshold": 0,
            "open_api_direct_unlock": True,
            "storage_mode": "115",
            "dolby_preference": "any",
            "season": "",
            "resolution": "",
            "advanced_mode": False,
        }

        with patch("app.app._append_self_service_log"), \
             patch("app.app._hdhive_open_api_resources", return_value={
                 "success": True,
                 "data": [
                     {
                         "slug": "ABCDEFGHIJKLMNOP",
                         "title": "示例片名",
                         "unlock_points": 0,
                     }
                 ],
             }), \
             patch("app.app._hdhive_open_api_unlock", return_value={
                 "success": True,
                 "data": {"full_url": "https://115.com/s/demo?password=abcd"},
             }) as open_api_unlock, \
             patch("app.app._get_hdhive_cached_unlocked_url", return_value=""), \
             patch("app.app._try_115_share_transfer", return_value=(True, "transfer_ok")), \
             patch("app.app._set_self_service_result") as set_result, \
             patch("app.app._self_service_notify_result"):
            app_module._run_self_service_request(payload)

        set_result.assert_called()
        rid, status, message, detail = set_result.call_args[0][:4]
        self.assertEqual(rid, "rid-search-cache-hit")
        self.assertEqual(status, "success")
        self.assertIn("资源已入库", message)
        self.assertIn("来源: Open API 搜索", detail)
        open_api_unlock.assert_called_once()

    def test_run_self_service_open_api_search_reuses_cached_url_before_unlock(self):
        payload = {
            "request_id": "rid-search-cache-reuse",
            "query": "示例剧 S01",
            "title": "示例剧",
            "notify_targets": ["@tester"],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电视剧",
            "year": "",
            "note": "",
            "hdhive_url": "",
            "use_open_api": True,
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "tmdb_id": "12345",
            "unlock_threshold": 0,
            "open_api_direct_unlock": True,
            "storage_mode": "115",
            "dolby_preference": "any",
            "season": "S01",
            "resolution": "",
            "advanced_mode": False,
        }

        with patch("app.app._append_self_service_log"), \
             patch("app.app._hdhive_open_api_resources", return_value={
                 "success": True,
                 "data": [
                     {
                         "slug": "ABCDEFGHIJKLMNOP",
                         "title": "示例剧 S01",
                         "unlock_points": 0,
                     }
                 ],
             }), \
             patch("app.app._get_hdhive_cached_unlocked_url", return_value="https://115.com/s/cached?password=abcd") as cached_url, \
             patch("app.app._hdhive_open_api_unlock") as open_api_unlock, \
             patch("app.app._try_115_share_transfer", return_value=(True, "transfer_ok")) as transfer, \
             patch("app.app._set_self_service_result") as set_result, \
             patch("app.app._self_service_notify_result"):
            app_module._run_self_service_request(payload)

        rid, status, message, detail = set_result.call_args[0][:4]
        self.assertEqual(rid, "rid-search-cache-reuse")
        self.assertEqual(status, "success")
        self.assertIn("资源已入库", message)
        self.assertIn("未重复请求 HDHive 解锁 API", detail)
        cached_url.assert_called_once()
        transfer.assert_called_once()
        self.assertEqual(transfer.call_args.args[0], "https://115.com/s/cached?password=abcd")
        open_api_unlock.assert_not_called()

    def test_run_self_service_open_api_search_unlock_does_not_use_cookie_fallback_on_network_error(self):
        payload = {
            "request_id": "rid-search-cookie-fallback",
            "query": "示例片名",
            "title": "示例片名",
            "notify_targets": ["@tester"],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电影",
            "year": "",
            "note": "",
            "hdhive_url": "",
            "use_open_api": True,
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "tmdb_id": "12345",
            "unlock_threshold": 0,
            "open_api_direct_unlock": True,
            "open_api_no_site_fallback": False,
            "storage_mode": "115",
            "dolby_preference": "any",
            "season": "",
            "resolution": "",
            "advanced_mode": False,
        }

        with patch("app.app._append_self_service_log"), \
             patch("app.app._hdhive_open_api_resources", return_value={
                 "success": True,
                 "data": [
                     {
                         "slug": "ABCDEFGHIJKLMNOP",
                         "title": "示例片名",
                         "unlock_points": 0,
                     }
                 ],
             }), \
             patch("app.app._hdhive_open_api_unlock", return_value={
                 "success": False,
                 "code": "NETWORK_ERROR",
                 "message": "timeout",
             }) as open_api_unlock, \
             patch("app.app._get_hdhive_cached_unlocked_url", return_value=""), \
             patch("telegram_monitor.load_config", return_value={}), \
             patch("telegram_monitor._resolve_hdhive_115_url_with_note_sync", return_value=("https://115.com/s/cookie?password=abcd", "自动解锁成功(0积分)")) as legacy_resolver, \
             patch("app.app._try_115_share_transfer", return_value=(True, "transfer_ok")), \
             patch("app.app._set_self_service_result") as set_result, \
             patch("app.app._self_service_notify_result"):
            app_module._run_self_service_request(payload)

        rid, status, message, detail = set_result.call_args[0][:4]
        self.assertEqual(rid, "rid-search-cookie-fallback")
        self.assertEqual(status, "error")
        self.assertIn("资源未找到", message)
        self.assertIn("Open API", detail)
        self.assertNotIn("旧解析兜底成功", detail)
        open_api_unlock.assert_called_once()
        legacy_resolver.assert_not_called()

    def test_open_api_resources_negative_cache_avoids_repeated_400(self):
        with patch("app.app._hdhive_open_api_request", return_value={"success": False, "code": "400", "message": "bad request"}) as request_call:
            first = app_module._hdhive_open_api_resources("https://hdhive.com", "api-key", "movie", "12345")
            second = app_module._hdhive_open_api_resources("https://hdhive.com", "api-key", "movie", "12345")

        self.assertEqual(first.get("code"), "400")
        self.assertEqual(second.get("code"), "400")
        self.assertEqual(request_call.call_count, 1)

    def test_open_api_unlock_coalesces_concurrent_same_slug(self):
        response = {
            "success": True,
            "data": {
                "slug": "ABCDEFGHIJKLMNOP",
                "full_url": "https://115.com/s/demo?password=abcd",
            },
        }
        entered_request = threading.Event()
        release_request = threading.Event()

        def _request_once(*args, **kwargs):
            entered_request.set()
            release_request.wait(2)
            return response

        with patch("app.app._hdhive_open_api_request", side_effect=_request_once) as request_call, \
             patch("app.app._remember_hdhive_cached_unlocked_url"):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(
                    app_module._hdhive_open_api_unlock,
                    "https://hdhive.com",
                    "api-key",
                    "ABCDEFGHIJKLMNOP",
                    access_token="access-token",
                )
                self.assertTrue(entered_request.wait(1))
                second = pool.submit(
                    app_module._hdhive_open_api_unlock,
                    "https://hdhive.com",
                    "api-key",
                    "ABCDEFGHIJKLMNOP",
                    access_token="access-token",
                )
                release_request.set()
                first_result = first.result(timeout=3)
                second_result = second.result(timeout=3)

        self.assertTrue(first_result.get("success"))
        self.assertTrue(second_result.get("success"))
        self.assertEqual(first_result.get("data", {}).get("full_url"), "https://115.com/s/demo?password=abcd")
        self.assertEqual(second_result.get("data", {}).get("full_url"), "https://115.com/s/demo?password=abcd")
        self.assertEqual(request_call.call_count, 1)

    def test_open_api_unlock_caches_success_without_share_url(self):
        response = {
            "success": True,
            "message": "解锁成功",
            "data": {
                "slug": "ABCDEFGHIJKLMNOP",
                "already_owned": False,
            },
        }

        with patch("app.app._hdhive_open_api_request", return_value=response) as request_call, \
             patch("app.app._remember_hdhive_cached_unlocked_url"):
            first = app_module._hdhive_open_api_unlock(
                "https://hdhive.com",
                "api-key",
                "ABCDEFGHIJKLMNOP",
                access_token="access-token",
            )
            second = app_module._hdhive_open_api_unlock(
                "https://hdhive.com",
                "api-key",
                "ABCDEFGHIJKLMNOP",
                access_token="another-client-token",
            )

        self.assertTrue(first.get("success"))
        self.assertTrue(second.get("success"))
        self.assertTrue(second.get("local_cache_hit"))
        self.assertEqual(request_call.call_count, 1)

    def test_open_api_unlock_cache_normalizes_hyphenated_slug(self):
        hyphenated = "12345678-90ab-cdef-1234-567890abcdef"
        compact = "1234567890abcdef1234567890abcdef"
        response = {
            "success": True,
            "message": "解锁成功",
            "data": {
                "slug": compact,
                "full_url": "https://115.com/s/demo?password=abcd",
            },
        }

        with patch("app.app._hdhive_open_api_request", return_value=response) as request_call, \
             patch("app.app._remember_hdhive_cached_unlocked_url"):
            first = app_module._hdhive_open_api_unlock(
                "https://hdhive.com",
                "api-key",
                hyphenated,
                access_token="access-token",
            )
            second = app_module._hdhive_open_api_unlock(
                "https://hdhive.com",
                "api-key",
                compact,
                access_token="another-client-token",
            )

        self.assertTrue(first.get("success"))
        self.assertTrue(second.get("success"))
        self.assertTrue(second.get("local_cache_hit"))
        self.assertEqual(request_call.call_count, 1)

    def test_cached_unlocked_url_requires_matching_episode_marker(self):
        with patch("telegram_monitor._get_hdhive_unlock_episode_entry", return_value={
            "resolved_url": "https://115.com/s/cached?password=abcd",
            "episode_marker": "s01e010",
        }):
            same = app_module._get_hdhive_cached_unlocked_url(
                "ABCDEFGHIJKLMNOP",
                episode_hint_text="示例剧 S01E10",
                requested_seasons=[1],
            )
            changed = app_module._get_hdhive_cached_unlocked_url(
                "ABCDEFGHIJKLMNOP",
                episode_hint_text="示例剧 S01E11",
                requested_seasons=[1],
            )
            unknown = app_module._get_hdhive_cached_unlocked_url(
                "ABCDEFGHIJKLMNOP",
                episode_hint_text="示例剧",
                requested_seasons=[],
            )

        self.assertEqual(same, "https://115.com/s/cached?password=abcd")
        self.assertEqual(changed, "")
        self.assertEqual(unknown, "")

    def test_open_api_resources_rejects_invalid_query_without_remote_call(self):
        with patch("app.app._hdhive_open_api_request") as request_call:
            result = app_module._hdhive_open_api_resources("https://hdhive.com", "api-key", "series", "tv:abc")

        self.assertEqual(result.get("code"), "400")
        self.assertTrue(result.get("local_validation"))
        request_call.assert_not_called()

    def test_open_api_resources_normalizes_typed_tmdb_key(self):
        with patch("app.app._hdhive_open_api_request", return_value={"success": True, "data": []}) as request_call:
            result = app_module._hdhive_open_api_resources("https://hdhive.com", "api-key", "", "tv:12345")

        self.assertTrue(result.get("success"))
        request_call.assert_called_once()
        self.assertEqual(request_call.call_args[0][1], "https://hdhive.com/api/open/resources/tv/12345")

    def test_open_api_resources_does_not_cache_empty_success(self):
        with patch("app.app._hdhive_open_api_request", return_value={"success": True, "data": []}) as request_call:
            first = app_module._hdhive_open_api_resources("https://hdhive.com", "api-key", "movie", "12345")
            second = app_module._hdhive_open_api_resources("https://hdhive.com", "api-key", "movie", "12345")

        self.assertTrue(first.get("success"))
        self.assertTrue(second.get("success"))
        self.assertEqual(request_call.call_count, 2)

    def test_run_self_service_with_tmdb_id_prefers_single_type_probe(self):
        payload = {
            "request_id": "rid-tmdb-single-probe",
            "query": "示例片名",
            "title": "示例片名",
            "notify_targets": ["@tester"],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "",
            "year": "",
            "note": "",
            "hdhive_url": "",
            "use_open_api": True,
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "tmdb_id": "12345",
            "unlock_threshold": 0,
            "open_api_direct_unlock": False,
            "open_api_no_site_fallback": True,
            "storage_mode": "115",
            "dolby_preference": "any",
            "season": "",
            "resolution": "",
            "advanced_mode": False,
        }

        with patch("app.app._append_self_service_log"), \
             patch("app.app._hdhive_open_api_resources", return_value={"success": False, "code": "400", "message": "bad request"}) as open_api_resources, \
             patch("app.app._set_self_service_result") as set_result, \
             patch("app.app._self_service_notify_result"):
            app_module._run_self_service_request(payload)

        self.assertEqual(open_api_resources.call_count, 1)
        set_result.assert_called()
        rid, status, _message, detail = set_result.call_args[0][:4]
        self.assertEqual(rid, "rid-tmdb-single-probe")
        self.assertEqual(status, "error")
        self.assertIn("已禁用站点回退", detail)

    def test_run_self_service_open_api_no_site_fallback_stops_without_site_retry(self):
        payload = {
            "request_id": "rid-open-api-only",
            "query": "示例片名",
            "title": "示例片名",
            "notify_targets": ["@tester"],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电影",
            "year": "",
            "note": "",
            "hdhive_url": "",
            "use_open_api": True,
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "tmdb_id": "12345",
            "unlock_threshold": 0,
            "open_api_direct_unlock": False,
            "open_api_no_site_fallback": True,
            "storage_mode": "115",
            "dolby_preference": "any",
            "season": "",
            "resolution": "",
            "advanced_mode": False,
        }

        with patch("app.app._append_self_service_log"), \
             patch("app.app._hdhive_open_api_resources", return_value={"success": True, "data": []}), \
             patch("app.app._search_hdhive_resource_urls") as site_search, \
             patch("app.app._set_self_service_result") as set_result, \
             patch("app.app._self_service_notify_result"):
            app_module._run_self_service_request(payload)

        site_search.assert_not_called()
        set_result.assert_called()
        rid, status, _message, detail = set_result.call_args[0][:4]
        self.assertEqual(rid, "rid-open-api-only")
        self.assertEqual(status, "error")
        self.assertIn("已禁用站点回退", detail)

    def test_run_self_service_does_not_cache_transient_open_api_miss(self):
        payload = {
            "request_id": "rid-open-api-transient",
            "query": "示例片名",
            "title": "示例片名",
            "notify_targets": ["@tester"],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电影",
            "year": "",
            "note": "",
            "hdhive_url": "",
            "use_open_api": True,
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "tmdb_id": "12345",
            "unlock_threshold": 0,
            "open_api_direct_unlock": False,
            "open_api_no_site_fallback": True,
            "storage_mode": "115",
            "dolby_preference": "any",
            "season": "",
            "resolution": "",
            "advanced_mode": False,
        }

        with patch("app.app._append_self_service_log"), \
             patch("app.app._hdhive_open_api_resources", return_value={"success": False, "code": "NETWORK_ERROR", "message": "timeout"}) as open_api_resources, \
             patch("app.app._set_self_service_result") as set_result, \
             patch("app.app._self_service_notify_result"):
            app_module._run_self_service_request(dict(payload))
            app_module._run_self_service_request(dict(payload))

        self.assertEqual(open_api_resources.call_count, 2)
        self.assertIn("Open API 网络异常", set_result.call_args[0][3])

    def test_run_self_service_reports_open_api_rate_limit_reason(self):
        payload = {
            "request_id": "rid-open-api-rate-limit",
            "query": "示例片名",
            "title": "示例片名",
            "notify_targets": ["@tester"],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电影",
            "year": "",
            "note": "",
            "hdhive_url": "",
            "use_open_api": True,
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "tmdb_id": "12345",
            "unlock_threshold": 0,
            "open_api_direct_unlock": False,
            "open_api_no_site_fallback": True,
            "storage_mode": "115",
            "dolby_preference": "any",
            "season": "",
            "resolution": "",
            "advanced_mode": False,
        }

        with patch("app.app._append_self_service_log"), \
             patch("app.app._hdhive_open_api_resources", return_value={"success": False, "code": "429", "message": "Open API 请求过于频繁，请 60 秒后重试"}), \
             patch("app.app._set_self_service_result") as set_result, \
             patch("app.app._self_service_notify_result"):
            app_module._run_self_service_request(payload)

        detail = set_result.call_args[0][3]
        self.assertIn("Open API 风控/冷却", detail)
        self.assertIn("已禁用站点回退", detail)


if __name__ == "__main__":
    unittest.main()
