import os
import tempfile
import unittest
from unittest.mock import patch

import file_monitor


class _RecordingClient:
    """Target-account client that records check_file_exists calls."""

    def __init__(self, check_result):
        self.check_result = check_result
        self.check_calls = []

    def check_file_exists(self, file_sha1, file_size, file_name, **kwargs):
        self.check_calls.append(
            {
                "sha1": file_sha1,
                "size": file_size,
                "name": file_name,
                "file_path": kwargs.get("file_path"),
                "range_reader": kwargs.get("range_reader"),
            }
        )
        return dict(self.check_result)


class _SourceClient:
    """Source-account client serving a canned listing for every folder."""

    def __init__(self, items_by_cid):
        self.items_by_cid = items_by_cid
        self.listed_cids = []

    def list_folder_items(self, cid, limit=1150):
        self.listed_cids.append(cid)
        return {"success": True, "items": list(self.items_by_cid.get(str(cid), []))}


def _meta(name, sha1="api-sha1-deadbeef", size=1234, pickcode="pc-123", file_id="f-1"):
    return {
        "name": name,
        "is_dir": False,
        "id": file_id,
        "sha1": sha1,
        "size": size,
        "pickcode": pickcode,
    }


class SecondTransferApiMetaTests(unittest.TestCase):
    def test_api_meta_hit_skips_local_sha1_and_uses_pickcode_range_reader(self):
        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            content = b"episode-content"
            src = os.path.join(src_dir, "episode.mkv")
            with open(src, "wb") as f:
                f.write(content)
            source_client = _SourceClient({"src-cid": [_meta("episode.mkv")]})
            target_client = _RecordingClient(
                {
                    "success": True,
                    "can_transfer": True,
                    "already_exists": True,
                    "transferred": True,
                }
            )
            task = {
                "enable_second_transfer": True,
                "second_transfer_cooldown": 0,
                "target_cid": "123",
                "source_cid": "src-cid",
                "source_dir": src_dir,
                "source_client_115": source_client,
                "delete_source_after_transfer": False,
            }

            def _boom(_path, _chunk=8 * 1024 * 1024):
                raise AssertionError("compute_sha1 must not run when API metadata is available")

            with patch.object(file_monitor, "log_message"), patch.object(
                file_monitor, "compute_sha1", side_effect=_boom
            ):
                result = file_monitor.process_stable_item(
                    src,
                    "episode.mkv",
                    dst_dir,
                    "move",
                    "rename",
                    task,
                    True,
                    False,
                    {"size": len(content), "mtime": os.path.getmtime(src)},
                    target_client,
                    0.0,
                )

            self.assertTrue(result.get("success"))
            self.assertEqual(len(target_client.check_calls), 1)
            call = target_client.check_calls[0]
            self.assertEqual(call["sha1"], "api-sha1-deadbeef")
            self.assertEqual(call["size"], 1234)
            self.assertIsNone(call["file_path"])
            self.assertIsNotNone(call["range_reader"])
            self.assertFalse(os.path.exists(src), "move must delete the source after a second-transfer hit")

    def test_api_meta_walks_subdirectories_via_relpath(self):
        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            sub = os.path.join(src_dir, "LTX")
            os.makedirs(sub)
            src = os.path.join(sub, "nested.mkv")
            with open(src, "wb") as f:
                f.write(b"nested")
            source_client = _SourceClient(
                {
                    "root-cid": [{"name": "LTX", "is_dir": True, "id": "ltx-cid"}],
                    "ltx-cid": [_meta("nested.mkv", sha1="nested-sha1")],
                }
            )
            target_client = _RecordingClient(
                {
                    "success": True,
                    "can_transfer": True,
                    "already_exists": True,
                    "transferred": True,
                }
            )
            task = {
                "enable_second_transfer": True,
                "second_transfer_cooldown": 0,
                "target_cid": "123",
                "source_cid": "root-cid",
                "source_dir": src_dir,
                "source_client_115": source_client,
                "delete_source_after_transfer": False,
            }

            with patch.object(file_monitor, "log_message"):
                result = file_monitor.process_stable_item(
                    src,
                    "nested.mkv",
                    dst_dir,
                    "copy",
                    "rename",
                    task,
                    True,
                    False,
                    {"size": 6, "mtime": os.path.getmtime(src)},
                    target_client,
                    0.0,
                )

            self.assertTrue(result.get("success"))
            self.assertIn("root-cid", source_client.listed_cids)
            self.assertIn("ltx-cid", source_client.listed_cids)
            self.assertEqual(target_client.check_calls[0]["sha1"], "nested-sha1")

    def test_api_meta_miss_falls_back_to_local_sha1(self):
        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            content = b"fallback-content"
            src = os.path.join(src_dir, "episode.mkv")
            with open(src, "wb") as f:
                f.write(content)
            source_client = _SourceClient({"src-cid": []})
            target_client = _RecordingClient(
                {"success": True, "can_transfer": False, "need_upload": True}
            )
            task = {
                "enable_second_transfer": True,
                "second_transfer_cooldown": 0,
                "target_cid": "123",
                "source_cid": "src-cid",
                "source_dir": src_dir,
                "source_client_115": source_client,
                "delete_source_after_transfer": False,
            }

            with patch.object(file_monitor, "log_message"):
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
                    target_client,
                    0.0,
                )

            self.assertTrue(result.get("success"))
            self.assertEqual(len(target_client.check_calls), 1)
            self.assertEqual(target_client.check_calls[0]["sha1"], file_monitor.compute_sha1(src))
            copied = os.path.join(dst_dir, "episode.mkv")
            self.assertTrue(os.path.exists(copied))

    def test_api_meta_without_source_config_skips_shortcut(self):
        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            content = b"no-source-config"
            src = os.path.join(src_dir, "episode.mkv")
            with open(src, "wb") as f:
                f.write(content)
            target_client = _RecordingClient(
                {
                    "success": True,
                    "can_transfer": True,
                    "already_exists": True,
                    "transferred": True,
                }
            )
            expected_sha1 = file_monitor.compute_sha1(src)
            task = {
                "enable_second_transfer": True,
                "second_transfer_cooldown": 0,
                "target_cid": "123",
                "delete_source_after_transfer": False,
            }

            with patch.object(file_monitor, "log_message"):
                result = file_monitor.process_stable_item(
                    src,
                    "episode.mkv",
                    dst_dir,
                    "move",
                    "rename",
                    task,
                    True,
                    False,
                    {"size": len(content), "mtime": os.path.getmtime(src)},
                    target_client,
                    0.0,
                )

            self.assertTrue(result.get("success"))
            self.assertEqual(len(target_client.check_calls), 1)
            self.assertEqual(target_client.check_calls[0]["sha1"], expected_sha1)
            self.assertEqual(target_client.check_calls[0]["file_path"], src)
            self.assertFalse(os.path.exists(src))


if __name__ == "__main__":
    unittest.main()
