import unittest
from contextlib import nullcontext
from urllib.error import HTTPError
from unittest.mock import MagicMock, patch

from app import api_115 as api115
from app.api_115 import Client115


def _http_405():
    return HTTPError("https://api.115.com/files", 405, "Method Not Allowed", None, None)


class FsFiles405CooldownTests(unittest.TestCase):
    def setUp(self):
        self.client = Client115(cookie=None)  # 不初始化真实 p115client
        self.client.p115_client = MagicMock()
        self.no_lock = patch.object(api115, "_P115SerializedOperation", return_value=nullcontext())

    def test_405_exception_marks_cooldown_then_shortcircuits(self):
        with self.no_lock, patch.object(self.client, "_call_p115_metadata", side_effect=_http_405()):
            r1 = self.client.list_folder_items("0")
        self.assertFalse(r1["success"])
        self.assertEqual(r1["error"], "FS_FILES_EXCEPTION")
        self.assertTrue(self.client.fs_files_cooling_down())

        # 冷却期内不再真正发起 fs_files 调用
        with self.no_lock, patch.object(self.client, "_call_p115_metadata") as call_mock:
            r2 = self.client.list_folder_items("0")
        call_mock.assert_not_called()
        self.assertEqual(r2["error"], "FS_FILES_RATE_LIMITED_COOLDOWN")

    def test_405_response_body_marks_cooldown(self):
        resp = {"state": False, "error": "HTTP Error 405: Method Not Allowed"}
        with self.no_lock, patch.object(self.client, "_call_p115_metadata", return_value=resp):
            r = self.client.list_folder_items("0")
        self.assertFalse(r["success"])
        self.assertTrue(self.client.fs_files_cooling_down())

    def test_non_405_failure_does_not_mark_cooldown(self):
        with self.no_lock, patch.object(self.client, "_call_p115_metadata", return_value={"state": False, "error": "boom"}):
            r = self.client.list_folder_items("0")
        self.assertFalse(r["success"])
        self.assertFalse(self.client.fs_files_cooling_down())

    def test_success_does_not_mark_cooldown(self):
        with self.no_lock, patch.object(self.client, "_call_p115_metadata", return_value={"state": True, "data": {"count": 0}}):
            r = self.client.list_folder_items("0")
        self.assertTrue(r["success"])
        self.assertFalse(self.client.fs_files_cooling_down())


if __name__ == "__main__":
    unittest.main()
