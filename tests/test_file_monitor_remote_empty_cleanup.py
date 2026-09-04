import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

import file_monitor
import app.app as app_module


class FakeClient:
    def __init__(self, children):
        self.children = children
        self.deleted = []

    def list_folder_items(self, cid, offset=0, limit=1150):
        items = self.children.get(str(cid), [])
        return {"success": True, "items": items[offset:offset + limit]}

    def delete_items(self, ids):
        self.deleted.extend(ids)
        return {"success": True}


class RemoteEmptyCleanupTestCase(unittest.TestCase):
    def test_deletes_only_topmost_trees_without_pending_files(self):
        client = FakeClient({
            "root": [
                {"id": "empty", "name": "empty", "is_dir": True},
                {"id": "keep", "name": "keep", "is_dir": True},
            ],
            "empty": [{"id": "nested", "name": "nested", "is_dir": True}],
            "nested": [{"id": "txt", "name": "note.txt", "size": 10, "is_dir": False}],
            "keep": [{"id": "video", "name": "movie.mkv", "size": 200, "is_dir": False}],
        })
        result = file_monitor.cleanup_empty_remote_dirs_for_task(
            client, "root", {"extension_whitelist": ["mkv"], "sync_min_file_size_bytes": 100}
        )
        self.assertTrue(result["success"])
        self.assertEqual(client.deleted, ["empty"])
        self.assertNotIn("root", client.deleted)
        self.assertNotIn("keep", client.deleted)

    def test_blacklist_and_incomplete_names_follow_task_rules(self):
        client = FakeClient({
            "root": [{"id": "dir", "name": "dir", "is_dir": True}],
            "dir": [
                {"id": "tmp", "name": "movie.tmp", "size": 999, "is_dir": False},
                {"id": "txt", "name": "note.txt", "size": 999, "is_dir": False},
            ],
        })
        result = file_monitor.cleanup_empty_remote_dirs_for_task(
            client, "root", {"extension_whitelist": ["txt"], "extension_filter_mode": "blacklist"}
        )
        self.assertTrue(result["success"])
        self.assertEqual(client.deleted, ["dir"])

    def test_rejects_root_cid(self):
        result = file_monitor.cleanup_empty_remote_dirs_for_task(FakeClient({}), "0", {})
        self.assertFalse(result["success"])

    def test_route_uses_selected_task_source_account(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "config.json"
            task = {"source_dir": "/source", "source_cid": "U_1_123", "source_115_account": "secondary"}
            path.write_text(json.dumps({
                "telegram": {"api_id": 1, "api_hash": "hash", "session_name": "telegram_monitor"},
                "channels_to_forward": [], "restricted_channels": [], "bot": {"token": ""},
                "file_monitoring_tasks": [task], "115_cookie": "primary", "115_secondary_cookie": "secondary"
            }), encoding="utf-8")
            with patch.object(app_module, "CONFIG_FILE", str(path)), \
                    patch.object(app_module, "Client115") as client_class, \
                    patch.object(file_monitor, "cleanup_empty_remote_dirs_for_task", return_value={"success": True, "message": "done"}) as cleanup:
                client = app_module.app.test_client()
                with client.session_transaction() as session:
                    session["logged_in"] = True
                response = client.post("/file_config", data={
                    "action": "cleanup_task_empty_dirs", "source_dir": "/source"
                })
            self.assertEqual(response.status_code, 302)
            client_class.assert_called_once_with(cookie="secondary")
            cleanup.assert_called_once_with(client_class.return_value, "123", task)


if __name__ == "__main__":
    unittest.main()
