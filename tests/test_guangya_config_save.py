import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app.app as app_module


class GuangyaConfigSaveTestCase(unittest.TestCase):
    def test_manage_config_saves_guangya_settings(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            config_path.write_text(json.dumps({
                "telegram": {"api_id": 1, "api_hash": "hash", "session_name": "telegram_monitor"},
                "channels_to_forward": [],
                "restricted_channels": [],
                "file_monitoring_tasks": [],
                "bot": {"token": ""},
            }), encoding="utf-8")

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "get_monitor_status", return_value="未启动"), \
                 patch.object(app_module, "get_bot_monitor_status", return_value="未启动"):
                client = app_module.app.test_client()
                with client.session_transaction() as sess:
                    sess["logged_in"] = True

                response = client.post("/config", data={
                    "action": "update_guangya",
                    "guangya_access_token": "access-token",
                    "guangya_refresh_token": "refresh-token",
                    "guangya_target_cid": "cid-1",
                    "guangya_target_path": "影视/电视剧",
                })

            self.assertEqual(response.status_code, 302)
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved.get("guangya_access_token"), "access-token")
            self.assertEqual(saved.get("guangya_refresh_token"), "refresh-token")
            self.assertEqual(saved.get("guangya_target_cid"), "cid-1")
            self.assertEqual(saved.get("guangya_target_path"), "影视/电视剧")


if __name__ == "__main__":
    unittest.main()

