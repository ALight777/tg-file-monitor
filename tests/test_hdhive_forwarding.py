import asyncio
import base64
import json
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch


def _install_telegram_monitor_import_stubs():
    try:
        import telethon  # noqa: F401
    except ModuleNotFoundError:
        telethon = types.ModuleType("telethon")
        telethon.sync = types.ModuleType("telethon.sync")
        telethon.sync.TelegramClient = object
        telethon.events = types.ModuleType("telethon.events")
        telethon.events.NewMessage = lambda *args, **kwargs: None
        telethon.errors = types.ModuleType("telethon.errors")

        class FloodWaitError(Exception):
            def __init__(self, seconds=0):
                super().__init__(f"Flood wait: {seconds}")
                self.seconds = seconds

        telethon.errors.FloodWaitError = FloodWaitError
        telethon.tl = types.ModuleType("telethon.tl")
        telethon.tl.types = types.ModuleType("telethon.tl.types")

        class MessageMediaPhoto:
            pass

        class MessageMediaDocument:
            pass

        class MessageMediaWebPage:
            pass

        telethon.tl.types.MessageMediaPhoto = MessageMediaPhoto
        telethon.tl.types.MessageMediaDocument = MessageMediaDocument
        telethon.tl.types.MessageMediaWebPage = MessageMediaWebPage
        sys.modules["telethon"] = telethon
        sys.modules["telethon.sync"] = telethon.sync
        sys.modules["telethon.events"] = telethon.events
        sys.modules["telethon.errors"] = telethon.errors
        sys.modules["telethon.tl"] = telethon.tl
        sys.modules["telethon.tl.types"] = telethon.tl.types

    try:
        import dotenv  # noqa: F401
    except ModuleNotFoundError:
        dotenv = types.ModuleType("dotenv")
        dotenv.load_dotenv = lambda *args, **kwargs: False
        sys.modules["dotenv"] = dotenv


_install_telegram_monitor_import_stubs()

import telegram_monitor

from telegram_monitor import _should_send_copy_instead_of_forward


class HDHiveForwardingDecisionTestCase(unittest.TestCase):
    def setUp(self):
        try:
            telegram_monitor._HDHIVE_OPEN_API_RATE_LIMIT_CACHE.clear()
        except Exception:
            pass
        try:
            telegram_monitor._HDHIVE_OPEN_API_BACKOFF_CACHE.clear()
        except Exception:
            pass
        try:
            telegram_monitor._HDHIVE_UNLOCK_EPISODE_STATE_CACHE = {}
        except Exception:
            pass
        try:
            telegram_monitor._hdhive_resolve_cache.clear()
        except Exception:
            pass
        try:
            telegram_monitor._HDHIVE_SYMEDIA_BRIDGE_TOKEN_CACHE.clear()
        except Exception:
            pass
        try:
            telegram_monitor._HDHIVE_UNLOCK_ACTION_ID = None
            telegram_monitor._HDHIVE_UNLOCK_ACTION_ID_LAST_REFRESH_TS = 0
        except Exception:
            pass
        self._persist_state_patcher = patch(
            "telegram_monitor._persist_hdhive_unlock_episode_state",
            return_value=None,
        )
        self._persist_state_patcher.start()
        self._title_fetch_patcher = patch(
            "telegram_monitor._fetch_hdhive_resource_title_sync",
            return_value="",
        )
        self._title_fetch_patcher.start()

    def tearDown(self):
        try:
            self._persist_state_patcher.stop()
        except Exception:
            pass
        try:
            self._title_fetch_patcher.stop()
        except Exception:
            pass
        try:
            telegram_monitor._HDHIVE_OPEN_API_BACKOFF_CACHE.clear()
        except Exception:
            pass

    def test_hdhive_hit_always_uses_rewritten_copy(self):
        self.assertTrue(
            _should_send_copy_instead_of_forward(
                media_type_detected="video",
                convert_hdhive_enabled=False,
                has_hdhive=True,
            )
        )

    def test_convert_hdhive_without_hit_keeps_original_forward_for_media(self):
        self.assertFalse(
            _should_send_copy_instead_of_forward(
                media_type_detected="video",
                convert_hdhive_enabled=True,
                has_hdhive=False,
            )
        )

    def test_convert_hdhive_without_hit_keeps_original_forward_for_text(self):
        self.assertFalse(
            _should_send_copy_instead_of_forward(
                media_type_detected="text",
                convert_hdhive_enabled=True,
                has_hdhive=False,
            )
        )

    def test_plain_text_without_conversion_still_uses_send_message(self):
        self.assertTrue(
            _should_send_copy_instead_of_forward(
                media_type_detected="text",
                convert_hdhive_enabled=False,
                has_hdhive=False,
            )
        )

    def test_plain_media_without_conversion_keeps_forward(self):
        self.assertFalse(
            _should_send_copy_instead_of_forward(
                media_type_detected="video",
                convert_hdhive_enabled=False,
                has_hdhive=False,
            )
        )

    def test_extract_hdhive_urls_matches_new_resource_format(self):
        url = "https://hdhive.com/resource/ABCDEFGHIJKLMNOP"
        self.assertEqual(
            telegram_monitor._extract_hdhive_urls_from_text(f"资源链接：{url}"),
            [url],
        )

    def test_extract_hdhive_urls_still_matches_legacy_resource_format(self):
        url = "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"
        self.assertEqual(
            telegram_monitor._extract_hdhive_urls_from_text(f"资源链接：{url}"),
            [url],
        )

    def test_convert_hdhive_new_resource_format_rewrites_message(self):
        source_url = "https://hdhive.com/resource/ABCDEFGHIJKLMNOP"
        real_url = "https://115.com/s/example?password=abcd"
        msg = SimpleNamespace(message=f"资源链接：{source_url}", entities=[], media=None, reply_markup=None)

        with patch(
            "telegram_monitor.resolve_hdhive_115_url_with_note",
            new=AsyncMock(return_value=(real_url, "解析成功")),
        ) as resolver:
            changed, new_text = asyncio.run(telegram_monitor.convert_message_hdhive_links(msg))

        self.assertTrue(changed)
        resolver.assert_awaited_once_with(
            source_url,
            episode_hint_text=f"资源链接：{source_url}",
        )
        self.assertIn(real_url, new_text)
        self.assertNotIn(source_url, new_text)

    def test_split_media_caption_and_followups_keeps_short_text_intact(self):
        caption, followups = telegram_monitor._split_media_caption_and_followups(
            "短说明",
            caption_limit=20,
            message_limit=50,
        )
        self.assertEqual(caption, "短说明")
        self.assertEqual(followups, [])

    def test_split_media_caption_and_followups_preserves_all_ed2k_links(self):
        links = [
            f"ed2k://|file|Example.S01E{i:02d}.mkv|123456|ABCDEF1234567890ABCDEF12345678{i:02d}|/"
            for i in range(1, 9)
        ]
        text = "资源合集\n" + "\n".join(links)
        caption, followups = telegram_monitor._split_media_caption_and_followups(
            text,
            caption_limit=120,
            message_limit=160,
        )

        self.assertLessEqual(len(caption), 120)
        self.assertTrue(followups)
        self.assertTrue(all(len(chunk) <= 160 for chunk in followups))

        merged = "\n".join([caption] + followups)
        for link in links:
            self.assertIn(link, merged)

    def test_split_text_for_telegram_messages_hard_splits_long_token(self):
        long_token = "ed2k://|file|" + ("A" * 300) + "|123456|HASHVALUE|/"
        chunks = telegram_monitor._split_text_for_telegram_messages(long_token, max_length=80)
        self.assertTrue(chunks)
        self.assertTrue(all(len(chunk) <= 80 for chunk in chunks))
        self.assertEqual("".join(chunks), long_token)

    def test_resolve_with_note_returns_free_resource_url_without_unlock(self):
        source_url = "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"
        real_url = "https://115cdn.com/s/example?password=abcd"
        url_info = {
            "url": real_url,
            "access_code": "",
            "unlock_points": 0,
        }

        with patch.object(telegram_monitor, "current_config", {}, create=True), \
             patch("telegram_monitor._get_hdhive_open_api_key", return_value=""), \
             patch("telegram_monitor._get_hdhive_cookie_header", return_value="foo=bar"), \
             patch("telegram_monitor._hdhive_go_api_get_url_info_sync", return_value=url_info), \
             patch("telegram_monitor._hdhive_unlock_resource_sync") as unlock:
            resolved, note = telegram_monitor._resolve_hdhive_115_url_with_note_sync(source_url)

        self.assertEqual(resolved, real_url)
        self.assertEqual(note, "免积分资源，解析成功")
        unlock.assert_not_called()

    def test_resolve_with_note_honors_threshold_for_camel_case_unlock_points(self):
        source_url = "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"
        url_info = {
            "url": "https://115cdn.com/s/locked-resource?password=abcd",
            "access_code": "",
            "unlockPoints": "8",
            "already_owned": False,
        }

        with patch.object(
            telegram_monitor,
            "current_config",
            {"hdhive_open_api_direct_unlock": False, "hdhive_auto_unlock_points_threshold": 5},
            create=True,
        ), \
             patch("telegram_monitor._get_hdhive_open_api_key", return_value=""), \
             patch("telegram_monitor._get_hdhive_cookie_header", return_value="foo=bar"), \
             patch("telegram_monitor._hdhive_go_api_get_url_info_sync", return_value=url_info), \
             patch("telegram_monitor._hdhive_unlock_resource_sync") as unlock:
            resolved, note = telegram_monitor._resolve_hdhive_115_url_with_note_sync(source_url)

        self.assertIsNone(resolved)
        self.assertIn("需要 8 积分 > 阈值 5", note)
        unlock.assert_not_called()

    def test_resolve_with_note_does_not_use_open_api_unlock_when_direct_unlock_disabled(self):
        source_url = "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"

        with patch.object(
            telegram_monitor,
            "current_config",
            {"hdhive_open_api_direct_unlock": False, "hdhive_auto_unlock_points_threshold": 0},
            create=True,
        ), \
             patch("telegram_monitor._get_hdhive_open_api_key", return_value="api-key"), \
             patch("telegram_monitor._get_hdhive_cookie_header", return_value=""), \
             patch("telegram_monitor._hdhive_open_api_unlock") as open_api_unlock, \
             patch("telegram_monitor._hdhive_go_api_get_url_info_sync") as cookie_resolver:
            resolved, note = telegram_monitor._resolve_hdhive_115_url_with_note_sync(source_url)

        self.assertIsNone(resolved)
        self.assertIn("未配置 HDHive Cookie", note)
        self.assertIn("Open API 直链解锁已关闭", note)
        open_api_unlock.assert_not_called()
        cookie_resolver.assert_not_called()

    def test_open_api_request_surfaces_cloudflare_html_error(self):
        fake_response = Mock()
        fake_response.status_code = 403
        fake_response.headers = {"Content-Type": "text/html; charset=UTF-8"}
        fake_response.text = "<html><title>Attention Required! | Cloudflare</title></html>"
        fake_response.json.side_effect = ValueError("not json")

        with patch("telegram_monitor._requests_request", return_value=fake_response):
            result = telegram_monitor._hdhive_open_api_request(
                "GET",
                "https://hdhive.com/api/open/ping",
                "api-key",
            )

        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "403")
        self.assertEqual(result["message"], "Cloudflare challenge blocked request")

    def test_build_hdhive_full_url_supports_ed2k(self):
        ed2k_url = "ed2k://|file|Example.S01E01.mkv|123456|ABCDEF1234567890ABCDEF1234567890|/"
        self.assertEqual(
            telegram_monitor._build_hdhive_full_url({"full_url": ed2k_url}),
            ed2k_url,
        )
        self.assertEqual(
            telegram_monitor._build_hdhive_full_url({"url": ed2k_url, "access_code": "ignored"}),
            ed2k_url,
        )

    def test_resolve_with_note_uses_open_api_unlock_for_ed2k_when_direct_unlock_enabled(self):
        source_url = "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"
        ed2k_url = "ed2k://|file|Example.S01E01.mkv|123456|ABCDEF1234567890ABCDEF1234567890|/"
        unlock_resp = {
            "success": True,
            "message": "免费资源",
            "data": {
                "url": ed2k_url,
                "already_owned": False,
            }
        }

        with patch.object(
            telegram_monitor,
            "current_config",
            {"hdhive_open_api_direct_unlock": True, "hdhive_auto_unlock_points_threshold": 0},
            create=True,
        ), \
             patch("telegram_monitor._get_hdhive_open_api_key", return_value="api-key"), \
             patch("telegram_monitor._get_hdhive_cookie_header", return_value=""), \
             patch("telegram_monitor._hdhive_open_api_unlock", return_value=unlock_resp) as open_api_unlock, \
             patch("telegram_monitor._hdhive_go_api_get_url_info_sync") as cookie_resolver:
            resolved, note = telegram_monitor._resolve_hdhive_115_url_with_note_sync(source_url)

        self.assertEqual(resolved, ed2k_url)
        self.assertIn("Open API：免费资源", note)
        open_api_unlock.assert_called_once_with("https://hdhive.com", "api-key", "ABCDEFGHIJKLMNOP")
        cookie_resolver.assert_not_called()

    def test_resolve_with_note_skips_open_api_unlock_when_already_owned_without_direct_url(self):
        source_url = "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"
        cookie_real_url = "https://115cdn.com/s/cookie-owned?password=abcd"
        cookie_url_info = {
            "url": cookie_real_url,
            "access_code": "",
            "already_owned": True,
        }

        with patch.object(
            telegram_monitor,
            "current_config",
            {"hdhive_open_api_direct_unlock": True, "hdhive_auto_unlock_points_threshold": 0},
            create=True,
        ), \
             patch("telegram_monitor._get_hdhive_open_api_key", return_value="api-key"), \
             patch("telegram_monitor._hdhive_open_api_unlock") as open_api_unlock, \
             patch("telegram_monitor._get_hdhive_cookie_header", return_value="foo=bar"), \
             patch("telegram_monitor._hdhive_go_api_get_url_info_sync", return_value=cookie_url_info):
            resolved, note = telegram_monitor._resolve_hdhive_115_url_with_note_sync(source_url)

        self.assertEqual(resolved, cookie_real_url)
        self.assertIn("已解锁，解析成功", note)
        open_api_unlock.assert_not_called()

    def test_resolve_with_note_episode_unchanged_ignores_cached_url_and_uses_cookie(self):
        source_url = "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"
        stale_cached_url = "https://115cdn.com/s/stale?password=abcd"
        current_real_url = "https://115cdn.com/s/current?password=abcd"
        telegram_monitor._set_hdhive_unlock_episode_entry(
            "ABCDEFGHIJKLMNOP",
            episode_marker="s01e008",
            title="示例剧 S01E08",
            resolved_url=stale_cached_url,
        )
        cookie_url_info = {
            "url": current_real_url,
            "access_code": "",
            "already_owned": True,
        }

        with patch("telegram_monitor._fetch_hdhive_resource_title_sync", return_value="示例剧 S01E08"), \
             patch("telegram_monitor._get_hdhive_open_api_key", return_value="api-key"), \
             patch("telegram_monitor._get_hdhive_cookie_header", return_value="foo=bar"), \
             patch("telegram_monitor._hdhive_go_api_get_url_info_sync", return_value=cookie_url_info) as cookie_info:
            resolved, note = telegram_monitor._resolve_hdhive_115_url_with_note_sync(source_url)

        self.assertEqual(resolved, current_real_url)
        self.assertIn("标题集数未更新", note)
        self.assertIn("已解锁，解析成功", note)
        cookie_info.assert_called_once()

    def test_resolve_with_note_episode_unchanged_skips_open_api_unlock_and_uses_cookie(self):
        source_url = "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"
        cookie_real_url = "https://115cdn.com/s/cookie-owned?password=abcd"
        telegram_monitor._set_hdhive_unlock_episode_entry(
            "ABCDEFGHIJKLMNOP",
            episode_marker="s01e008",
            title="示例剧 S01E08",
        )
        cookie_url_info = {
            "url": cookie_real_url,
            "access_code": "",
            "already_owned": True,
        }

        with patch("telegram_monitor._fetch_hdhive_resource_title_sync", return_value="示例剧 S01E08"), \
             patch("telegram_monitor._get_hdhive_open_api_key", return_value="api-key"), \
             patch("telegram_monitor._hdhive_open_api_unlock") as open_api_unlock, \
             patch("telegram_monitor._get_hdhive_cookie_header", return_value="foo=bar"), \
             patch("telegram_monitor._hdhive_go_api_get_url_info_sync", return_value=cookie_url_info):
            resolved, note = telegram_monitor._resolve_hdhive_115_url_with_note_sync(source_url)

        self.assertEqual(resolved, cookie_real_url)
        self.assertIn("标题集数未更新", note)
        self.assertIn("已解锁，解析成功", note)
        open_api_unlock.assert_not_called()

    def test_plain_hdhive_resolver_does_not_reuse_positive_cache(self):
        source_url = "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"
        stale_real_url = "https://115cdn.com/s/stale?password=abcd"
        current_real_url = "https://115cdn.com/s/current?password=abcd"
        telegram_monitor._hdhive_resolve_cache[source_url] = (telegram_monitor.time.time(), stale_real_url)

        session = Mock()
        session.get.return_value = Mock()

        with patch("telegram_monitor.requests.Session", return_value=session), \
             patch("telegram_monitor._pick_real_url_from_response", return_value=current_real_url), \
             patch("telegram_monitor._get_hdhive_cookie_header", return_value=""):
            resolved = telegram_monitor._resolve_hdhive_115_url_sync(source_url)

        self.assertEqual(resolved, current_real_url)
        session.get.assert_called_once()
        self.assertNotIn(source_url, telegram_monitor._hdhive_resolve_cache)

    def test_open_api_rate_limit_allows_three_requests_per_minute(self):
        url = "https://hdhive.com/api/open/ping"
        api_key = "api-key"

        wait1 = telegram_monitor._reserve_hdhive_open_api_slot(url, api_key, now_ts=100.0)
        wait2 = telegram_monitor._reserve_hdhive_open_api_slot(url, api_key, now_ts=110.0)
        wait3 = telegram_monitor._reserve_hdhive_open_api_slot(url, api_key, now_ts=120.0)
        wait4 = telegram_monitor._reserve_hdhive_open_api_slot(url, api_key, now_ts=130.0)
        wait5 = telegram_monitor._reserve_hdhive_open_api_slot(url, api_key, now_ts=161.0)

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

        with patch("telegram_monitor._wait_for_hdhive_open_api_slot"), \
             patch("telegram_monitor.time.sleep") as sleep_mock, \
             patch("telegram_monitor._requests_request", side_effect=[too_many, success]) as req_mock:
            result = telegram_monitor._hdhive_open_api_request(
                "GET",
                "https://hdhive.com/api/open/ping",
                "api-key",
            )

        self.assertTrue(bool(result.get("success")))
        self.assertEqual(req_mock.call_count, 2)
        sleep_mock.assert_called_once_with(2)

    def test_open_api_request_retries_named_rate_limit_code(self):
        too_many = Mock()
        too_many.status_code = 200
        too_many.headers = {"Content-Type": "application/json"}
        too_many.text = '{"success": false, "code": "OPENAPI_COOLDOWN"}'
        too_many.json.return_value = {
            "success": False,
            "code": "OPENAPI_COOLDOWN",
            "message": "cooldown",
            "retry_after_seconds": 1,
        }
        success = Mock()
        success.status_code = 200
        success.headers = {"Content-Type": "application/json"}
        success.text = '{"success": true}'
        success.json.return_value = {"success": True, "data": {"ok": True}}

        with patch("telegram_monitor._wait_for_hdhive_open_api_slot"), \
             patch("telegram_monitor.time.sleep") as sleep_mock, \
             patch("telegram_monitor._requests_request", side_effect=[too_many, success]) as req_mock:
            result = telegram_monitor._hdhive_open_api_request(
                "GET",
                "https://hdhive.com/api/open/ping",
                "api-key",
            )

        self.assertTrue(bool(result.get("success")))
        self.assertEqual(req_mock.call_count, 2)
        sleep_mock.assert_called_once_with(1)

    def test_open_api_request_refreshes_bearer_token_once(self):
        expired = Mock()
        expired.status_code = 401
        expired.headers = {"Content-Type": "application/json"}
        expired.text = '{"success": false, "code": "OPENAPI_REFRESH_REQUIRED"}'
        expired.json.return_value = {
            "success": False,
            "code": "OPENAPI_REFRESH_REQUIRED",
            "message": "expired",
        }
        refreshed = Mock()
        refreshed.status_code = 200
        refreshed.headers = {"Content-Type": "application/json"}
        refreshed.text = '{"success": true}'
        refreshed.json.return_value = {
            "success": True,
            "data": {
                "access_token": "fresh-access",
                "refresh_token": "fresh-refresh",
            },
        }
        success = Mock()
        success.status_code = 200
        success.headers = {"Content-Type": "application/json"}
        success.text = '{"success": true}'
        success.json.return_value = {"success": True, "data": {"ok": True}}

        with patch("telegram_monitor._wait_for_hdhive_open_api_slot"), \
             patch("telegram_monitor._persist_hdhive_open_api_tokens") as token_updater, \
             patch("telegram_monitor._requests_request", side_effect=[expired, refreshed, success]) as req_mock:
            result = telegram_monitor._hdhive_open_api_request(
                "GET",
                "https://hdhive.com/api/open/quota",
                "api-key",
                access_token="expired-access",
                refresh_token="old-refresh",
            )

        self.assertTrue(result.get("success"))
        self.assertEqual(req_mock.call_count, 3)
        self.assertEqual(req_mock.call_args_list[0].kwargs["headers"].get("Authorization"), "Bearer expired-access")
        self.assertEqual(req_mock.call_args_list[1].args[1], "https://hdhive.com/api/public/openapi/oauth/refresh")
        self.assertNotIn("Authorization", req_mock.call_args_list[1].kwargs["headers"])
        self.assertEqual(req_mock.call_args_list[2].kwargs["headers"].get("Authorization"), "Bearer fresh-access")
        token_updater.assert_called_once_with("fresh-access", "fresh-refresh")

    def test_open_api_business_request_requires_oauth_token(self):
        with patch("telegram_monitor._requests_request") as req_mock:
            result = telegram_monitor._hdhive_open_api_request(
                "GET",
                "https://hdhive.com/api/open/resources/movie/550",
                "api-key",
            )

        self.assertFalse(result.get("success"))
        self.assertEqual(result.get("code"), "OPENAPI_USER_REQUIRED")
        req_mock.assert_not_called()

    def test_open_api_business_request_refreshes_before_call_when_access_missing(self):
        refreshed = Mock()
        refreshed.status_code = 200
        refreshed.headers = {"Content-Type": "application/json"}
        refreshed.text = '{"success": true}'
        refreshed.json.return_value = {
            "success": True,
            "data": {
                "access_token": "fresh-access",
                "refresh_token": "fresh-refresh",
            },
        }
        success = Mock()
        success.status_code = 200
        success.headers = {"Content-Type": "application/json"}
        success.text = '{"success": true}'
        success.json.return_value = {"success": True, "data": {"ok": True}}

        with patch("telegram_monitor._wait_for_hdhive_open_api_slot"), \
             patch("telegram_monitor._persist_hdhive_open_api_tokens") as token_updater, \
             patch("telegram_monitor._requests_request", side_effect=[refreshed, success]) as req_mock:
            result = telegram_monitor._hdhive_open_api_request(
                "GET",
                "https://hdhive.com/api/open/resources/movie/550",
                "api-key",
                refresh_token="old-refresh",
            )

        self.assertTrue(result.get("success"))
        self.assertEqual(req_mock.call_count, 2)
        self.assertEqual(req_mock.call_args_list[0].args[1], "https://hdhive.com/api/public/openapi/oauth/refresh")
        self.assertNotIn("Authorization", req_mock.call_args_list[0].kwargs["headers"])
        self.assertEqual(req_mock.call_args_list[1].kwargs["headers"].get("Authorization"), "Bearer fresh-access")
        token_updater.assert_called_once_with("fresh-access", "fresh-refresh")

    def test_resolve_with_note_uses_cookie_without_open_api_detail_probe(self):
        source_url = "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"
        cookie_url_info = {
            "url": "https://115cdn.com/s/cookie-fallback?password=abcd",
            "access_code": "",
            "unlock_points": 0,
        }

        with patch.object(
            telegram_monitor,
            "current_config",
            {"hdhive_open_api_direct_unlock": False, "hdhive_auto_unlock_points_threshold": 0},
            create=True,
        ), \
             patch("telegram_monitor._get_hdhive_open_api_key", return_value="api-key"), \
             patch("telegram_monitor._get_hdhive_cookie_header", return_value="foo=bar"), \
             patch("telegram_monitor._hdhive_go_api_get_url_info_sync", return_value=cookie_url_info):
            resolved, note = telegram_monitor._resolve_hdhive_115_url_with_note_sync(source_url)

        self.assertEqual(resolved, "https://115cdn.com/s/cookie-fallback?password=abcd")
        self.assertIn("免积分资源，解析成功", note)

    def test_hdhive_chunk_paths_include_flight_embedded_page_chunk(self):
        flight = '1b:I[123,["887","static/chunks/app/(no-layout)/resource/115/%5Bslug%5D/page-demo.js"],"default"]\n'
        html = f'<script>self.__next_f.push({json.dumps([1, flight])})</script>'

        paths = telegram_monitor._extract_hdhive_chunk_paths_from_html(html)

        self.assertIn("/_next/static/chunks/app/(no-layout)/resource/115/%5Bslug%5D/page-demo.js", paths)

    def test_refresh_unlock_action_id_reads_resource_page_flight_chunk(self):
        slug = "ABCDEFGHIJKLMNOP"
        action_id = "60d211f19a89b5e396a2df88324d2851caf01feb1e"
        flight = '1b:I[123,["887","static/chunks/app/(no-layout)/resource/115/%5Bslug%5D/page-demo.js"],"default"]\n'
        html_response = Mock()
        html_response.text = f'<script>self.__next_f.push({json.dumps([1, flight])})</script>'
        chunk_response = Mock()
        chunk_response.text = (
            f'let a=(0,t.createServerReference)("{action_id}",'
            't.callServer,void 0,t.findSourceMapURL,"unlockResource");'
        )

        telegram_monitor._HDHIVE_UNLOCK_ACTION_ID = None
        telegram_monitor._HDHIVE_UNLOCK_ACTION_ID_LAST_REFRESH_TS = 0
        with patch("telegram_monitor._requests_get", side_effect=[html_response, chunk_response]):
            refreshed = telegram_monitor._refresh_hdhive_unlock_action_id_if_needed(slug)

        self.assertEqual(refreshed, action_id)

    def test_hdhive_go_api_get_url_info_uses_signed_resource_api(self):
        slug = "ABCDEFGHIJKLMNOP"
        signed_resp = {
            "success": True,
            "data": {
                "url": "https://115cdn.com/s/signed-cookie?password=abcd",
                "unlock_points": 0,
            },
        }

        with patch("telegram_monitor._hdhive_cookie_expired_message", return_value=""), \
             patch("telegram_monitor._hdhive_signed_api_request", return_value=signed_resp) as signed_request, \
             patch("telegram_monitor._hdhive_encrypte_sync") as legacy_encrypt:
            info = telegram_monitor._hdhive_go_api_get_url_info_sync("foo=bar", slug)

        self.assertEqual(info.get("url"), "https://115cdn.com/s/signed-cookie?password=abcd")
        signed_request.assert_called_once()
        legacy_encrypt.assert_not_called()

    def test_hdhive_unlock_resource_uses_signed_unlock_api(self):
        slug = "ABCDEFGHIJKLMNOP"
        signed_resp = {
            "success": True,
            "data": {
                "full_url": "https://115cdn.com/s/signed-unlock?password=abcd",
                "unlock_points": 0,
            },
        }

        with patch("telegram_monitor._hdhive_cookie_expired_message", return_value=""), \
             patch("telegram_monitor._hdhive_signed_api_request", return_value=signed_resp) as signed_request, \
             patch("telegram_monitor._refresh_hdhive_unlock_action_id_if_needed") as legacy_action:
            unlocked = telegram_monitor._hdhive_unlock_resource_sync("foo=bar", slug)

        self.assertEqual(unlocked.get("full_url"), "https://115cdn.com/s/signed-unlock?password=abcd")
        signed_request.assert_called_once()
        legacy_action.assert_not_called()

    def test_resolve_with_note_uses_open_api_unlock_when_cookie_missing_and_direct_unlock_enabled(self):
        source_url = "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"
        unlock_resp = {
            "success": True,
            "message": "免费资源",
            "data": {
                "url": "https://115cdn.com/s/open-api-unlock?password=abcd",
                "full_url": "https://115cdn.com/s/open-api-unlock?password=abcd",
                "access_code": "",
                "already_owned": False,
            },
        }

        with patch.object(
            telegram_monitor,
            "current_config",
            {"hdhive_open_api_direct_unlock": True, "hdhive_auto_unlock_points_threshold": 0},
            create=True,
        ), \
             patch("telegram_monitor._get_hdhive_open_api_key", return_value="api-key"), \
             patch("telegram_monitor._hdhive_open_api_unlock", return_value=unlock_resp) as open_api_unlock, \
             patch("telegram_monitor._get_hdhive_cookie_header", return_value=""), \
             patch("telegram_monitor._hdhive_go_api_get_url_info_sync") as cookie_resolver:
            resolved, note = telegram_monitor._resolve_hdhive_115_url_with_note_sync(source_url)

        self.assertEqual(resolved, "https://115cdn.com/s/open-api-unlock?password=abcd")
        self.assertIn("未配置 HDHive Cookie", note)
        self.assertIn("Open API：免费资源", note)
        open_api_unlock.assert_called_once_with("https://hdhive.com", "api-key", "ABCDEFGHIJKLMNOP")
        cookie_resolver.assert_not_called()

    def test_resolve_with_note_auto_login_refreshes_expired_cookie_and_retries(self):
        source_url = "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"
        payload = base64.urlsafe_b64encode(json.dumps({"exp": 100}).encode()).decode().rstrip("=")
        expired_cookie = f"token=header.{payload}.sig"
        refreshed_cookie = "token=fresh; csrf_access_token=fresh-csrf"
        real_url = "https://115cdn.com/s/refreshed-cookie?password=abcd"

        with patch.object(
            telegram_monitor,
            "current_config",
            {
                "hdhive_cookie": expired_cookie,
                "hdhive_auth": {
                    "auto_login": True,
                    "username": "alice",
                    "password": "secret",
                },
                "hdhive_auto_unlock_points_threshold": 0,
            },
            create=True,
        ), \
             patch("telegram_monitor._hdhive_auto_login_refresh_cookie_from_web", return_value={
                 "success": True,
                 "status": "ok",
                 "message": "HDHive 自动登录成功，已获取新 Cookie",
                 "refreshed_cookie": refreshed_cookie,
             }) as refresh_login, \
             patch("telegram_monitor._fetch_hdhive_resource_title_sync", return_value=""), \
             patch("telegram_monitor._hdhive_go_api_get_url_info_sync", return_value={
                 "url": real_url,
                 "unlock_points": 0,
             }) as cookie_resolver:
            resolved, note = telegram_monitor._resolve_hdhive_115_url_with_note_sync(source_url)

        self.assertEqual(resolved, real_url)
        self.assertIn("自动登录成功", note)
        refresh_login.assert_called_once()
        cookie_resolver.assert_called_once_with(refreshed_cookie, "ABCDEFGHIJKLMNOP")

    def test_resolve_with_note_auto_login_refreshes_server_side_auth_failure(self):
        source_url = "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"
        old_cookie = "token=old"
        refreshed_cookie = "token=fresh; csrf_access_token=fresh-csrf"
        real_url = "https://115cdn.com/s/refreshed-after-auth-error?password=abcd"

        with patch.object(
            telegram_monitor,
            "current_config",
            {
                "hdhive_cookie": old_cookie,
                "hdhive_auth": {
                    "auto_login": True,
                    "username": "alice",
                    "password": "secret",
                },
                "hdhive_auto_unlock_points_threshold": 0,
            },
            create=True,
        ), \
             patch("telegram_monitor._hdhive_auto_login_refresh_cookie_from_web", return_value={
                 "success": True,
                 "status": "ok",
                 "message": "HDHive 自动登录成功，已获取新 Cookie",
                 "refreshed_cookie": refreshed_cookie,
             }) as refresh_login, \
             patch("telegram_monitor._fetch_hdhive_resource_title_sync", return_value=""), \
             patch("telegram_monitor._hdhive_go_api_get_url_info_sync", side_effect=[
                 {"__error": "请先登录", "__auth_error": True},
                 {"url": real_url, "unlock_points": 0},
             ]) as cookie_resolver:
            resolved, note = telegram_monitor._resolve_hdhive_115_url_with_note_sync(source_url)

        self.assertEqual(resolved, real_url)
        self.assertIn("自动登录成功", note)
        refresh_login.assert_called_once()
        self.assertEqual(cookie_resolver.call_args_list[0].args, (old_cookie, "ABCDEFGHIJKLMNOP"))
        self.assertEqual(cookie_resolver.call_args_list[1].args, (refreshed_cookie, "ABCDEFGHIJKLMNOP"))

    def test_resolve_with_note_uses_open_api_relay_when_cookie_missing(self):
        source_url = "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"
        unlock_resp = {
            "success": True,
            "message": "免费资源",
            "data": {
                "full_url": "https://115cdn.com/s/relay-unlock?password=abcd",
                "url": "https://115cdn.com/s/relay-unlock?password=abcd",
                "already_owned": False,
            },
        }

        with patch.object(
            telegram_monitor,
            "current_config",
            {
                "hdhive_open_api_direct_unlock": True,
                "hdhive_open_api_relay_enabled": True,
                "hdhive_open_api_relay_base_url": "https://relay.example",
                "hdhive_open_api_relay_token": "relay-token",
                "hdhive_auto_unlock_points_threshold": 0,
            },
            create=True,
        ), \
             patch("telegram_monitor._get_hdhive_open_api_key", return_value=""), \
             patch("telegram_monitor._hdhive_open_api_relay_unlock", return_value=unlock_resp) as relay_unlock, \
             patch("telegram_monitor._hdhive_open_api_unlock") as direct_unlock, \
             patch("telegram_monitor._get_hdhive_cookie_header", return_value=""), \
             patch("telegram_monitor._hdhive_go_api_get_url_info_sync") as cookie_resolver:
            resolved, note = telegram_monitor._resolve_hdhive_115_url_with_note_sync(source_url)

        self.assertEqual(resolved, "https://115cdn.com/s/relay-unlock?password=abcd")
        self.assertIn("Open API 中转", note)
        relay_unlock.assert_called_once_with("https://relay.example", "relay-token", "ABCDEFGHIJKLMNOP")
        direct_unlock.assert_not_called()
        cookie_resolver.assert_not_called()

    def test_resolve_with_note_uses_symedia_bridge_when_cookie_missing(self):
        source_url = "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"
        bridge_resp = {
            "success": True,
            "message": "解析成功",
            "data": {
                "full_url": "https://115.com/s/symedia-demo?password=abcd",
                "url": "https://115.com/s/symedia-demo?password=abcd",
            },
        }

        with patch.object(
            telegram_monitor,
            "current_config",
            {
                "hdhive_open_api_direct_unlock": True,
                "hdhive_symedia_bridge_relay_enabled": True,
                "hdhive_symedia_bridge_relay_base_url": "https://symedia-relay.example",
                "hdhive_symedia_bridge_relay_token": "hsr-token",
                "hdhive_symedia_bridge_cloud_type": "channel_115",
                "hdhive_auto_unlock_points_threshold": 0,
            },
            create=True,
        ), \
             patch("telegram_monitor._get_hdhive_open_api_key", return_value=""), \
             patch("telegram_monitor._hdhive_symedia_bridge_resolve_115_share_url", return_value=bridge_resp) as bridge_resolve, \
             patch("telegram_monitor._hdhive_open_api_unlock") as direct_unlock, \
             patch("telegram_monitor._get_hdhive_cookie_header", return_value=""), \
             patch("telegram_monitor._hdhive_go_api_get_url_info_sync") as cookie_resolver:
            resolved, note = telegram_monitor._resolve_hdhive_115_url_with_note_sync(source_url)

        self.assertEqual(resolved, "https://115.com/s/symedia-demo?password=abcd")
        self.assertIn("Symedia 桥接", note)
        bridge_resolve.assert_called_once()
        direct_unlock.assert_not_called()
        cookie_resolver.assert_not_called()

    def test_resolve_with_note_does_not_use_relay_when_direct_unlock_disabled(self):
        source_url = "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"

        with patch.object(
            telegram_monitor,
            "current_config",
            {
                "hdhive_open_api_direct_unlock": False,
                "hdhive_open_api_relay_enabled": True,
                "hdhive_open_api_relay_base_url": "https://relay.example",
                "hdhive_open_api_relay_token": "relay-token",
            },
            create=True,
        ), \
             patch("telegram_monitor._get_hdhive_open_api_key", return_value=""), \
             patch("telegram_monitor._hdhive_open_api_relay_unlock") as relay_unlock, \
             patch("telegram_monitor._get_hdhive_cookie_header", return_value=""):
            resolved, note = telegram_monitor._resolve_hdhive_115_url_with_note_sync(source_url)

        self.assertIsNone(resolved)
        self.assertIn("Open API 直链解锁已关闭", note)
        relay_unlock.assert_not_called()

    def test_open_api_relay_unlock_posts_to_relay_endpoint(self):
        fake_response = Mock()
        fake_response.status_code = 200
        fake_response.text = "{}"
        fake_response.json.return_value = {
            "success": True,
            "data": {
                "full_url": "https://115cdn.com/s/relay-helper?password=abcd",
            },
        }

        with patch("telegram_monitor._requests_request", return_value=fake_response) as request_mock:
            result = telegram_monitor._hdhive_open_api_relay_unlock(
                "https://relay.example",
                "relay-token",
                "ABCDEFGHIJKLMNOP",
            )

        self.assertTrue(result.get("success"))
        self.assertEqual(
            request_mock.call_args.args[:2],
            ("POST", "https://relay.example/api/hdhive/relay/unlock"),
        )
        self.assertEqual(request_mock.call_args.kwargs["json"], {"slug": "ABCDEFGHIJKLMNOP"})
        self.assertEqual(request_mock.call_args.kwargs["headers"].get("Authorization"), "Bearer relay-token")

    def test_symedia_bridge_relay_resolve_extracts_115_share_url(self):
        fake_response = Mock()
        fake_response.status_code = 200
        fake_response.text = "{}"
        fake_response.json.return_value = {
            "success": True,
            "data": {
                "share_url": "https://115.com/s/symedia-helper?password=abcd",
            },
        }

        with patch.object(
            telegram_monitor,
            "current_config",
            {
                "hdhive_base_url": "https://hdhive.com",
                "hdhive_symedia_bridge_relay_enabled": True,
                "hdhive_symedia_bridge_relay_base_url": "https://symedia-relay.example",
                "hdhive_symedia_bridge_relay_token": "hsr-token",
                "hdhive_symedia_bridge_cloud_type": "channel_115",
            },
            create=True,
        ), patch("telegram_monitor._requests_request", return_value=fake_response) as request_mock:
            result = telegram_monitor._hdhive_symedia_bridge_resolve_115_share_url(
                "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
            )

        self.assertTrue(result.get("success"))
        self.assertEqual(result.get("data", {}).get("full_url"), "https://115.com/s/symedia-helper?password=abcd")
        self.assertEqual(
            request_mock.call_args.args[:2],
            ("POST", "https://symedia-relay.example/api/hdhive/symedia-relay/discover/hdhive/share/resolve"),
        )
        self.assertEqual(request_mock.call_args.kwargs["headers"].get("Authorization"), "Bearer hsr-token")


if __name__ == "__main__":
    unittest.main()
