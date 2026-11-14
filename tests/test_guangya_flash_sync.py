import hashlib
import os
import tempfile
import unittest
from unittest.mock import patch

import file_monitor
from app.api_guangya import GuangyaAuthError, calculate_gcid


class _FakeGuangyaClient:
    def __init__(self, result=None, exc=None):
        self.result = result or {"success": True, "data": {"fileId": "f1"}}
        self.exc = exc
        self.calls = []
        self.folders = []

    def ensure_folder_path(self, folder_path, parent_id=""):
        self.folders.append(folder_path)
        return "folder-1", ""

    def flash_import_file(self, **kwargs):
        self.calls.append(kwargs)
        if self.exc:
            raise self.exc
        return dict(self.result)


class TestCalculateGcid(unittest.TestCase):
    def test_small_file_matches_block_sha1_definition(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.bin")
            data = os.urandom(100_000)
            with open(path, "wb") as fh:
                fh.write(data)
            expected = hashlib.sha1(hashlib.sha1(data).digest()).hexdigest().upper()
            self.assertEqual(calculate_gcid(path), expected)

    def test_multi_chunk_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "b.bin")
            data = os.urandom(262144 * 2 + 17)
            with open(path, "wb") as fh:
                fh.write(data)
            h1 = hashlib.sha1(data[:262144]).digest()
            h2 = hashlib.sha1(data[262144:524288]).digest()
            h3 = hashlib.sha1(data[524288:]).digest()
            expected = hashlib.sha1(h1 + h2 + h3).hexdigest().upper()
            self.assertEqual(calculate_gcid(path), expected)

    def test_deterministic_and_content_sensitive(self):
        with tempfile.TemporaryDirectory() as tmp:
            p1 = os.path.join(tmp, "c1")
            p2 = os.path.join(tmp, "c2")
            with open(p1, "wb") as fh:
                fh.write(b"hello guangya")
            with open(p2, "wb") as fh:
                fh.write(b"hello guangyb")
            self.assertEqual(calculate_gcid(p1), calculate_gcid(p1))
            self.assertNotEqual(calculate_gcid(p1), calculate_gcid(p2))


class TestMountRootMatching(unittest.TestCase):
    def test_roots_from_config_list_and_string(self):
        roots = file_monitor._guangya_flash_mount_roots_from_config(
            {"cloudfs_guangya_mount_roots": ["/CloudNAS/guangya/", " /mnt/gy2 ,"]}
        )
        self.assertIn("/CloudNAS/guangya", roots)
        self.assertIn("/mnt/gy2", roots)
        roots2 = file_monitor._guangya_flash_mount_roots_from_config(
            {"cloudfs_guangya_mount_roots": "/CloudNAS/gy\n/mnt/gy3"}
        )
        self.assertEqual(len(roots2), 2)

    def test_longest_prefix_match(self):
        roots = ["/CloudNAS/guangya", "/CloudNAS/guangya/sub"]
        self.assertEqual(
            file_monitor._guangya_flash_mount_root_for("/CloudNAS/guangya/sub/dir", roots),
            "/CloudNAS/guangya/sub",
        )
        self.assertEqual(
            file_monitor._guangya_flash_mount_root_for("/CloudNAS/other/dir", roots),
            "",
        )


class TestGuangyaFlashSync(unittest.TestCase):
    def setUp(self):
        file_monitor._GUANGYA_FLASH_CLIENT = None
        file_monitor._GUANGYA_FLASH_CLIENT_KEY = None
        file_monitor._GUANGYA_FLASH_AUTH_DISABLED = False
        file_monitor._GUANGYA_FLASH_FOLDER_CACHE.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.mount = os.path.join(self.tmp.name, "CloudNAS", "guangya")
        os.makedirs(os.path.join(self.mount, "movies"), exist_ok=True)
        self.src = os.path.join(self.tmp.name, "src.mkv")
        with open(self.src, "wb") as fh:
            fh.write(b"fake video bytes")
        self.config = {
            "guangya_flash_sync_enabled": True,
            "cloudfs_guangya_mount_roots": [self.mount],
            "guangya_access_token": "tok",
        }

    def _run(self, client, target_name="dst.mkv", action="move", delete_after=False):
        target = os.path.join(self.mount, "movies", target_name)
        with patch.object(file_monitor, "load_config", return_value=self.config), \
             patch.object(file_monitor, "_guangya_flash_client_from_config", return_value=(client, "")):
            return file_monitor._try_guangya_flash_sync(
                self.src, target, action, delete_source_after_transfer=delete_after
            )

    def test_disabled_config_returns_false(self):
        self.config["guangya_flash_sync_enabled"] = False
        client = _FakeGuangyaClient()
        self.assertFalse(self._run_flash(client))
        self.assertEqual(client.calls, [])
        self.assertTrue(os.path.exists(self.src))

    def _run_flash(self, client, **kwargs):
        return self._run(client, **kwargs)

    def test_no_mount_match_returns_false(self):
        client = _FakeGuangyaClient()
        target = os.path.join(self.tmp.name, "elsewhere", "dst.mkv")
        with patch.object(file_monitor, "load_config", return_value=self.config), \
             patch.object(file_monitor, "_guangya_flash_client_from_config", return_value=(client, "")):
            self.assertFalse(file_monitor._try_guangya_flash_sync(self.src, target, "move"))
        self.assertEqual(client.calls, [])

    def test_hit_move_uploads_and_deletes_source(self):
        client = _FakeGuangyaClient()
        self.assertTrue(self._run(client, action="move"))
        self.assertFalse(os.path.exists(self.src))
        self.assertEqual(len(client.calls), 1)
        call = client.calls[0]
        self.assertEqual(call["file_name"], "dst.mkv")
        self.assertEqual(call["size"], len(b"fake video bytes"))
        self.assertEqual(call["parent_id"], "folder-1")
        self.assertTrue(call["gcid"])
        self.assertEqual(client.folders, ["movies"])

    def test_hit_copy_keeps_source(self):
        client = _FakeGuangyaClient()
        self.assertTrue(self._run(client, action="copy"))
        self.assertTrue(os.path.exists(self.src))

    def test_hit_copy_and_delete_removes_source(self):
        client = _FakeGuangyaClient()
        self.assertTrue(self._run(client, action="copy_and_delete"))
        self.assertFalse(os.path.exists(self.src))

    def test_hit_copy_with_delete_after_removes_source(self):
        client = _FakeGuangyaClient()
        self.assertTrue(self._run(client, action="copy", delete_after=True))
        self.assertFalse(os.path.exists(self.src))

    def test_not_found_falls_back_and_keeps_source(self):
        client = _FakeGuangyaClient(result={"success": False, "not_found": True, "message": "miss"})
        self.assertFalse(self._run(client, action="move"))
        self.assertTrue(os.path.exists(self.src))

    def test_failure_falls_back_and_keeps_source(self):
        client = _FakeGuangyaClient(result={"success": False, "message": "boom"})
        self.assertFalse(self._run(client, action="move"))
        self.assertTrue(os.path.exists(self.src))

    def test_auth_error_disables_feature(self):
        client = _FakeGuangyaClient(exc=GuangyaAuthError("expired"))
        self.assertFalse(self._run(client, action="move"))
        self.assertTrue(file_monitor._GUANGYA_FLASH_AUTH_DISABLED)
        client2 = _FakeGuangyaClient()
        self.assertFalse(self._run(client2, action="move"))
        self.assertEqual(client2.calls, [])
        self.assertTrue(os.path.exists(self.src))


if __name__ == "__main__":
    unittest.main()
