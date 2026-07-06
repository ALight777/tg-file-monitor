import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import app.app as app_module


class HDHiveLegacyCookieRemovalTestCase(unittest.TestCase):
    LEGACY_KEYS = tuple(
        f"hdhive_{suffix}"
        for suffix in (
            "cookie",
            "auth",
            "cookie_monitor",
            "checkin",
            "auto_unlock_points_threshold",
        )
    ) + ("self_service_" + "cookie_check_mode",)

    def test_removed_runtime_helpers_are_not_exported(self):
        removed = (
            "_test_hdhive_" + "cookie",
            "_merge_hdhive_" + "cookie_header",
            "_hdhive_do_" + "checkin",
            "_hdhive_do_" + "checkin_via_server_action",
            "_run_hdhive_" + "checkin",
            "_append_hdhive_" + "checkin_log",
            "_hdhive_" + "cookie_query_unlock_points",
        )
        for name in removed:
            self.assertFalse(hasattr(app_module, name), name)

    def test_save_config_drops_legacy_fields(self):
        config = {
            "hdhive_base_url": "https://hdhive.com",
            "hdhive_open_api_key": "secret",
            "self_service_enabled": True,
            **{key: "legacy" for key in self.LEGACY_KEYS},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            with patch.object(app_module, "CONFIG_FILE", str(config_path)):
                app_module.save_config(config)
            saved = json.loads(config_path.read_text(encoding="utf-8"))

        for key in self.LEGACY_KEYS:
            self.assertNotIn(key, saved)
        self.assertEqual(saved["hdhive_base_url"], "https://hdhive.com")
        self.assertEqual(saved["hdhive_open_api_key"], "secret")

    def test_extension_config_does_not_expose_legacy_fields(self):
        template_path = Path(__file__).resolve().parents[1] / "app" / "templates" / "extension_config.html"
        html = template_path.read_text(encoding="utf-8")

        for key in self.LEGACY_KEYS:
            self.assertNotIn(key, html)
        self.assertNotIn("Hdhive Cookie", html)
        self.assertNotIn("Hdhive 签到", html)


if __name__ == "__main__":
    unittest.main()
