import os
import unittest
import time
from unittest.mock import patch

import app.app as app_module


class VersionUpdateCheckTestCase(unittest.TestCase):
    def _future_patch_version(self):
        current = app_module._extract_version_candidate(app_module.VERSION) or "0.0.0"
        parts = current.split(".")
        major = int(parts[0]) if len(parts) > 0 and parts[0].isdigit() else 0
        minor = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        patch_text = parts[2] if len(parts) > 2 else "0"
        patch_num = int("".join(ch for ch in patch_text if ch.isdigit()) or "0")
        return f"{major}.{minor}.{patch_num + 1}"

    def setUp(self):
        with app_module._VERSION_CHECK_LOCK:
            app_module._VERSION_CHECK_CACHE["expires_at"] = 0.0
            app_module._VERSION_CHECK_CACHE["payload"] = None

    def tearDown(self):
        with app_module._VERSION_CHECK_LOCK:
            app_module._VERSION_CHECK_CACHE["expires_at"] = 0.0
            app_module._VERSION_CHECK_CACHE["payload"] = None

    def test_version_payload_detects_newer_release(self):
        payload = app_module._build_version_check_payload(
            {
                "latest_version": "v0.6.91",
                "source": "unit",
                "detail_url": "https://example.test/releases",
            },
            current_version="0.6.90",
        )

        self.assertTrue(payload["success"])
        self.assertTrue(payload["update_available"])
        self.assertEqual(payload["current_version"], "0.6.90")
        self.assertEqual(payload["latest_version"], "0.6.91")
        self.assertIn("发现新版本", payload["message"])

    def test_current_release_notes_match_application_version(self):
        release = app_module.CURRENT_RELEASE_NOTES

        self.assertEqual(release["version"], app_module.VERSION)
        self.assertGreaterEqual(len(release["changes"]), 2)
        self.assertIn(f"/v{app_module.VERSION}", release["url"])
        self.assertEqual(app_module.RELEASE_HISTORY[0], release)
        self.assertGreaterEqual(len(app_module.RELEASE_HISTORY), 50)
        current_parts = tuple(int(part) for part in app_module.RELEASE_HISTORY[0]["version"].split("."))
        previous_parts = tuple(int(part) for part in app_module.RELEASE_HISTORY[1]["version"].split("."))
        self.assertGreater(current_parts, previous_parts)

    def test_homepage_has_release_notes_dialog(self):
        body, _filename, _uptodate = app_module.app.jinja_env.loader.get_source(
            app_module.app.jinja_env,
            "index.html",
        )

        self.assertIn('data-bs-target="#releaseNotesModal"', body)
        self.assertIn('id="releaseNotesModal"', body)
        self.assertIn("release_history", body)
        self.assertIn("release.changes", body)
        self.assertIn('id="releaseNotesToggle"', body)
        self.assertIn("release-notes-extra", body)
        index_css_path = os.path.join(os.path.dirname(app_module.__file__), "static", "pages", "index.css")
        with open(index_css_path, "r", encoding="utf-8") as f:
            index_css = f.read()
        self.assertIn(".release-notes-item > span", index_css)
        self.assertIn("color: var(--mp-ink, #334155) !important", index_css)
        self.assertIn("release-notes-link small", body)

    def test_version_check_api_returns_update_status(self):
        client = app_module.app.test_client()
        with client.session_transaction() as sess:
            sess["logged_in"] = True

        latest_version = self._future_patch_version()
        with patch.object(app_module, "load_config", return_value={}), \
             patch.object(app_module, "_fetch_latest_version_info", return_value={
                 "latest_version": latest_version,
                 "source": "docker",
                 "detail_url": "https://hub.docker.com/r/y1nf0x/tg-file-monitor/tags",
             }):
            response = client.get("/api/version/check?force=1")

        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertTrue(data["success"])
        self.assertTrue(data["update_available"])
        self.assertEqual(data["current_version"], app_module.VERSION)
        self.assertEqual(data["latest_version"], latest_version)
        self.assertEqual(data["source"], "docker")

    def test_version_check_force_bypasses_cached_payload(self):
        client = app_module.app.test_client()
        with client.session_transaction() as sess:
            sess["logged_in"] = True

        cached_payload = app_module._build_version_check_payload(
            {"latest_version": app_module.VERSION, "source": "cached"},
            current_version=app_module.VERSION,
        )
        with app_module._VERSION_CHECK_LOCK:
            app_module._VERSION_CHECK_CACHE["payload"] = cached_payload
            app_module._VERSION_CHECK_CACHE["expires_at"] = time.time() + 3600

        latest_version = self._future_patch_version()
        with patch.object(app_module, "load_config", return_value={}), \
             patch.object(app_module, "_fetch_latest_version_info", return_value={
                 "latest_version": latest_version,
                 "source": "docker",
             }) as fetch_latest:
            cached_response = client.get("/api/version/check")
            forced_response = client.get("/api/version/check?force=1")

        self.assertEqual(cached_response.status_code, 200)
        self.assertFalse(cached_response.get_json()["update_available"])
        self.assertEqual(forced_response.status_code, 200)
        forced_data = forced_response.get_json()
        self.assertTrue(forced_data["update_available"])
        self.assertEqual(forced_data["latest_version"], latest_version)
        fetch_latest.assert_called_once()


if __name__ == "__main__":
    unittest.main()
