import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app.app as app_module
import file_monitor


class FileMonitorExtensionWhitelistTestCase(unittest.TestCase):
    def test_normalize_extension_whitelist_accepts_common_separators(self):
        self.assertEqual(
            file_monitor._normalize_extension_whitelist(" .MKV, mp4，srt、ass; mkv "),
            ["mkv", "mp4", "srt", "ass"],
        )
        self.assertEqual(file_monitor._normalize_extension_whitelist("*"), [])

    def test_file_monitor_max_workers_is_bounded(self):
        self.assertEqual(file_monitor._resolve_file_monitor_max_workers({"file_monitor_max_workers": "3"}), 3)
        self.assertEqual(file_monitor._resolve_file_monitor_max_workers({"file_monitor_max_workers": "0"}), 1)
        self.assertEqual(file_monitor._resolve_file_monitor_max_workers({"file_monitor_max_workers": "99"}), 16)

    def test_filename_matches_extension_whitelist_case_insensitive(self):
        self.assertTrue(file_monitor._filename_matches_extension_whitelist("Movie.MKV", ["mkv"]))
        self.assertTrue(file_monitor._filename_matches_extension_whitelist("archive.tar.gz", ["tar.gz"]))
        self.assertFalse(file_monitor._filename_matches_extension_whitelist("poster.jpg", ["mkv", "mp4"]))

    def test_recording_folder_name_uses_prefix_before_timestamp(self):
        self.assertEqual(
            file_monitor._recording_folder_name_from_filename("七月演绎2026-05-25T16_05_03.mp4"),
            "七月演绎",
        )
        self.assertEqual(
            file_monitor._recording_folder_name_from_filename("七月演绎 2026-05-25T16:05:03.mp4"),
            "七月演绎",
        )
        self.assertEqual(file_monitor._recording_folder_name_from_filename("普通视频.mp4"), "")

    def test_directory_state_counts_only_whitelisted_files(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "movie.mkv").write_bytes(b"movie")
            (root / "poster.jpg").write_bytes(b"poster")
            (root / "sub").mkdir()
            (root / "sub" / "episode.MP4").write_bytes(b"episode")

            state = file_monitor.get_directory_state(str(root), ["mkv", "mp4"])

            self.assertEqual(state["file_count"], 2)
            self.assertEqual(state["total_size"], len(b"movie") + len(b"episode"))

    def test_directory_copy_and_delete_only_removes_whitelisted_files(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source = base / "source" / "Season 1"
            dest = base / "dest"
            source.mkdir(parents=True)
            dest.mkdir()
            (source / "episode.mkv").write_bytes(b"episode")
            (source / "poster.jpg").write_bytes(b"poster")
            (source / "subs").mkdir()
            (source / "subs" / "episode.srt").write_bytes(b"subtitle")

            ok = file_monitor.perform_local_action(
                str(source),
                source.name,
                str(dest),
                "copy_and_delete",
                "rename",
                extension_whitelist=["mkv", "srt"],
            )

            self.assertTrue(ok)
            self.assertTrue((dest / "Season 1" / "episode.mkv").exists())
            self.assertTrue((dest / "Season 1" / "subs" / "episode.srt").exists())
            self.assertFalse((dest / "Season 1" / "poster.jpg").exists())
            self.assertFalse((source / "episode.mkv").exists())
            self.assertFalse((source / "subs" / "episode.srt").exists())
            self.assertTrue((source / "poster.jpg").exists())

    def test_recording_files_are_grouped_by_prefix_folder(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source = base / "source"
            dest = base / "dest"
            source.mkdir()
            dest.mkdir()
            filename = "七月演绎2026-05-25T16_05_03.mp4"
            (source / filename).write_bytes(b"recording")

            ok = file_monitor.perform_local_action(
                str(source / filename),
                filename,
                str(dest),
                "copy",
                "rename",
                group_recordings_by_prefix=True,
            )

            self.assertTrue(ok)
            self.assertTrue((dest / "七月演绎" / filename).exists())
            self.assertFalse((dest / filename).exists())

    def test_recursive_incremental_move_reuses_existing_host_folder(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source_host = base / "抖音直播" / "主播A"
            dest = base / "dest"
            source_host.mkdir(parents=True)
            (dest / "主播A").mkdir(parents=True)
            filename = "2026-05-26_200000.mp4"
            source_file = source_host / filename
            source_file.write_bytes(b"recording")

            ok = file_monitor.perform_local_action(
                str(source_file),
                os.path.join("主播A", filename),
                str(dest),
                "move",
                "rename",
            )

            self.assertTrue(ok)
            self.assertTrue((dest / "主播A" / filename).exists())
            self.assertFalse((dest / "主播A (1)").exists())
            self.assertTrue(source_host.exists())
            self.assertFalse(source_file.exists())

    def test_recursive_incremental_duplicate_renames_file_not_host_folder(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source_host = base / "抖音直播" / "主播A"
            dest_host = base / "dest" / "主播A"
            source_host.mkdir(parents=True)
            dest_host.mkdir(parents=True)
            filename = "2026-05-26_200000.mp4"
            (dest_host / filename).write_bytes(b"old")
            source_file = source_host / filename
            source_file.write_bytes(b"new")

            ok = file_monitor.perform_local_action(
                str(source_file),
                os.path.join("主播A", filename),
                str(base / "dest"),
                "copy",
                "rename",
            )

            self.assertTrue(ok)
            self.assertTrue((dest_host / filename).exists())
            self.assertEqual((dest_host / "2026-05-26_200000 (1).mp4").read_bytes(), b"new")
            self.assertFalse((base / "dest" / "主播A (1)").exists())

    def test_overwrite_copy_uses_temp_replace_for_existing_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source = base / "source.ass"
            target = base / "target.ass"
            source.write_bytes(b"new-subtitle")
            target.write_bytes(b"old-subtitle-longer")
            copy_destinations = []

            def fake_copy2(src, dst):
                copy_destinations.append(dst)
                Path(dst).write_bytes(Path(src).read_bytes())

            with patch.object(file_monitor.shutil, "copy2", side_effect=fake_copy2):
                file_monitor._copy_file_for_sync(str(source), str(target), overwrite=True)

            self.assertEqual(target.read_bytes(), b"new-subtitle")
            self.assertEqual(len(copy_destinations), 1)
            self.assertNotEqual(copy_destinations[0], str(target))
            self.assertFalse(Path(copy_destinations[0]).exists())

    def test_overwrite_move_replaces_existing_file_and_deletes_source(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source_dir = base / "source"
            dest = base / "dest"
            source_dir.mkdir()
            dest.mkdir()
            filename = "movie.ass"
            source_file = source_dir / filename
            target_file = dest / filename
            source_file.write_bytes(b"new")
            target_file.write_bytes(b"old-content")

            ok = file_monitor.perform_local_action(
                str(source_file),
                filename,
                str(dest),
                "move",
                "overwrite",
            )

            self.assertTrue(ok)
            self.assertFalse(source_file.exists())
            self.assertEqual(target_file.read_bytes(), b"new")

    def test_recursive_sync_file_iterator_preserves_relative_paths_and_filters(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "主播A").mkdir()
            (root / "主播A" / "episode.mp4").write_bytes(b"video")
            (root / "主播A" / "poster.jpg").write_bytes(b"poster")
            (root / ".hidden").mkdir()
            (root / ".hidden" / "skip.mp4").write_bytes(b"skip")

            items = list(file_monitor._iter_recursive_sync_files(str(root), ["mp4"]))

            self.assertEqual(len(items), 1)
            self.assertEqual(items[0][1], os.path.join("主播A", "episode.mp4"))

    def test_file_config_add_saves_extension_whitelist(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            config_path = base / "config.json"
            source_dir = base / "source"
            destination_dir = base / "dest"
            source_dir.mkdir()
            destination_dir.mkdir()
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
                        "action": "add",
                        "source_dir": str(source_dir),
                        "destination_dir": str(destination_dir),
                        "action_type": "copy",
                        "stable_time": "10",
                        "dir_stable_time": "30",
                        "handle_duplicate": "rename",
                        "mid_copy_check_interval": "30",
                        "mid_copy_chunk_size_mb": "8",
                        "extension_whitelist": ".MKV, mp4，srt",
                        "group_recordings_by_prefix": "on",
                        "recursive_file_sync": "on",
                    },
                )

            self.assertEqual(response.status_code, 302)
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["file_monitoring_tasks"][0]["extension_whitelist"], ["mkv", "mp4", "srt"])
            self.assertTrue(saved["file_monitoring_tasks"][0]["group_recordings_by_prefix"])
            self.assertTrue(saved["file_monitoring_tasks"][0]["recursive_file_sync"])

    def test_file_config_update_global_saves_max_workers(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            config_path = base / "config.json"
            browse_root = base / "browse"
            browse_root.mkdir()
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
                        "action": "update_global",
                        "allowed_browse_path": str(browse_root),
                        "file_monitor_max_workers": "4",
                        "trace_media_detection": "on",
                    },
                )

            self.assertEqual(response.status_code, 302)
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved.get("file_monitor_max_workers"), 4)
            self.assertTrue(saved.get("trace_media_detection"))


if __name__ == "__main__":
    unittest.main()
