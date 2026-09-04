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
