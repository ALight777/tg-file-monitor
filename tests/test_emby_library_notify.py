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
                    "episode_group_delay_seconds": 300,
                    "include_cover": True,
                    "image_base_url": "",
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
        self.assertEqual(payload["contentType"], 1)
        self.assertLessEqual(len(payload["summary"]), 96)

        html_payload, html_err = app_module._build_wxpusher_message_payload(
            {
                "enabled": True,
                "app_token": "token",
                "uids": "UID_1",
            },
            "<div>hello</div>",
            "summary",
            content_type=2,
        )

        self.assertEqual(html_err, "")
        self.assertEqual(html_payload["contentType"], 2)

    def test_wxpusher_html_uses_dark_mode_safe_inline_styles(self):
        content = app_module._emby_library_notify_html_from_lines(
            ["Emby 新入库", "标题: 家业"],
            cover_url="https://example.test/cover.jpg?a=1&b=2",
        )

        self.assertIn("background-color:#ffffff !important;", content)
        self.assertIn("color:#111827 !important;", content)
        self.assertIn(
            'style="font-size:16px;font-weight:600;margin:0 0 8px 0;color:#111827 !important;"',
            content,
        )
        self.assertIn('<span style="color:#111827 !important;">标题: 家业</span>', content)
        self.assertIn("https://example.test/cover.jpg?a=1&amp;b=2", content)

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
        self.assertEqual(send_message.call_args.kwargs.get("content_type"), 2)
        self.assertIn('<img src="http://emby/Items/movie-new/Images/Primary?api_key=emby-key', content)
        self.assertIn("标题: 家业 (2026)", content)
        self.assertIn("年份: 2026", content)
        self.assertIn("体积: 1.0 GB", content)
        self.assertIn("规格: 4K", content)
        saved = save_state.call_args.args[0]
        self.assertIn("movie-new", saved["seen_item_ids"])
        self.assertIn("movie-old", saved["seen_item_ids"])

    def test_episode_items_are_grouped_by_series_and_season(self):
        config = self._base_config()
        config["drama_calendar"]["emby_library_notify"]["episode_group_delay_seconds"] = 0
        episodes = [
            {
                "Id": f"episode-{idx}",
                "Type": "Episode",
                "Name": name,
                "ProductionYear": 2026,
                "SeriesId": "series-1",
                "SeriesName": "艾米丽在巴黎",
                "ParentIndexNumber": 5,
                "IndexNumber": idx,
                "DateCreated": f"2026-06-07T08:03:{10 + idx:02d}Z",
                "MediaSources": [
                    {
                        "Id": f"source-{idx}",
                        "Size": 1073741824,
                        "Container": "mkv",
                        "MediaStreams": [
                            {"Type": "Video", "Width": 1920, "Height": 1080, "Codec": "h264"},
                            {"Type": "Audio", "Codec": "aac"},
                        ],
                    }
                ],
            }
            for idx, name in (
                (2, "真真假假"),
                (3, "性事不顺"),
                (4, "第 4 集"),
            )
        ]

        with patch.object(app_module, "_emby_resolve_user_id", return_value=("emby-user", "")), \
             patch.object(app_module, "_emby_fetch_recent_library_notify_items", return_value=(list(reversed(episodes)), "")), \
             patch.object(app_module, "_load_emby_library_notify_state_data", return_value={
                 "initialized": True,
                 "seen_item_ids": [],
                 "last_seen_date_created": "",
                 "last_notified_items": [],
                 "updated_at": 0,
             }), \
             patch.object(app_module, "_save_emby_library_notify_state_data") as save_state, \
             patch.object(app_module, "_append_emby_manage_log"), \
             patch.object(app_module, "_wxpusher_send_message", return_value=(True, "ok")) as send_message:
            result = app_module._run_emby_library_notify_once(config)

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["summary"]["new"], 3)
        self.assertEqual(result["summary"]["notified"], 1)
        self.assertEqual(result["summary"]["notified_items"], 3)
        send_message.assert_called_once()
        content = send_message.call_args.args[1]
        wx_summary = send_message.call_args.args[2]
        self.assertEqual(send_message.call_args.kwargs.get("content_type"), 2)
        self.assertIn('<img src="http://emby/Items/series-1/Images/Primary?api_key=emby-key', content)
        self.assertIn("标题: 艾米丽在巴黎 (2026) S05 E02-E04 共3集", content)
        self.assertIn("年份: 2026", content)
        self.assertIn("总体积: 3.0 GB", content)
        self.assertIn("分集: E02 真真假假；E03 性事不顺；E04 第 4 集", content)
        self.assertIn("艾米丽在巴黎 (2026) S05 E02-E04 共3集", wx_summary)
        saved = save_state.call_args.args[0]
        self.assertEqual(set(saved["seen_item_ids"]), {"episode-2", "episode-3", "episode-4"})
        self.assertEqual(len(saved["seen_logical_keys"]), 3)

    def test_episode_repack_with_new_emby_id_is_skipped_by_logical_key(self):
        config = self._base_config()
        config["drama_calendar"]["emby_library_notify"]["episode_group_delay_seconds"] = 0
        old_item = {
            "Id": "episode-old",
            "Type": "Episode",
            "Name": "第 24 集",
            "ProductionYear": 2026,
            "SeriesId": "series-yaoyan",
            "SeriesName": "耀眼",
            "ParentIndexNumber": 1,
            "IndexNumber": 24,
            "DateCreated": "2026-06-09T04:12:48Z",
        }
        replacement_item = dict(old_item)
        replacement_item["Id"] = "episode-new"
        replacement_item["DateCreated"] = "2026-06-09T04:57:02Z"
        logical_key = app_module._emby_library_notify_logical_key(old_item)

        with patch.object(app_module, "_emby_resolve_user_id", return_value=("emby-user", "")), \
             patch.object(app_module, "_emby_fetch_recent_library_notify_items", return_value=([replacement_item], "")), \
             patch.object(app_module, "_load_emby_library_notify_state_data", return_value={
                 "initialized": True,
                 "seen_item_ids": ["episode-old"],
                 "seen_logical_keys": [logical_key],
                 "last_seen_date_created": "2026-06-09T04:12:48Z",
                 "last_notified_items": [],
                 "pending_episode_groups": {},
                 "updated_at": 0,
             }), \
             patch.object(app_module, "_save_emby_library_notify_state_data") as save_state, \
             patch.object(app_module, "_wxpusher_send_message") as send_message:
            result = app_module._run_emby_library_notify_once(config)

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["summary"]["new"], 0)
        self.assertEqual(result["summary"].get("pending_items"), 0)
        send_message.assert_not_called()
        saved = save_state.call_args.args[0]
        self.assertEqual(set(saved["seen_item_ids"]), {"episode-old", "episode-new"})
        self.assertIn(logical_key, saved["seen_logical_keys"])

    def test_episode_repack_is_skipped_by_legacy_notified_title(self):
        config = self._base_config()
        config["drama_calendar"]["emby_library_notify"]["episode_group_delay_seconds"] = 0
        replacement_item = {
            "Id": "episode-new",
            "Type": "Episode",
            "Name": "第 24 集",
            "ProductionYear": 2026,
            "SeriesId": "series-yaoyan",
            "SeriesName": "耀眼",
            "ParentIndexNumber": 1,
            "IndexNumber": 24,
            "DateCreated": "2026-06-09T04:57:02Z",
        }

        with patch.object(app_module, "_emby_resolve_user_id", return_value=("emby-user", "")), \
             patch.object(app_module, "_emby_fetch_recent_library_notify_items", return_value=([replacement_item], "")), \
             patch.object(app_module, "_load_emby_library_notify_state_data", return_value={
                 "initialized": True,
                 "seen_item_ids": ["episode-old"],
                 "last_seen_date_created": "2026-06-09T04:12:48Z",
                 "last_notified_items": [{
                     "item_id": "episode-old",
                     "title": "耀眼 (2026) S01 E24",
                     "notified_at": "2026-06-09 12:12:48",
                 }],
                 "pending_episode_groups": {},
                 "updated_at": 0,
             }), \
             patch.object(app_module, "_save_emby_library_notify_state_data") as save_state, \
             patch.object(app_module, "_wxpusher_send_message") as send_message:
            result = app_module._run_emby_library_notify_once(config)

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["summary"]["new"], 0)
        send_message.assert_not_called()
        saved = save_state.call_args.args[0]
        self.assertEqual(set(saved["seen_item_ids"]), {"episode-old", "episode-new"})
        self.assertIn(
            app_module._emby_library_notify_logical_key(replacement_item),
            saved["seen_logical_keys"],
        )

    def test_episode_group_waits_until_delay_after_last_new_episode(self):
        episodes = [
            {
                "Id": f"episode-{idx}",
                "Type": "Episode",
                "Name": name,
                "ProductionYear": 2026,
                "SeriesId": "series-1",
                "SeriesName": "艾米丽在巴黎",
                "ParentIndexNumber": 5,
                "IndexNumber": idx,
                "DateCreated": f"2026-06-07T08:03:{10 + idx:02d}Z",
                "MediaSources": [{"Id": f"source-{idx}", "Size": 1073741824}],
            }
            for idx, name in ((2, "真真假假"), (3, "性事不顺"))
        ]
        pending_key = app_module._emby_library_notify_episode_group_key(episodes[0])

        with patch.object(app_module, "_emby_resolve_user_id", return_value=("emby-user", "")), \
             patch.object(app_module, "_emby_fetch_recent_library_notify_items", return_value=(list(reversed(episodes)), "")), \
             patch.object(app_module, "_load_emby_library_notify_state_data", return_value={
                 "initialized": True,
                 "seen_item_ids": [],
                 "last_seen_date_created": "",
                 "last_notified_items": [],
                 "pending_episode_groups": {},
                 "updated_at": 0,
             }), \
             patch.object(app_module, "_save_emby_library_notify_state_data") as save_state, \
             patch.object(app_module, "_wxpusher_send_message") as send_message, \
             patch.object(app_module.time, "time", return_value=1000.0):
            result = app_module._run_emby_library_notify_once(self._base_config())

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["summary"]["new"], 2)
        self.assertEqual(result["summary"]["pending_items"], 2)
        self.assertEqual(result["summary"]["notified"], 0)
        send_message.assert_not_called()
        saved = save_state.call_args.args[0]
        self.assertEqual(saved["seen_item_ids"], [])
        self.assertIn(pending_key, saved["pending_episode_groups"])

        pending_state = saved["pending_episode_groups"]
        with patch.object(app_module, "_emby_resolve_user_id", return_value=("emby-user", "")), \
             patch.object(app_module, "_emby_fetch_recent_library_notify_items", return_value=(list(reversed(episodes)), "")), \
             patch.object(app_module, "_load_emby_library_notify_state_data", return_value={
                 "initialized": True,
                 "seen_item_ids": [],
                 "last_seen_date_created": "",
                 "last_notified_items": [],
                 "pending_episode_groups": pending_state,
                 "updated_at": 0,
             }), \
             patch.object(app_module, "_save_emby_library_notify_state_data") as save_state_ready, \
             patch.object(app_module, "_append_emby_manage_log"), \
             patch.object(app_module, "_wxpusher_send_message", return_value=(True, "ok")) as send_message_ready, \
             patch.object(app_module.time, "time", return_value=1301.0):
            ready_result = app_module._run_emby_library_notify_once(self._base_config())

        self.assertEqual(ready_result["status"], "success")
        self.assertEqual(ready_result["summary"]["new"], 0)
        self.assertEqual(ready_result["summary"]["notified"], 1)
        self.assertEqual(ready_result["summary"]["notified_items"], 2)
        send_message_ready.assert_called_once()
        content = send_message_ready.call_args.args[1]
        self.assertEqual(send_message_ready.call_args.kwargs.get("content_type"), 2)
        self.assertIn("标题: 艾米丽在巴黎 (2026) S05 E02-E03 共2集", content)
        saved_ready = save_state_ready.call_args.args[0]
        self.assertEqual(set(saved_ready["seen_item_ids"]), {"episode-2", "episode-3"})
        self.assertEqual(saved_ready["pending_episode_groups"], {})


if __name__ == "__main__":
    unittest.main()
