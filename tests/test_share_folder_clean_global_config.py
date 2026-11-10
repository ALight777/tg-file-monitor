# -*- coding: utf-8 -*-
"""全局「转存目录名清洗」开关的 Web 保存测试。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app.app as app_module


def _base_config():
    return {
        "telegram": {"api_id": 1, "api_hash": "hash", "session_name": "telegram_monitor"},
        "channels_to_forward": [],
        "restricted_channels": [],
        "file_monitoring_tasks": [],
        "bot": {"token": ""},
    }


class ShareFolderCleanGlobalConfigTestCase(unittest.TestCase):
    def _post_update_115(self, config_path, extra_data):
        with patch.object(app_module, "CONFIG_FILE", str(config_path)), patch.object(
            app_module, "get_file_monitor_status", return_value="未启动"
        ):
            client = app_module.app.test_client()
            with client.session_transaction() as sess:
                sess["logged_in"] = True
            data = {
                "action": "update_115",
                "cookie_115": "",
                "target_115_cid": "100",
            }
            data.update(extra_data)
            return client.post("/file_config", data=data)

    def test_update_115_saves_share_folder_clean_flags(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            config_path.write_text(json.dumps(_base_config()), encoding="utf-8")
            response = self._post_update_115(
                config_path,
                {
                    "share_folder_clean_present": "1",
                    "share_folder_clean_enabled": "on",
                    # append_year 未勾选
                },
            )
            self.assertEqual(response.status_code, 302)
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            clean = saved.get("share_folder_clean") or {}
            self.assertTrue(clean.get("enabled"))
            self.assertFalse(clean.get("append_year"))

    def test_update_115_without_marker_preserves_existing_flags(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            cfg = _base_config()
            cfg["share_folder_clean"] = {"enabled": False, "append_year": False}
            config_path.write_text(json.dumps(cfg), encoding="utf-8")
            response = self._post_update_115(config_path, {})
            self.assertEqual(response.status_code, 302)
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            clean = saved.get("share_folder_clean") or {}
            self.assertFalse(clean.get("enabled"))
            self.assertFalse(clean.get("append_year"))

    def test_update_115_can_disable_globally(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            cfg = _base_config()
            cfg["share_folder_clean"] = {"enabled": True, "append_year": True}
            config_path.write_text(json.dumps(cfg), encoding="utf-8")
            response = self._post_update_115(
                config_path,
                {"share_folder_clean_present": "1"},  # 两个开关都未勾选
            )
            self.assertEqual(response.status_code, 302)
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            clean = saved.get("share_folder_clean") or {}
            self.assertFalse(clean.get("enabled"))
            self.assertFalse(clean.get("append_year"))


if __name__ == "__main__":
    unittest.main()
