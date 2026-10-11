import unittest
from unittest.mock import patch

import app.app as app_module


class WatchCalendarTestCase(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()
        with self.client.session_transaction() as session:
            session["logged_in"] = True
        self.config = {
            "drama_calendar": {
                "tmdb_api_key": "tmdb-key",
                "tmdb_language": "zh-CN",
                "emby_gap_fill": {"base_url": "http://emby", "api_key": "emby-key"},
                "moviepilot_sync": {
                    "enabled": True,
                    "base_url": "http://moviepilot:3000",
                    "api_token": "mp-token",
                    "timeout_seconds": 10,
                },
            },
        }

    def test_month_range_starts_monday_and_ends_sunday(self):
        month = app_module._watch_calendar_month("2026-07")

        self.assertEqual(month["grid_start"].isoformat(), "2026-06-29")
        self.assertEqual(month["grid_end"].isoformat(), "2026-08-02")
        self.assertEqual(month["previous"], "2026-06")
        self.assertEqual(month["next"], "2026-08")

    def test_calendar_builds_tmdb_events_and_library_states(self):
        subscriptions = [
            {
                "id": 101,
                "name": "示例追剧",
                "type": "电视剧",
                "tmdbid": 12345,
                "season": 1,
                "year": "2026",
                "poster": "https://image.example/poster.jpg",
                "total_episode": 12,
                "lack_episode": 8,
                "last_update": "2026-07-16 12:00:00",
            },
            {"id": 102, "name": "电影忽略", "type": "电影", "tmdbid": 8},
        ]
        season_detail = {
            "episodes": [
                {"air_date": "2026-06-29", "episode_number": 2, "name": "第二集", "runtime": 45},
                {"air_date": "2026-07-03", "episode_number": 3, "name": "第三集", "runtime": 45},
                {"air_date": "2026-07-03", "episode_number": 4, "name": "第四集", "runtime": 46},
                {"air_date": "2026-07-10", "episode_number": 4, "name": "第四集"},
                {"air_date": "2026-07-10", "episode_number": 5, "name": "第五集"},
                {"air_date": "2026-07-17", "episode_number": 6, "name": "第六集"},
                {"air_date": "2026-08-03", "episode_number": 7, "name": "范围外"},
            ],
        }

        with patch.object(app_module, "_watch_calendar_subscription_items", return_value=(subscriptions, "")), \
             patch.object(app_module, "_drama_emby_library_states", return_value={"tv:12345:1": {"state": "partial", "episodes": [1, 2, 3, 4]}}), \
             patch.object(app_module, "_tmdb_fetch_tv_season_detail", return_value=season_detail):
            payload = app_module._build_watch_calendar_view(self.config, "2026-07", force_refresh=True)

        self.assertTrue(payload["success"])
        self.assertEqual(payload["summary"]["subscriptions"], 1)
        self.assertEqual(payload["summary"]["events"], 4)
        days = {day["date"]: day for day in payload["days"]}
        self.assertFalse(days["2026-06-29"]["in_month"])
        self.assertEqual(days["2026-07-03"]["events"][0]["episode_label"], "第3-4集")
        self.assertEqual(days["2026-07-03"]["events"][0]["state"], "complete")
        self.assertEqual(days["2026-07-10"]["events"][0]["state"], "partial")
        self.assertEqual(days["2026-07-17"]["events"][0]["state"], "none")
        self.assertNotIn("2026-08-03", days)

    def test_calendar_accepts_new_moviepilot_tmdb_identity_fields(self):
        subscriptions = [
            {'id': 1, 'name': '新版剧集', 'type': '电视剧', 'media_source': 'themoviedb', 'media_id': '123', 'season': 1},
            {'id': 2, 'name': '兼容别名', 'type': '电视剧', 'media_source': 'tmdb', 'media_id': '456', 'season': 2},
            {'id': 3, 'name': '豆瓣不能当 TMDB', 'type': '电视剧', 'media_source': 'douban', 'media_id': '789', 'season': 1},
            {'id': 4, 'name': '无来源不能猜测', 'type': '电视剧', 'media_id': '999', 'season': 1},
        ]
        season_detail = {'episodes': [{'air_date': '2026-07-10', 'episode_number': 1, 'name': '第一集'}]}
        with patch.object(app_module, '_watch_calendar_subscription_items', return_value=(subscriptions, '')), \
             patch.object(app_module, '_watch_calendar_local_titles', return_value=[]), \
             patch.object(app_module, '_drama_emby_library_states', return_value={}), \
             patch.object(app_module, '_tmdb_fetch_tv_season_detail', return_value=season_detail) as fetch:
            payload = app_module._build_watch_calendar_view(self.config, '2026-07', force_refresh=True)
        self.assertEqual(payload['summary']['subscriptions'], 2)
        self.assertEqual(payload['summary']['events'], 2)
        self.assertEqual({(call.args[1], call.args[2]) for call in fetch.call_args_list}, {('123', 1), ('456', 2)})
        day = next(day for day in payload['days'] if day['date'] == '2026-07-10')
        self.assertEqual({event['title'] for event in day['events']}, {'新版剧集', '兼容别名'})

    def test_calendar_reports_missing_configuration(self):
        with patch.object(app_module, "_watch_calendar_local_titles", return_value=[]):
            payload = app_module._build_watch_calendar_view({"drama_calendar": {}}, "2026-07", force_refresh=True)

        self.assertFalse(payload["success"])
        self.assertFalse(payload["configured"])
        self.assertIn("TMDB", payload["error"])

    def test_calendar_falls_back_to_local_titles_and_emby(self):
        config = {
            "drama_calendar": {
                "tmdb_api_key": "tmdb-key",
                "moviepilot_sync": {"enabled": False},
                "emby_gap_fill": {"base_url": "http://emby", "api_key": "emby-key"},
            },
        }
        local_subscriptions = [{
            "id": "local:123:1",
            "name": "本机追剧",
            "_local_title": "本机追剧",
            "type": "电视剧",
            "tmdbid": 123,
            "season": 1,
            "total_episode": 10,
            "lack_episode": None,
            "_library_known": False,
        }]
        season_detail = {
            "episodes": [{"air_date": "2026-07-03", "episode_number": 1, "name": "第一集"}],
        }

        with patch.object(app_module, "_watch_calendar_local_titles", return_value=["本机追剧"]), \
             patch.object(app_module, "_watch_calendar_local_subscription_items", return_value=(local_subscriptions, "")), \
             patch.object(app_module, "_drama_emby_library_states", return_value={"tv:123:1": {"state": "complete", "episodes": [1]}}), \
             patch.object(app_module, "_tmdb_fetch_tv_season_detail", return_value=season_detail):
            payload = app_module._build_watch_calendar_view(config, "2026-07", force_refresh=True)

        self.assertTrue(payload["success"])
        self.assertEqual(payload["source"], "local")
        self.assertEqual(payload["source_label"], "本机追剧白名单 + Emby")
        days = {day["date"]: day for day in payload["days"]}
        self.assertEqual(days["2026-07-03"]["events"][0]["state"], "complete")

    def test_calendar_refreshes_builtin_source_when_local_title_has_no_tmdb_match(self):
        config = {
            "drama_calendar": {
                "tmdb_api_key": "tmdb-key",
                "moviepilot_sync": {"enabled": False},
            },
        }
        refreshed_subscription = [{
            "id": "local:456:1",
            "name": "刷新剧集",
            "_local_title": "刷新剧集",
            "type": "电视剧",
            "tmdbid": 456,
            "season": 1,
            "total_episode": 8,
            "_library_known": False,
        }]
        season_detail = {
            "episodes": [{"air_date": "2026-07-08", "episode_number": 2, "name": "第二集"}],
        }

        with patch.object(app_module, "_watch_calendar_local_titles", return_value=["失效剧名"]), \
             patch.object(
                 app_module,
                 "_watch_calendar_local_subscription_items",
                 side_effect=[([], "未匹配"), (refreshed_subscription, "")],
             ) as local_items, \
             patch.object(app_module, "_run_drama_calendar_source_map", return_value=(True, {"calendar": ["刷新剧集"]}, "")), \
             patch.object(app_module, "_watch_calendar_emby_episode_map", return_value={}), \
             patch.object(app_module, "_tmdb_fetch_tv_season_detail", return_value=season_detail):
            payload = app_module._build_watch_calendar_view(config, "2026-07", force_refresh=True)

        self.assertTrue(payload["success"])
        self.assertEqual(payload["source"], "local")
        self.assertEqual(payload["source_label"], "本机追剧源")
        self.assertEqual(local_items.call_count, 2)

    def test_calendar_page_and_json_endpoint_render(self):
        response = self.client.get("/watch_calendar")
        body = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        self.assertIn("追剧日历", body)
        self.assertIn("watchCalendarGrid", body)
        self.assertIn("/api/watch_calendar", body)

        fake_payload = {
            "success": True,
            "month": "2026-07",
            "days": [],
            "summary": {},
        }
        with patch.object(app_module, "load_config", return_value=self.config), \
             patch.object(app_module, "_build_watch_calendar_view", return_value=fake_payload) as build:
            api_response = self.client.get("/api/watch_calendar?month=2026-07&refresh=1")

        self.assertEqual(api_response.status_code, 200)
        self.assertEqual(api_response.get_json()["month"], "2026-07")
        self.assertEqual(build.call_args.args[1], "2026-07")
        self.assertTrue(build.call_args.kwargs["force_refresh"])


if __name__ == "__main__":
    unittest.main()
