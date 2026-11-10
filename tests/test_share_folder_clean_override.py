# -*- coding: utf-8 -*-
"""频道级目录名清洗三态覆盖（跟随全局/开/关）的链路测试。"""

import unittest
from unittest.mock import patch

from app import bot_monitor


class _FakeClient:
    def __init__(self, folder_id="123", folder_name="玫瑰战争4K HDR 高码率"):
        self._item = {"id": folder_id, "name": folder_name, "is_dir": True}
        self.renames = []

    def list_folder_items(self, cid, limit=200):
        return {"success": True, "items": [self._item]}

    def rename_item(self, item_id, new_name):
        self.renames.append((item_id, new_name))
        return {"success": True}


class ShareFolderCleanOverrideTestCase(unittest.TestCase):
    def _items(self, name="玫瑰战争4K HDR 高码率"):
        return [{"id": "s1", "name": name, "is_dir": True}]

    def test_override_off_skips_even_when_globally_enabled(self):
        client = _FakeClient()
        cfg = {"share_folder_clean": {"enabled": True}}
        with patch.object(bot_monitor, "get_115_client", return_value=(client, "")):
            renames = bot_monitor._clean_received_115_share_folders_sync(cfg, "999", self._items(), "off")
        self.assertEqual(renames, [])
        self.assertEqual(client.renames, [])

    def test_override_on_forces_even_when_globally_disabled(self):
        client = _FakeClient()
        cfg = {"share_folder_clean": {"enabled": False, "append_year": False}}
        with patch.object(bot_monitor, "get_115_client", return_value=(client, "")):
            renames = bot_monitor._clean_received_115_share_folders_sync(cfg, "999", self._items(), "on")
        self.assertEqual(renames, [("玫瑰战争4K HDR 高码率", "玫瑰战争")])
        self.assertEqual(client.renames, [("123", "玫瑰战争")])

    def test_empty_override_follows_global_enabled(self):
        client = _FakeClient()
        cfg = {"share_folder_clean": {"enabled": True, "append_year": False}}
        with patch.object(bot_monitor, "get_115_client", return_value=(client, "")):
            renames = bot_monitor._clean_received_115_share_folders_sync(cfg, "999", self._items(), "")
        self.assertEqual(renames, [("玫瑰战争4K HDR 高码率", "玫瑰战争")])

    def test_empty_override_follows_global_disabled(self):
        client = _FakeClient()
        cfg = {"share_folder_clean": {"enabled": False}}
        with patch.object(bot_monitor, "get_115_client", return_value=(client, "")):
            renames = bot_monitor._clean_received_115_share_folders_sync(cfg, "999", self._items(), "")
        self.assertEqual(renames, [])
        self.assertEqual(client.renames, [])

    def test_invalid_override_value_falls_back_to_global(self):
        client = _FakeClient()
        cfg = {"share_folder_clean": {"enabled": False}}
        with patch.object(bot_monitor, "get_115_client", return_value=(client, "")):
            renames = bot_monitor._clean_received_115_share_folders_sync(cfg, "999", self._items(), "bogus")
        self.assertEqual(renames, [])

    def test_clean_name_unchanged_means_no_rename(self):
        client = _FakeClient(folder_name="玫瑰战争")
        cfg = {"share_folder_clean": {"enabled": True}}
        with patch.object(bot_monitor, "get_115_client", return_value=(client, "")):
            renames = bot_monitor._clean_received_115_share_folders_sync(cfg, "999", self._items("玫瑰战争"), "")
        self.assertEqual(renames, [])

    def test_missing_target_cid_skips(self):
        cfg = {"share_folder_clean": {"enabled": True}}
        renames = bot_monitor._clean_received_115_share_folders_sync(cfg, "", self._items(), "on")
        self.assertEqual(renames, [])


class ForwardedChannelOverrideTestCase(unittest.TestCase):
    def test_entry_value_parsing(self):
        entry = {"channel_id": 1, "share_folder_clean": "off"}
        with patch.object(bot_monitor, "_forwarded_channel_entry", return_value=entry):
            self.assertEqual(bot_monitor._forwarded_channel_share_folder_clean({}, object()), "off")
        entry["share_folder_clean"] = "ON"
        with patch.object(bot_monitor, "_forwarded_channel_entry", return_value=entry):
            self.assertEqual(bot_monitor._forwarded_channel_share_folder_clean({}, object()), "on")
        entry["share_folder_clean"] = "bogus"
        with patch.object(bot_monitor, "_forwarded_channel_entry", return_value=entry):
            self.assertEqual(bot_monitor._forwarded_channel_share_folder_clean({}, object()), "")
        with patch.object(bot_monitor, "_forwarded_channel_entry", return_value=None):
            self.assertEqual(bot_monitor._forwarded_channel_share_folder_clean({}, object()), "")


class GetShareFolderCleanConfigTestCase(unittest.TestCase):
    def test_defaults(self):
        cfg = bot_monitor._get_share_folder_clean_config({})
        self.assertTrue(cfg["enabled"])
        self.assertTrue(cfg["append_year"])

    def test_string_flags(self):
        cfg = bot_monitor._get_share_folder_clean_config({"share_folder_clean": {"enabled": "off", "append_year": "0"}})
        self.assertFalse(cfg["enabled"])
        self.assertFalse(cfg["append_year"])


if __name__ == "__main__":
    unittest.main()
