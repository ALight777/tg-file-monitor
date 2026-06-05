import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app.app as app_module


class FileConfig115CleanupTestCase(unittest.TestCase):
    def test_has_file_monitor_tasks_accepts_cleanup_only_mode(self):
        self.assertTrue(
            app_module._has_file_monitor_tasks(
                {
                    "file_monitoring_tasks": [],
                    "115_auto_cleanup_enabled": True,
                    "115_auto_cleanup_cid": "123456",
                }
            )
        )
        self.assertTrue(
            app_module._has_file_monitor_tasks(
                {
                    "file_monitoring_tasks": [],
                    "115_auto_cleanup_enabled": True,
                    "115_target_cid": "654321",
                }
            )
        )
        self.assertFalse(
            app_module._has_file_monitor_tasks(
                {
                    "file_monitoring_tasks": [],
                    "115_auto_cleanup_enabled": True,
                    "115_auto_cleanup_cid": "",
                    "115_target_cid": "",
                }
            )
        )

    def test_file_config_update_115_saves_cleanup_settings(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            config_path.write_text(
                json.dumps(
                    {
                        "telegram": {"api_id": 1, "api_hash": "hash", "session_name": "telegram_monitor"},
                        "channels_to_forward": [],
                        "restricted_channels": [],
                        "file_monitoring_tasks": [],
                        "bot": {"token": ""},
                    }
                ),
                encoding="utf-8",
            )

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), patch.object(
                app_module, "get_file_monitor_status", return_value="未启动"
            ):
                client = app_module.app.test_client()
                with client.session_transaction() as sess:
                    sess["logged_in"] = True

                response = client.post(
                    "/file_config",
                    data={
                        "action": "update_115",
                        "cookie_115": "UID=1;SEID=abc",
                        "target_115_cid": "100",
                        "auto_cleanup_115_enabled": "on",
                        "auto_cleanup_115_cid": "U_1_200",
                        "auto_cleanup_115_interval_minutes": "60",
                        "auto_cleanup_115_include_dirs": "on",
                    },
                )

            self.assertEqual(response.status_code, 302)
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved.get("115_cookie"), "UID=1;SEID=abc")
            self.assertEqual(saved.get("web_115_cookie"), "UID=1;SEID=abc")
            self.assertEqual(saved.get("115_target_cid"), "100")
            self.assertTrue(saved.get("115_auto_cleanup_enabled"))
            self.assertEqual(saved.get("115_auto_cleanup_cid"), "200")
            self.assertEqual(saved.get("115_auto_cleanup_interval_minutes"), 60)
            self.assertTrue(saved.get("115_auto_cleanup_include_dirs"))

    def test_extension_config_update_115_saves_cleanup_settings(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            config_path.write_text(
                json.dumps(
                    {
                        "telegram": {"api_id": 1, "api_hash": "hash", "session_name": "telegram_monitor"},
                        "channels_to_forward": [],
                        "restricted_channels": [],
                        "file_monitoring_tasks": [],
                        "bot": {"token": ""},
                    }
                ),
                encoding="utf-8",
            )

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), patch.object(
                app_module, "get_file_monitor_status", return_value="未启动"
            ):
                client = app_module.app.test_client()
                with client.session_transaction() as sess:
                    sess["logged_in"] = True

                response = client.post(
                    "/extension_config",
                    data={
                        "action": "update_115",
                        "cookie_115": "UID=2;SEID=def",
                        "target_115_cid": "101",
                        "auto_cleanup_115_enabled": "on",
                        "auto_cleanup_115_cid": "U_1_201",
                        "auto_cleanup_115_interval_minutes": "30",
                    },
                )

            self.assertEqual(response.status_code, 302)
            self.assertIn("#section-storage", response.headers.get("Location", ""))
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved.get("115_cookie"), "UID=2;SEID=def")
            self.assertEqual(saved.get("web_115_cookie"), "UID=2;SEID=def")
            self.assertEqual(saved.get("115_target_cid"), "101")
            self.assertTrue(saved.get("115_auto_cleanup_enabled"))
            self.assertEqual(saved.get("115_auto_cleanup_cid"), "201")
            self.assertEqual(saved.get("115_auto_cleanup_interval_minutes"), 30)
            self.assertFalse(saved.get("115_auto_cleanup_include_dirs"))


if __name__ == "__main__":
    unittest.main()
