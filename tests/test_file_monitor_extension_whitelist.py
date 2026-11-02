import json
import errno
import os
import tempfile
from unittest.mock import patch
import unittest
from pathlib import Path

import app.app as app_module
import file_monitor


class FileMonitorExtensionWhitelistTestCase(unittest.TestCase):
    def test_lowered_worker_limit_blocks_new_submissions_until_pending_drains(self):
        pending = {object(): {} for _ in range(5)}
        self.assertFalse(file_monitor._file_monitor_can_submit(pending, 3))
        pending = dict(list(pending.items())[:2])
        self.assertTrue(file_monitor._file_monitor_can_submit(pending, 3))

    def test_extract_rar_in_place_moves_output_and_removes_archive(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            archive = Path(tmpdir) / "sample.rar"
            archive.write_bytes(b"rar")

            def fake_run(command, **kwargs):
                output_dir = Path(next(arg[2:] for arg in command if arg.startswith("-o")))
                (output_dir / "movie.mp4").write_bytes(b"video")
                return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

            with patch.object(file_monitor.subprocess, "run", side_effect=fake_run):
                self.assertTrue(file_monitor._extract_rar_in_place(str(archive)))

            self.assertFalse(archive.exists())
            self.assertTrue((Path(tmpdir) / "movie.mp4").exists())

    def test_extract_rar_failure_keeps_archive(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            archive = Path(tmpdir) / "sample.rar"
            archive.write_bytes(b"rar")
            failed = type("Result", (), {"returncode": 2, "stdout": "", "stderr": "bad archive"})()
            with patch.object(file_monitor.subprocess, "run", return_value=failed):
                self.assertFalse(file_monitor._extract_rar_in_place(str(archive)))
            self.assertTrue(archive.exists())

    def test_stable_directory_extracts_nested_rar_before_whitelist_cleanup(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            source_dir = root / "91cm-255"
            destination = root / "destination"
            source_dir.mkdir()
            destination.mkdir()
            archive = source_dir / "hhd800.com@91cm-255.rar"
            archive.write_bytes(b"rar")
            task = {
                "sync_extract_rar": True,
                "extension_whitelist": ["mp4", "mkv"],
                "sync_remove_empty_subdirs": True,
            }

            def fake_run(command, **kwargs):
                output_dir = Path(next(arg[2:] for arg in command if arg.startswith("-o")))
                (output_dir / "91cm-255.mp4").write_bytes(b"video")
                return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

            with patch.object(file_monitor.subprocess, "run", side_effect=fake_run):
                result = file_monitor.process_stable_item(
                    str(source_dir), source_dir.name, str(destination), "move", "overwrite",
                    task, False, True, {"size": archive.stat().st_size}, None, 0,
                )

            self.assertTrue(result["success"])
            self.assertTrue(result["archive_extracted"])
            self.assertFalse(archive.exists())
            self.assertTrue((source_dir / "91cm-255.mp4").exists())

    def test_directory_with_nested_rar_is_detected(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            nested = Path(tmpdir) / "download" / "nested"
            nested.mkdir(parents=True)
            (nested / "movie.rar").write_bytes(b"rar")
            self.assertTrue(file_monitor._directory_has_rar(str(Path(tmpdir) / "download")))

    def test_organized_filename_converts_traditional_chinese_before_rules(self):
        self.assertEqual(
            file_monitor._organized_filename("臺北電影.mp4", {}),
            "台北电影.mp4",
        )

    def test_local_action_creates_missing_keyword_route_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            source = root / "incoming.mkv"
            destination = root / "routes" / "Taipei" / "nested"
            source.write_bytes(b"video")

            result = file_monitor.perform_local_action(
                str(source), source.name, str(destination), "move", "rename"
            )

            self.assertTrue(result)
            self.assertEqual((destination / source.name).read_bytes(), b"video")
            self.assertFalse(source.exists())

    def test_sync_keyword_destination_uses_first_case_insensitive_match(self):
        destination, keyword = file_monitor._sync_keyword_destination(
            "My-Taipei-4K.mp4",
            "/media/default",
            [
                {"keyword": "TAIPEI", "destination": "Taipei"},
                {"keyword": "4K", "destination": "/media/4k"},
            ],
        )
        self.assertEqual(destination, "/media/default/Taipei")
        self.assertEqual(keyword, "TAIPEI")

    def test_sync_keyword_destination_keeps_default_without_match(self):
        destination, keyword = file_monitor._sync_keyword_destination(
            "movie.mp4", "/media/default", [{"keyword": "FC2", "destination": "/media/fc2"}]
        )
        self.assertEqual(destination, "/media/default")
        self.assertEqual(keyword, "")

    def test_sync_keyword_destination_supports_pipe_alternatives(self):
        destination, keyword = file_monitor._sync_keyword_destination(
            "movie, special.mp4", "/media/default",
            [{"keyword": "movie|台北", "destination": "国内成人"}],
        )
        self.assertEqual(destination, "/media/default/国内成人")
        self.assertEqual(keyword, "movie")

    def test_renamed_filename_is_used_for_keyword_routing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            source = root / "raw.mp4"
            destination = root / "dest"
            routed = root / "routed"
            source.write_bytes(b"video")
            task = {
                "sync_rename_rules": [{"pattern": "^raw", "replacement": "Taipei"}],
                "sync_keyword_routes": [{"keyword": "taipei", "destination": str(routed)}],
            }

            result = file_monitor.process_stable_item(
                str(source), source.name, str(destination), "move", "rename",
                task, True, False, {"size": source.stat().st_size}, None, 0,
            )

            self.assertTrue(result["success"])
            self.assertTrue((routed / "Taipei.mp4").exists())
            self.assertFalse(source.exists())

    def test_normalize_extension_whitelist_accepts_common_separators(self):
        self.assertEqual(
            file_monitor._normalize_extension_whitelist(" .MKV, mp4，srt、ass; mkv "),
            ["mkv", "mp4", "srt", "ass"],
        )
        self.assertEqual(file_monitor._normalize_extension_whitelist("*"), [])

    def test_file_monitor_max_workers_is_bounded(self):
        self.assertEqual(file_monitor._resolve_file_monitor_max_workers({"file_monitor_max_workers": "3"}), 3)
        self.assertEqual(file_monitor._resolve_file_monitor_max_workers({"file_monitor_max_workers": "0"}), 1)
        self.assertEqual(file_monitor._resolve_file_monitor_max_workers({"file_monitor_max_workers": "99"}), 10)
        self.assertEqual(file_monitor._resolve_rar_max_workers({"file_monitor_rar_max_workers": "2"}), 2)
        self.assertEqual(file_monitor._resolve_rar_max_workers({"file_monitor_rar_max_workers": "99"}), 4)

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

    def test_stable_directory_with_downloader_temp_file_is_not_moved(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            source = Path(tmpdir) / "神瞳觉醒"
            destination = Path(tmpdir) / "destination"
            source.mkdir()
            destination.mkdir()
            (source / "poster.jpg").write_bytes(b"poster")
            (source / "神瞳觉醒 - 第01集.mp4.part").write_bytes(b"partial")
            result = file_monitor.process_stable_item(
                str(source), source.name, str(destination), "move", "rename",
                {}, False, True, file_monitor.get_directory_state(str(source)), None, 0,
            )
            self.assertFalse(result["success"])
            self.assertTrue(result["incomplete_download"])
            self.assertTrue(source.exists())
            self.assertFalse((destination / source.name).exists())

    def test_directory_sync_moves_completed_episode_and_keeps_active_qb_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            source_root = root / "downloads"
            source = source_root / "死有对证"
            destination = root / "destination"
            source.mkdir(parents=True)
            destination.mkdir()
            complete = source / "死有对证.S01E25.mp4"
            active = source / "死有对证.S01E23.mp4.!qB"
            complete.write_bytes(b"complete episode")
            active.write_bytes(b"partial episode")

            result = file_monitor.process_stable_item(
                str(source), source.name, str(destination), "move", "rename",
                {"source_dir": str(source_root)}, False, True,
                file_monitor.get_directory_state(str(source)), None, 0,
            )

            self.assertTrue(result["success"])
            self.assertTrue((destination / source.name / complete.name).exists())
            self.assertTrue(active.exists())
            self.assertTrue(source.exists())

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

    def test_hash_named_directory_uses_eligible_media_name(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source = base / "btih_3857200030C3"
            dest = base / "dest"
            source.mkdir()
            dest.mkdir()
            (source / "片名 01.mp4").write_bytes(b"one")
            (source / "片名 02.mp4").write_bytes(b"two")

            ok = file_monitor.perform_local_action(
                str(source), source.name, str(dest), "move", "rename",
                extension_whitelist=["mp4"],
            )

            self.assertTrue(ok)
            self.assertTrue((dest / "片名" / "片名 01.mp4").exists())
            self.assertTrue((dest / "片名" / "片名 02.mp4").exists())
            self.assertFalse(source.exists())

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

    def test_single_media_directory_flatten_does_not_recreate_prefix_folder(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source = base / "download"
            dest = base / "dest"
            source.mkdir()
            dest.mkdir()
            filename = "七月演绎2026-05-25T16_05_03.mp4"
            (source / filename).write_bytes(b"media")

            ok = file_monitor.perform_local_action(
                str(source), source.name, str(dest), "move", "rename",
                extension_whitelist=["mp4"],
                group_recordings_by_prefix=True,
            )

            self.assertTrue(ok)
            self.assertTrue((dest / filename).exists())
            self.assertFalse((dest / "七月演绎" / filename).exists())
            self.assertFalse(source.exists())

    def test_single_alphanumeric_media_file_inherits_directory_name_when_enabled(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source = base / "完整影片标题"
            dest = base / "dest"
            source.mkdir()
            dest.mkdir()
            (source / "G2403.mp4").write_bytes(b"media")

            ok = file_monitor.perform_local_action(
                str(source), source.name, str(dest), "move", "rename",
                extension_whitelist=["mp4"],
                sync_inherit_parent_name_for_alnum_single_file=True,
            )

            self.assertTrue(ok)
            self.assertTrue((dest / "完整影片标题.mp4").exists())
            self.assertFalse((dest / "G2403.mp4").exists())
            self.assertFalse(source.exists())

    def test_single_descriptive_media_file_keeps_its_name_when_inheritance_enabled(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source = base / "上级目录标题"
            dest = base / "dest"
            source.mkdir()
            dest.mkdir()
            filename = "已有中文片名.mp4"
            (source / filename).write_bytes(b"media")

            ok = file_monitor.perform_local_action(
                str(source), source.name, str(dest), "move", "rename",
                extension_whitelist=["mp4"],
                sync_inherit_parent_name_for_alnum_single_file=True,
            )

            self.assertTrue(ok)
            self.assertTrue((dest / filename).exists())
            self.assertFalse((dest / "上级目录标题.mp4").exists())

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

    def test_move_removes_source_subdir_when_only_filtered_files_remain(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source_root = base / "source"
            source_dir = source_root / "btih_123"
            destination = base / "destination"
            source_dir.mkdir(parents=True)
            destination.mkdir()
            video = source_dir / "movie.mp4"
            video.write_bytes(b"video")
            (source_dir / "ad.html").write_text("ad")
            (source_dir / "notice.txt").write_text("notice")
            task = {
                "source_dir": str(source_root),
                "extension_whitelist": ["mp4", "mkv"],
                "extension_filter_mode": "whitelist",
                "sync_remove_empty_subdirs": True,
            }

            result = file_monitor.process_stable_item(
                str(video), video.name, str(destination), "move", "overwrite",
                task, True, False, {"size": video.stat().st_size}, None, 0,
            )

            self.assertTrue(result["success"])
            self.assertTrue((destination / "movie.mp4").exists())
            self.assertFalse(source_dir.exists())
            self.assertTrue(source_root.exists())

    def test_move_removes_empty_source_subdir_without_cleanup_option(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source_root = base / "source"
            source_dir = source_root / "btih_empty"
            destination = base / "destination"
            source_dir.mkdir(parents=True)
            destination.mkdir()
            video = source_dir / "movie.mp4"
            video.write_bytes(b"video")
            task = {"source_dir": str(source_root), "extension_whitelist": ["mp4"]}

            result = file_monitor.process_stable_item(
                str(video), video.name, str(destination), "move", "overwrite",
                task, True, False, {"size": video.stat().st_size}, None, 0,
            )

            self.assertTrue(result["success"])
            self.assertFalse(source_dir.exists())

    def test_stale_directory_without_eligible_files_is_cleaned_before_move(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source_root = base / "source"
            source_dir = source_root / "btih_stale"
            destination = base / "destination"
            source_dir.mkdir(parents=True)
            destination.mkdir()
            (source_dir / "notice.txt").write_text("notice")
            (source_dir / "ad.html").write_text("ad")
            task = {
                "source_dir": str(source_root),
                "extension_whitelist": ["mp4", "mkv"],
                "extension_filter_mode": "whitelist",
                "sync_remove_empty_subdirs": True,
            }

            result = file_monitor.process_stable_item(
                str(source_dir), source_dir.name, str(destination), "move", "overwrite",
                task, False, True, {"size": 0}, None, 0,
            )

            self.assertTrue(result["success"])
            self.assertTrue(result["cleanup_only"])
            self.assertFalse(source_dir.exists())
            self.assertFalse((destination / source_dir.name).exists())

    def test_stale_empty_directory_is_cleaned_before_move(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source_root = base / "source"
            source_dir = source_root / "btih_empty"
            destination = base / "destination"
            source_dir.mkdir(parents=True)
            destination.mkdir()
            task = {
                "source_dir": str(source_root),
                "extension_whitelist": ["mp4"],
                "sync_remove_empty_subdirs": True,
            }

            result = file_monitor.process_stable_item(
                str(source_dir), source_dir.name, str(destination), "move", "overwrite",
                task, False, True, {"size": 0}, None, 0,
            )

            self.assertTrue(result["success"])
            self.assertFalse(source_dir.exists())
            self.assertFalse((destination / source_dir.name).exists())

    def test_directory_keyword_route_uses_contained_video_filename(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source_root = base / "source"
            source_dir = source_root / "btih_nico"
            destination = base / "destination"
            source_dir.mkdir(parents=True)
            destination.mkdir()
            video = source_dir / "UmateNicoLove_妮可的特殊按摩服务.mp4"
            video.write_bytes(b"video")
            task = {
                "source_dir": str(source_root),
                "extension_whitelist": ["mp4"],
                "sync_keyword_routes": [{"keyword": "妮可", "destination": "妮可"}],
            }

            routed, keyword = file_monitor._sync_keyword_destination_for_item(
                str(source_dir), source_dir.name, str(destination), task
            )

            self.assertEqual(keyword, "妮可")
            self.assertEqual(routed, str(destination / "妮可"))

    def test_move_keeps_source_subdir_when_another_video_remains(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source_root = base / "source"
            source_dir = source_root / "btih_123"
            destination = base / "destination"
            source_dir.mkdir(parents=True)
            destination.mkdir()
            video = source_dir / "movie.mp4"
            video.write_bytes(b"video")
            (source_dir / "pending.mkv").write_bytes(b"pending")
            (source_dir / "ad.html").write_text("ad")
            task = {
                "source_dir": str(source_root),
                "extension_whitelist": ["mp4", "mkv"],
                "extension_filter_mode": "whitelist",
                "sync_remove_empty_subdirs": True,
            }

            result = file_monitor.process_stable_item(
                str(video), video.name, str(destination), "move", "overwrite",
                task, True, False, {"size": video.stat().st_size}, None, 0,
            )

            self.assertTrue(result["success"])
            self.assertTrue(source_dir.exists())
            self.assertTrue((source_dir / "pending.mkv").exists())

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

            with patch.object(file_monitor, "verify_file_integrity") as verify_mock:
                ok = file_monitor.perform_local_action(
                    str(source_file),
                    filename,
                    str(dest),
                    "move",
                    "overwrite",
                )

            self.assertTrue(ok)
            verify_mock.assert_not_called()
            self.assertFalse(source_file.exists())
            self.assertEqual(target_file.read_bytes(), b"new")

    def test_same_cloudfs_mount_exdev_never_falls_back_to_copy(self):
        source = "/CloudNAS/115open/incoming/movie.mp4"
        target = "/CloudNAS/115open/library/movie.mp4"
        exdev = OSError(errno.EXDEV, "cross-device link")

        with patch.object(file_monitor, "_ensure_parent_dir"), \
             patch.object(file_monitor.os.path, "exists", return_value=False), \
             patch.object(file_monitor.os, "rename", side_effect=exdev), \
             patch.object(file_monitor, "_copy_file_for_sync") as copy_mock:
            with self.assertRaisesRegex(OSError, "禁止回退本地复制"):
                file_monitor._move_file_for_sync(source, target, overwrite=True)

        copy_mock.assert_not_called()

    def test_cloudfs_stale_target_conflict_keeps_source_for_retry(self):
        source = "/CloudNAS/115open/incoming/movie.mp4"
        target = "/CloudNAS/115open/library/movie.mp4"
        rename_error = OSError(errno.EEXIST, "file exists")
        remove_error = OSError(errno.ENOENT, "not found")

        with patch.object(file_monitor, "_ensure_parent_dir"), \
             patch.object(file_monitor.os.path, "exists", return_value=False), \
             patch.object(file_monitor.os, "rename", side_effect=rename_error), \
             patch.object(file_monitor.os, "remove", side_effect=remove_error) as remove_mock:
            with self.assertRaisesRegex(OSError, "保留源文件等待重试"):
                file_monitor._move_file_for_sync(source, target, overwrite=True)

        remove_mock.assert_called_once_with(target)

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

    def test_recursive_scan_batch_is_bounded_and_returns_stat_state(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for index in range(3):
                (root / f"episode-{index}.mp4").write_bytes(b"video")

            iterator = iter(file_monitor._iter_recursive_sync_files(str(root), ["mp4"]))
            items, done = file_monitor._recursive_scan_batch(iterator, 2)

            self.assertFalse(done)
            self.assertEqual(len(items), 2)
            self.assertEqual(set(items[0][2]), {"size", "mtime"})
            remaining, done = file_monitor._recursive_scan_batch(iterator, 2)
            self.assertTrue(done)
            self.assertEqual(len(remaining), 1)

    def test_cloudnas_destination_requires_live_fuse_mount(self):
        mountinfo = [
            ("/", "ext4"),
            ("/CloudNAS", "ext4"),
            ("/CloudNAS/115open", "fuse.CloudDrive2"),
        ]
        with patch.object(file_monitor, "_read_mountinfo", return_value=mountinfo):
            ready, mount_root = file_monitor._cloudfs_destination_status(
                "/CloudNAS/115open/我的接收/待归档"
            )

        self.assertTrue(ready)
        self.assertEqual(mount_root, "/CloudNAS/115open")

    def test_cloudnas_ext4_fallback_is_rejected_before_any_write(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            source = Path(tmpdir) / "episode.mp4"
            source.write_bytes(b"video")
            with patch.object(
                file_monitor,
                "_read_mountinfo",
                return_value=[("/", "ext4"), ("/CloudNAS", "ext4")],
            ), patch.object(file_monitor.os, "makedirs") as makedirs_mock:
                ok = file_monitor.perform_local_action(
                    str(source),
                    source.name,
                    "/CloudNAS/115open/我的接收/待归档",
                    "move",
                    "overwrite",
                )

            self.assertFalse(ok)
            self.assertTrue(source.exists())
            makedirs_mock.assert_not_called()

    def test_unmounted_cloudnas_process_result_keeps_source_and_backs_off(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            source = Path(tmpdir) / "episode.mp4"
            source.write_bytes(b"video")
            task = {"source_dir": tmpdir, "enable_second_transfer": False}
            before = file_monitor.time.monotonic()
            with patch.object(
                file_monitor,
                "_read_mountinfo",
                return_value=[("/", "ext4"), ("/CloudNAS", "ext4")],
            ), patch.object(file_monitor, "perform_local_action") as action_mock:
                result = file_monitor.process_stable_item(
                    str(source),
                    source.name,
                    "/CloudNAS/115open/我的接收/待归档",
                    "move",
                    "overwrite",
                    task,
                    True,
                    False,
                    {"size": source.stat().st_size},
                    None,
                    0,
                )

            self.assertFalse(result["success"])
            self.assertTrue(result["mount_unavailable"])
            self.assertGreaterEqual(result["retry_after"], before + 59)
            self.assertTrue(source.exists())
            action_mock.assert_not_called()

    def test_huangguo_recursive_scan_emits_one_complete_series_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / "黄果短剧"
            complete = root / "完整剧"
            incomplete = root / "下载中"
            poster_only = root / "只有海报"
            for path in (complete, incomplete, poster_only):
                path.mkdir(parents=True)
            (complete / "poster.jpg").write_bytes(b"poster")
            (complete / "tvshow.nfo").write_text("metadata", encoding="utf-8")
            (complete / "完整剧 - 第01集.mp4").write_bytes(b"episode-1")
            (complete / "完整剧 - 第02集.mp4").write_bytes(b"episode-2")
            (incomplete / "poster.jpg").write_bytes(b"poster")
            (incomplete / "下载中.mp4").write_bytes(b"partial")
            (incomplete / ".huangguo-downloading.part").touch()
            (poster_only / "poster.jpg").write_bytes(b"poster")

            task = {
                "source_dir": str(root),
                "destination_dir": "/CloudNAS/115open/待归档/黄果短剧",
                "recursive_file_sync": True,
            }
            self.assertTrue(file_monitor._uses_atomic_recursive_directory_publish(task))
            iterator, state_loader = file_monitor._recursive_scan_components(
                str(root), [], "whitelist", False, True
            )
            items, done = file_monitor._recursive_scan_batch(iterator, 64, state_loader)

            self.assertTrue(done)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0][0], str(complete))
            self.assertEqual(items[0][1], "完整剧")
            self.assertTrue(items[0][2]["is_dir"])
            self.assertEqual(items[0][2]["file_count"], 4)

    def test_all_huangguo_category_tasks_use_atomic_directory_publish(self):
        for source_dir in (
            "/app/downloads/黄果短剧",
            "/app/downloads/ai换脸",
            "/app/downloads/ai魔改",
            "/app/downloads/黄果AI成人漫剧",
            "/app/downloads/ai_manju",
        ):
            with self.subTest(source_dir=source_dir):
                self.assertTrue(file_monitor._uses_atomic_recursive_directory_publish({
                    "source_dir": source_dir,
                    "destination_dir": "/CloudNAS/115open/我的接收/av待归档",
                    "recursive_file_sync": True,
                }))

    def test_atomic_series_publish_uses_hidden_staging_then_removes_source(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source = base / "downloads" / "完整剧"
            destination = base / "destination"
            source.mkdir(parents=True)
            destination.mkdir()
            (source / "poster.jpg").write_bytes(b"poster")
            (source / "tvshow.nfo").write_text("metadata", encoding="utf-8")
            (source / "完整剧 - 第01集.mp4").write_bytes(b"episode")
            final_path = destination / "完整剧"
            final_visibility_during_copy = []
            original_copy = file_monitor._copy_file_for_sync

            def recording_copy(src, dst, overwrite=False):
                final_visibility_during_copy.append(final_path.exists())
                return original_copy(src, dst, overwrite=overwrite)

            with patch.object(
                file_monitor,
                "_copy_file_for_sync",
                side_effect=recording_copy,
            ):
                result = file_monitor._atomic_publish_directory(
                    str(source),
                    "完整剧",
                    str(destination),
                    "overwrite",
                    extension_whitelist=["mp4", "jpg", "nfo"],
                    remove_source=True,
                )

            self.assertFalse(any(final_visibility_during_copy))
            self.assertEqual(Path(result["target_path"]), final_path)
            self.assertFalse(source.exists())
            self.assertEqual((final_path / "poster.jpg").read_bytes(), b"poster")
            self.assertEqual((final_path / "完整剧 - 第01集.mp4").read_bytes(), b"episode")
            self.assertFalse((destination / ".tg-file-monitor-staging").exists())

    def test_atomic_series_verification_failure_preserves_source_and_hides_final(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source = base / "downloads" / "失败剧"
            destination = base / "destination"
            source.mkdir(parents=True)
            destination.mkdir()
            (source / "poster.jpg").write_bytes(b"poster")
            (source / "失败剧.mp4").write_bytes(b"episode")

            with patch.object(
                file_monitor,
                "verify_file_integrity_with_metadata",
                return_value=(False, "simulated failure", {}),
            ):
                with self.assertRaisesRegex(RuntimeError, "暂存校验失败"):
                    file_monitor._atomic_publish_directory(
                        str(source),
                        "失败剧",
                        str(destination),
                        "overwrite",
                        remove_source=True,
                    )

            self.assertTrue(source.exists())
            self.assertTrue((source / "失败剧.mp4").exists())
            self.assertFalse((destination / "失败剧").exists())
            self.assertFalse((destination / ".tg-file-monitor-staging").exists())

    def test_atomic_publish_retries_when_cloudfs_reports_stale_existing_target(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source = base / "downloads" / "冲突剧"
            destination = base / "destination"
            source.mkdir(parents=True)
            destination.mkdir()
            (source / "冲突剧.mp4").write_bytes(b"new episode")
            final_path = destination / "冲突剧"
            final_path.mkdir()
            (final_path / "冲突剧.mp4").write_bytes(b"already published")
            original_rename = file_monitor.os.rename
            calls = []

            def stale_exists_rename(src, dst):
                calls.append((src, dst))
                if dst == str(final_path) and len([item for item in calls if item[1] == str(final_path)]) == 1:
                    raise OSError(errno.EEXIST, "File exists")
                return original_rename(src, dst)

            import errno
            with patch.object(file_monitor.os, "rename", side_effect=stale_exists_rename):
                result = file_monitor._atomic_publish_directory(
                    str(source),
                    "冲突剧",
                    str(destination),
                    "overwrite",
                    remove_source=True,
                )

            self.assertEqual(Path(result["target_path"]), final_path)
            self.assertTrue((final_path / "冲突剧.mp4").exists())
            self.assertFalse(source.exists())

    def test_atomic_cloudfs_publish_keeps_source_when_backend_persistence_is_unconfirmed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            cloud_mount = base / "cloud"
            source = base / "downloads" / "待确认剧"
            destination = cloud_mount / "待归档"
            source.mkdir(parents=True)
            destination.mkdir(parents=True)
            (source / "待确认剧.mp4").write_bytes(b"episode")

            class Backend:
                def confirm_remote_persistence(self, _path, _expected):
                    return False, "remote queue still pending"

            with patch.object(
                file_monitor,
                "_ensure_cloudfs_destination_ready",
                return_value=str(cloud_mount),
            ):
                with self.assertRaisesRegex(RuntimeError, "后端确认"):
                    file_monitor._atomic_publish_directory(
                        str(source),
                        "待确认剧",
                        str(destination),
                        "overwrite",
                        client_115=Backend(),
                        remove_source=True,
                        persistence_timeout_seconds=0,
                        persistence_poll_seconds=0,
                    )

            self.assertTrue(source.exists())
            self.assertTrue((source / "待确认剧.mp4").exists())
            self.assertFalse((destination / "待确认剧").exists())
            staging_root = cloud_mount / ".tg-file-monitor-staging"
            self.assertEqual(len(list(staging_root.rglob("series-*"))), 1)

            # A retry must reuse the same staged object instead of creating a
            # second CloudFS upload batch.
            with patch.object(
                file_monitor,
                "_ensure_cloudfs_destination_ready",
                return_value=str(cloud_mount),
            ):
                with self.assertRaisesRegex(RuntimeError, "后端确认"):
                    file_monitor._atomic_publish_directory(
                        str(source),
                        "待确认剧",
                        str(destination),
                        "overwrite",
                        client_115=Backend(),
                        remove_source=True,
                        persistence_timeout_seconds=0,
                        persistence_poll_seconds=0,
                    )
            self.assertEqual(len(list(staging_root.rglob("series-*"))), 1)

    def test_atomic_cloudfs_publish_deletes_source_only_after_backend_confirmation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            cloud_mount = base / "cloud"
            source = base / "downloads" / "已确认剧"
            destination = cloud_mount / "待归档"
            source.mkdir(parents=True)
            destination.mkdir(parents=True)
            (source / "已确认剧.mp4").write_bytes(b"episode")

            class Backend:
                def __init__(self):
                    self.calls = []

                def confirm_remote_persistence(self, remote_path, expected):
                    self.calls.append((remote_path, dict(expected)))
                    return True, "persisted"

            backend = Backend()
            with patch.object(
                file_monitor,
                "_ensure_cloudfs_destination_ready",
                return_value=str(cloud_mount),
            ):
                result = file_monitor._atomic_publish_directory(
                    str(source),
                    "已确认剧",
                    str(destination),
                    "overwrite",
                    client_115=backend,
                    remove_source=True,
                )

            self.assertFalse(source.exists())
            self.assertTrue((destination / "已确认剧" / "已确认剧.mp4").exists())
            self.assertEqual(len(backend.calls), 1)
            # Staged paths are sharded by digest prefix so one directory can
            # never grow into the thousands of entries CloudDrive cannot list.
            self.assertRegex(
                backend.calls[0][0],
                r"^/\.tg-file-monitor-staging/[0-9a-f]{2}/series-",
            )
            self.assertIn("已确认剧.mp4", backend.calls[0][1])

    def test_cloudfs_persistence_checker_uses_fs_dir_getid_and_fs_files(self):
        class Raw115:
            def fs_dir_getid(self, payload):
                self.payload = dict(payload)
                return {"state": True, "data": {"id": "staging-cid"}}

        class Client:
            def __init__(self):
                self.p115_client = Raw115()

            def list_folder_items(self, cid, offset=0, limit=1150):
                self.list_args = (cid, offset, limit)
                return {
                    "success": True,
                    "items": [{"name": "episode.mp4", "is_dir": False, "size": 7}],
                }

        client = Client()
        confirmed, detail = file_monitor._confirm_cloudfs_staging_persistence(
            client,
            "/CloudNAS/115open",
            "/CloudNAS/115open/.tg-file-monitor-staging/series-1",
            {"episode.mp4": 7},
        )

        self.assertTrue(confirmed, detail)
        self.assertEqual(client.p115_client.payload, {
            "path": "/.tg-file-monitor-staging/series-1",
        })
        self.assertEqual(client.list_args[0], "staging-cid")

    def test_cloudfs_persistence_wait_polls_until_backend_reports_complete(self):
        class Backend:
            def __init__(self):
                self.calls = 0

            def confirm_remote_persistence(self, _path, _expected):
                self.calls += 1
                return (self.calls >= 2), "pending" if self.calls < 2 else "persisted"

        backend = Backend()
        confirmed, detail = file_monitor._wait_for_cloudfs_staging_persistence(
            backend,
            "/CloudNAS/115open",
            "/CloudNAS/115open/.tg-file-monitor-staging/series-1",
            {"episode.mp4": {"size": 7, "sha1": "ABC"}},
            timeout_seconds=1,
            poll_seconds=0,
        )

        self.assertTrue(confirmed, detail)
        self.assertEqual(backend.calls, 2)

    def test_cloudfs_persistence_checker_rejects_same_size_wrong_sha1(self):
        class Raw115:
            def fs_dir_getid(self, _payload):
                return {"state": True, "data": {"id": "staging-cid"}}

        class Client:
            p115_client = Raw115()

            def __init__(self, sha1):
                self.sha1 = sha1

            def list_folder_items(self, _cid, offset=0, limit=1150):
                return {
                    "success": True,
                    "items": [{
                        "name": "episode.mp4",
                        "is_dir": False,
                        "size": 7,
                        "sha1": self.sha1,
                    }],
                }

        expected = {"episode.mp4": {"size": 7, "sha1": "ABCDEF"}}
        wrong, wrong_detail = file_monitor._confirm_cloudfs_staging_persistence(
            Client("000000"),
            "/CloudNAS/115open",
            "/CloudNAS/115open/.tg-file-monitor-staging/series-1",
            expected,
        )
        correct, correct_detail = file_monitor._confirm_cloudfs_staging_persistence(
            Client("abcdef"),
            "/CloudNAS/115open",
            "/CloudNAS/115open/.tg-file-monitor-staging/series-1",
            expected,
        )

        self.assertFalse(wrong, wrong_detail)
        self.assertTrue(correct, correct_detail)

    def test_process_stable_huangguo_directory_publishes_whole_series(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source_root = base / "黄果短剧"
            source = source_root / "事务剧"
            destination = base / "destination"
            source.mkdir(parents=True)
            destination.mkdir()
            (source / "poster.jpg").write_bytes(b"poster")
            (source / "tvshow.nfo").write_text("metadata", encoding="utf-8")
            (source / "事务剧 - 第01集.mp4").write_bytes(b"episode")
            task = {
                "source_dir": str(source_root),
                "destination_dir": str(destination),
                "recursive_file_sync": True,
                "enable_second_transfer": False,
                "extension_whitelist": ["mp4", "jpg", "nfo"],
            }

            result = file_monitor.process_stable_item(
                str(source),
                "事务剧",
                str(destination),
                "move",
                "overwrite",
                task,
                False,
                True,
                file_monitor._atomic_directory_state(
                    str(source), task["extension_whitelist"]
                ),
                None,
                0,
            )

            self.assertTrue(result["success"])
            self.assertFalse(source.exists())
            self.assertTrue((destination / "事务剧" / "poster.jpg").exists())
            self.assertTrue((destination / "事务剧" / "事务剧 - 第01集.mp4").exists())

    def test_recursive_sync_skips_files_under_huangguo_download_marker(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            active = root / "AI换脸 活跃条目"
            nested = active / "nested"
            nested.mkdir(parents=True)
            (active / ".huangguo-downloading.part").touch()
            (active / "poster.jpg").write_bytes(b"poster")
            (active / "video.mp4").write_bytes(b"video")
            (nested / "extra.mp4").write_bytes(b"nested video")

            self.assertEqual(
                list(file_monitor._iter_recursive_sync_files(str(root), ["mp4", "jpg"])),
                [],
            )

    def test_recursive_sync_requires_video_before_publishing_ai_poster(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            item = root / "AI换脸 失败条目"
            item.mkdir()
            (item / "poster.jpg").write_bytes(b"poster")
            self.assertEqual(
                list(
                    file_monitor._iter_recursive_sync_files(
                        str(root), ["mp4", "jpg"], require_video_for_poster=True
                    )
                ),
                [],
            )
            (item / "video.mp4").write_bytes(b"video")
            names = [path for path, _ in file_monitor._iter_recursive_sync_files(
                str(root), ["mp4", "jpg"], require_video_for_poster=True
            )]
            self.assertEqual(len(names), 2)

    def test_recursive_sync_skips_poster_when_video_missing_marker_exists(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            item = root / "AI魔改 失败条目"
            item.mkdir()
            (item / ".huangguo-video-missing").touch()
            (item / "poster.jpg").write_bytes(b"poster")

            self.assertEqual(
                list(file_monitor._iter_recursive_sync_files(str(root), ["mp4", "jpg"])),
                [],
            )

    def test_recursive_sync_preserves_relative_path_when_copying_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            source = root / "source" / "神瞳觉醒"
            destination = root / "destination"
            source.mkdir(parents=True)
            destination.mkdir()
            media = source / "神瞳觉醒 - 第01集.mp4"
            media.write_bytes(b"video")

            result = file_monitor.process_stable_item(
                str(media),
                os.path.join("神瞳觉醒", media.name),
                str(destination),
                "copy",
                "rename",
                {"recursive_file_sync": True, "extension_whitelist": ["mp4"]},
                True,
                False,
                {"size": media.stat().st_size},
                None,
                0.0,
            )

            self.assertTrue(result["success"])
            self.assertTrue((destination / "神瞳觉醒" / media.name).exists())
            self.assertFalse((destination / media.name).exists())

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
                        "sync_inherit_parent_name_for_alnum_single_file": "on",
                    },
                )

            self.assertEqual(response.status_code, 302)
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["file_monitoring_tasks"][0]["extension_whitelist"], ["mkv", "mp4", "srt"])
            self.assertTrue(saved["file_monitoring_tasks"][0]["group_recordings_by_prefix"])
            self.assertTrue(saved["file_monitoring_tasks"][0]["recursive_file_sync"])
            self.assertTrue(saved["file_monitoring_tasks"][0]["sync_inherit_parent_name_for_alnum_single_file"])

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
                        "file_monitor_rar_max_workers": "2",
                        "trace_media_detection": "on",
                    },
                )

            self.assertEqual(response.status_code, 302)
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved.get("file_monitor_max_workers"), 4)
            self.assertEqual(saved.get("file_monitor_rar_max_workers"), 2)
            self.assertTrue(saved.get("trace_media_detection"))


if __name__ == "__main__":
    unittest.main()


class OrphanFragmentCleanupTestCase(unittest.TestCase):
    def test_orphan_fragment_is_removed_when_final_file_exists(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            final = Path(tmpdir) / "movie.mp4"
            final.write_bytes(b"video")
            orphan = Path(tmpdir) / "movie.mp4.part-Frag15.part"
            orphan.write_bytes(b"frag")
            self.assertFalse(file_monitor._directory_has_incomplete_download(tmpdir))
            self.assertFalse(orphan.exists())
            self.assertTrue(final.exists())

    def test_active_fragment_without_final_file_still_blocks(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            orphan = Path(tmpdir) / "movie.mp4.part-Frag15.part"
            orphan.write_bytes(b"frag")
            self.assertTrue(file_monitor._directory_has_incomplete_download(tmpdir))
            self.assertTrue(orphan.exists())

    def test_atomic_state_ignores_orphan_fragment(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "movie.mp4").write_bytes(b"video")
            (Path(tmpdir) / "movie.mp4.part-Frag3.part").write_bytes(b"frag")
            state = file_monitor._atomic_directory_state(tmpdir, ["mp4"])
            self.assertIsNotNone(state)
            self.assertFalse(state["incomplete"])
