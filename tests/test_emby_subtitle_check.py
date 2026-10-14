import unittest
from unittest.mock import patch
from werkzeug.datastructures import MultiDict

import app.app as app_module


class EmbySubtitleCheckTestCase(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()
        with self.client.session_transaction() as session:
            session["logged_in"] = True

    def test_subtitle_check_tab_is_removed(self):
        with patch.object(app_module, "load_config", return_value={}):
            response = self.client.get("/emby_manage?tab=subtitle")

        body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        # 页签已改为「仅图标 + 文字」紧凑 pill（0.11.9 起去掉 emoji）
        self.assertIn("bi bi-speedometer2", body)
        self.assertIn("数据看板", body)
        self.assertNotIn("电视剧字幕检查", body)
        self.assertNotIn("tab=subtitle", body)

    def test_legacy_subtitle_actions_do_not_run(self):
        with patch.object(app_module, "load_config", return_value={}), \
             patch.object(app_module, "_start_emby_subtitle_check_background") as start_mock, \
             patch.object(app_module, "_stop_emby_subtitle_check") as stop_mock, \
             patch.object(app_module, "save_config") as save_mock:
            response = self.client.post(
                "/emby_manage",
                data={"action": "run_emby_subtitle_check"},
                follow_redirects=False,
            )

        self.assertEqual(response.status_code, 302)
        self.assertIn("tab=dashboard", response.headers.get("Location", ""))
        start_mock.assert_not_called()
        stop_mock.assert_not_called()
        save_mock.assert_not_called()

    def test_normalize_emby_subtitle_check_config(self):
        cfg = app_module._normalize_emby_subtitle_check_config(
            {
                "enabled": "true",
                "auto_download": "on",
                "library_ids": "lib1, lib2,lib1",
                "max_series": "0",
                "max_episodes_per_series": "-1",
                "max_episodes_total": "500000",
                "request_timeout_seconds": "2",
                "search_languages": "chi, zho, zh-CN",
                "prefer_perfect_match": "0",
            }
        )
        self.assertTrue(cfg.get("enabled"))
        self.assertTrue(cfg.get("auto_download"))
        self.assertEqual(cfg.get("library_ids"), "lib1,lib2")
        self.assertEqual(cfg.get("max_series"), 0)
        self.assertEqual(cfg.get("max_episodes_per_series"), 0)
        self.assertEqual(cfg.get("max_episodes_total"), 200000)
        self.assertEqual(cfg.get("request_timeout_seconds"), 5)
        self.assertEqual(cfg.get("search_languages"), "chi,zho,zh-CN")
        self.assertFalse(cfg.get("prefer_perfect_match"))

    def test_emby_subtitle_check_cfg_from_form(self):
        form = MultiDict(
            [
                ("drama_emby_subtitle_enabled", "on"),
                ("drama_emby_subtitle_auto_download", "on"),
                ("drama_emby_subtitle_prefer_perfect_match", "on"),
                ("drama_emby_subtitle_library_id", "lib-tv-1"),
                ("drama_emby_subtitle_library_id", "lib-tv-2"),
                ("drama_emby_subtitle_max_series", "120"),
                ("drama_emby_subtitle_max_episodes_per_series", "24"),
                ("drama_emby_subtitle_max_episodes_total", "1800"),
                ("drama_emby_subtitle_request_timeout_seconds", "40"),
                ("drama_emby_subtitle_search_languages", "chi,zh-CN"),
            ]
        )
        with app_module.app.test_request_context("/emby_manage", method="POST", data=form):
            cfg = app_module._emby_subtitle_check_cfg_from_form({})
        self.assertTrue(cfg.get("enabled"))
        self.assertTrue(cfg.get("auto_download"))
        self.assertTrue(cfg.get("prefer_perfect_match"))
        self.assertEqual(cfg.get("library_ids"), "lib-tv-1,lib-tv-2")
        self.assertEqual(cfg.get("max_series"), 120)
        self.assertEqual(cfg.get("max_episodes_per_series"), 24)
        self.assertEqual(cfg.get("max_episodes_total"), 1800)
        self.assertEqual(cfg.get("request_timeout_seconds"), 40)
        self.assertEqual(cfg.get("search_languages"), "chi,zh-CN")

    def test_episode_subtitle_snapshot_classification(self):
        item = {
            "MediaSources": [
                {
                    "Id": "src-1",
                    "MediaStreams": [
                        {
                            "Type": "Subtitle",
                            "Language": "chi",
                            "Codec": "ass",
                            "IsExternal": False,
                            "DeliveryMethod": "Embed",
                            "IsTextSubtitleStream": True,
                        },
                        {
                            "Type": "Subtitle",
                            "Language": "eng",
                            "Codec": "srt",
                            "IsExternal": True,
                            "DeliveryMethod": "External",
                            "IsTextSubtitleStream": True,
                        },
                        {
                            "Type": "Subtitle",
                            "Language": "zho",
                            "Codec": "pgs",
                            "IsExternal": False,
                            "DeliveryMethod": "Encode",
                            "IsTextSubtitleStream": False,
                        },
                    ],
                }
            ]
        }
        snapshot = app_module._emby_episode_subtitle_snapshot(item)
        self.assertTrue(snapshot.get("has_chinese"))
        self.assertEqual(snapshot.get("counts", {}).get("内封"), 1)
        self.assertEqual(snapshot.get("counts", {}).get("外挂"), 1)
        self.assertEqual(snapshot.get("counts", {}).get("内嵌"), 1)
        self.assertEqual(snapshot.get("chinese_counts", {}).get("内封"), 1)
        self.assertEqual(snapshot.get("chinese_counts", {}).get("内嵌"), 1)
        self.assertEqual(snapshot.get("chinese_counts", {}).get("外挂"), 0)

    def test_pick_best_remote_subtitle_prefers_hash_match(self):
        candidates = [
            {"Id": "a", "Name": "普通字幕", "DownloadCount": 999, "IsHashMatch": False},
            {"Id": "b", "Name": "精确匹配", "DownloadCount": 10, "IsHashMatch": True},
        ]
        best = app_module._emby_pick_best_remote_subtitle(candidates, prefer_perfect_match=True)
        self.assertEqual(best.get("Id"), "b")


if __name__ == "__main__":
    unittest.main()
