import json
import time
import unittest
from unittest.mock import Mock, patch

import app.app as app_module
from app.api_guangya import ClientGuangya


class GuangyaFlashImportTestCase(unittest.TestCase):
    def test_web_parser_accepts_comma_separated_objects_without_array_brackets(self):
        payload = app_module._parse_guangya_flash_json_text(
            '{"path":"A.mkv","size":"100","gcid":"g1"},\n'
            '{"path":"B.mkv","size":"200","gcid":"g2"}'
        )
        self.assertEqual(len(payload), 2)
        self.assertEqual(payload[1]["path"], "B.mkv")

    def test_flash_import_file_creates_task_and_checks_gcid(self):
        client = ClientGuangya(access_token="token")
        responses = [
            {"code": 0, "data": {"taskId": "task-1"}},
            {"code": 0, "data": {"canFlashUpload": True, "taskId": "task-2"}},
            {"code": 0, "data": {"fileId": "file-1", "fileName": "东游记.mkv"}},
        ]
        with patch.object(client, "_post", side_effect=responses) as post_mock:
            result = client.flash_import_file(
                parent_id="dir-1",
                file_name="东游记.mkv",
                size=2477729178,
                gcid="d7217225dd7e5d354a0a6256493cbb6a57f0578e",
            )

        self.assertTrue(result.get("success"))
        self.assertEqual(post_mock.call_args_list[0].args[0], "/userres/v1/get_res_center_token")
        self.assertEqual(post_mock.call_args_list[0].args[1]["res"]["fileSize"], 2477729178)
        self.assertEqual(post_mock.call_args_list[1].args[0], "/userres/v1/check_can_flash_upload")
        self.assertEqual(post_mock.call_args_list[1].args[1], {
            "taskId": "task-1",
            "gcid": "d7217225dd7e5d354a0a6256493cbb6a57f0578e",
        })

    def test_import_flash_json_builds_parent_path_and_counts_results(self):
        client = ClientGuangya(access_token="token")
        entries = [
            {"path": "剧集/东游记/Season 1/E01.mkv", "size": "100", "gcid": "gcid-1"},
            {"path": "剧集/东游记/Season 1/E02.mkv", "size": "200", "gcid": "gcid-2"},
        ]
        with patch.object(client, "ensure_folder_path", return_value=("season-dir", "")) as ensure_dir, \
             patch.object(client, "flash_import_file", side_effect=[
                 {"success": True, "message": "ok"},
                 {"success": False, "not_found": True, "message": "miss"},
             ]) as import_file:
            result = client.import_flash_json(entries, target_cid="root-dir")

        self.assertEqual(result.get("total"), 2)
        self.assertEqual(result.get("imported"), 1)
        self.assertEqual(result.get("not_found"), 1)
        self.assertEqual(result.get("failed"), 0)
        ensure_dir.assert_called_once_with("剧集/东游记/Season 1", parent_id="root-dir")
        self.assertEqual(import_file.call_count, 2)
        self.assertEqual(import_file.call_args_list[0].kwargs["file_name"], "E01.mkv")

    def test_import_flash_json_drops_library_prefix_before_tmdb_media_folder(self):
        client = ClientGuangya(access_token="token")
        entries = [{
            "path": "剧集/国产剧集/2022/罚罪 (2022) {tmdb-208919}/Season 1/罚罪.S01E01.mp4",
            "size": "100",
            "gcid": "gcid-1",
        }]
        with patch.object(client, "ensure_folder_path", return_value=("season-dir", "")) as ensure_dir, \
             patch.object(client, "flash_import_file", return_value={"success": True, "message": "ok"}) as import_file:
            result = client.import_flash_json(entries, target_cid="root-dir")

        self.assertEqual(result.get("imported"), 1)
        ensure_dir.assert_called_once_with(
            "罚罪 (2022) {tmdb-208919}/Season 1",
            parent_id="root-dir",
        )
        self.assertEqual(import_file.call_args.kwargs["file_name"], "罚罪.S01E01.mp4")

    def test_extension_page_submits_flash_json_import(self):
        config = {
            "guangya_access_token": "token",
            "guangya_refresh_token": "refresh",
            "guangya_target_cid": "root-dir",
        }
        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session["logged_in"] = True
        payload = [{"path": "剧集/东游记.mkv", "size": "100", "gcid": "gcid-1"}]
        with patch("app.app.load_config", return_value=config), \
             patch("app.app._start_guangya_flash_import_background_task", return_value=(True, {"total": 1})) as start_task:
            response = client.post("/extension_config", data={
                "action": "import_guangya_flash_json",
                "guangya_flash_json": json.dumps(payload, ensure_ascii=False),
            }, follow_redirects=False)

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("#section-guangya"))
        start_task.assert_called_once_with(
            payload,
            access_token="token",
            refresh_token="refresh",
            target_cid="root-dir",
            target_path="",
        )

    def test_background_flash_import_updates_progress_and_finishes(self):
        app_module._set_guangya_flash_import_state(status="idle", running=False)
        mock_client = Mock()

        def import_entries(entries, *, target_cid="", progress_cb=None):
            progress_cb({
                "processed": 1,
                "input_total": 1,
                "imported": 1,
                "not_found": 0,
                "failed": 0,
            })
            return {"success": True, "imported": 1, "not_found": 0, "failed": 0}

        mock_client.import_flash_json.side_effect = import_entries
        with patch("app.app.ClientGuangya", return_value=mock_client):
            started, _ = app_module._start_guangya_flash_import_background_task(
                [{"path": "A.mkv", "size": "100", "gcid": "g1"}],
                access_token="token",
                target_cid="root-dir",
            )
            self.assertTrue(started)
            deadline = time.time() + 2
            while app_module._get_guangya_flash_import_state().get("running") and time.time() < deadline:
                time.sleep(0.01)

        state = app_module._get_guangya_flash_import_state()
        self.assertEqual(state.get("status"), "success")
        self.assertEqual(state.get("processed"), 1)
        self.assertEqual(state.get("imported"), 1)


if __name__ == "__main__":
    unittest.main()
