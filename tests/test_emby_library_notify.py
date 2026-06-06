import unittest
from unittest.mock import patch

from app import app as app_module


class EmbyLibraryNotifyTestCase(unittest.TestCase):
    def _base_config(self):
        return {
            "wxpusher": {
                "enabled": True,
                "base_url": "https://wxpusher.zjiecode.com",
                "app_token": "wx-token",
                "uids": "UID_A,UID_B",
                "topic_ids": "",
                "timeout_seconds": 10,
            },
            "drama_calendar": {
                "emby_gap_fill": {
                    "base_url": "http://emby",
                    "api_key": "emby-key",
                    "user_id": "emby-user",
                    "library_ids": "",
                },
                "emby_library_notify": {
                    "enabled": True,
                    "interval_seconds": 60,
                    "recent_limit": 50,
                    "library_ids": "",
                    "item_types": "Movie,Episode",
                    "startup_baseline_only": True,
                    "summary_prefix": "Emby 新入库",
                },
            },
        }

    def test_wxpusher_payload_supports_multiple_uids_and_topics(self):
        payload, err = app_module._build_wxpusher_message_payload(
            {
                "enabled": True,
                "app_token": "token",
                "uids": "UID_1\nUID_2,UID_1",
                "topic_ids": "12, 13, bad, 12",
            },
            "hello",
            "summary" * 30,
        )

        self.assertEqual(err, "")
        self.assertEqual(payload["appToken"], "token")
        self.assertEqual(payload["uids"], ["UID_1", "UID_2"])
        self.assertEqual(payload["topicIds"], [12, 13])
        self.assertLessEqual(len(payload["summary"]), 96)

    def test_first_run_builds_baseline_without_sending(self):
        item = {
            "Id": "movie-1",
            "Type": "Movie",
            "Name": "家业",
            "ProductionYear": 2026,
            "DateCreated": "2026-06-06T01:02:03.0000000Z",
        }

        with patch.object(app_module, "_emby_resolve_user_id", return_value=("emby-user", "")), \
             patch.object(app_module, "_emby_fetch_recent_library_notify_items", return_value=([item], "")), \
             patch.object(app_module, "_load_emby_library_notify_state_data", return_value={
                 "initialized": False,
                 "seen_item_ids": [],
                 "last_seen_date_created": "",
                 "last_notified_items": [],
                 "updated_at": 0,
             }), \
             patch.object(app_module, "_save_emby_library_notify_state_data") as save_state, \
             patch.object(app_module, "_wxpusher_send_message") as send_message:
            result = app_module._run_emby_library_notify_once(self._base_config())

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["summary"]["notified"], 0)
        send_message.assert_not_called()
        saved = save_state.call_args.args[0]
        self.assertTrue(saved["initialized"])
        self.assertEqual(saved["seen_item_ids"], ["movie-1"])

    def test_new_item_sends_wxpusher_and_marks_seen(self):
        old_item = {
            "Id": "movie-old",
            "Type": "Movie",
            "Name": "旧片",
            "DateCreated": "2026-06-05T01:02:03Z",
        }
        new_item = {
            "Id": "movie-new",
            "Type": "Movie",
            "Name": "家业",
            "ProductionYear": 2026,
            "DateCreated": "2026-06-06T01:02:03Z",
            "MediaSources": [
                {
                    "Id": "source-1",
                    "Size": 1073741824,
                    "Container": "mkv",
                    "MediaStreams": [
                        {"Type": "Video", "Width": 3840, "Height": 2160, "Codec": "hevc"},
                        {"Type": "Audio", "Codec": "eac3"},
                    ],
                }
            ],
        }

        with patch.object(app_module, "_emby_resolve_user_id", return_value=("emby-user", "")), \
             patch.object(app_module, "_emby_fetch_recent_library_notify_items", return_value=([new_item, old_item], "")), \
             patch.object(app_module, "_load_emby_library_notify_state_data", return_value={
                 "initialized": True,
                 "seen_item_ids": ["movie-old"],
                 "last_seen_date_created": "2026-06-05T01:02:03Z",
                 "last_notified_items": [],
                 "updated_at": 0,
             }), \
             patch.object(app_module, "_save_emby_library_notify_state_data") as save_state, \
             patch.object(app_module, "_append_emby_manage_log"), \
             patch.object(app_module, "_wxpusher_send_message", return_value=(True, "ok")) as send_message:
            result = app_module._run_emby_library_notify_once(self._base_config())

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["summary"]["new"], 1)
        self.assertEqual(result["summary"]["notified"], 1)
        content = send_message.call_args.args[1]
        self.assertIn("标题: 家业 (2026)", content)
        self.assertIn("体积: 1.0 GB", content)
        self.assertIn("规格: 4K", content)
        saved = save_state.call_args.args[0]
        self.assertIn("movie-new", saved["seen_item_ids"])
        self.assertIn("movie-old", saved["seen_item_ids"])


if __name__ == "__main__":
    unittest.main()
