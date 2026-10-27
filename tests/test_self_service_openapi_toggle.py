import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from unittest.mock import Mock, patch

import app.app as app_module


class SelfServiceOpenApiToggleTestCase(unittest.TestCase):
    def setUp(self):
        for name in (
            "_HDHIVE_OPEN_API_RATE_LIMIT_CACHE",
            "_HDHIVE_OPEN_API_BACKOFF_CACHE",
            "_OPEN_API_RESOURCES_CACHE",
            "_OPEN_API_RESOURCES_NEGATIVE_CACHE",
            "_HDHIVE_UNLOCK_RESULT_CACHE",
            "_HDHIVE_UNLOCK_INFLIGHT",
            "_SELF_SERVICE_OPEN_API_SEARCH_CACHE",
            "_RELAY_BRIDGE_RESOURCE_META_CACHE",
            "_RELAY_BRIDGE_115_SHARE_TITLE_CACHE",
            "_RELAY_BRIDGE_115_SHARE_TITLE_INFLIGHT",
        ):
            try:
                getattr(app_module, name).clear()
            except Exception:
                pass

    def _write_config(self, path: Path, **overrides):
        data = {
            "telegram": {"api_id": 1, "api_hash": "hash", "session_name": "telegram_monitor"},
            "channels_to_forward": [],
            "restricted_channels": [],
            "file_monitoring_tasks": [],
            "bot": {"token": ""},
            "self_service_enabled": True,
            "self_service_target_user_ids": "12345",
            "self_service_use_open_api": True,
            "self_service_open_api_no_site_fallback": True,
            "self_service_resource_provider": "hdhive",
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_direct_unlock": True,
            "hdhive_open_api_relay_status_interval_minutes": 60,
            "hdhive_base_url": "https://hdhive.com",
            "115_cookie": "UID=test;",
            "115_target_cid": "cid-1",
        }
        data.update(overrides)
        path.write_text(json.dumps(data), encoding="utf-8")
        return data

    def test_load_config_parses_string_false_for_open_api_flags(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(
                config_path,
                self_service_use_open_api="false",
                self_service_open_api_no_site_fallback="off",
                self_service_resource_provider="pansou",
                hdhive_open_api_direct_unlock="false",
                pansou_enabled="false",
            )

            with patch.object(app_module, "CONFIG_FILE", str(config_path)):
                loaded = app_module.load_config()
                runtime = app_module._get_self_service_runtime(loaded)

            self.assertIs(loaded.get("self_service_use_open_api"), False)
            self.assertIs(loaded.get("self_service_open_api_no_site_fallback"), False)
            self.assertIs(loaded.get("hdhive_open_api_direct_unlock"), False)
            self.assertIs(loaded.get("pansou_enabled"), False)
            self.assertIs(runtime.get("use_open_api"), False)
            self.assertIs(runtime.get("open_api_no_site_fallback"), False)
            self.assertIs(runtime.get("allow_open_api_direct"), False)
            self.assertIs(runtime.get("pansou_enabled"), False)

    def test_manage_config_can_save_self_service_open_api_off(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(config_path, self_service_use_open_api=True)

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "get_monitor_status", return_value="未启动"), \
                 patch.object(app_module, "get_bot_monitor_status", return_value="未启动"):
                client = app_module.app.test_client()
                with client.session_transaction() as sess:
                    sess["logged_in"] = True

                response = client.post("/config", data={
                    "action": "update_self_service",
                    "self_service_enabled": "on",
                    "self_service_target_user_ids": "12345",
                    "self_service_notify_sender": "telegram_monitor",
                    "self_service_storage_mode": "115",
                    "self_service_search_max_results": "5",
                    "self_service_use_open_api": "off",
                    "self_service_resource_provider": "hdhive",
                    "self_service_open_api_rate_limit_per_minute": "3",
                })

            self.assertEqual(response.status_code, 302)
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertIs(saved.get("self_service_use_open_api"), False)

    def test_manage_config_saves_hdhive_relay_settings(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(config_path)

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "HDHIVE_OPEN_API_RELAY_STATE_FILE", str(Path(tmpdir) / "relay_state.json")), \
                 patch.object(app_module, "get_monitor_status", return_value="未启动"), \
                 patch.object(app_module, "get_bot_monitor_status", return_value="未启动"):
                client = app_module.app.test_client()
                with client.session_transaction() as sess:
                    sess["logged_in"] = True

                response = client.post("/config", data={
                    "action": "update_hdhive_access",
                    "hdhive_base_url": "https://hdhive.com",
                    "hdhive_open_api_key": "app-secret",
                    "hdhive_open_api_client_id": "client-1",
                    "hdhive_open_api_relay_server_enabled": "on",
                    "hdhive_open_api_relay_public_base_url": "https://relay.example",
                    "hdhive_open_api_relay_invite_key": "invite",
                    "hdhive_open_api_relay_enabled": "on",
                    "hdhive_open_api_relay_base_url": "https://relay.example",
                    "hdhive_open_api_relay_token": "htr-token",
                    "hdhive_open_api_relay_status_interval_minutes": "45",
                })

            self.assertEqual(response.status_code, 302)
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved.get("hdhive_open_api_client_id"), "client-1")
            self.assertTrue(saved.get("hdhive_open_api_relay_server_enabled"))
            self.assertEqual(saved.get("hdhive_open_api_relay_public_base_url"), "https://relay.example")
            self.assertEqual(saved.get("hdhive_open_api_relay_invite_key"), "invite")
            self.assertTrue(saved.get("hdhive_open_api_relay_enabled"))
            self.assertEqual(saved.get("hdhive_open_api_relay_token"), "htr-token")
            self.assertEqual(saved.get("hdhive_open_api_relay_status_interval_minutes"), 45)

    def test_extension_config_hdhive_card_drops_legacy_cookie_fields(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(config_path)

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "HDHIVE_SYMEDIA_BRIDGE_RELAY_STATE_FILE", str(Path(tmpdir) / "symedia_state.json")):
                client = app_module.app.test_client()
                with client.session_transaction() as sess:
                    sess["logged_in"] = True

                legacy_prefix = "hdhive_"
                legacy_form = {
                    legacy_prefix + "cookie": "session=demo;",
                    legacy_prefix + "auto_unlock_points_threshold": "8",
                    legacy_prefix + "auth_auto_login": "on",
                    legacy_prefix + "auth_username": "alice",
                    legacy_prefix + "auth_password": "secret",
                    legacy_prefix + "cookie_monitor_enabled": "on",
                    legacy_prefix + "cookie_monitor_force_cookie_test": "on",
                    legacy_prefix + "cookie_monitor_auto_refresh": "on",
                    legacy_prefix + "cookie_monitor_interval_minutes": "30",
                    legacy_prefix + "cookie_monitor_on_invalid": "switch_open_api",
                    legacy_prefix + "cookie_monitor_notify_user_ids": "123",
                    legacy_prefix + "checkin_enabled": "on",
                    legacy_prefix + "checkin_mode": "gamble",
                    legacy_prefix + "checkin_time": "08:30",
                    legacy_prefix + "checkin_run_on_start": "on",
                    legacy_prefix + "checkin_notify_user_ids": "456",
                }
                response = client.post("/extension_config", data={
                    "action": "update_hdhive_symedia_bridge",
                    "hdhive_base_url": "https://hdhive.example/",
                    "hdhive_open_api_relay_status_interval_minutes": "90",
                    **legacy_form,
                })

            self.assertEqual(response.status_code, 302)
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved.get("hdhive_base_url"), "https://hdhive.example")
            self.assertEqual(saved.get("hdhive_open_api_relay_status_interval_minutes"), 90)
            self.assertNotIn("hdhive_" + "cookie", saved)
            self.assertNotIn("hdhive_" + "auto_unlock_points_threshold", saved)
            self.assertNotIn("hdhive_" + "auth", saved)
            self.assertNotIn("hdhive_" + "cookie_monitor", saved)
            self.assertNotIn("hdhive_" + "checkin", saved)

    def test_extension_config_page_exposes_drama_linkage_panel(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(config_path, drama_calendar={
                "finish_detect_mode": "hybrid",
                "tmdb_api_key": "tmdb-key",
                "moviepilot_sync": {
                    "enabled": True,
                    "base_url": "http://moviepilot:3000",
                    "api_token": "mp-token",
                    "timeout_seconds": 20,
                },
            })

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "HDHIVE_SYMEDIA_BRIDGE_RELAY_STATE_FILE", str(Path(tmpdir) / "symedia_state.json")):
                client = app_module.app.test_client()
                with client.session_transaction() as sess:
                    sess["logged_in"] = True

                response = client.get("/extension_config")

            body = response.get_data(as_text=True)
            self.assertEqual(response.status_code, 200)
            self.assertIn("MP 联动 / TMDB 判定", body)
            self.assertIn('name="action" value="update_drama_linkage"', body)
            self.assertIn('name="drama_moviepilot_base_url"', body)
            self.assertIn('name="drama_tmdb_api_key"', body)

    def test_extension_config_saves_drama_linkage_settings(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(config_path, drama_calendar={
                "source": ["calendar", "douban"],
                "home_url": "https://keep.example/",
                "auto_sync_enabled": True,
                "moviepilot_sync": {
                    "enabled": False,
                    "base_url": "http://old-moviepilot:3000",
                    "api_token": "old-token",
                    "timeout_seconds": 10,
                },
            })

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "HDHIVE_SYMEDIA_BRIDGE_RELAY_STATE_FILE", str(Path(tmpdir) / "symedia_state.json")):
                client = app_module.app.test_client()
                with client.session_transaction() as sess:
                    sess["logged_in"] = True

                response = client.post("/extension_config", data={
                    "action": "update_drama_linkage",
                    "drama_moviepilot_sync_enabled": "on",
                    "drama_moviepilot_base_url": "http://moviepilot:3000",
                    "drama_moviepilot_api_token": "mp-token",
                    "drama_moviepilot_timeout_seconds": "22",
                    "drama_finish_detect_mode": "tmdb",
                    "drama_remove_finished_after_days": "14",
                    "drama_tmdb_api_key": "tmdb-key",
                    "drama_tmdb_language": "zh-CN",
                    "drama_tmdb_region": "US",
                    "drama_tmdb_year_tolerance": "3",
                    "drama_tmdb_min_score": "75",
                })

            self.assertEqual(response.status_code, 302)
            redirect_target = urlparse(response.headers.get("Location", ""))
            self.assertEqual(redirect_target.path, "/extension_config")
            self.assertEqual(redirect_target.fragment, "section-drama-linkage")
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            drama = saved.get("drama_calendar", {})
            self.assertEqual(drama.get("source"), ["calendar", "douban"])
            self.assertEqual(drama.get("home_url"), "https://keep.example/")
            self.assertTrue(drama.get("auto_sync_enabled"))
            self.assertEqual(drama.get("finish_detect_mode"), "tmdb")
            self.assertEqual(drama.get("remove_finished_after_days"), 14)
            self.assertEqual(drama.get("tmdb_api_key"), "tmdb-key")
            self.assertEqual(drama.get("tmdb_language"), "zh-CN")
            self.assertEqual(drama.get("tmdb_region"), "US")
            self.assertEqual(drama.get("tmdb_year_tolerance"), 3)
            self.assertEqual(drama.get("tmdb_min_score"), 75)
            self.assertEqual(drama.get("moviepilot_sync"), {
                "enabled": True,
                "base_url": "http://moviepilot:3000",
                "api_token": "mp-token",
                "timeout_seconds": 22,
            })

    def test_drama_linkage_parser_preserves_absent_extension_fields(self):
        base = {
            "finish_detect_mode": "tmdb",
            "remove_finished_after_days": 14,
            "tmdb_api_key": "tmdb-key",
            "tmdb_language": "zh-CN",
            "tmdb_region": "US",
            "tmdb_year_tolerance": 3,
            "tmdb_min_score": 75,
            "moviepilot_sync": {
                "enabled": True,
                "base_url": "http://moviepilot:3000",
                "api_token": "mp-token",
                "timeout_seconds": 22,
            },
        }

        updated = app_module._drama_linkage_cfg_from_form(base, {})

        self.assertEqual(updated.get("finish_detect_mode"), "tmdb")
        self.assertEqual(updated.get("remove_finished_after_days"), 14)
        self.assertEqual(updated.get("tmdb_api_key"), "tmdb-key")
        self.assertEqual(updated.get("tmdb_region"), "US")
        self.assertEqual(updated.get("tmdb_year_tolerance"), 3)
        self.assertEqual(updated.get("tmdb_min_score"), 75)
        self.assertEqual(updated.get("moviepilot_sync"), base["moviepilot_sync"])

    def test_hdhive_login_refresh_endpoint_removed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(config_path)

            with patch.object(app_module, "CONFIG_FILE", str(config_path)):
                client = app_module.app.test_client()
                with client.session_transaction() as sess:
                    sess["logged_in"] = True

                response = client.post("/api/hdhive/login_refresh", json={
                    "base_url": "https://hdhive.example/",
                    "username": "alice",
                    "password": "secret",
                })

            self.assertEqual(response.status_code, 404)

    def test_runtime_falls_back_to_hdhive_when_pansou_is_selected_but_disabled(self):
        cfg = {
            "self_service_enabled": True,
            "self_service_resource_provider": "pansou",
            "self_service_use_open_api": False,
            "hdhive_open_api_key": "",
            "hdhive_open_api_relay_enabled": True,
            "hdhive_open_api_relay_base_url": "https://relay.example",
            "hdhive_open_api_relay_token": "relay-token",
            "pansou_enabled": False,
            "pansou_base_url": "http://pansou:8888",
        }

        runtime = app_module._get_self_service_runtime(cfg)

        self.assertEqual(runtime.get("resource_provider"), "hdhive")
        self.assertIs(runtime.get("use_open_api"), True)

    def test_runtime_allows_open_api_relay_without_direct_key(self):
        cfg = {
            "self_service_enabled": True,
            "self_service_resource_provider": "hdhive",
            "self_service_use_open_api": True,
            "hdhive_open_api_key": "",
            "hdhive_open_api_relay_enabled": True,
            "hdhive_open_api_relay_base_url": "https://relay.example",
            "hdhive_open_api_relay_token": "htr-token",
        }

        runtime = app_module._get_self_service_runtime(cfg)

        self.assertTrue(runtime.get("use_open_api"))
        self.assertTrue(runtime.get("hdhive_open_api_relay_ready"))
        self.assertEqual(runtime.get("hdhive_api_key"), "")

    def test_runtime_allows_symedia_bridge_without_direct_key(self):
        cfg = {
            "self_service_enabled": True,
            "self_service_resource_provider": "hdhive",
            "self_service_use_open_api": True,
            "hdhive_open_api_key": "",
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_base_url": "http://symedia:8095",
            "hdhive_symedia_bridge_username": "admin",
            "hdhive_symedia_bridge_password": "secret",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_symedia_bridge_115_parent_id": "cid-1",
        }

        runtime = app_module._get_self_service_runtime(cfg)

        self.assertTrue(runtime.get("use_open_api"))
        self.assertTrue(runtime.get("hdhive_symedia_bridge_ready"))
        self.assertFalse(runtime.get("hdhive_open_api_direct_ready"))
        self.assertEqual(runtime.get("hdhive_api_key"), "")

    def test_runtime_allows_symedia_bridge_local_mode_without_parent_id(self):
        cfg = {
            "self_service_enabled": True,
            "self_service_resource_provider": "hdhive",
            "self_service_use_open_api": True,
            "hdhive_open_api_key": "",
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_base_url": "http://symedia:8095",
            "hdhive_symedia_bridge_username": "admin",
            "hdhive_symedia_bridge_password": "secret",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_symedia_bridge_transfer_mode": "local_115",
            "hdhive_symedia_bridge_115_parent_id": "",
        }

        runtime = app_module._get_self_service_runtime(cfg)

        self.assertTrue(runtime.get("use_open_api"))
        self.assertTrue(runtime.get("hdhive_symedia_bridge_ready"))
        self.assertEqual(runtime.get("hdhive_symedia_bridge_transfer_mode"), "local_115")

    def test_runtime_allows_symedia_bridge_relay_without_direct_credentials(self):
        cfg = {
            "self_service_enabled": True,
            "self_service_resource_provider": "hdhive",
            "self_service_use_open_api": True,
            "hdhive_open_api_key": "",
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_relay_enabled": True,
            "hdhive_symedia_bridge_relay_base_url": "https://owner.example/api/hdhive/symedia-relay",
            "hdhive_symedia_bridge_relay_token": "hsr-token",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_symedia_bridge_transfer_mode": "local_115",
        }

        runtime = app_module._get_self_service_runtime(cfg)
        bridge = app_module._symedia_bridge_client_config(cfg)

        self.assertTrue(runtime.get("use_open_api"))
        self.assertTrue(runtime.get("hdhive_symedia_bridge_ready"))
        self.assertTrue(runtime.get("hdhive_symedia_bridge_relay_ready"))
        self.assertTrue(bridge.get("relay_ready"))
        self.assertFalse(bridge.get("direct_auth_ready"))

    def test_runtime_allows_symedia_bridge_relay_without_direct_bridge_toggle(self):
        cfg = {
            "self_service_enabled": True,
            "self_service_resource_provider": "hdhive",
            "self_service_use_open_api": True,
            "hdhive_open_api_key": "",
            "hdhive_symedia_bridge_enabled": False,
            "hdhive_symedia_bridge_relay_enabled": True,
            "hdhive_symedia_bridge_relay_base_url": "https://owner.example/api/hdhive/symedia-relay",
            "hdhive_symedia_bridge_relay_token": "hsr-token",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_symedia_bridge_transfer_mode": "local_115",
        }

        runtime = app_module._get_self_service_runtime(cfg)
        bridge = app_module._symedia_bridge_client_config(cfg)

        self.assertTrue(runtime.get("use_open_api"))
        self.assertTrue(runtime.get("hdhive_symedia_bridge_ready"))
        self.assertTrue(runtime.get("hdhive_symedia_bridge_relay_ready"))
        self.assertTrue(bridge.get("enabled"))
        self.assertFalse(bridge.get("direct_enabled"))
        self.assertTrue(bridge.get("relay_ready"))

    def test_symedia_bridge_request_uses_relay_when_no_direct_credentials(self):
        payload = {
            "hdhive_symedia_bridge_enabled": False,
            "hdhive_symedia_bridge_relay_enabled": True,
            "hdhive_symedia_bridge_relay_base_url": "https://owner.example",
            "hdhive_symedia_bridge_relay_token": "hsr-token",
        }

        with patch.object(app_module, "_hdhive_symedia_bridge_relay_client_request", return_value={"success": True}) as relay_request:
            resp = app_module._symedia_bridge_request(
                payload,
                "POST",
                "/discover/search_resources",
                json_body={"media_type": "movie", "tmdb_id": 550},
            )

        self.assertTrue(resp.get("success"))
        relay_request.assert_called_once()
        self.assertEqual(relay_request.call_args.args[:4], ("https://owner.example", "hsr-token", "POST", "/discover/search_resources"))

    def test_symedia_relay_client_request_retries_transient_ssl_error(self):
        ok_resp = Mock(status_code=200)
        ok_resp.json.return_value = {"success": True, "data": []}

        with patch.object(app_module, "time") as time_module, \
             patch.object(app_module, "_requests_request", side_effect=[
                 app_module.requests.exceptions.SSLError("[SSL: UNEXPECTED_EOF_WHILE_READING] EOF"),
                 ok_resp,
             ]) as request_call:
            time_module.sleep.return_value = None
            resp = app_module._hdhive_symedia_bridge_relay_client_request(
                "https://owner.example",
                "hsr-token",
                "POST",
                "/discover/search_resources",
                json_body={"media_type": "movie", "tmdb_id": 550},
            )

        self.assertTrue(resp.get("success"))
        self.assertEqual(request_call.call_count, 2)
        self.assertEqual(time_module.sleep.call_args.args[0], 0.8)

    def test_symedia_relay_client_request_writes_client_bridge_log(self):
        ok_resp = Mock(status_code=200)
        ok_resp.json.return_value = {"success": True, "data": []}

        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "relay.log"
            with patch.object(app_module, "LOG_DIR", tmpdir), \
                 patch.object(app_module, "HDHIVE_RELAY_BRIDGE_LOG_FILE", str(log_path)), \
                 patch.object(app_module, "_requests_request", return_value=ok_resp):
                resp = app_module._hdhive_symedia_bridge_relay_client_request(
                    "https://owner.example",
                    "hsr-token",
                    "POST",
                    "/discover/search_resources",
                    json_body={"media_type": "movie", "tmdb_id": 550},
                )

            log_text = log_path.read_text(encoding="utf-8")

        self.assertTrue(resp.get("success"))
        self.assertIn("[RELAY-BRIDGE] symedia search", log_text)
        self.assertIn("direction=client", log_text)
        self.assertIn("path=/discover/search_resources", log_text)
        self.assertIn("status=200", log_text)
        self.assertIn("ok=1", log_text)
        self.assertNotIn("hsr-token", log_text)

    def test_open_api_relay_client_request_writes_client_bridge_log(self):
        ok_resp = Mock(status_code=200)
        ok_resp.json.return_value = {"success": True, "data": {"full_url": "https://115cdn.com/s/x?password=abcd"}}

        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "relay.log"
            with patch.object(app_module, "LOG_DIR", tmpdir), \
                 patch.object(app_module, "HDHIVE_RELAY_BRIDGE_LOG_FILE", str(log_path)), \
                 patch.object(app_module, "_requests_request", return_value=ok_resp):
                resp = app_module._hdhive_open_api_relay_client_request(
                    "https://relay.example",
                    "relay-token",
                    "POST",
                    "/unlock",
                    json_body={"slug": "ABCDEFGHIJKLMNOP"},
                )

            log_text = log_path.read_text(encoding="utf-8")

        self.assertTrue(resp.get("success"))
        self.assertIn("[RELAY-BRIDGE] openapi unlock", log_text)
        self.assertIn("direction=client", log_text)
        self.assertIn("path=/unlock", log_text)
        self.assertIn("status=200", log_text)
        self.assertIn("ok=1", log_text)
        self.assertNotIn("relay-token", log_text)

    def test_symedia_relay_client_request_returns_actionable_tls_error(self):
        exc = app_module.requests.exceptions.SSLError(
            "HTTPSConnectionPool(host='owner.example', port=443): "
            "Max retries exceeded with url: /api/hdhive/symedia-relay/discover/search_resources "
            "(Caused by SSLError(SSLEOFError(8, '[SSL: UNEXPECTED_EOF_WHILE_READING] EOF')))"
        )

        with patch.object(app_module, "time") as time_module, \
             patch.object(app_module, "_requests_request", side_effect=exc) as request_call:
            time_module.sleep.return_value = None
            resp = app_module._hdhive_symedia_bridge_relay_client_request(
                "https://owner.example",
                "hsr-token",
                "POST",
                "/discover/search_resources",
                json_body={"media_type": "movie", "tmdb_id": 550},
            )

        self.assertFalse(resp.get("success"))
        self.assertEqual(resp.get("code"), "NETWORK_ERROR")
        self.assertEqual(resp.get("attempts"), 2)
        self.assertIn("TLS 连接被提前关闭", resp.get("message", ""))
        self.assertIn("已重试 1 次", resp.get("message", ""))
        self.assertIn("UNEXPECTED_EOF_WHILE_READING", resp.get("detail", ""))
        self.assertEqual(request_call.call_count, 2)

    def test_symedia_relay_client_request_does_not_retry_transfer(self):
        exc = app_module.requests.exceptions.SSLError("[SSL: UNEXPECTED_EOF_WHILE_READING] EOF")

        with patch.object(app_module, "time") as time_module, \
             patch.object(app_module, "_requests_request", side_effect=exc) as request_call:
            resp = app_module._hdhive_symedia_bridge_relay_client_request(
                "https://owner.example",
                "hsr-token",
                "POST",
                "/telegramsearch/transfer",
                json_body={"url": "https://115.com/s/example"},
            )

        self.assertFalse(resp.get("success"))
        self.assertEqual(resp.get("attempts"), 1)
        request_call.assert_called_once()
        time_module.sleep.assert_not_called()

    def test_symedia_bridge_api_probe_checks_relay_status_and_query(self):
        payload = {
            "hdhive_symedia_bridge_enabled": False,
            "hdhive_symedia_bridge_relay_enabled": True,
            "hdhive_symedia_bridge_relay_base_url": "https://owner.example",
            "hdhive_symedia_bridge_relay_token": "hsr-token",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
        }

        with patch.object(app_module, "_hdhive_symedia_bridge_relay_client_request", side_effect=[
            {"success": True, "capabilities": ["query", "resolve"]},
            {"success": True, "data": []},
        ]) as relay_request:
            result = app_module._test_hdhive_symedia_bridge_api(payload)

        self.assertTrue(result.get("success"))
        self.assertIn("桥接查询接口", result.get("message", ""))
        self.assertEqual(relay_request.call_args_list[0].args[:4], ("https://owner.example", "hsr-token", "GET", "/status"))
        self.assertEqual(relay_request.call_args_list[1].args[:4], ("https://owner.example", "hsr-token", "POST", "/discover/search_resources"))

    def test_symedia_relay_resolve_falls_back_to_configured_open_api(self):
        cfg = {
            "hdhive_base_url": "https://hdhive.com",
            "hdhive_symedia_bridge_relay_server_enabled": True,
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_base_url": "http://symedia:8095",
            "hdhive_symedia_bridge_username": "admin",
            "hdhive_symedia_bridge_password": "secret",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_open_api_relay_enabled": True,
            "hdhive_open_api_relay_base_url": "https://relay.example",
            "hdhive_open_api_relay_token": "htr-token",
        }

        with patch.object(
            app_module,
            "_hdhive_symedia_bridge_relay_auth_context",
            return_value=(cfg, "token-hash", {"label": "friend", "scope": "query resolve"}, None),
        ), \
             patch.object(
                 app_module,
                 "_symedia_bridge_resolve_115_share_url",
                 return_value=(False, "symedia_share_resolve_unavailable:Symedia 未提供 115 分享链接解析接口"),
             ) as legacy_resolve, \
             patch.object(app_module, "_hdhive_resolve_115_via_configured_open_api", return_value={
                 "success": True,
                 "message": "HDHive OpenAPI 中转解析成功",
                 "data": {
                     "slug": "ABCDEFGHIJKLMNOP",
                     "url": "https://115.com/s/demo?password=abcd",
                     "unlock_points": 88,
                 },
             }) as open_api_resolve, \
             patch.object(app_module, "_log_relay_bridge_call"):
            client = app_module.app.test_client()
            response = client.post(
                "/api/hdhive/symedia-relay/discover/hdhive/share/resolve",
                json={"url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"},
            )

        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertTrue(data.get("success"))
        self.assertEqual(data.get("url"), "https://115.com/s/demo?password=abcd")
        self.assertEqual(data.get("unlock_points"), 88)
        self.assertEqual(data.get("data", {}).get("unlock_points"), 88)
        legacy_resolve.assert_called_once()
        open_api_resolve.assert_called_once_with(
            cfg,
            "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
            slug="ABCDEFGHIJKLMNOP",
        )

    def test_symedia_relay_resolve_local_dedup_does_not_fallback(self):
        cfg = {
            "hdhive_base_url": "https://hdhive.com",
            "hdhive_symedia_bridge_relay_server_enabled": True,
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_base_url": "http://symedia:8095",
            "hdhive_symedia_bridge_username": "admin",
            "hdhive_symedia_bridge_password": "secret",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_open_api_relay_enabled": True,
            "hdhive_open_api_relay_base_url": "https://relay.example",
            "hdhive_open_api_relay_token": "htr-token",
        }
        local_dedup_resp = {
            "success": False,
            "code": "HDHIVE_UNLOCK_IN_PROGRESS",
            "message": "同一资源正在解锁中，请稍后重试",
            "local_dedup": True,
        }

        with patch.object(
            app_module,
            "_hdhive_symedia_bridge_relay_auth_context",
            return_value=(cfg, "token-hash", {"label": "friend", "scope": "query resolve"}, None),
        ), \
             patch.object(app_module, "_symedia_bridge_resolve_115_share_response", return_value=local_dedup_resp) as direct_resolve, \
             patch.object(app_module, "_hdhive_resolve_115_via_configured_open_api") as open_api_resolve, \
             patch.object(app_module, "_log_relay_bridge_call") as log_call:
            client = app_module.app.test_client()
            response = client.post(
                "/api/hdhive/symedia-relay/discover/hdhive/share/resolve",
                json={"url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP"},
            )

        self.assertEqual(response.status_code, 409)
        data = response.get_json()
        self.assertFalse(data.get("success"))
        self.assertTrue(data.get("local_dedup"))
        self.assertEqual(data.get("code"), "HDHIVE_UNLOCK_IN_PROGRESS")
        direct_resolve.assert_called_once()
        open_api_resolve.assert_not_called()
        log_call.assert_called_once()
        self.assertEqual(log_call.call_args.args[3], 409)

    def test_symedia_relay_resolve_logs_request_title(self):
        cfg = {
            "hdhive_base_url": "https://hdhive.com",
            "hdhive_symedia_bridge_relay_server_enabled": True,
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_base_url": "http://symedia:8095",
            "hdhive_symedia_bridge_username": "admin",
            "hdhive_symedia_bridge_password": "secret",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
        }

        with patch.object(
            app_module,
            "_hdhive_symedia_bridge_relay_auth_context",
            return_value=(cfg, "token-hash", {"label": "friend", "scope": "query resolve"}, None),
        ), \
             patch.object(app_module, "_symedia_bridge_resolve_115_share_response", return_value={
                 "success": True,
                 "data": {
                     "share_url": "https://115.com/s/sharecode?password=abcd",
                     "unlock_points": 6,
                 },
             }), \
             patch.object(app_module, "_log_relay_bridge_call") as log_call:
            client = app_module.app.test_client()
            response = client.post(
                "/api/hdhive/symedia-relay/discover/hdhive/share/resolve",
                json={
                    "url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
                    "title": "剧集| 完美婚姻的定式 (2023)**",
                },
            )

        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data.get("title"), "剧集| 完美婚姻的定式 (2023)**")
        self.assertEqual(data.get("data", {}).get("title"), "剧集| 完美婚姻的定式 (2023)**")
        self.assertEqual(log_call.call_args.kwargs.get("title"), "剧集| 完美婚姻的定式 (2023)**")
        self.assertEqual(log_call.call_args.kwargs.get("share_url"), "https://115.com/s/sharecode?password=abcd")

    def test_symedia_relay_resolve_promotes_nested_unlock_cost_to_log_and_response(self):
        cfg = {
            "hdhive_base_url": "https://hdhive.com",
            "hdhive_symedia_bridge_relay_server_enabled": True,
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_base_url": "http://symedia:8095",
            "hdhive_symedia_bridge_username": "admin",
            "hdhive_symedia_bridge_password": "secret",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
        }
        slug = "1234567890abcdef1234567890abcdea"
        share_url = "ed2k://|file|nested-points.iso|123|ABCDEF|/"
        bridge_response = {
            "success": True,
            "data": {
                "share_url": share_url,
                "raw": {
                    "unlock": {
                        "success": True,
                        "data": {
                            "billing": {
                                "deducted_points": -4,
                            },
                        },
                    },
                },
            },
        }

        with patch.object(
            app_module,
            "_hdhive_symedia_bridge_relay_auth_context",
            return_value=(cfg, "token-hash", {"label": "friend", "scope": "query resolve"}, None),
        ), \
             patch.object(app_module, "_hdhive_unlock_response_once", side_effect=lambda _base, _slug, producer: producer()), \
             patch.object(app_module, "_symedia_bridge_request", return_value=bridge_response), \
             patch.object(app_module, "_log_relay_bridge_call") as log_call:
            client = app_module.app.test_client()
            response = client.post(
                "/api/hdhive/symedia-relay/discover/hdhive/share/resolve",
                json={"url": f"https://hdhive.com/resource/115/{slug}", "title": "嵌套积分影片"},
            )

        self.assertEqual(response.status_code, 200)
        response_data = response.get_json()
        self.assertEqual(response_data.get("unlock_points"), 4)
        self.assertEqual(response_data.get("data", {}).get("unlock_points"), 4)
        self.assertEqual(log_call.call_args.kwargs.get("unlock_points"), 4)

    def test_hdhive_test_connection_prefers_symedia_bridge_when_ready(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(
                config_path,
                hdhive_open_api_key="app-secret",
                hdhive_symedia_bridge_relay_enabled=True,
                hdhive_symedia_bridge_relay_base_url="https://owner.example",
                hdhive_symedia_bridge_relay_token="hsr-token",
            )

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "_test_hdhive_symedia_bridge_api", return_value={
                     "success": True,
                     "status": "ok",
                     "message": "外部 Symedia 授权网关可用，已成功调用桥接查询接口",
                     "details": ["query:ok"],
                 }) as bridge_test, \
                 patch.object(app_module, "_hdhive_open_api_ping") as open_api_ping:
                client = app_module.app.test_client()
                with client.session_transaction() as sess:
                    sess["logged_in"] = True

                response = client.post("/api/hdhive/test_connection", json={"mode": "auto"})

            self.assertEqual(response.status_code, 200)
            data = response.get_json()
            self.assertTrue(data.get("success"))
            self.assertIn("桥接查询接口", data.get("message", ""))
            bridge_test.assert_called_once()
            open_api_ping.assert_not_called()

    def test_hdhive_test_connection_uses_inline_symedia_bridge_fields(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(config_path, hdhive_symedia_bridge_relay_enabled=False)

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "_test_hdhive_symedia_bridge_api", return_value={
                     "success": True,
                     "status": "ok",
                     "message": "桥接测试成功",
                 }) as bridge_test:
                client = app_module.app.test_client()
                with client.session_transaction() as sess:
                    sess["logged_in"] = True

                response = client.post("/api/hdhive/test_connection", json={
                    "mode": "bridge",
                    "hdhive_symedia_bridge_relay_enabled": True,
                    "hdhive_symedia_bridge_relay_base_url": "https://owner.example",
                    "hdhive_symedia_bridge_relay_token": "hsr-token",
                    "hdhive_symedia_bridge_cloud_type": "channel_115",
                })

            self.assertEqual(response.status_code, 200)
            called_config = bridge_test.call_args.args[0]
            self.assertTrue(called_config.get("hdhive_symedia_bridge_relay_enabled"))
            self.assertEqual(called_config.get("hdhive_symedia_bridge_relay_base_url"), "https://owner.example")
            self.assertEqual(called_config.get("hdhive_symedia_bridge_relay_token"), "hsr-token")

    def test_runtime_allows_symedia_bridge_search_without_symedia_parent_id(self):
        cfg = {
            "self_service_enabled": True,
            "self_service_resource_provider": "hdhive",
            "self_service_use_open_api": True,
            "hdhive_open_api_key": "",
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_base_url": "http://symedia:8095",
            "hdhive_symedia_bridge_username": "admin",
            "hdhive_symedia_bridge_password": "secret",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_symedia_bridge_transfer_mode": "symedia",
            "hdhive_symedia_bridge_115_parent_id": "",
        }

        runtime = app_module._get_self_service_runtime(cfg)
        bridge = app_module._symedia_bridge_client_config(cfg)

        self.assertTrue(runtime.get("use_open_api"))
        self.assertTrue(runtime.get("hdhive_symedia_bridge_ready"))
        self.assertFalse(runtime.get("hdhive_symedia_bridge_transfer_ready"))
        self.assertTrue(bridge.get("ready"))
        self.assertFalse(bridge.get("transfer_ready"))

    def test_hdhive_resource_transfer_uses_symedia_bridge(self):
        payload = {
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_base_url": "http://symedia:8095",
            "hdhive_symedia_bridge_username": "admin",
            "hdhive_symedia_bridge_password": "secret",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_symedia_bridge_115_parent_id": "cid-1",
        }

        with patch.object(app_module, "_symedia_bridge_request", return_value={"success": True}) as bridge_request, \
             patch.object(app_module, "_append_transfer_log_record"):
            ok, note = app_module._try_115_share_transfer("https://hdhive.com/resource/115/abc123", payload)

        self.assertTrue(ok)
        self.assertEqual(note, "transfer_ok")
        self.assertEqual(bridge_request.call_args.args[1], "POST")
        self.assertEqual(bridge_request.call_args.args[2], "/telegramsearch/transfer")
        self.assertEqual(
            bridge_request.call_args.kwargs["json_body"],
            {
                "cloud_type": "channel_115",
                "parent_id": "cid-1",
                "url": "https://hdhive.com/resource/115/abc123",
            },
        )

    def test_hdhive_resource_transfer_symedia_mode_requires_parent_id_only_on_transfer(self):
        payload = {
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_base_url": "http://symedia:8095",
            "hdhive_symedia_bridge_username": "admin",
            "hdhive_symedia_bridge_password": "secret",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_symedia_bridge_transfer_mode": "symedia",
            "hdhive_symedia_bridge_115_parent_id": "",
        }

        with patch.object(app_module, "_symedia_bridge_request") as bridge_request, \
             patch.object(app_module, "_append_transfer_log_record"):
            ok, note = app_module._try_115_share_transfer("https://hdhive.com/resource/115/abc123", payload)

        self.assertFalse(ok)
        self.assertEqual(note, "symedia_missing_parent_id")
        bridge_request.assert_not_called()

    def test_hdhive_resource_transfer_local_mode_uses_project_115(self):
        payload = {
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_base_url": "http://symedia:8095",
            "hdhive_symedia_bridge_username": "admin",
            "hdhive_symedia_bridge_password": "secret",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_symedia_bridge_transfer_mode": "local_115",
            "115_cookie": "UID=1;",
            "115_target_cid": "cid-local",
        }

        with patch.object(app_module, "_symedia_bridge_resolve_115_share_url", return_value=(True, "https://115.com/s/sharecode?password=abcd")) as resolver, \
             patch.object(app_module, "_try_local_115_share_transfer", return_value=(True, "transfer_ok")) as local_transfer, \
             patch.object(app_module, "_append_transfer_log_record"):
            ok, note = app_module._try_115_share_transfer("https://hdhive.com/resource/115/abc123", payload)

        self.assertTrue(ok)
        self.assertEqual(note, "transfer_ok")
        resolver.assert_called_once_with("https://hdhive.com/resource/115/abc123", payload)
        local_transfer.assert_called_once_with("https://115.com/s/sharecode?password=abcd", payload)

    def test_hdhive_resource_transfer_passes_log_context_title_to_symedia_relay(self):
        payload = {
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_relay_enabled": True,
            "hdhive_symedia_bridge_relay_base_url": "https://owner.example",
            "hdhive_symedia_bridge_relay_token": "hsr-token",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_symedia_bridge_transfer_mode": "local_115",
            "115_cookie": "UID=1;",
            "115_target_cid": "cid-local",
        }

        with patch.object(app_module, "_hdhive_symedia_bridge_relay_client_request", return_value={
            "success": True,
            "data": {"share_url": "https://115.com/s/sharecode?password=abcd"},
        }) as relay_request, \
             patch.object(app_module, "_try_local_115_share_transfer", return_value=(True, "transfer_ok")), \
             patch.object(app_module, "_append_transfer_log_record"):
            ok, note = app_module._try_115_share_transfer(
                "https://hdhive.com/resource/115/abc123",
                payload,
                log_context={"title": "剧集| 完美婚姻的定式 (2023)**"},
            )

        self.assertTrue(ok)
        self.assertEqual(note, "transfer_ok")
        sent_body = relay_request.call_args.kwargs["json_body"]
        self.assertEqual(sent_body.get("title"), "剧集| 完美婚姻的定式 (2023)**")

    def test_symedia_bridge_resolve_115_share_url_from_configured_endpoint(self):
        payload = {
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_base_url": "http://symedia:8095",
            "hdhive_symedia_bridge_username": "admin",
            "hdhive_symedia_bridge_password": "secret",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_symedia_bridge_transfer_mode": "local_115",
            "hdhive_symedia_bridge_share_resolve_path": "/discover/hdhive/share/resolve",
        }

        with patch.object(
            app_module,
            "_symedia_bridge_request",
            return_value={"success": True, "data": {"share_url": "https://115.com/s/sharecode?password=abcd"}},
        ) as bridge_request:
            ok, url = app_module._symedia_bridge_resolve_115_share_url("https://hdhive.com/resource/115/abc123", payload)

        self.assertTrue(ok)
        self.assertEqual(url, "https://115.com/s/sharecode?password=abcd")
        self.assertEqual(bridge_request.call_args.args[2], "/discover/hdhive/share/resolve")

    def test_symedia_bridge_resolve_preserves_ed2k_result(self):
        ed2k_url = "ed2k://|file|example.iso|123|ABCDEF|/"
        payload = {
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_base_url": "http://symedia:8095",
            "hdhive_symedia_bridge_username": "admin",
            "hdhive_symedia_bridge_password": "secret",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
        }

        with patch.object(
            app_module,
            "_symedia_bridge_request",
            return_value={
                "success": True,
                "data": {
                    "resource_url": "https://hdhive.com/resource/115/abc123",
                    "url": ed2k_url,
                    "full_url": ed2k_url,
                },
            },
        ) as bridge_request:
            ok, url = app_module._symedia_bridge_resolve_115_share_url(
                "https://hdhive.com/resource/115/abc123",
                payload,
            )

        self.assertTrue(ok)
        self.assertEqual(url, ed2k_url)
        self.assertEqual(bridge_request.call_count, 1)
        self.assertEqual(bridge_request.call_args.kwargs.get("timeout"), 35)
        self.assertEqual(
            app_module._build_hdhive_full_url({
                "resource_url": "https://hdhive.com/resource/115/abc123",
                "url": ed2k_url,
            }),
            ed2k_url,
        )

    def test_symedia_bridge_resolve_115_share_url_sends_title_to_relay(self):
        payload = {
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_relay_enabled": True,
            "hdhive_symedia_bridge_relay_base_url": "https://owner.example",
            "hdhive_symedia_bridge_relay_token": "hsr-token",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_symedia_bridge_transfer_mode": "local_115",
            "hdhive_symedia_bridge_share_resolve_path": "/discover/hdhive/share/resolve",
            "title": "剧集| 完美婚姻的定式 (2023)**",
        }

        with patch.object(
            app_module,
            "_hdhive_symedia_bridge_relay_client_request",
            return_value={"success": True, "data": {"share_url": "https://115.com/s/sharecode?password=abcd"}},
        ) as relay_request:
            ok, url = app_module._symedia_bridge_resolve_115_share_url("https://hdhive.com/resource/115/abc123", payload)

        self.assertTrue(ok)
        self.assertEqual(url, "https://115.com/s/sharecode?password=abcd")
        sent_body = relay_request.call_args.kwargs["json_body"]
        self.assertEqual(sent_body.get("title"), "剧集| 完美婚姻的定式 (2023)**")
        self.assertEqual(sent_body.get("request_title"), "剧集| 完美婚姻的定式 (2023)**")

    def test_symedia_bridge_payload_title_ignores_generic_hdhive_title(self):
        self.assertEqual(app_module._symedia_bridge_payload_title({"title": "HDHIVE"}), "")
        self.assertEqual(app_module._symedia_bridge_payload_title({"title": "Attention Required! | Cloudflare"}), "")
        self.assertEqual(
            app_module._symedia_bridge_payload_title({"title": "剧集| 完美婚姻的定式 (2023)**"}),
            "剧集| 完美婚姻的定式 (2023)**",
        )

    def test_symedia_bridge_payload_title_strips_overview_noise(self):
        noisy_title = (
            "[剧集] 盘龙(2026)S01E01-E13 4K WEB-DL DDP2.0 HiveWeb "
            "简介: 玉兰大陆，一个充满神奇生物与绚丽魔法的魔幻世界。"
            "分享: 白可乐 TMDB: 283805 大小: 76.54GB 字幕: 内嵌简中"
        )

        self.assertEqual(
            app_module._symedia_bridge_payload_title({"title": noisy_title}),
            "盘龙(2026)",
        )

    def test_symedia_bridge_resolve_115_share_url_returns_nested_points(self):
        payload = {
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_base_url": "http://symedia:8095",
            "hdhive_symedia_bridge_username": "admin",
            "hdhive_symedia_bridge_password": "secret",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_symedia_bridge_transfer_mode": "local_115",
            "hdhive_symedia_bridge_share_resolve_path": "/discover/hdhive/share/resolve",
        }

        with patch.object(
            app_module,
            "_symedia_bridge_request",
            return_value={
                "success": True,
                "data": {
                    "share_url": "https://115.com/s/sharecode?password=abcd",
                    "raw": {"mode": "signed_openapi", "points": 115},
                },
            },
        ):
            ok, url, points = app_module._symedia_bridge_resolve_115_share_url(
                "https://hdhive.com/resource/115/abc123",
                payload,
                return_points=True,
            )

        self.assertTrue(ok)
        self.assertEqual(url, "https://115.com/s/sharecode?password=abcd")
        self.assertEqual(points, 115)

    def test_symedia_bridge_local_mode_reports_missing_share_resolver(self):
        payload = {
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_base_url": "http://symedia:8095",
            "hdhive_symedia_bridge_username": "admin",
            "hdhive_symedia_bridge_password": "secret",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_symedia_bridge_transfer_mode": "local_115",
        }

        with patch.object(app_module, "_symedia_bridge_request", return_value={"status": 404, "detail": "Not Found"}):
            ok, note = app_module._symedia_bridge_resolve_115_share_url("https://hdhive.com/resource/115/abc123", payload)

        self.assertFalse(ok)
        self.assertTrue(note.startswith("symedia_share_resolve_unavailable:"))

    def test_symedia_bridge_local_mode_preserves_upstream_resolve_error(self):
        payload = {
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_base_url": "http://symedia:8095",
            "hdhive_symedia_bridge_username": "admin",
            "hdhive_symedia_bridge_password": "secret",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_symedia_bridge_transfer_mode": "local_115",
        }

        with patch.object(
            app_module,
            "_symedia_bridge_request",
            return_value={"success": False, "status": 502, "message": "HDHive upstream timeout"},
        ) as bridge_request:
            ok, note = app_module._symedia_bridge_resolve_115_share_url(
                "https://hdhive.com/resource/115/abc123",
                payload,
            )

        self.assertFalse(ok)
        self.assertEqual(note, "symedia_share_resolve_failed:HDHive upstream timeout")
        self.assertEqual(bridge_request.call_count, 1)

    def test_configured_open_api_resolve_uses_unlock_endpoint(self):
        cfg = {
            "hdhive_base_url": "https://hdhive.com",
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "hdhive_open_api_refresh_token": "refresh-token",
        }

        with patch.object(app_module, "_hdhive_open_api_unlock", return_value={
            "success": True,
            "data": {
                "slug": "ABCDEFGHIJKLMNOP",
                "full_url": "https://115.com/s/demo?password=abcd",
            },
        }) as unlock, \
             patch.object(app_module, "_hdhive_open_api_check_resource") as check_resource, \
             patch.object(app_module, "_hdhive_open_api_relay_unlock") as relay_unlock:
            resp = app_module._hdhive_resolve_115_via_configured_open_api(
                cfg,
                "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
                local_rate_limit_per_minute=7,
            )

        self.assertTrue(resp.get("success"))
        self.assertEqual(resp.get("data", {}).get("full_url"), "https://115.com/s/demo?password=abcd")
        unlock.assert_called_once_with(
            "https://hdhive.com",
            "api-key",
            "ABCDEFGHIJKLMNOP",
            local_rate_limit_per_minute=7,
            access_token="access-token",
            refresh_token="refresh-token",
        )
        check_resource.assert_not_called()
        relay_unlock.assert_not_called()

    def test_self_service_can_search_with_symedia_bridge_only(self):
        payload = {
            "query": "家业 电视剧",
            "title": "家业",
            "targets": [12345],
            "notify_targets": [12345],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电视剧",
            "year": "2026",
            "tmdb_id": "tv:275966",
            "use_open_api": True,
            "resource_provider": "hdhive",
            "open_api_no_site_fallback": True,
            "storage_mode": "115",
            "hdhive_open_api_key": "",
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_base_url": "http://symedia:8095",
            "hdhive_symedia_bridge_username": "admin",
            "hdhive_symedia_bridge_password": "secret",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_symedia_bridge_115_parent_id": "cid-1",
            "request_id": "rid-symedia",
        }
        resource = app_module._symedia_bridge_normalize_resource_item({
            "title": "家业 (2026)",
            "slug": "abc123",
            "pan_type": "115",
            "resource_url": "https://hdhive.com/resource/115/abc123",
            "is_unlocked": True,
            "unlock_points": 0,
        })

        with patch.object(app_module, "_symedia_bridge_search_resources", return_value={"success": True, "data": [resource]}) as search, \
             patch.object(app_module, "_try_115_share_transfer", return_value=(True, "transfer_ok")) as transfer, \
             patch.object(app_module, "_hdhive_open_api_resources") as official_resources, \
             patch.object(app_module, "_set_self_service_result") as set_result, \
             patch.object(app_module, "_self_service_notify_result"), \
             patch.object(app_module, "_append_self_service_log"):
            app_module._run_self_service_request(payload)

        search.assert_called_once()
        self.assertEqual(search.call_args.args[1], "tv")
        self.assertEqual(search.call_args.args[2], "275966")
        transfer.assert_called_once()
        self.assertEqual(transfer.call_args.args[:2], ("https://hdhive.com/resource/115/abc123", payload))
        self.assertEqual(transfer.call_args.kwargs.get("log_context", {}).get("source"), "symedia")
        self.assertEqual(transfer.call_args.kwargs.get("log_context", {}).get("request_id"), "rid-symedia")
        official_resources.assert_not_called()
        self.assertTrue(any(call.args[1] == "success" for call in set_result.call_args_list))

    def test_relay_oauth_start_redirects_and_stores_pending_state(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            state_path = Path(tmpdir) / "relay_state.json"
            self._write_config(
                config_path,
                hdhive_open_api_key="app-secret",
                hdhive_open_api_client_id="client-1",
                hdhive_open_api_relay_server_enabled=True,
                hdhive_open_api_relay_public_base_url="https://relay.example",
                hdhive_open_api_relay_invite_key="invite",
            )

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "HDHIVE_OPEN_API_RELAY_STATE_FILE", str(state_path)):
                client = app_module.app.test_client()
                response = client.get("/api/hdhive/relay/oauth/start?invite_key=invite&label=demo")

            self.assertEqual(response.status_code, 302)
            parsed = urlparse(response.headers["Location"])
            params = parse_qs(parsed.query)
            self.assertEqual(parsed.scheme, "https")
            self.assertEqual(parsed.netloc, "hdhive.com")
            self.assertEqual(parsed.path, "/openapi/authorize")
            self.assertEqual(params.get("client_id"), ["client-1"])
            self.assertEqual(params.get("redirect_uri"), ["https://relay.example/api/hdhive/relay/oauth/callback"])
            self.assertEqual(params.get("scope"), ["query unlock"])
            state = params.get("state", [""])[0]
            self.assertTrue(state)

            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertIn(state, saved.get("pending", {}))
            self.assertEqual(saved["pending"][state]["label"], "demo")

    def test_relay_resources_uses_stored_client_token_and_can_update_refresh(self):
        relay_token = "htr-test-token"
        token_hash = app_module._hdhive_open_api_relay_token_hash(relay_token)
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            state_path = Path(tmpdir) / "relay_state.json"
            self._write_config(
                config_path,
                hdhive_open_api_key="app-secret",
                hdhive_open_api_relay_server_enabled=True,
            )
            state_path.write_text(json.dumps({
                "clients": [{
                    "token_hash": token_hash,
                    "label": "client",
                    "access_token": "old-access",
                    "refresh_token": "old-refresh",
                    "scope": "query unlock",
                    "created_at": "2026-05-22 00:00:00",
                    "created_at_ts": 1,
                    "revoked": False,
                }],
                "pending": {},
            }), encoding="utf-8")

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "HDHIVE_OPEN_API_RELAY_STATE_FILE", str(state_path)), \
                 patch.object(app_module, "_hdhive_open_api_resources", return_value={"success": True, "data": []}) as resources:
                client = app_module.app.test_client()
                response = client.get(
                    "/api/hdhive/relay/resources/movie/550",
                    headers={"Authorization": f"Bearer {relay_token}"},
                )

                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.get_json().get("success"))
                self.assertEqual(resources.call_args.kwargs.get("access_token"), "old-access")
                updater = resources.call_args.kwargs.get("token_updater")
                updater("new-access", "new-refresh")

            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["clients"][0]["access_token"], "new-access")
            self.assertEqual(saved["clients"][0]["refresh_token"], "new-refresh")

    def test_relay_unlock_reuses_cached_success_across_clients(self):
        token_a = "htr-client-a"
        token_b = "htr-client-b"
        slug_plain = "1234567890abcdef1234567890abcdef"
        slug_hyphenated = "12345678-90ab-cdef-1234-567890abcdef"
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            state_path = Path(tmpdir) / "relay_state.json"
            log_path = Path(tmpdir) / "relay_bridge.log"
            self._write_config(
                config_path,
                hdhive_open_api_key="app-secret",
                hdhive_open_api_relay_server_enabled=True,
            )
            state_path.write_text(json.dumps({
                "clients": [
                    {
                        "token_hash": app_module._hdhive_open_api_relay_token_hash(token_a),
                        "label": "client-a",
                        "access_token": "access-a",
                        "refresh_token": "refresh-a",
                        "scope": "query unlock",
                        "created_at": "2026-07-06 00:00:00",
                        "created_at_ts": 1,
                        "revoked": False,
                    },
                    {
                        "token_hash": app_module._hdhive_open_api_relay_token_hash(token_b),
                        "label": "client-b",
                        "access_token": "access-b",
                        "refresh_token": "refresh-b",
                        "scope": "query unlock",
                        "created_at": "2026-07-06 00:00:00",
                        "created_at_ts": 1,
                        "revoked": False,
                    },
                ],
                "pending": {},
            }), encoding="utf-8")

            unlock_resp = {
                "success": True,
                "data": {
                    "title": "缓存测试影片",
                    "unlock_points": 0,
                    "already_owned": True,
                },
            }
            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "HDHIVE_OPEN_API_RELAY_STATE_FILE", str(state_path)), \
                 patch.object(app_module, "HDHIVE_RELAY_BRIDGE_LOG_FILE", str(log_path)), \
                 patch.object(app_module, "_hdhive_open_api_request", return_value=unlock_resp) as request_mock:
                client = app_module.app.test_client()
                first = client.post(
                    "/api/hdhive/relay/unlock",
                    json={"slug": slug_hyphenated},
                    headers={"Authorization": f"Bearer {token_a}"},
                )
                second = client.post(
                    "/api/hdhive/relay/unlock",
                    json={"slug": slug_plain},
                    headers={"Authorization": f"Bearer {token_b}"},
                )

            self.assertEqual(first.status_code, 200)
            self.assertEqual(second.status_code, 200)
            self.assertTrue(first.get_json().get("success"))
            second_json = second.get_json()
            self.assertTrue(second_json.get("success"))
            self.assertTrue(second_json.get("cached"))
            self.assertTrue(second_json.get("local_cache_hit"))
            request_mock.assert_called_once()
            self.assertEqual(request_mock.call_args.kwargs.get("json_body"), {"slug": slug_hyphenated})

    def test_symedia_relay_token_can_query_without_exposing_credentials(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            state_path = Path(tmpdir) / "symedia_relay_state.json"
            self._write_config(
                config_path,
                hdhive_symedia_bridge_enabled=True,
                hdhive_symedia_bridge_base_url="http://symedia:8095",
                hdhive_symedia_bridge_username="admin",
                hdhive_symedia_bridge_password="secret",
                hdhive_symedia_bridge_relay_server_enabled=True,
                hdhive_symedia_bridge_relay_public_base_url="https://owner.example",
            )

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "HDHIVE_SYMEDIA_BRIDGE_RELAY_STATE_FILE", str(state_path)):
                client = app_module.app.test_client()
                with client.session_transaction() as sess:
                    sess["logged_in"] = True

                create_resp = client.post(
                    "/api/hdhive/symedia-relay/tokens",
                    json={"label": "friend", "scope": "query resolve"},
                )
                self.assertEqual(create_resp.status_code, 200)
                token = create_resp.get_json().get("token")
                self.assertTrue(str(token).startswith("hsr_"))
                saved_state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertNotIn(token, state_path.read_text(encoding="utf-8"))
                self.assertEqual(saved_state["clients"][0]["label"], "friend")

                resource = app_module._symedia_bridge_normalize_resource_item({
                    "title": "示例电影",
                    "slug": "abc123",
                    "resource_url": "https://hdhive.com/resource/115/abc123",
                })
                with patch.object(app_module, "_symedia_bridge_search_resources", return_value={"success": True, "data": [resource]}) as search:
                    query_resp = client.post(
                        "/api/hdhive/symedia-relay/discover/search_resources",
                        headers={"Authorization": f"Bearer {token}"},
                        json={"media_type": "movie", "tmdb_id": 550, "title": "示例电影"},
                    )

            self.assertEqual(query_resp.status_code, 200)
            data = query_resp.get_json()
            self.assertTrue(data.get("success"))
            self.assertEqual(data.get("hdhive", {}).get("items", [])[0]["title"], "示例电影")
            search.assert_called_once()

    def test_symedia_relay_resolve_reuses_cached_success_across_clients(self):
        token_a = "hsr-client-a"
        token_b = "hsr-client-b"
        slug = "ABCDEFGHIJKLMNOP"
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            state_path = Path(tmpdir) / "symedia_relay_state.json"
            log_path = Path(tmpdir) / "relay_bridge.log"
            self._write_config(
                config_path,
                hdhive_base_url="https://hdhive.com",
                hdhive_symedia_bridge_enabled=True,
                hdhive_symedia_bridge_base_url="http://symedia:8095",
                hdhive_symedia_bridge_username="admin",
                hdhive_symedia_bridge_password="secret",
                hdhive_symedia_bridge_cloud_type="channel_115",
                hdhive_symedia_bridge_relay_server_enabled=True,
            )
            state_path.write_text(json.dumps({
                "clients": [
                    {
                        "token_hash": app_module._hdhive_symedia_bridge_relay_token_hash(token_a),
                        "label": "client-a",
                        "scope": "query resolve",
                        "created_at": "2026-07-06 00:00:00",
                        "created_at_ts": 1,
                        "revoked": False,
                    },
                    {
                        "token_hash": app_module._hdhive_symedia_bridge_relay_token_hash(token_b),
                        "label": "client-b",
                        "scope": "query resolve",
                        "created_at": "2026-07-06 00:00:00",
                        "created_at_ts": 1,
                        "revoked": False,
                    },
                ],
                "pending": {},
            }), encoding="utf-8")

            bridge_resp = {
                "success": True,
                "data": {
                    "share_url": "https://115.com/s/demo?password=abcd",
                    "unlock_points": 0,
                },
            }
            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "HDHIVE_SYMEDIA_BRIDGE_RELAY_STATE_FILE", str(state_path)), \
                 patch.object(app_module, "HDHIVE_RELAY_BRIDGE_LOG_FILE", str(log_path)), \
                 patch.object(app_module, "_symedia_bridge_request", return_value=bridge_resp) as bridge_request:
                client = app_module.app.test_client()
                first = client.post(
                    "/api/hdhive/symedia-relay/discover/hdhive/share/resolve",
                    json={"url": f"https://hdhive.com/resource/115/{slug}", "title": "缓存测试影片"},
                    headers={"Authorization": f"Bearer {token_a}"},
                )
                second = client.post(
                    "/api/hdhive/symedia-relay/discover/hdhive/share/resolve",
                    json={"url": f"https://hdhive.com/resource/115/{slug}", "title": "缓存测试影片"},
                    headers={"Authorization": f"Bearer {token_b}"},
                )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertTrue(first.get_json().get("success"))
        second_json = second.get_json()
        self.assertTrue(second_json.get("success"))
        self.assertTrue(second_json.get("cached"))
        self.assertTrue(second_json.get("local_cache_hit"))
        self.assertEqual(second_json.get("url"), "https://115.com/s/demo?password=abcd")
        bridge_request.assert_called_once()

    def test_symedia_relay_admin_can_revoke_issued_token(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            state_path = Path(tmpdir) / "symedia_relay_state.json"
            self._write_config(
                config_path,
                hdhive_symedia_bridge_enabled=True,
                hdhive_symedia_bridge_base_url="http://symedia:8095",
                hdhive_symedia_bridge_username="admin",
                hdhive_symedia_bridge_password="secret",
                hdhive_symedia_bridge_relay_server_enabled=True,
                hdhive_symedia_bridge_relay_public_base_url="https://owner.example",
            )

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "HDHIVE_SYMEDIA_BRIDGE_RELAY_STATE_FILE", str(state_path)):
                client = app_module.app.test_client()
                with client.session_transaction() as sess:
                    sess["logged_in"] = True

                create_resp = client.post(
                    "/api/hdhive/symedia-relay/tokens",
                    json={"label": "friend", "scope": "query resolve"},
                )
                self.assertEqual(create_resp.status_code, 200)
                created = create_resp.get_json()
                token = created.get("token")
                token_hash = created.get("client", {}).get("token_hash")
                self.assertTrue(token_hash)

                stats = app_module._get_hdhive_symedia_bridge_relay_stats()
                self.assertEqual(stats.get("client_count"), 1)
                self.assertEqual(stats.get("clients", [])[0].get("label"), "friend")

                revoke_resp = client.post(
                    "/api/hdhive/symedia-relay/tokens/revoke",
                    json={"token_hash": token_hash},
                )
                self.assertEqual(revoke_resp.status_code, 200)
                self.assertTrue(revoke_resp.get_json().get("success"))

                status_resp = client.get(
                    "/api/hdhive/symedia-relay/status",
                    headers={"Authorization": f"Bearer {token}"},
                )
                self.assertEqual(status_resp.status_code, 401)
                stats_after = app_module._get_hdhive_symedia_bridge_relay_stats()
                self.assertEqual(stats_after.get("client_count"), 0)
                self.assertEqual(stats_after.get("revoked_count"), 1)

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
        token_updater = Mock()

        with patch.object(app_module, "_wait_for_hdhive_open_api_slot"), \
             patch.object(app_module, "_requests_request", side_effect=[expired, refreshed, success]) as req_mock:
            result = app_module._hdhive_open_api_request(
                "GET",
                "https://hdhive.com/api/open/quota",
                "api-key",
                access_token="expired-access",
                refresh_token="old-refresh",
                token_updater=token_updater,
            )

        self.assertTrue(result.get("success"))
        self.assertEqual(req_mock.call_count, 3)
        self.assertEqual(req_mock.call_args_list[0].kwargs["headers"].get("Authorization"), "Bearer expired-access")
        self.assertEqual(req_mock.call_args_list[1].args[1], "https://hdhive.com/api/public/openapi/oauth/refresh")
        self.assertNotIn("Authorization", req_mock.call_args_list[1].kwargs["headers"])
        self.assertEqual(req_mock.call_args_list[2].kwargs["headers"].get("Authorization"), "Bearer fresh-access")
        token_updater.assert_called_once_with("fresh-access", "fresh-refresh")

    def test_open_api_relay_status_uses_configured_probe_cache(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            relay_state_path = Path(tmpdir) / "relay_state.json"
            relay_log_path = Path(tmpdir) / "relay_bridge.log"
            self._write_config(
                config_path,
                hdhive_open_api_key="app-secret",
                hdhive_open_api_relay_server_enabled=True,
                hdhive_open_api_relay_status_interval_minutes=60,
            )
            token = "htr_test_token"
            token_hash = app_module._hdhive_open_api_relay_token_hash(token)
            relay_state_path.write_text(json.dumps({
                "pending": {},
                "clients": [{
                    "token_hash": token_hash,
                    "label": "friend",
                    "access_token": "user-access",
                    "refresh_token": "user-refresh",
                    "scope": "query unlock",
                    "created_at": "2026-05-30 00:00:00",
                    "created_at_ts": 1,
                    "last_used_at": "",
                    "last_refresh_at": "",
                    "revoked": False,
                }],
                "updated_at": 1,
            }), encoding="utf-8")

            upstream = Mock()
            upstream.status_code = 200
            upstream.headers = {"Content-Type": "application/json"}
            upstream.text = '{"success": true}'
            upstream.json.return_value = {
                "success": True,
                "data": {
                    "id": 1,
                    "username": "demo",
                },
            }

            with app_module._HDHIVE_OPEN_API_RELAY_STATUS_CACHE_LOCK:
                app_module._HDHIVE_OPEN_API_RELAY_STATUS_CACHE.clear()

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "HDHIVE_OPEN_API_RELAY_STATE_FILE", str(relay_state_path)), \
                 patch.object(app_module, "HDHIVE_RELAY_BRIDGE_LOG_FILE", str(relay_log_path)), \
                 patch.object(app_module, "_wait_for_hdhive_open_api_slot"), \
                 patch.object(app_module, "_requests_request", return_value=upstream) as req_mock:
                client = app_module.app.test_client()
                first = client.get("/api/hdhive/relay/status", headers={"Authorization": f"Bearer {token}"})
                second = client.get("/api/hdhive/relay/status", headers={"Authorization": f"Bearer {token}"})

            self.assertEqual(first.status_code, 200)
            self.assertEqual(second.status_code, 200)
            self.assertEqual(req_mock.call_count, 1)
            self.assertTrue(second.get_json().get("cached"))
            self.assertEqual(second.get_json().get("relay", {}).get("status_interval_minutes"), 60)
            log_text = relay_log_path.read_text(encoding="utf-8")
            self.assertIn("[RELAY-BRIDGE] openapi status", log_text)
            self.assertIn("cached=1", log_text)
            self.assertIn("client=friend", log_text)

    def test_relay_bridge_log_rendering_is_structured_for_readability(self):
        lines = [
            "[2026-07-06 20:05:27] [INFO] [RELAY-BRIDGE] symedia resolve 分享解析 "
            "method=POST path=/api/hdhive/symedia-relay/discover/hdhive/share/resolve "
            "status=200 ok=1 duration_ms=4722 ip=113.89.1.2 client=me scope=query "
            "title=示例电影 share_url=https://115.com/s/demo?password=abcd unlock_points=0 "
            "slug=7fdcd86bO1f048c8a546a8dd6d261985 token=abc123",
            "[2026-07-06 15:23:37] [ERROR] [RELAY-BRIDGE] symedia resolve 分享解析失败 "
            "method=POST path=/api/hdhive/symedia-relay/plugin/hdhive/share/resolve "
            "status=502 ok=0 duration_ms=80108 ip=113.89.1.2 "
            "slug=7fdcd86bO1f048c8a546a8dd6d261985 err=upstream timeout",
        ]

        html = app_module._render_relay_bridge_log_output(lines)

        self.assertIn("relay-log-summary", html)
        self.assertIn("共 2 条", html)
        self.assertIn("错误 1", html)
        self.assertIn("Symedia · 解析", html)
        self.assertIn("200 / 成功", html)
        self.assertIn("502 / 失败", html)
        self.assertIn("4.7s", html)
        self.assertIn("80.1s", html)
        self.assertIn("<b>影片</b>示例电影", html)
        self.assertNotIn("<b>115</b>", html)
        self.assertNotIn("<a href=\"https://115.com/s/demo?password=abcd\"", html)
        self.assertIn("<b>share_url</b>https://115.com/s/demo?password=abcd", html)
        self.assertIn("<b>积分</b>0", html)
        self.assertNotIn("<b>影片</b>7fdcd86bO1f048c8a546a8dd6d261985", html)
        self.assertNotIn("relay-log-path", html)
        self.assertIn("relay-log-raw-line", html)
        self.assertNotIn("<pre", html)

    def test_relay_bridge_log_uses_cached_resource_title_for_resolve(self):
        slug = "ABCDEFGHIJKLMNOP"
        with app_module._RELAY_BRIDGE_RESOURCE_META_CACHE_LOCK:
            app_module._RELAY_BRIDGE_RESOURCE_META_CACHE.clear()

        app_module._relay_bridge_remember_resource_meta({
            "slug": slug,
            "title": "真实片名",
            "full_url": f"https://hdhive.com/resource/115/{slug}",
            "unlock_points": 12,
            "storage_type": "115",
        })

        fields = app_module._relay_bridge_unlock_log_fields(
            {"success": True, "data": {"share_url": "https://115.com/s/demo?password=abcd"}},
            body={"url": f"https://hdhive.com/resource/115/{slug}"},
            slug=slug,
        )

        self.assertEqual(fields.get("title"), "真实片名")
        self.assertEqual(fields.get("unlock_points"), 12)
        self.assertEqual(fields.get("share_url"), "https://115.com/s/demo?password=abcd")

    def test_relay_bridge_log_uses_cached_title_for_nested_share_link(self):
        share_url = "https://115cdn.com/s/swsllos3wye?password=32ff"
        with app_module._RELAY_BRIDGE_RESOURCE_META_CACHE_LOCK:
            app_module._RELAY_BRIDGE_RESOURCE_META_CACHE.clear()

        app_module._relay_bridge_remember_resource_meta({
            "title": "嵌套分享真实片名",
            "slug": "ABCDEFGHIJKLMNOP",
            "data": {
                "shareUrl": share_url,
            },
            "raw": {
                "unlock": {
                    "points": 0,
                },
            },
        })

        fields = app_module._relay_bridge_unlock_log_fields(
            {"success": True, "data": {"share_url": share_url}},
            body={"url": share_url},
        )

        self.assertEqual(fields.get("title"), "嵌套分享真实片名")
        self.assertEqual(fields.get("unlock_points"), 0)
        self.assertEqual(fields.get("share_url"), share_url)

    def test_relay_bridge_log_renders_cached_115_share_title_without_link_chip(self):
        share_url = "https://115cdn.com/s/swsllos3wye?password=32ff"
        app_module._relay_bridge_remember_115_share_title(share_url, "真实影片名")

        html = app_module._render_relay_bridge_log_output([
            "[2026-07-08 19:02:35] [INFO] [RELAY-BRIDGE] symedia resolve 分享解析 "
            "method=POST path=/api/hdhive/symedia-relay/discover/hdhive/share/resolve "
            f"status=200 ok=1 duration_ms=2 ip=113.89.17.114 client=一个光 scope=query share_url={share_url}"
        ])

        self.assertIn("<b>影片</b>真实影片名", html)
        self.assertIn(f"<b>share_url</b>{share_url}", html)
        self.assertNotIn("<b>115</b>", html)
        self.assertNotIn(f'<a href="{share_url}"', html)

    def test_relay_bridge_log_displays_compact_title_without_overview(self):
        share_url = "https://115cdn.com/s/swspanlong?password=32ff"
        noisy_title = (
            "[剧集] 盘龙(2026)S01E01-E13 4K WEB-DL DDP2.0 HiveWeb "
            "简介: 玉兰大陆，一个充满神奇生物与绚丽魔法的魔幻世界。"
            "分享: 白可乐 TMDB: 283805 大小: 76.54GB 字幕: 内嵌简中"
        )

        html = app_module._render_relay_bridge_log_output([
            "[2026-07-09 08:36:51] [INFO] [RELAY-BRIDGE] symedia resolve 分享解析 "
            "method=POST path=/api/hdhive/symedia-relay/discover/hdhive/share/resolve "
            f"status=200 ok=1 duration_ms=4400 ip=113.89.17.114 client=一个光 scope=query title={noisy_title} "
            f"share_url={share_url} unlock_points=0"
        ])

        self.assertIn("<b>影片</b>盘龙(2026)", html)
        self.assertIn(f"<b>share_url</b>{share_url}", html)
        self.assertNotIn("<b>115</b>", html)
        self.assertNotIn(f'<a href="{share_url}"', html)
        self.assertNotIn("<b>影片</b>[剧集]", html)
        self.assertNotIn("<b>影片</b>盘龙(2026)S01E01", html)
        self.assertNotIn(">盘龙(2026)S01E01", html)

    def test_relay_bridge_log_uses_matching_transfer_log_title_for_share_url(self):
        share_url = "https://115cdn.com/s/swsrecent?password=32ff"
        with tempfile.TemporaryDirectory() as tmpdir:
            transfer_log_path = Path(tmpdir) / "transfer_records.jsonl"
            with patch.object(app_module, "TRANSFER_LOG_FILE", str(transfer_log_path)):
                app_module._append_transfer_log_record(
                    status="success",
                    title="转存日志真实片名",
                    content="转存日志真实片名",
                    link="https://115.com/s/swsrecent?password=32ff",
                    source_label="Telegram Bot 115 转存",
                )
                html = app_module._render_relay_bridge_log_output([
                    "[2026-07-08 20:01:10] [INFO] [RELAY-BRIDGE] symedia resolve 分享解析 "
                    "method=POST path=/api/hdhive/symedia-relay/discover/hdhive/share/resolve "
                    f"status=200 ok=1 duration_ms=2 ip=113.89.17.114 client=一个光 scope=query title=鬼门 share_url={share_url} token=abc123",
                ])

        self.assertIn("<b>影片</b>转存日志真实片名", html)
        self.assertIn(f"<b>share_url</b>{share_url}", html)
        self.assertNotIn("<b>115</b>", html)
        self.assertNotIn(f'<a href="{share_url}"', html)
        self.assertNotIn("<b>影片</b>鬼门", html)

    def test_relay_bridge_log_does_not_use_generic_hdhive_title(self):
        share_url = "https://115cdn.com/s/swsgeneric?password=32ff"
        html = app_module._render_relay_bridge_log_output([
            "[2026-07-08 22:31:53] [INFO] [RELAY-BRIDGE] symedia resolve 分享解析 "
            "method=POST path=/api/hdhive/symedia-relay/discover/hdhive/share/resolve "
            f"status=200 ok=1 duration_ms=6600 ip=85.235.67.246 client=me scope=query share_url={share_url} title=HDHIVE unlock_points=6",
        ])

        self.assertIn(f"<b>share_url</b>{share_url}", html)
        self.assertNotIn("<b>115</b>", html)
        self.assertNotIn(f'<a href="{share_url}"', html)
        self.assertNotIn("<b>影片</b>HDHIVE", html)

    def test_relay_bridge_log_uses_raw_nested_transfer_log_link(self):
        share_url = "https://115cdn.com/s/swsl2rn3np4?password=qdO5"
        with tempfile.TemporaryDirectory() as tmpdir:
            transfer_log_path = Path(tmpdir) / "transfer_records.jsonl"
            transfer_log_path.write_text(
                json.dumps({
                    "status": "success",
                    "title": "剧集| 君君的太阳 (2013)**",
                    "content": "君君的太阳 (2013)",
                    "source_label": "Telegram Bot 影巢转存",
                    "extra": {
                        "symedia": {
                            "resolved": {
                                "share_url": "https://115.com/s/swsl2rn3np4?password=qdO5",
                            },
                        },
                    },
                }, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            with patch.object(app_module, "TRANSFER_LOG_FILE", str(transfer_log_path)):
                html = app_module._render_relay_bridge_log_output([
                    "[2026-07-08 21:44:47] [INFO] [RELAY-BRIDGE] symedia resolve 分享解析 "
                    "method=POST path=/api/hdhive/symedia-relay/discover/hdhive/share/resolve "
                    f"status=200 ok=1 duration_ms=10300 ip=85.235.67.246 client=me scope=query share_url={share_url} unlock_points=10",
                ])

        self.assertIn("<b>影片</b>剧集| 君君的太阳 (2013)**", html)
        self.assertIn(f"<b>share_url</b>{share_url}", html)
        self.assertNotIn("<b>115</b>", html)
        self.assertNotIn(f'<a href="{share_url}"', html)

    def test_relay_bridge_log_matches_transfer_raw_text_by_share_code(self):
        share_url = "https://115cdn.com/s/swslubw3za4?password=v138"
        with tempfile.TemporaryDirectory() as tmpdir:
            transfer_log_path = Path(tmpdir) / "transfer_records.jsonl"
            transfer_log_path.write_text(
                json.dumps({
                    "status": "success",
                    "title": "剧集| 完美婚姻的定式 (2023)**",
                    "content": "完美婚姻的定式 (2023) {tmdb-230524}",
                    "source_label": "Telegram Bot 影巢转存",
                    "message": (
                        "Symedia 桥接：解析成功；解锁积分: 6 "
                        "resolved=115cdn.com\\/s\\/swslubw3za4?password=v138"
                    ),
                }, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            with patch.object(app_module, "TRANSFER_LOG_FILE", str(transfer_log_path)):
                self.assertEqual(
                    app_module._relay_bridge_transfer_log_title_by_share_code_scan(share_url),
                    "剧集| 完美婚姻的定式 (2023)**",
                )
                html = app_module._render_relay_bridge_log_output([
                    "[2026-07-08 22:31:53] [INFO] [RELAY-BRIDGE] symedia resolve 分享解析 "
                    "method=POST path=/api/hdhive/symedia-relay/discover/hdhive/share/resolve "
                    f"status=200 ok=1 duration_ms=6600 ip=85.235.67.246 client=me scope=query share_url={share_url} unlock_points=6",
                ])

        self.assertIn("<b>影片</b>剧集| 完美婚姻的定式 (2023)**", html)
        self.assertIn(f"<b>share_url</b>{share_url}", html)
        self.assertNotIn("<b>115</b>", html)
        self.assertNotIn(f'<a href="{share_url}"', html)

    def test_relay_bridge_extracts_115_share_code_from_escaped_text(self):
        self.assertEqual(
            app_module._relay_bridge_115_share_codes_from_text(
                '{"link":"https:\\/\\/115cdn.com\\/s\\/swslubw3za4?password=v138"}'
            ),
            ["swslubw3za4"],
        )
        self.assertEqual(
            app_module._relay_bridge_115_share_codes_from_text(
                "resolved=115cdn.com\\/s\\/swsl2rn3np4?password=qdO5"
            ),
            ["swsl2rn3np4"],
        )

    def test_relay_bridge_transfer_log_share_code_title_index(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            transfer_log_path = Path(tmpdir) / "transfer_records.jsonl"
            transfer_log_path.write_text(
                json.dumps({
                    "status": "success",
                    "title": "剧集| 完美婚姻的定式 (2023)**",
                    "link": "https:\\/\\/115cdn.com\\/s\\/swslubw3za4?password=v138",
                    "source_label": "Telegram Bot 影巢转存",
                }, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            with patch.object(app_module, "TRANSFER_LOG_FILE", str(transfer_log_path)):
                index = app_module._relay_bridge_transfer_log_share_code_title_index()

        self.assertEqual(index.get("swslubw3za4"), "剧集| 完美婚姻的定式 (2023)**")

    def test_relay_bridge_log_uses_transfer_title_for_url_field(self):
        share_url = "https://115cdn.com/s/swslubw3za4?password=v138"
        with tempfile.TemporaryDirectory() as tmpdir:
            transfer_log_path = Path(tmpdir) / "transfer_records.jsonl"
            transfer_log_path.write_text(
                json.dumps({
                    "status": "success",
                    "title": "剧集| 完美婚姻的定式 (2023)**",
                    "link": "https://115cdn.com/s/swslubw3za4?password=v138",
                    "source_label": "Telegram Bot 影巢转存",
                }, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            with patch.object(app_module, "TRANSFER_LOG_FILE", str(transfer_log_path)):
                html = app_module._render_relay_bridge_log_output([
                    "[2026-07-08 22:31:53] [INFO] [RELAY-BRIDGE] symedia resolve 分享解析 "
                    "method=POST path=/api/hdhive/symedia-relay/discover/hdhive/share/resolve "
                    f"status=200 ok=1 duration_ms=6600 ip=85.235.67.246 client=me scope=query url={share_url}, unlock_points=6",
                ])

        self.assertIn("<b>影片</b>剧集| 完美婚姻的定式 (2023)**", html)
        self.assertIn(f"<b>share_url</b>{share_url}", html)
        self.assertNotIn("<b>115</b>", html)
        self.assertNotIn(f'<a href="{share_url}"', html)

    def test_relay_bridge_card_render_falls_back_to_transfer_log_title(self):
        share_url = "https://115cdn.com/s/swsl2rn3np4?password=qdO5"
        with tempfile.TemporaryDirectory() as tmpdir:
            transfer_log_path = Path(tmpdir) / "transfer_records.jsonl"
            transfer_log_path.write_text(
                json.dumps({
                    "status": "success",
                    "title": "剧集| 君君的太阳 (2013)**",
                    "link": "https://115cdn.com/s/swsl2rn3np4?password=qdO5",
                    "source_label": "Telegram Bot 影巢转存",
                }, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            item = app_module._parse_relay_bridge_log_line(
                "[2026-07-08 21:44:47] [INFO] [RELAY-BRIDGE] symedia resolve 分享解析 "
                "method=POST path=/api/hdhive/symedia-relay/discover/hdhive/share/resolve "
                f"status=200 ok=1 duration_ms=10300 ip=85.235.67.246 client=me scope=query share_url={share_url} unlock_points=10"
            )

            with patch.object(app_module, "TRANSFER_LOG_FILE", str(transfer_log_path)):
                html = app_module._render_relay_bridge_items_output([item])

        self.assertIn("<b>影片</b>剧集| 君君的太阳 (2013)**", html)
        self.assertIn(f"<b>share_url</b>{share_url}", html)
        self.assertNotIn("<b>115</b>", html)
        self.assertNotIn(f'<a href="{share_url}"', html)

    def test_relay_bridge_log_does_not_use_neighbor_search_title_for_share_url(self):
        share_url = "https://115cdn.com/s/swsrecent?password=32ff"
        with tempfile.TemporaryDirectory() as tmpdir:
            transfer_log_path = Path(tmpdir) / "transfer_records.jsonl"
            with patch.object(app_module, "TRANSFER_LOG_FILE", str(transfer_log_path)):
                html = app_module._render_relay_bridge_log_output([
                    "[2026-07-08 20:01:00] [INFO] [RELAY-BRIDGE] symedia search 资源搜索 "
                    "method=POST path=/api/hdhive/symedia-relay/discover/search_resources "
                    "status=200 ok=1 duration_ms=200 ip=113.89.17.114 client=一个光 scope=query "
                    "title=隔壁搜索片名 items=3 token=abc123",
                    "[2026-07-08 20:01:10] [INFO] [RELAY-BRIDGE] symedia resolve 分享解析 "
                    "method=POST path=/api/hdhive/symedia-relay/discover/hdhive/share/resolve "
                    f"status=200 ok=1 duration_ms=2 ip=113.89.17.114 client=一个光 scope=query share_url={share_url} token=abc123",
                ])

        self.assertIn(f"<b>share_url</b>{share_url}", html)
        self.assertNotIn("<b>115</b>", html)
        self.assertNotIn(f'<a href="{share_url}"', html)
        first_card = html.split("</article>", 1)[0]
        self.assertNotIn("<b>影片</b>隔壁搜索片名", first_card)

    def test_relay_bridge_title_cache_revision_changes_after_remember(self):
        before = app_module._relay_bridge_115_share_title_cache_rev()
        app_module._relay_bridge_remember_115_share_title(
            "https://115cdn.com/s/swsrev?password=32ff",
            "缓存修订片名",
        )

        self.assertGreater(app_module._relay_bridge_115_share_title_cache_rev(), before)

    def test_relay_bridge_log_fetches_115_share_title_for_bare_link(self):
        share_url = "https://115cdn.com/s/swsmovie?password=32ff"
        calls = []

        class FakeClient115:
            def __init__(self, cookie):
                self.cookie = cookie

            def inspect_share_link(self, link, list_limit=20, api_timeout_seconds=None):
                calls.append((link, list_limit, api_timeout_seconds, self.cookie))
                return {
                    "success": True,
                    "items": [
                        {"id": "file-1", "name": "真实电影.mkv"},
                    ],
                }

        parsed_items = app_module._relay_bridge_log_items_from_lines([
            "[2026-07-08 19:02:35] [INFO] [RELAY-BRIDGE] symedia resolve 分享解析 "
            "method=POST path=/api/hdhive/symedia-relay/discover/hdhive/share/resolve "
            f"status=200 ok=1 duration_ms=2 share_url={share_url}"
        ])

        with patch.object(app_module, "Client115", FakeClient115), \
             patch.object(app_module, "load_config", return_value={"115_cookie": "UID=1"}):
            app_module._relay_bridge_enrich_items_with_115_titles(parsed_items, max_fetches=1)

        self.assertEqual(parsed_items[0]["fields"].get("title"), "真实电影")
        self.assertEqual(calls[0][0], share_url)
        self.assertEqual(calls[0][3], "UID=1")

    def test_relay_bridge_resource_actions_keep_points_placeholder(self):
        html = app_module._render_relay_bridge_log_output([
            "[2026-07-07 00:56:27] [INFO] [RELAY-BRIDGE] symedia search 资源搜索 "
            "method=POST path=/api/hdhive/symedia-relay/discover/search_resources "
            "status=200 ok=1 duration_ms=3000 ip=113.89.17.213 client=me scope=query title=龙门"
        ])

        self.assertIn("<b>影片</b>龙门", html)
        self.assertIn("<b>积分</b>-", html)
        self.assertNotIn("<b>影片</b>https://", html)

    def test_relay_bridge_log_parser_handles_field_values_with_spaces(self):
        parsed = app_module._parse_relay_bridge_log_line(
            "[2026-07-06 17:33:34] [INFO] [RELAY-BRIDGE] symedia status 状态探活 "
            "method=GET path=/api/hdhive/symedia-relay/status status=200 ok=1 "
            "duration_ms=0 ip=85.235.67.246 client=me scope=query unlock ua=Mozilla/5.0 Test"
        )

        self.assertTrue(parsed.get("parsed"))
        self.assertEqual(parsed.get("relay_label"), "Symedia")
        self.assertEqual(parsed.get("action_label"), "状态探活")
        self.assertEqual(parsed.get("fields", {}).get("scope"), "query unlock")
        self.assertEqual(parsed.get("fields", {}).get("ua"), "Mozilla/5.0 Test")

    def test_open_api_business_request_requires_oauth_token(self):
        with patch.object(app_module, "_requests_request") as req_mock:
            result = app_module._hdhive_open_api_request(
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
        token_updater = Mock()

        with patch.object(app_module, "_wait_for_hdhive_open_api_slot"), \
             patch.object(app_module, "_requests_request", side_effect=[refreshed, success]) as req_mock:
            result = app_module._hdhive_open_api_request(
                "GET",
                "https://hdhive.com/api/open/resources/movie/550",
                "api-key",
                refresh_token="old-refresh",
                token_updater=token_updater,
            )

        self.assertTrue(result.get("success"))
        self.assertEqual(req_mock.call_count, 2)
        self.assertEqual(req_mock.call_args_list[0].args[1], "https://hdhive.com/api/public/openapi/oauth/refresh")
        self.assertNotIn("Authorization", req_mock.call_args_list[0].kwargs["headers"])
        self.assertEqual(req_mock.call_args_list[1].kwargs["headers"].get("Authorization"), "Bearer fresh-access")
        token_updater.assert_called_once_with("fresh-access", "fresh-refresh")

    def test_open_api_request_retries_named_rate_limit_code(self):
        too_many = Mock()
        too_many.status_code = 200
        too_many.headers = {"Content-Type": "application/json"}
        too_many.text = '{"success": false, "code": "USER_RATE_LIMIT_EXCEEDED"}'
        too_many.json.return_value = {
            "success": False,
            "code": "USER_RATE_LIMIT_EXCEEDED",
            "message": "user cooldown",
            "retry_after_seconds": 1,
        }
        success = Mock()
        success.status_code = 200
        success.headers = {"Content-Type": "application/json"}
        success.text = '{"success": true}'
        success.json.return_value = {"success": True, "data": {"ok": True}}

        with patch.object(app_module, "_wait_for_hdhive_open_api_slot"), \
             patch.object(app_module.time, "sleep") as sleep_mock, \
             patch.object(app_module, "_requests_request", side_effect=[too_many, success]) as req_mock:
            result = app_module._hdhive_open_api_request(
                "GET",
                "https://hdhive.com/api/open/resources/movie/550",
                "api-key",
                access_token="access-token",
            )

        self.assertTrue(result.get("success"))
        self.assertEqual(req_mock.call_count, 2)
        sleep_mock.assert_called_once_with(1)

    def test_open_api_failure_describes_oauth_and_scope_errors(self):
        oauth_reason = app_module._describe_hdhive_open_api_failure({
            "success": False,
            "code": "OPENAPI_USER_REQUIRED",
            "description": "业务接口缺少 OpenAPI 用户身份",
        })
        scope_reason = app_module._describe_hdhive_open_api_failure({
            "success": False,
            "code": "USER_SCOPE_NOT_ALLOWED",
            "description": "用户授权 scope 不足",
        })

        self.assertIn("用户 OAuth 授权 Token", oauth_reason)
        self.assertIn("scope 不足", scope_reason)
        self.assertTrue(app_module._hdhive_open_api_failure_is_transient({
            "success": False,
            "code": "APP_RATE_LIMIT_EXCEEDED",
            "retry_after_seconds": 60,
        }))

    def test_advanced_hdhive_site_search_runs_when_open_api_is_off(self):
        payload = {
            "request_id": "rid-advanced",
            "query": "测试影片 2026 电影",
            "title": "测试影片",
            "targets": [12345],
            "notify_targets": [12345],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电影",
            "year": "2026",
            "use_open_api": False,
            "resource_provider": "hdhive",
            "storage_mode": "115",
            "advanced_mode": True,
            "115_cookie": "UID=test;",
            "115_target_cid": "cid-1",
        }

        with patch.object(app_module, "_search_hdhive_resource_urls", return_value=(
            ["https://hdhive.com/resource/ABCDEFGHIJKLMNOP"],
            ["debug"],
            [],
            [],
        )) as search, \
             patch.object(app_module, "_set_self_service_result") as set_result, \
             patch.object(app_module, "_self_service_notify_interactive_ready") as notify_ready, \
             patch.object(app_module, "_hdhive_open_api_resources") as open_api_resources, \
             patch.object(app_module, "_hdhive_open_api_unlock") as open_api_unlock, \
             patch.object(app_module, "Client115", object()):
            app_module._run_self_service_request(payload)

        search.assert_called()
        open_api_resources.assert_not_called()
        open_api_unlock.assert_not_called()
        notify_ready.assert_called_once()
        self.assertEqual(set_result.call_args[0][1], "interactive")
        extras = set_result.call_args.kwargs.get("extras") or set_result.call_args[1].get("extras")
        resources = extras.get("resources") or []
        self.assertEqual(resources[0].get("slug"), "ABCDEFGHIJKLMNOP")
        self.assertEqual(resources[0].get("source_label"), "影巢")

    def test_all_provider_shows_hdhive_and_pansou_site_candidates_when_open_api_is_off(self):
        payload = {
            "request_id": "rid-all-hdhive-first",
            "query": "测试影片 2026 电影",
            "title": "测试影片",
            "targets": [12345],
            "notify_targets": [12345],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电影",
            "year": "2026",
            "use_open_api": False,
            "resource_provider": "all",
            "storage_mode": "115",
            "advanced_mode": True,
            "pansou_enabled": True,
            "pansou_base_url": "http://pansou:8888",
            "pansou_cloud_types": ["115"],
            "115_cookie": "UID=test;",
            "115_target_cid": "cid-1",
        }
        pansou_item = {
            "title": "PanSou 候选",
            "url": "https://115.com/s/pansou-demo?password=abcd",
            "provider": "pansou",
            "_source": "pansou",
            "storage_type": "115",
        }

        with patch.object(app_module, "_pansou_search_resources", return_value=([pansou_item], "")) as pansou_search, \
             patch.object(app_module, "_search_hdhive_resource_urls", return_value=(
                 ["https://hdhive.com/resource/ABCDEFGHIJKLMNOP"],
                 ["debug"],
                 [],
                 [],
             )) as hdhive_search, \
             patch.object(app_module, "_set_self_service_result") as set_result, \
             patch.object(app_module, "_self_service_notify_interactive_ready") as notify_ready, \
             patch.object(app_module, "_hdhive_open_api_resources") as open_api_resources, \
             patch.object(app_module, "_hdhive_open_api_unlock") as open_api_unlock, \
             patch.object(app_module, "Client115", object()):
            app_module._run_self_service_request(payload)

        pansou_search.assert_called_once()
        hdhive_search.assert_called()
        open_api_resources.assert_not_called()
        open_api_unlock.assert_not_called()
        notify_ready.assert_called_once()
        self.assertEqual(set_result.call_args[0][1], "interactive")
        detail = set_result.call_args[0][3]
        self.assertIn("来源: 影巢站点搜索", detail)
        extras = set_result.call_args.kwargs.get("extras") or set_result.call_args[1].get("extras")
        resources = extras.get("resources") or []
        self.assertEqual(resources[0].get("slug"), "ABCDEFGHIJKLMNOP")
        self.assertEqual([item.get("source_label") for item in resources], ["影巢", "PanSou"])
        self.assertEqual(resources[1].get("full_url"), "https://115.com/s/pansou-demo?password=abcd")

    def test_all_provider_shows_symedia_and_pansou_candidates_in_advanced_open_api_mode(self):
        payload = {
            "request_id": "rid-all-symedia-pansou",
            "query": "测试影片 2026 电影",
            "title": "测试影片",
            "targets": [12345],
            "notify_targets": [12345],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电影",
            "year": "2026",
            "tmdb_id": "movie:550",
            "use_open_api": True,
            "resource_provider": "all",
            "open_api_no_site_fallback": True,
            "storage_mode": "115",
            "advanced_mode": True,
            "pansou_enabled": True,
            "pansou_base_url": "http://pansou:8888",
            "pansou_cloud_types": ["115"],
            "hdhive_symedia_bridge_enabled": True,
            "hdhive_symedia_bridge_base_url": "http://symedia:8095",
            "hdhive_symedia_bridge_username": "admin",
            "hdhive_symedia_bridge_password": "secret",
            "hdhive_symedia_bridge_cloud_type": "channel_115",
            "hdhive_symedia_bridge_115_parent_id": "cid-1",
            "115_cookie": "UID=test;",
            "115_target_cid": "cid-1",
        }
        symedia_item = app_module._symedia_bridge_normalize_resource_item({
            "title": "测试影片 影巢候选",
            "slug": "ABCDEFGHIJKLMNOP",
            "pan_type": "115",
            "resource_url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
            "is_unlocked": True,
            "unlock_points": 0,
        })
        pansou_item = {
            "title": "PanSou 候选",
            "url": "https://115.com/s/pansou-demo?password=abcd",
            "provider": "pansou",
            "_source": "pansou",
            "storage_type": "115",
        }

        with patch.object(app_module, "_pansou_search_resources", return_value=([pansou_item], "")) as pansou_search, \
             patch.object(app_module, "_symedia_bridge_search_resources", return_value={"success": True, "data": [symedia_item]}) as symedia_search, \
             patch.object(app_module, "_hdhive_open_api_resources") as official_resources, \
             patch.object(app_module, "_set_self_service_result") as set_result, \
             patch.object(app_module, "_self_service_notify_interactive_ready") as notify_ready, \
             patch.object(app_module, "Client115", object()):
            app_module._run_self_service_request(payload)

        pansou_search.assert_called_once()
        symedia_search.assert_called_once()
        official_resources.assert_not_called()
        notify_ready.assert_called_once()
        self.assertEqual(set_result.call_args[0][1], "interactive")
        detail = set_result.call_args[0][3]
        self.assertIn("来源: Symedia 桥接搜索 + PanSou 搜索", detail)
        extras = set_result.call_args.kwargs.get("extras") or set_result.call_args[1].get("extras")
        resources = extras.get("resources") or []
        self.assertEqual([item.get("source_label") for item in resources], ["影巢", "PanSou"])
        self.assertEqual(resources[1].get("full_url"), "https://115.com/s/pansou-demo?password=abcd")

    def test_all_provider_falls_back_to_pansou_when_site_search_is_empty(self):
        payload = {
            "request_id": "rid-all-pansou-fallback",
            "query": "测试影片 2026 电影",
            "title": "测试影片",
            "targets": [12345],
            "notify_targets": [12345],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电影",
            "year": "2026",
            "use_open_api": False,
            "resource_provider": "all",
            "storage_mode": "115",
            "advanced_mode": True,
            "pansou_enabled": True,
            "pansou_base_url": "http://pansou:8888",
            "pansou_cloud_types": ["115"],
            "115_cookie": "UID=test;",
            "115_target_cid": "cid-1",
        }
        pansou_item = {
            "title": "PanSou 候选",
            "url": "https://115.com/s/pansou-demo?password=abcd",
            "provider": "pansou",
            "_source": "pansou",
            "storage_type": "115",
        }

        with patch.object(app_module, "_pansou_search_resources", return_value=([pansou_item], "")) as pansou_search, \
             patch.object(app_module, "_search_hdhive_resource_urls", return_value=([], ["debug"], [], [])) as hdhive_search, \
             patch.object(app_module, "_set_self_service_result") as set_result, \
             patch.object(app_module, "_self_service_notify_interactive_ready") as notify_ready, \
             patch.object(app_module, "_hdhive_open_api_resources") as open_api_resources, \
             patch.object(app_module, "_hdhive_open_api_unlock") as open_api_unlock, \
             patch.object(app_module, "Client115", object()):
            app_module._run_self_service_request(payload)

        pansou_search.assert_called_once()
        hdhive_search.assert_called()
        open_api_resources.assert_not_called()
        open_api_unlock.assert_not_called()
        notify_ready.assert_called_once()
        self.assertEqual(set_result.call_args[0][1], "interactive")
        detail = set_result.call_args[0][3]
        self.assertIn("来源: PanSou 搜索", detail)
        extras = set_result.call_args.kwargs.get("extras") or set_result.call_args[1].get("extras")
        resources = extras.get("resources") or []
        self.assertEqual(resources[0].get("source_label"), "PanSou")

    def test_manual_transfer_does_not_call_open_api_when_self_service_open_api_is_off(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(config_path, self_service_use_open_api=False)
            result = {
                "advanced_mode": True,
                "resources": [{"slug": "ABCDEFGHIJKLMNOP", "title": "候选资源"}],
                "interactive_meta": {
                    "title": "测试影片",
                    "storage_mode": "115",
                    "manual_transfer_supported": True,
                },
            }

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "_get_self_service_result_for_context", return_value=result), \
                 patch.object(app_module, "_get_self_service_result", return_value={}), \
                 patch.object(app_module, "_set_self_service_result") as set_result, \
                 patch.object(app_module, "_hdhive_open_api_unlock") as open_api_unlock:
                client = app_module.app.test_client()
                response = client.post("/self_service_transfer", json={
                    "rid": "rid-1",
                    "slug": "ABCDEFGHIJKLMNOP",
                })

            self.assertEqual(response.status_code, 200)
            payload = response.get_json()
            self.assertFalse(payload.get("success"))
            open_api_unlock.assert_not_called()
            detail = set_result.call_args[0][3]
            self.assertIn("OpenAPI", detail)

    def test_manual_transfer_rejects_hdhive_without_open_api_or_bridge(self):
        import telegram_monitor

        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(
                config_path,
                self_service_use_open_api=False,
            )
            result = {
                "advanced_mode": True,
                "resources": [{
                    "slug": "ABCDEFGHIJKLMNOP",
                    "title": "候选资源",
                    "provider": "hdhive",
                    "_source": "hdhive_site",
                    "hdhive_url": "https://hdhive.com/resource/ABCDEFGHIJKLMNOP",
                }],
                "interactive_meta": {
                    "title": "测试影片",
                    "storage_mode": "115",
                    "manual_transfer_supported": True,
                },
            }

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "_get_self_service_result_for_context", return_value=result), \
                 patch.object(app_module, "_get_self_service_result", return_value={}), \
                 patch.object(app_module, "_set_self_service_result") as set_result, \
                 patch.object(app_module, "_self_service_notify_result") as notify_result, \
                 patch.object(app_module, "_try_115_share_transfer", return_value=(True, "transfer_ok")) as transfer, \
                 patch.object(app_module, "_hdhive_open_api_unlock") as open_api_unlock, \
                 patch.object(telegram_monitor, "load_config", return_value={}), \
                 patch.object(
                     telegram_monitor,
                     "_resolve_hdhive_115_url_with_note_sync",
                     return_value=("https://115.com/s/demo?password=abcd", "旧解析路径成功"),
                 ) as legacy_resolver:
                client = app_module.app.test_client()
                response = client.post("/self_service_transfer", json={
                    "rid": "rid-1",
                    "slug": "ABCDEFGHIJKLMNOP",
                })

            self.assertEqual(response.status_code, 200)
            payload = response.get_json()
            self.assertFalse(payload.get("success"))
            open_api_unlock.assert_not_called()
            legacy_resolver.assert_not_called()
            transfer.assert_not_called()
            self.assertIn("OpenAPI", set_result.call_args[0][3])
            notify_result.assert_not_called()

    def test_manual_transfer_uses_symedia_candidate_without_legacy_resolver(self):
        import telegram_monitor

        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(
                config_path,
                self_service_use_open_api=False,
                hdhive_symedia_bridge_enabled=True,
                hdhive_symedia_bridge_base_url="http://symedia:8095",
                hdhive_symedia_bridge_username="admin",
                hdhive_symedia_bridge_password="secret",
                hdhive_symedia_bridge_cloud_type="channel_115",
                hdhive_symedia_bridge_transfer_mode="local_115",
            )
            result = {
                "advanced_mode": True,
                "resources": [{
                    "slug": "ABCDEFGHIJKLMNOP",
                    "title": "候选资源",
                    "provider": "symedia",
                    "_source": "symedia_hdhive",
                    "full_url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
                    "hdhive_url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
                }],
                "interactive_meta": {
                    "title": "测试影片",
                    "storage_mode": "115",
                    "manual_transfer_supported": True,
                },
            }

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "_get_self_service_result_for_context", return_value=result), \
                 patch.object(app_module, "_get_self_service_result", return_value={}), \
                 patch.object(app_module, "_set_self_service_result") as set_result, \
                 patch.object(app_module, "_self_service_notify_result") as notify_result, \
                 patch.object(app_module, "_try_115_share_transfer", return_value=(True, "transfer_ok")) as transfer, \
                 patch.object(app_module, "_hdhive_open_api_unlock") as open_api_unlock, \
                 patch.object(telegram_monitor, "load_config", return_value={}), \
                 patch.object(
                     telegram_monitor,
                     "_resolve_hdhive_115_url_with_note_sync",
                     return_value=("https://115.com/s/demo?password=abcd", "旧解析路径成功"),
                 ) as legacy_resolver:
                client = app_module.app.test_client()
                response = client.post("/self_service_transfer", json={
                    "rid": "rid-1",
                    "slug": "ABCDEFGHIJKLMNOP",
                })

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload.get("success"))
        open_api_unlock.assert_not_called()
        legacy_resolver.assert_not_called()
        transfer.assert_called_once()
        self.assertEqual(transfer.call_args.args[0], "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP")
        self.assertIn("转存成功", set_result.call_args[0][3])
        notify_result.assert_called_once()

    def test_manual_transfer_uses_existing_symedia_candidate_without_subscription_resolver(self):
        import telegram_monitor

        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(
                config_path,
                self_service_use_open_api=True,
                hdhive_open_api_key="",
                hdhive_open_api_relay_enabled=False,
                hdhive_open_api_relay_base_url="",
                hdhive_open_api_relay_token="",
                hdhive_symedia_bridge_enabled=True,
                hdhive_symedia_bridge_base_url="http://symedia:8095",
                hdhive_symedia_bridge_username="admin",
                hdhive_symedia_bridge_password="secret",
                hdhive_symedia_bridge_cloud_type="channel_115",
                hdhive_symedia_bridge_transfer_mode="local_115",
            )
            result = {
                "advanced_mode": True,
                "resources": [{
                    "slug": "ABCDEFGHIJKLMNOP",
                    "title": "候选资源",
                    "provider": "symedia",
                    "_source": "symedia_hdhive",
                    "full_url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
                    "hdhive_url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
                }],
                "interactive_meta": {
                    "title": "测试影片",
                    "storage_mode": "115",
                    "manual_transfer_supported": True,
                },
            }

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "_get_self_service_result_for_context", return_value=result), \
                 patch.object(app_module, "_get_self_service_result", return_value={}), \
                 patch.object(app_module, "_set_self_service_result") as set_result, \
                 patch.object(app_module, "_self_service_notify_result") as notify_result, \
                 patch.object(app_module, "_try_115_share_transfer", return_value=(True, "transfer_ok")) as transfer, \
                 patch.object(app_module, "_hdhive_open_api_relay_unlock") as relay_unlock, \
                 patch.object(app_module, "_hdhive_open_api_unlock") as direct_unlock, \
                 patch.object(app_module, "_symedia_bridge_resolve_115_share_response") as symedia_resolve, \
                 patch.object(telegram_monitor, "load_config", return_value={}), \
                 patch.object(
                     telegram_monitor,
                     "_resolve_hdhive_115_url_with_note_sync",
                     return_value=("https://115.com/s/demo?password=abcd", "订阅解析成功"),
                 ) as subscription_resolver:
                client = app_module.app.test_client()
                response = client.post("/self_service_transfer", json={
                    "rid": "rid-1",
                    "slug": "ABCDEFGHIJKLMNOP",
                })

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json().get("success"))
        relay_unlock.assert_not_called()
        direct_unlock.assert_not_called()
        symedia_resolve.assert_not_called()
        subscription_resolver.assert_not_called()
        transfer.assert_called_once()
        self.assertEqual(transfer.call_args.args[0], "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP")
        self.assertIn("转存成功", set_result.call_args[0][3])
        notify_result.assert_called_once()

    def test_manual_transfer_falls_back_to_open_api_relay_after_symedia_miss(self):
        import telegram_monitor

        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(
                config_path,
                self_service_use_open_api=True,
                hdhive_open_api_key="",
                hdhive_open_api_relay_enabled=True,
                hdhive_open_api_relay_base_url="https://relay.example",
                hdhive_open_api_relay_token="htr-token",
                hdhive_symedia_bridge_enabled=True,
                hdhive_symedia_bridge_base_url="http://symedia:8095",
                hdhive_symedia_bridge_username="admin",
                hdhive_symedia_bridge_password="secret",
                hdhive_symedia_bridge_cloud_type="channel_115",
                hdhive_symedia_bridge_transfer_mode="local_115",
            )
            result = {
                "advanced_mode": True,
                "resources": [{
                    "slug": "ABCDEFGHIJKLMNOP",
                    "title": "候选资源",
                    "provider": "symedia",
                    "_source": "symedia_hdhive",
                    "full_url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
                    "hdhive_url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
                }],
                "interactive_meta": {
                    "title": "测试影片",
                    "storage_mode": "115",
                    "manual_transfer_supported": True,
                },
            }

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "_get_self_service_result_for_context", return_value=result), \
                 patch.object(app_module, "_get_self_service_result", return_value={}), \
                 patch.object(app_module, "_set_self_service_result") as set_result, \
                 patch.object(app_module, "_self_service_notify_result") as notify_result, \
                 patch.object(app_module, "_try_115_share_transfer", side_effect=[
                     (False, "symedia_share_resolve_unavailable:Symedia 未提供 115 分享链接解析接口"),
                     (True, "transfer_ok"),
                 ]) as transfer, \
                 patch.object(app_module, "_hdhive_open_api_relay_unlock", return_value={"success": True, "data": {
                     "slug": "ABCDEFGHIJKLMNOP",
                     "url": "https://115.com/s/demo?password=abcd",
                 }}) as relay_unlock, \
                 patch.object(app_module, "_get_hdhive_cached_unlocked_url", return_value=""), \
                 patch.object(app_module, "_hdhive_open_api_unlock") as direct_unlock, \
                 patch.object(telegram_monitor, "load_config", return_value={}), \
                 patch.object(
                     telegram_monitor,
                     "_resolve_hdhive_115_url_with_note_sync",
                     return_value=("", "旧解析路径失败"),
                 ) as legacy_resolver:
                client = app_module.app.test_client()
                response = client.post("/self_service_transfer", json={
                    "rid": "rid-1",
                    "slug": "ABCDEFGHIJKLMNOP",
                })

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload.get("success"))
        relay_unlock.assert_called_once_with("https://relay.example", "htr-token", "ABCDEFGHIJKLMNOP", allow_uncapped=True)
        direct_unlock.assert_not_called()
        legacy_resolver.assert_not_called()
        self.assertEqual(transfer.call_count, 2)
        self.assertEqual(transfer.call_args_list[0].args[0], "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP")
        self.assertEqual(transfer.call_args_list[1].args[0], "https://115.com/s/demo?password=abcd")
        self.assertIn("转存成功", set_result.call_args[0][3])
        notify_result.assert_called_once()

    def test_manual_transfer_falls_back_to_official_open_api_after_symedia_miss(self):
        import telegram_monitor

        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(
                config_path,
                self_service_use_open_api=True,
                hdhive_open_api_key="api-key",
                hdhive_open_api_access_token="access-token",
                hdhive_open_api_refresh_token="refresh-token",
                hdhive_open_api_relay_enabled=False,
                hdhive_open_api_relay_base_url="",
                hdhive_open_api_relay_token="",
                hdhive_symedia_bridge_enabled=True,
                hdhive_symedia_bridge_base_url="http://symedia:8095",
                hdhive_symedia_bridge_username="admin",
                hdhive_symedia_bridge_password="secret",
                hdhive_symedia_bridge_cloud_type="channel_115",
                hdhive_symedia_bridge_transfer_mode="local_115",
            )
            result = {
                "advanced_mode": True,
                "resources": [{
                    "slug": "ABCDEFGHIJKLMNOP",
                    "title": "候选资源",
                    "provider": "symedia",
                    "_source": "symedia_hdhive",
                    "full_url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
                    "hdhive_url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
                }],
                "interactive_meta": {
                    "title": "测试影片",
                    "storage_mode": "115",
                    "manual_transfer_supported": True,
                },
            }

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "_get_self_service_result_for_context", return_value=result), \
                 patch.object(app_module, "_get_self_service_result", return_value={}), \
                 patch.object(app_module, "_set_self_service_result") as set_result, \
                 patch.object(app_module, "_self_service_notify_result") as notify_result, \
                 patch.object(app_module, "_try_115_share_transfer", side_effect=[
                     (False, "symedia_share_resolve_unavailable:Symedia 未提供 115 分享链接解析接口"),
                     (True, "transfer_ok"),
                 ]) as transfer, \
                 patch.object(app_module, "_hdhive_open_api_unlock", return_value={"success": True, "data": {
                     "slug": "ABCDEFGHIJKLMNOP",
                     "url": "https://115.com/s/demo?password=abcd",
                 }}) as direct_unlock, \
                 patch.object(app_module, "_get_hdhive_cached_unlocked_url", return_value=""), \
                 patch.object(app_module, "_hdhive_open_api_relay_unlock") as relay_unlock, \
                 patch.object(app_module, "_symedia_bridge_resolve_115_share_response") as symedia_resolve, \
                 patch.object(telegram_monitor, "load_config", return_value={}), \
                 patch.object(
                     telegram_monitor,
                     "_resolve_hdhive_115_url_with_note_sync",
                     return_value=("", "旧解析路径失败"),
                 ) as legacy_resolver:
                client = app_module.app.test_client()
                response = client.post("/self_service_transfer", json={
                    "rid": "rid-1",
                    "slug": "ABCDEFGHIJKLMNOP",
                })

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json().get("success"))
        direct_unlock.assert_called_once_with(
            "https://hdhive.com",
            "api-key",
            "ABCDEFGHIJKLMNOP",
            local_rate_limit_per_minute=3,
            access_token="access-token",
            refresh_token="refresh-token",
        )
        relay_unlock.assert_not_called()
        symedia_resolve.assert_not_called()
        legacy_resolver.assert_not_called()
        self.assertEqual(transfer.call_count, 2)
        self.assertEqual(transfer.call_args_list[0].args[0], "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP")
        self.assertEqual(transfer.call_args_list[1].args[0], "https://115.com/s/demo?password=abcd")
        self.assertIn("转存成功", set_result.call_args[0][3])
        notify_result.assert_called_once()

    def test_manual_transfer_falls_back_to_official_open_api_even_when_self_service_open_api_switch_is_off(self):
        import telegram_monitor

        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(
                config_path,
                self_service_use_open_api=False,
                hdhive_open_api_key="api-key",
                hdhive_open_api_access_token="access-token",
                hdhive_open_api_refresh_token="refresh-token",
                hdhive_open_api_relay_enabled=False,
                hdhive_open_api_relay_base_url="",
                hdhive_open_api_relay_token="",
                hdhive_symedia_bridge_enabled=True,
                hdhive_symedia_bridge_base_url="http://symedia:8095",
                hdhive_symedia_bridge_username="admin",
                hdhive_symedia_bridge_password="secret",
                hdhive_symedia_bridge_cloud_type="channel_115",
                hdhive_symedia_bridge_transfer_mode="local_115",
            )
            result = {
                "advanced_mode": True,
                "resources": [{
                    "slug": "ABCDEFGHIJKLMNOP",
                    "title": "候选资源",
                    "provider": "symedia",
                    "_source": "symedia_hdhive",
                    "full_url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
                    "hdhive_url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
                }],
                "interactive_meta": {
                    "title": "测试影片",
                    "storage_mode": "115",
                    "manual_transfer_supported": True,
                },
            }

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "_get_self_service_result_for_context", return_value=result), \
                 patch.object(app_module, "_get_self_service_result", return_value={}), \
                 patch.object(app_module, "_set_self_service_result") as set_result, \
                 patch.object(app_module, "_self_service_notify_result") as notify_result, \
                 patch.object(app_module, "_try_115_share_transfer", side_effect=[
                     (False, "symedia_share_resolve_unavailable:Symedia 未提供 115 分享链接解析接口"),
                     (True, "transfer_ok"),
                 ]) as transfer, \
                 patch.object(app_module, "_hdhive_open_api_unlock", return_value={"success": True, "data": {
                     "slug": "ABCDEFGHIJKLMNOP",
                     "url": "https://115.com/s/demo?password=abcd",
                 }}) as direct_unlock, \
                 patch.object(app_module, "_get_hdhive_cached_unlocked_url", return_value=""), \
                 patch.object(app_module, "_hdhive_open_api_relay_unlock") as relay_unlock, \
                 patch.object(app_module, "_symedia_bridge_resolve_115_share_response") as symedia_resolve, \
                 patch.object(telegram_monitor, "load_config", return_value={}), \
                 patch.object(
                     telegram_monitor,
                     "_resolve_hdhive_115_url_with_note_sync",
                     return_value=("", "旧解析路径失败"),
                 ) as legacy_resolver:
                client = app_module.app.test_client()
                response = client.post("/self_service_transfer", json={
                    "rid": "rid-1",
                    "slug": "ABCDEFGHIJKLMNOP",
                })

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json().get("success"))
        direct_unlock.assert_called_once_with(
            "https://hdhive.com",
            "api-key",
            "ABCDEFGHIJKLMNOP",
            local_rate_limit_per_minute=3,
            access_token="access-token",
            refresh_token="refresh-token",
        )
        relay_unlock.assert_not_called()
        symedia_resolve.assert_not_called()
        legacy_resolver.assert_not_called()
        self.assertEqual(transfer.call_count, 2)
        self.assertEqual(transfer.call_args_list[0].args[0], "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP")
        self.assertEqual(transfer.call_args_list[1].args[0], "https://115.com/s/demo?password=abcd")
        self.assertIn("转存成功", set_result.call_args[0][3])
        notify_result.assert_called_once()

    def test_manual_transfer_falls_back_to_symedia_relay_resolve_after_share_miss(self):
        import telegram_monitor

        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(
                config_path,
                self_service_use_open_api=True,
                hdhive_open_api_key="",
                hdhive_open_api_relay_enabled=False,
                hdhive_open_api_relay_base_url="",
                hdhive_open_api_relay_token="",
                hdhive_symedia_bridge_enabled=False,
                hdhive_symedia_bridge_relay_enabled=True,
                hdhive_symedia_bridge_relay_base_url="https://owner.example",
                hdhive_symedia_bridge_relay_token="hsr-token",
                hdhive_symedia_bridge_cloud_type="channel_115",
                hdhive_symedia_bridge_transfer_mode="local_115",
            )
            result = {
                "advanced_mode": True,
                "resources": [{
                    "slug": "ABCDEFGHIJKLMNOP",
                    "title": "候选资源",
                    "provider": "symedia",
                    "_source": "symedia_hdhive",
                    "full_url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
                    "hdhive_url": "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP",
                }],
                "interactive_meta": {
                    "title": "测试影片",
                    "storage_mode": "115",
                    "manual_transfer_supported": True,
                },
            }

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "_get_self_service_result_for_context", return_value=result), \
                 patch.object(app_module, "_get_self_service_result", return_value={}), \
                 patch.object(app_module, "_set_self_service_result") as set_result, \
                 patch.object(app_module, "_self_service_notify_result") as notify_result, \
                 patch.object(app_module, "_try_115_share_transfer", side_effect=[
                     (False, "symedia_share_resolve_unavailable:Symedia 未提供 115 分享链接解析接口"),
                     (True, "transfer_ok"),
                 ]) as transfer, \
                 patch.object(
                     app_module,
                     "_symedia_bridge_resolve_115_share_url",
                     return_value=(True, "https://115.com/s/demo?password=abcd"),
                 ) as symedia_resolve, \
                 patch.object(app_module, "_get_hdhive_cached_unlocked_url", return_value=""), \
                 patch.object(app_module, "_hdhive_open_api_relay_unlock") as relay_unlock, \
                 patch.object(app_module, "_hdhive_open_api_unlock") as direct_unlock, \
                 patch.object(telegram_monitor, "load_config", return_value={}), \
                 patch.object(
                     telegram_monitor,
                     "_resolve_hdhive_115_url_with_note_sync",
                     return_value=("", "旧解析路径失败"),
                 ) as legacy_resolver:
                client = app_module.app.test_client()
                response = client.post("/self_service_transfer", json={
                    "rid": "rid-1",
                    "slug": "ABCDEFGHIJKLMNOP",
                })

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json().get("success"))
        relay_unlock.assert_not_called()
        direct_unlock.assert_not_called()
        legacy_resolver.assert_not_called()
        symedia_resolve.assert_called_once()
        self.assertEqual(symedia_resolve.call_args.args[0], "https://hdhive.com/resource/115/ABCDEFGHIJKLMNOP")
        self.assertEqual(transfer.call_count, 2)
        self.assertEqual(transfer.call_args_list[1].args[0], "https://115.com/s/demo?password=abcd")
        self.assertIn("转存成功", set_result.call_args[0][3])
        notify_result.assert_called_once()

    def test_manual_transfer_derives_slug_from_hdhive_full_url_after_symedia_resolver_miss(self):
        import telegram_monitor

        hdhive_url = "https://hdhive.com/resource/115/6d6ff5994fb2402b9eab4be99ee737dc"
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            self._write_config(
                config_path,
                self_service_use_open_api=False,
                hdhive_symedia_bridge_enabled=True,
                hdhive_symedia_bridge_base_url="http://symedia:8095",
                hdhive_symedia_bridge_username="admin",
                hdhive_symedia_bridge_password="secret",
                hdhive_symedia_bridge_cloud_type="channel_115",
                hdhive_symedia_bridge_transfer_mode="local_115",
            )
            result = {
                "advanced_mode": True,
                "resources": [{
                    "title": "人间中毒",
                    "provider": "symedia",
                    "_source": "symedia_hdhive",
                    "full_url": hdhive_url,
                    "hdhive_url": hdhive_url,
                }],
                "interactive_meta": {
                    "title": "人间中毒",
                    "storage_mode": "115",
                    "manual_transfer_supported": True,
                },
            }

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "_get_self_service_result_for_context", return_value=result), \
                 patch.object(app_module, "_get_self_service_result", return_value={}), \
                 patch.object(app_module, "_set_self_service_result") as set_result, \
                 patch.object(app_module, "_self_service_notify_result"), \
                 patch.object(app_module, "_try_115_share_transfer", return_value=(True, "transfer_ok")) as transfer, \
                 patch.object(app_module, "_hdhive_open_api_unlock") as open_api_unlock, \
                 patch.object(telegram_monitor, "load_config", return_value={}), \
                 patch.object(
                     telegram_monitor,
                     "_resolve_hdhive_115_url_with_note_sync",
                     return_value=("https://115.com/s/demo?password=abcd", "旧解析路径成功"),
                 ) as legacy_resolver:
                client = app_module.app.test_client()
                response = client.post("/self_service_transfer", json={
                    "rid": "rid-1",
                    "full_url": hdhive_url,
                })

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json().get("success"))
        open_api_unlock.assert_not_called()
        legacy_resolver.assert_not_called()
        transfer.assert_called_once()
        self.assertEqual(transfer.call_args.args[0], hdhive_url)
        extras = set_result.call_args.kwargs.get("extras") or set_result.call_args[1].get("extras")
        resources = extras.get("resources") or []
        self.assertEqual(resources[0].get("last_action_status"), "success")
        self.assertEqual(resources[0].get("full_url"), hdhive_url)

    def test_self_service_request_uses_relay_instead_of_direct_open_api(self):
        payload = {
            "request_id": "rid-relay",
            "query": "测试影片 2026 电影",
            "title": "测试影片",
            "targets": [12345],
            "notify_targets": [12345],
            "max_results": 5,
            "base_url": "https://hdhive.com",
            "type": "电影",
            "year": "2026",
            "use_open_api": True,
            "resource_provider": "hdhive",
            "tmdb_id": "550",
            "open_api_no_site_fallback": True,
            "hdhive_open_api_key": "",
            "hdhive_open_api_relay_enabled": True,
            "hdhive_open_api_relay_base_url": "https://relay.example",
            "hdhive_open_api_relay_token": "htr-token",
            "storage_mode": "115",
            "115_cookie": "UID=test;",
            "115_target_cid": "cid-1",
        }
        resource_item = {
            "slug": "ABCDEFGHIJKLMNOP",
            "title": "测试影片",
            "unlock_points": 0,
            "is_official": True,
            "storage_type": "115",
        }

        with patch.object(app_module, "_self_service_open_api_search_cache_get", return_value=None), \
             patch.object(app_module, "_self_service_open_api_search_cache_set"), \
             patch.object(app_module, "_hdhive_open_api_relay_resources", return_value={"success": True, "data": [resource_item]}) as relay_resources, \
             patch.object(app_module, "_hdhive_open_api_relay_unlock", return_value={"success": True, "data": {
                 "slug": "ABCDEFGHIJKLMNOP",
                 "title": "测试影片",
                 "url": "https://115.com/s/demo?password=abcd",
             }}) as relay_unlock, \
             patch.object(app_module, "_hdhive_open_api_resources") as direct_resources, \
             patch.object(app_module, "_hdhive_open_api_unlock") as direct_unlock, \
             patch.object(app_module, "_get_hdhive_cached_unlocked_url", return_value=""), \
             patch.object(app_module, "_try_115_share_transfer", return_value=(True, "transfer_ok")), \
             patch.object(app_module, "_set_self_service_result") as set_result, \
             patch.object(app_module, "_self_service_notify_result"):
            app_module._run_self_service_request(payload)

        relay_resources.assert_called_once()
        relay_unlock.assert_called_once_with("https://relay.example", "htr-token", "ABCDEFGHIJKLMNOP", allow_uncapped=True)
        direct_resources.assert_not_called()
        direct_unlock.assert_not_called()
        self.assertEqual(set_result.call_args[0][1], "success")
        self.assertIn("Open API 中转搜索", set_result.call_args[0][3])


if __name__ == "__main__":
    unittest.main()
