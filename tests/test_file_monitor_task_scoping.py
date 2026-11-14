import os
import tempfile
import unittest
from unittest.mock import patch

import app.app as app_module
from app.app import app
import file_monitor


class TestPopFileStatesForPath(unittest.TestCase):
    def test_pops_all_task_scopes_for_path_only(self):
        states = {
            (("src", "destA", "copy"), "/src/a.mkv"): {"completed": True},
            (("src", "destB", "move"), "/src/a.mkv"): {"completed": True},
            (("src", "destA", "copy"), "/src/b.mkv"): {"completed": True},
        }
        file_monitor._pop_file_states_for_path(states, "/src/a.mkv")
        self.assertEqual(list(states.keys()), [(("src", "destA", "copy"), "/src/b.mkv")])


class TestDuplicateTaskPolicy(unittest.TestCase):
    """Same source may sync to multiple destinations; only a fully identical
    task (source + destination + action) is rejected."""

    def setUp(self):
        self.client = app.test_client()
        with self.client.session_transaction() as sess:
            sess["logged_in"] = True
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.source = os.path.join(self.tmp.name, "src")
        os.makedirs(self.source, exist_ok=True)
        self.dest_a = os.path.join(self.tmp.name, "destA")
        self.dest_b = os.path.join(self.tmp.name, "destB")
        self.config = {"file_monitoring_tasks": [], "web_password": ""}
        # manage_file_config reloads config from disk; patch load_config used
        # inside the route via app_module.
        self.load_patch = patch.object(app_module, "load_config", return_value=self.config)
        self.save_patch = patch.object(app_module, "save_config", side_effect=self._capture_save)
        self.load_patch.start()
        self.save_patch.start()
        self.addCleanup(self.load_patch.stop)
        self.addCleanup(self.save_patch.stop)

    def _capture_save(self, cfg):
        # The route mutates and saves the same dict load_config returned; only
        # copy when it is a different object, otherwise clear() would wipe it.
        if cfg is not self.config:
            self.config.clear()
            self.config.update(cfg)

    def _flashes(self):
        with self.client.session_transaction() as sess:
            return [message for _category, message in sess.get("_flashes", [])]

    def _post_task(self, destination):
        return self.client.post("/file_config", data={
            "action": "add",
            "source_dir": self.source,
            "destination_dir": destination,
            "action_type": "copy",
            "stable_time": "10",
            "dir_stable_time": "30",
            "handle_duplicate": "rename",
            "mid_copy_check_interval": "30",
            "mid_copy_chunk_size_mb": "8",
        }, follow_redirects=False)

    def test_same_source_different_destination_allowed(self):
        response = self._post_task(self.dest_a)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.config.get("file_monitoring_tasks", [])), 1)
        response = self._post_task(self.dest_b)
        self.assertEqual(response.status_code, 302)
        self.assertIn("添加成功", " ".join(self._flashes()))
        tasks = self.config.get("file_monitoring_tasks", [])
        self.assertEqual(len(tasks), 2)
        self.assertEqual(tasks[0]["source_dir"], tasks[1]["source_dir"])
        self.assertNotEqual(tasks[0]["destination_dir"], tasks[1]["destination_dir"])

    def test_fully_identical_task_rejected(self):
        response = self._post_task(self.dest_a)
        self.assertEqual(response.status_code, 302)
        self.assertIn("添加成功", " ".join(self._flashes()))
        self.assertEqual(len(self.config.get("file_monitoring_tasks", [])), 1)
        response = self._post_task(self.dest_a)
        self.assertEqual(response.status_code, 302)
        self.assertIn("完全相同", " ".join(self._flashes()))
        self.assertEqual(len(self.config.get("file_monitoring_tasks", [])), 1)


if __name__ == "__main__":
    unittest.main()
