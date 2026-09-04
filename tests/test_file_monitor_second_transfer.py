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


class FileMonitorSecondTransferTestCase(unittest.TestCase):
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

    def test_initial_relogin_required_disables_mid_copy_recheck_and_logs_message(self):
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

            self.assertTrue(result.get("success"))
            self.assertEqual(client.calls, 1)
            copied = os.path.join(dst_dir, "episode.mkv")
            self.assertTrue(os.path.exists(copied))
            joined_logs = "\n".join(str(call.args[0]) for call in log_mock.call_args_list if call.args)
            self.assertIn("请重新登录 115", joined_logs)
            self.assertIn("COOKIE_RELOGIN_REQUIRED", joined_logs)

    def test_initial_upload_init_restricted_disables_mid_copy_recheck(self):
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

            self.assertTrue(result.get("success"))
            self.assertEqual(client.calls, 1)
            copied = os.path.join(dst_dir, "episode.mkv")
            self.assertTrue(os.path.exists(copied))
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

    def test_single_file_directory_uses_filesystem_move_for_cd2_flatten(self):
        with tempfile.TemporaryDirectory() as src_parent, tempfile.TemporaryDirectory() as dst_dir:
            source = os.path.join(src_parent, "Single")
            os.makedirs(source)
            self._make_file(source, "489155.com@episode.mkv", b"already in 115")
            client = _HitClient(check_result={})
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

    def test_single_alphanumeric_file_inherits_directory_name_before_second_transfer(self):
        with tempfile.TemporaryDirectory() as src_parent, tempfile.TemporaryDirectory() as dst_dir:
            source = os.path.join(src_parent, "完整影片标题")
            os.makedirs(source)
            self._make_file(source, "G2403.mp4", b"already in 115")
            client = _HitClient(check_result={})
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
