import os
import tempfile
import unittest
from unittest.mock import patch

import file_monitor


class _ExceptionClient:
    def check_file_exists(self, *args, **kwargs):
        raise RuntimeError("115 temporary failure")


class _HitClient:
    def __init__(self, check_result, copy_result=None):
        self.check_result = check_result
        self.copy_result = copy_result or {}
        self.copy_calls = []

    def check_file_exists(self, *args, **kwargs):
        return dict(self.check_result)

    def copy_file_to_folder(self, **kwargs):
        self.copy_calls.append(kwargs)
        return dict(self.copy_result)


class _ReloginRequiredClient:
    def __init__(self):
        self.calls = 0

    def check_file_exists(self, *args, **kwargs):
        self.calls += 1
        return {
            "success": False,
            "can_transfer": False,
            "error": "COOKIE_RELOGIN_REQUIRED",
            "message": "115 上传初始化返回 405，请重新登录 115 后更新 Cookie。",
        }


class _UploadInitRestrictedClient:
    def __init__(self):
        self.calls = 0

    def check_file_exists(self, *args, **kwargs):
        self.calls += 1
        return {
            "success": False,
            "can_transfer": False,
            "error": "UPLOAD_INIT_RESTRICTED",
            "message": "115 上传初始化接口返回 HTTP 405（upload_init 与 legacy /3.0 均失败）。",
        }


class _DirectoryTransferClient:
    def __init__(self):
        self.ensure_calls = []
        self.check_calls = []
        self.copy_calls = []

    def ensure_folder_path(self, parent_cid, path_parts):
        parts = tuple(path_parts)
        self.ensure_calls.append((str(parent_cid), parts))
        return {
            "success": True,
            "cid": "root-cid" if str(parent_cid) == "123" else "season-cid",
        }

    def check_file_exists(self, _sha1, _size, filename, **kwargs):
        self.check_calls.append((filename, kwargs.get("target")))
        if filename == "hit.mkv":
            return {
                "success": True,
                "can_transfer": True,
                "already_exists": True,
                "transferred": False,
                "file_id": "file-hit",
            }
        return {"success": True, "can_transfer": False, "need_upload": True}

    def copy_file_to_folder(self, **kwargs):
        self.copy_calls.append(dict(kwargs))
        return {"success": True, "transferred": True}


class _EmptyTargetDirectoryTransferClient(_DirectoryTransferClient):
    def __init__(self):
        super().__init__()
        self.list_calls = []
        self.deleted_ids = []

    def list_folder_items(self, cid, **kwargs):
        self.list_calls.append(str(cid))
        return {"success": True, "items": []}

    def delete_items(self, ids):
        self.deleted_ids.extend(str(item) for item in ids)
        return {"success": True}


class FileMonitorSecondTransferTestCase(unittest.TestCase):
    def setUp(self):
        receipts = tempfile.TemporaryDirectory()
        self.addCleanup(receipts.cleanup)
        config_patch = patch.object(file_monitor, "CONFIG_DIR", receipts.name)
        config_patch.start()
        self.addCleanup(config_patch.stop)

    def _make_file(self, directory: str, name: str, content: bytes) -> str:
        path = os.path.join(directory, name)
        with open(path, "wb") as f:
            f.write(content)
        return path

    def test_mid_copy_check_exception_falls_back_to_local_copy(self):
        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            content = b"abcdef123456"
            src = self._make_file(src_dir, "sample.bin", content)
            sha1 = file_monitor.compute_sha1(src)

            with patch.object(file_monitor, "log_message"):
                ok = file_monitor.perform_local_action(
                    src,
                    "sample.bin",
                    dst_dir,
                    "copy",
                    "rename",
                    enable_mid_copy_check=True,
                    client_115=_ExceptionClient(),
                    file_sha1=sha1,
                    file_size=len(content),
                    target="U_1_123",
                    check_interval=0,
                    chunk_size=1,
                    delete_source_after_transfer=False,
                )

            self.assertTrue(ok)
            self.assertTrue(os.path.exists(src))
            copied = os.path.join(dst_dir, "sample.bin")
            self.assertTrue(os.path.exists(copied))
            with open(copied, "rb") as f:
                self.assertEqual(f.read(), content)

    def test_mid_copy_hit_copy_and_delete_uses_115_completion_before_deleting_source(self):
        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            content = b"abcdefghij"
            src = self._make_file(src_dir, "episode.mkv", content)
            sha1 = file_monitor.compute_sha1(src)
            client = _HitClient(
                check_result={
                    "success": True,
                    "can_transfer": True,
                    "already_exists": True,
                    "transferred": False,
                    "file_id": "fid-123",
                },
                copy_result={
                    "success": True,
                    "transferred": True,
                },
            )

            with patch.object(file_monitor, "log_message"):
                ok = file_monitor.perform_local_action(
                    src,
                    "episode.mkv",
                    dst_dir,
                    "copy_and_delete",
                    "rename",
                    enable_mid_copy_check=True,
                    client_115=client,
                    file_sha1=sha1,
                    file_size=len(content),
                    target="U_1_999",
                    check_interval=0,
                    chunk_size=1,
                    delete_source_after_transfer=False,
                )

            self.assertTrue(ok)
            self.assertFalse(os.path.exists(src))
            self.assertEqual(len(client.copy_calls), 1)
            self.assertEqual(client.copy_calls[0]["target_cid"], "999")
            self.assertEqual(client.copy_calls[0]["file_name"], "episode.mkv")

    def _patch_cross_device(self, dst_dir):
        """伪装目标目录在另一设备上（st_dev+1），触发 move 的中途秒传检测路径。"""
        real_stat = os.stat

        def fake_stat(path, *args, **kwargs):
            result = real_stat(path, *args, **kwargs)
            if str(path).startswith(dst_dir):
                return os.stat_result((
                    result.st_mode, result.st_ino, result.st_dev + 1,
                    result.st_nlink, result.st_uid, result.st_gid,
                    result.st_size, result.st_atime, result.st_mtime,
                    result.st_ctime,
                ))
            return result

        return patch("os.stat", side_effect=fake_stat)

    def test_mid_copy_move_cross_device_copies_and_deletes_source(self):
        """move 跨设备回退走复制+删源，中途检测参与且完成后删除源文件。"""
        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            content = b"move-mid-check-payload"
            src = self._make_file(src_dir, "move_sample.mkv", content)
            sha1 = file_monitor.compute_sha1(src)
            client = _HitClient(check_result={
                "success": True,
                "can_transfer": False,
                "need_upload": True,
            })

            with self._patch_cross_device(dst_dir), patch.object(file_monitor, "log_message"):
                ok = file_monitor.perform_local_action(
                    src,
                    "move_sample.mkv",
                    dst_dir,
                    "move",
                    "rename",
                    enable_mid_copy_check=True,
                    client_115=client,
                    file_sha1=sha1,
                    file_size=len(content),
                    target="U_1_123",
                    check_interval=0,
                    chunk_size=1,
                    delete_source_after_transfer=False,
                )

            self.assertTrue(ok)
            self.assertFalse(os.path.exists(src))
            moved = os.path.join(dst_dir, "move_sample.mkv")
            self.assertTrue(os.path.exists(moved))
            with open(moved, "rb") as f:
                self.assertEqual(f.read(), content)
            self.assertEqual(len(client.copy_calls), 0)

    def test_mid_copy_move_hit_completes_via_115_and_deletes_source(self):
        """move 中途检测命中：停止本地复制，走 115 完成并删除源文件。"""
        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            content = b"move-hit-payload"
            src = self._make_file(src_dir, "move_hit.mkv", content)
            sha1 = file_monitor.compute_sha1(src)
            client = _HitClient(
                check_result={
                    "success": True,
                    "can_transfer": True,
                    "already_exists": True,
                    "transferred": False,
                    "file_id": "fid-move",
                },
                copy_result={
                    "success": True,
                    "transferred": True,
                },
            )

            with self._patch_cross_device(dst_dir), patch.object(file_monitor, "log_message"):
                ok = file_monitor.perform_local_action(
                    src,
                    "move_hit.mkv",
                    dst_dir,
                    "move",
                    "rename",
                    enable_mid_copy_check=True,
                    client_115=client,
                    file_sha1=sha1,
                    file_size=len(content),
                    target="U_1_123",
                    check_interval=0,
                    chunk_size=1,
                    delete_source_after_transfer=False,
                )

            self.assertTrue(ok)
            self.assertFalse(os.path.exists(src))
            self.assertEqual(len(client.copy_calls), 1)
            self.assertEqual(client.copy_calls[0]["target_cid"], "123")
            self.assertFalse(os.path.exists(os.path.join(dst_dir, "move_hit.mkv")))

    def test_mid_copy_move_same_device_keeps_fast_rename(self):
        """move 同设备（瞬时 rename）不启用中途检测，客户端不被调用。"""
        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            content = b"fast-move-payload"
            src = self._make_file(src_dir, "fast_move.mkv", content)
            sha1 = file_monitor.compute_sha1(src)

            class _CountingClient:
                def __init__(self):
                    self.calls = 0

                def check_file_exists(self, *args, **kwargs):
                    self.calls += 1
                    return {"success": True, "can_transfer": False, "need_upload": True}

            client = _CountingClient()
            with patch.object(file_monitor, "log_message"):
                ok = file_monitor.perform_local_action(
                    src,
                    "fast_move.mkv",
                    dst_dir,
                    "move",
                    "rename",
                    enable_mid_copy_check=True,
                    client_115=client,
                    file_sha1=sha1,
                    file_size=len(content),
                    target="U_1_123",
                    check_interval=0,
                    chunk_size=1,
                    delete_source_after_transfer=False,
                )

            self.assertTrue(ok)
            self.assertEqual(client.calls, 0)
            self.assertFalse(os.path.exists(src))
            self.assertTrue(os.path.exists(os.path.join(dst_dir, "fast_move.mkv")))

    def test_mid_copy_hit_with_115_completion_failure_falls_back_to_local_copy(self):
        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            content = b"abcdefghij1234567890"
            src = self._make_file(src_dir, "movie.mp4", content)
            sha1 = file_monitor.compute_sha1(src)
            client = _HitClient(
                check_result={
                    "success": True,
                    "can_transfer": True,
                    "already_exists": True,
                    "transferred": False,
                    "file_id": "fid-456",
                },
                copy_result={
                    "success": False,
                    "message": "copy failed",
                },
            )

            with patch.object(file_monitor, "log_message"):
                ok = file_monitor.perform_local_action(
                    src,
                    "movie.mp4",
                    dst_dir,
                    "copy",
                    "rename",
                    enable_mid_copy_check=True,
                    client_115=client,
                    file_sha1=sha1,
                    file_size=len(content),
                    target="U_1_321",
                    check_interval=0,
                    chunk_size=1,
                    delete_source_after_transfer=False,
                )

            self.assertTrue(ok)
            self.assertTrue(os.path.exists(src))
            copied = os.path.join(dst_dir, "movie.mp4")
            self.assertTrue(os.path.exists(copied))
            with open(copied, "rb") as f:
                self.assertEqual(f.read(), content)
            self.assertEqual(len(client.copy_calls), 1)

    def test_mid_copy_check_respects_skip_duplicate_strategy(self):
        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            content = b"new-content"
            src = self._make_file(src_dir, "sample.ass", content)
            existing = self._make_file(dst_dir, "sample.ass", b"existing-target")
            sha1 = file_monitor.compute_sha1(src)

            with patch.object(file_monitor, "log_message"):
                ok = file_monitor.perform_local_action(
                    src,
                    "sample.ass",
                    dst_dir,
                    "copy_and_delete",
                    "skip",
                    enable_mid_copy_check=True,
                    client_115=_ExceptionClient(),
                    file_sha1=sha1,
                    file_size=len(content),
                    target="U_1_123",
                    check_interval=0,
                    chunk_size=1,
                    delete_source_after_transfer=False,
                )

            self.assertTrue(ok)
            self.assertTrue(os.path.exists(src))
            with open(existing, "rb") as f:
                self.assertEqual(f.read(), b"existing-target")

    def test_initial_relogin_required_preserves_source_without_upload(self):
        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            content = b"episode-content"
            src = self._make_file(src_dir, "episode.mkv", content)
            client = _ReloginRequiredClient()
            task = {
                "enable_second_transfer": True,
                "enable_mid_copy_check": True,
                "mid_copy_check_interval": 0,
                "mid_copy_chunk_size": 1,
                "second_transfer_cooldown": 0,
                "target_cid": "123",
                "delete_source_after_transfer": False,
            }

            with patch.object(file_monitor, "log_message") as log_mock:
                result = file_monitor.process_stable_item(
                    src,
                    "episode.mkv",
                    dst_dir,
                    "copy",
                    "rename",
                    task,
                    True,
                    False,
                    {"size": len(content), "mtime": os.path.getmtime(src)},
                    client,
                    0.0,
                )

            self.assertFalse(result.get("success"))
            self.assertGreater(result["retry_after"], 0)
            self.assertTrue(os.path.exists(src))
            self.assertEqual(client.calls, 1)
            copied = os.path.join(dst_dir, "episode.mkv")
            self.assertFalse(os.path.exists(copied))
            joined_logs = "\n".join(str(call.args[0]) for call in log_mock.call_args_list if call.args)
            self.assertIn("请重新登录 115", joined_logs)
            self.assertIn("COOKIE_RELOGIN_REQUIRED", joined_logs)

    def test_initial_upload_init_restricted_preserves_source_without_upload(self):
        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            content = b"episode-content"
            src = self._make_file(src_dir, "episode.mkv", content)
            client = _UploadInitRestrictedClient()
            task = {
                "enable_second_transfer": True,
                "enable_mid_copy_check": True,
                "mid_copy_check_interval": 0,
                "mid_copy_chunk_size": 1,
                "second_transfer_cooldown": 0,
                "target_cid": "123",
                "delete_source_after_transfer": False,
            }

            with patch.object(file_monitor, "log_message") as log_mock:
                result = file_monitor.process_stable_item(
                    src,
                    "episode.mkv",
                    dst_dir,
                    "copy",
                    "rename",
                    task,
                    True,
                    False,
                    {"size": len(content), "mtime": os.path.getmtime(src)},
                    client,
                    0.0,
                )

            self.assertFalse(result.get("success"))
            self.assertGreater(result["retry_after"], 0)
            self.assertTrue(os.path.exists(src))
            self.assertEqual(client.calls, 1)
            copied = os.path.join(dst_dir, "episode.mkv")
            self.assertFalse(os.path.exists(copied))
            joined_logs = "\n".join(str(call.args[0]) for call in log_mock.call_args_list if call.args)
            self.assertIn("UPLOAD_INIT_RESTRICTED", joined_logs)

    def test_directory_move_uses_second_transfer_per_file_and_preserves_subdirectories(self):
        with tempfile.TemporaryDirectory() as src_parent, tempfile.TemporaryDirectory() as dst_dir:
            source = os.path.join(src_parent, "Series")
            season = os.path.join(source, "Season 01")
            os.makedirs(season)
            self._make_file(season, "hit.mkv", b"already in 115")
            self._make_file(season, "miss.srt", b"local subtitle")
            client = _DirectoryTransferClient()
            task = {
                "enable_second_transfer": True,
                "target_cid": "123",
                "second_transfer_cooldown": 0,
                "delete_source_after_transfer": True,
            }

            with patch.object(file_monitor, "log_message"):
                result = file_monitor.process_stable_item(
                    source,
                    "Series",
                    dst_dir,
                    "move",
                    "overwrite",
                    task,
                    False,
                    True,
                    file_monitor.get_directory_state(source),
                    client,
                    0.0,
                )

            self.assertTrue(result.get("success"))
            self.assertNotIn("filesystem_move", result)
            self.assertTrue(client.ensure_calls)
            self.assertTrue(client.check_calls)
            self.assertFalse(os.path.exists(source))
            copied_subtitle = os.path.join(dst_dir, "Series", "Season 01", "miss.srt")
            self.assertTrue(os.path.isfile(copied_subtitle))

    def test_directory_sync_never_deletes_configured_target_cid_when_remote_listing_is_empty(self):
        with tempfile.TemporaryDirectory() as src_parent, tempfile.TemporaryDirectory() as dst_dir:
            source = os.path.join(src_parent, "New Series")
            os.makedirs(source)
            self._make_file(source, "episode-01.mkv", b"first upload")
            self._make_file(source, "episode-02.mkv", b"second upload")
            client = _EmptyTargetDirectoryTransferClient()
            task = {
                "source_dir": src_parent,
                "enable_second_transfer": True,
                "target_cid": "configured-root-cid",
                "sync_remove_empty_subdirs": True,
                "delete_source_after_transfer": False,
            }

            with patch.object(file_monitor, "log_message"):
                result = file_monitor.process_stable_item(
                    source,
                    "New Series",
                    dst_dir,
                    "copy",
                    "overwrite",
                    task,
                    False,
                    True,
                    file_monitor.get_directory_state(source),
                    client,
                    0.0,
                )

            self.assertTrue(result.get("success"))
            self.assertEqual(client.deleted_ids, [])
            self.assertNotIn("configured-root-cid", client.deleted_ids)
            self.assertTrue(os.path.isfile(os.path.join(dst_dir, "New Series", "episode-01.mkv")))
            self.assertTrue(os.path.isfile(os.path.join(dst_dir, "New Series", "episode-02.mkv")))

    def test_single_file_directory_uses_filesystem_move_for_cd2_flatten(self):
        with tempfile.TemporaryDirectory() as src_parent, tempfile.TemporaryDirectory() as dst_dir:
            source = os.path.join(src_parent, "Single")
            os.makedirs(source)
            self._make_file(source, "489155.com@episode.mkv", b"already in 115")
            client = _HitClient(check_result={"need_upload": True})
            task = {
                "enable_second_transfer": True,
                "target_cid": "123",
                "delete_source_after_transfer": True,
                "sync_rename_rules": ["489155\\.com@=>"],
            }

            with patch.object(file_monitor, "log_message"):
                result = file_monitor.process_stable_item(
                    source,
                    "Single",
                    dst_dir,
                    "move",
                    "overwrite",
                    task,
                    False,
                    True,
                    file_monitor.get_directory_state(source),
                    client,
                    0.0,
                )

            self.assertTrue(result.get("success"))
            self.assertNotIn("filesystem_move", result)
            self.assertEqual(client.copy_calls, [])
            self.assertFalse(os.path.exists(source))
            self.assertTrue(os.path.exists(os.path.join(dst_dir, "episode.mkv")))

    def test_single_file_fallback_keeps_115_client_for_local_publish(self):
        """Regression: a秒传 miss must still publish through the 115 client.

        The single-file fallback used to omit ``client_115`` when calling
        ``perform_local_action``, so every CloudFS destination died with
        「未配置 115 客户端，无法确认上传完成」 and the same item failed each
        round while the user's 115 login was perfectly fine.
        """
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as dest:
            self._make_file(source, "only.mkv", b"only")
            client = _DirectoryTransferClient()
            with patch.object(file_monitor, "log_message"), \
                    patch.object(file_monitor, "perform_local_action", return_value=True) as copy:
                result = file_monitor._process_directory_with_second_transfer(
                    source, "TV", dest, "copy", "overwrite", {}, client, "123", []
                )
            self.assertTrue(result["success"])
            kwargs = copy.call_args.kwargs
            self.assertIs(kwargs["client_115"], client)
            self.assertTrue(kwargs["target"].startswith("U_1_"))
            self.assertTrue(kwargs["file_sha1"])
            self.assertGreater(kwargs["file_size"], 0)

    def test_single_alphanumeric_file_inherits_directory_name_before_second_transfer(self):
        with tempfile.TemporaryDirectory() as src_parent, tempfile.TemporaryDirectory() as dst_dir:
            source = os.path.join(src_parent, "完整影片标题")
            os.makedirs(source)
            self._make_file(source, "G2403.mp4", b"already in 115")
            client = _HitClient(check_result={"need_upload": True})
            task = {
                "enable_second_transfer": True,
                "target_cid": "123",
                "delete_source_after_transfer": True,
                "sync_inherit_parent_name_for_alnum_single_file": True,
            }

            with patch.object(file_monitor, "log_message"):
                result = file_monitor.process_stable_item(
                    source,
                    "完整影片标题",
                    dst_dir,
                    "move",
                    "overwrite",
                    task,
                    False,
                    True,
                    file_monitor.get_directory_state(source),
                    client,
                    0.0,
                )

            self.assertTrue(result.get("success"))
            self.assertFalse(os.path.exists(source))
            self.assertTrue(os.path.exists(os.path.join(dst_dir, "完整影片标题.mp4")))
            self.assertFalse(os.path.exists(os.path.join(dst_dir, "G2403.mp4")))

    def test_directory_api_failure_does_not_copy_or_hash(self):
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as dest:
            self._make_file(source, "one.mkv", b"one")
            self._make_file(source, "two.mkv", b"two")
            client = _DirectoryTransferClient()
            with patch.object(client, "ensure_folder_path", return_value={"success": False, "message": "登录超时，请重新登录"}), \
                    patch.object(file_monitor, "perform_local_action") as copy, \
                    patch.object(file_monitor, "compute_sha1") as sha, patch.object(file_monitor, "log_message"):
                result = file_monitor._process_directory_with_second_transfer(source, "TV", dest, "copy", "overwrite", {}, client, "123", [])
            self.assertFalse(result["success"])
            self.assertGreater(result["retry_after"], 0)
            copy.assert_not_called()
            sha.assert_not_called()

    def test_directory_retry_skips_successful_files_and_tracks_changes(self):
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as dest:
            first = self._make_file(source, "one.mkv", b"one")
            second = self._make_file(source, "two.mkv", b"two")
            client = _DirectoryTransferClient()
            task = {"enable_mid_copy_check": True, "mid_copy_check_interval": 7}
            def run():
                return file_monitor._process_directory_with_second_transfer(source, "TV", dest, "copy", "overwrite", task, client, "123", [])
            with patch.object(file_monitor, "log_message"), patch.object(file_monitor, "perform_local_action", side_effect=lambda path, *a, **kw: path == first):
                result = run()
            self.assertFalse(result["success"])
            with patch.object(file_monitor, "log_message"), patch.object(file_monitor, "perform_local_action", return_value=True) as copy:
                result = run()
            self.assertTrue(result["success"])
            self.assertEqual(result["skipped"], 1)
            self.assertEqual(copy.call_args.args[0], second)
            self.assertEqual(copy.call_count, 1)
            self.assertTrue(copy.call_args.kwargs["enable_mid_copy_check"])
            self.assertEqual(copy.call_args.kwargs["check_interval"], 7)
            self.assertTrue(copy.call_args.kwargs["file_sha1"])
            self.assertEqual(client.ensure_calls[0], ("123", ("TV",)))
            # New calls reload persisted receipts, including after a process restart.
            with patch.object(file_monitor, "log_message"), patch.object(file_monitor, "perform_local_action") as copy:
                self.assertEqual(run()["skipped"], 2)
                copy.assert_not_called()
            with open(first, "ab") as stream:
                stream.write(b"changed")
            with patch.object(file_monitor, "log_message"), patch.object(file_monitor, "perform_local_action", return_value=True) as copy:
                self.assertTrue(run()["success"])
                self.assertEqual(copy.call_count, 1)
                self.assertEqual(copy.call_args.args[0], first)

    def test_target_removed_during_hash_is_resolved_again_from_configured_root(self):
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as dest:
            self._make_file(source, "one.mkv", b"one")
            client = _DirectoryTransferClient()
            with patch.object(file_monitor, "log_message"), \
                    patch.object(client, "ensure_folder_path", side_effect=[
                        {"success": True, "cid": "old-root"},
                        {"success": True, "cid": "old-target"},
                        {"success": True, "cid": "fresh-target"},
                    ]) as ensure, patch.object(file_monitor, "perform_local_action", return_value=True):
                result = file_monitor._process_directory_with_second_transfer(source, "TV", dest, "copy", "overwrite", {}, client, "123", [])
            self.assertTrue(result["success"])
            self.assertEqual(client.check_calls, [("one.mkv", "U_1_fresh-target")])
            self.assertTrue(all(call.args == ("123", ["TV"]) for call in ensure.call_args_list))

    def test_changing_source_is_not_submitted_to_115(self):
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as dest:
            original = self._make_file(source, "one.mkv", b"one")
            client = _DirectoryTransferClient()
            def changing_hash(path):
                with open(path, "ab") as stream:
                    stream.write(b"still downloading")
                return "STALEHASH"
            with patch.object(file_monitor, "log_message"), patch.object(file_monitor, "compute_sha1", side_effect=changing_hash), \
                    patch.object(file_monitor, "perform_local_action") as copy:
                result = file_monitor._process_directory_with_second_transfer(source, "TV", dest, "copy", "overwrite", {}, client, "123", [])
            self.assertFalse(result["success"])
            self.assertEqual(client.check_calls, [])
            copy.assert_not_called()
            self.assertTrue(os.path.exists(original))

    def test_single_file_copy_preserves_source_and_directory_level(self):
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as dest:
            original = self._make_file(source, "one.mkv", b"one")
            with patch.object(file_monitor, "log_message"):
                result = file_monitor._process_directory_with_second_transfer(source, "TV", dest, "copy", "overwrite", {}, _DirectoryTransferClient(), "123", [])
            self.assertTrue(result["success"])
            self.assertTrue(os.path.exists(original))
            self.assertTrue(os.path.exists(os.path.join(dest, "TV", "one.mkv")))

    def test_multi_file_directory_applies_rename_rules_to_inner_files(self):
        with tempfile.TemporaryDirectory() as src_parent, tempfile.TemporaryDirectory() as dst_dir:
            source = os.path.join(src_parent, "国产成人")
            os.makedirs(source)
            self._make_file(source, "489155.com@【小羊爱吃草】第一集.mp4", b"one")
            self._make_file(source, "www.98T.la@【小羊爱吃草】第二集.mp4", b"two")
            task = {"sync_rename_rules": ["489155\\.com@=>", "www\\.98T\\.la@=>"]}

            with patch.object(file_monitor, "log_message"):
                result = file_monitor.process_stable_item(
                    source, "国产成人", dst_dir, "move", "overwrite", task,
                    False, True, file_monitor.get_directory_state(source), None, 0.0,
                )

            self.assertTrue(result.get("success"))
            target = os.path.join(dst_dir, "国产成人")
            self.assertEqual(sorted(os.listdir(target)), [
                "【小羊爱吃草】第一集.mp4", "【小羊爱吃草】第二集.mp4",
            ])


if __name__ == "__main__":
    unittest.main()
