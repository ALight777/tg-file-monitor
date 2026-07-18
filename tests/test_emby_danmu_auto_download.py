import unittest
from unittest.mock import patch
from werkzeug.datastructures import MultiDict

import app.app as app_module


class _FakeResp:
    def __init__(self, status_code=202, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload if isinstance(payload, dict) else {}
        self.text = text or ""

    def json(self):
        return dict(self._payload)


class EmbyDanmuAutoDownloadTestCase(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()
        with app_module._DANMU_AUTO_DOWNLOAD_CACHE_LOCK:
            app_module._DANMU_AUTO_DOWNLOAD_SUCCESS_CACHE.clear()

    def _runtime_cfg(self, **overrides):
        danmu_cfg = app_module._default_danmu_auto_download_config()
        danmu_cfg.update(
            {
                "danmu_api_enabled": True,
                "danmu_api_base_url": "http://danmu.local",
                "danmu_api_key": "danmu-key",
                "danmu_webhook_api_key": "webhook-key",
                "danmu_webhook_cooldown_minutes": 0,
            }
        )
        danmu_cfg.update(overrides)
        return {
            "drama_calendar": {
                "emby_gap_fill": app_module._default_emby_gap_fill_config(),
                "danmu_auto_download": danmu_cfg,
            }
        }

    def test_normalize_danmu_auto_download_settings(self):
        cfg = app_module._normalize_danmu_auto_download_config(
            {
                "danmu_api_enabled": "true",
                "danmu_api_base_url": "http://danmu.local///",
                "danmu_api_key": "  key  ",
                "danmu_api_timeout_seconds": "999",
                "danmu_webhook_api_key": "  webhook  ",
                "danmu_webhook_cooldown_minutes": "-1",
                "danmu_trigger_detail_events": "ItemViewed, detail.opened",
                "danmu_trigger_play_events": "PlaybackStart, playback.start",
                "danmu_trigger_progress_events": "PlaybackProgress, playback.progress",
                "danmu_tv_download_scope": "episode",
                "danmu_next_episode_enabled": "on",
                "danmu_next_episode_progress_percent": "120",
            }
        )
        self.assertTrue(cfg.get("danmu_api_enabled"))
        self.assertEqual(cfg.get("danmu_api_base_url"), "http://danmu.local")
        self.assertEqual(cfg.get("danmu_api_key"), "key")
        self.assertEqual(cfg.get("danmu_api_timeout_seconds"), 120)
        self.assertEqual(cfg.get("danmu_webhook_api_key"), "webhook")
        self.assertEqual(cfg.get("danmu_webhook_cooldown_minutes"), 0)
        self.assertEqual(cfg.get("danmu_trigger_detail_events"), "ItemViewed,detail.opened")
        self.assertEqual(cfg.get("danmu_trigger_play_events"), "PlaybackStart,playback.start")
        self.assertEqual(cfg.get("danmu_trigger_progress_events"), "PlaybackProgress,playback.progress")
        self.assertEqual(cfg.get("danmu_tv_download_scope"), "single_episode")
        self.assertTrue(cfg.get("danmu_next_episode_enabled"))
        self.assertEqual(cfg.get("danmu_next_episode_progress_percent"), 99)

    def test_normalize_danmu_auto_download_settings_legacy_gap_fallback(self):
        cfg = app_module._normalize_danmu_auto_download_config(
            None,
            {
                "danmu_api_enabled": True,
                "danmu_api_base_url": "http://legacy.danmu",
                "danmu_api_key": "legacy-key",
                "danmu_webhook_api_key": "legacy-webhook",
            },
        )
        self.assertTrue(cfg.get("danmu_api_enabled"))
        self.assertEqual(cfg.get("danmu_api_base_url"), "http://legacy.danmu")
        self.assertEqual(cfg.get("danmu_api_key"), "legacy-key")
        self.assertEqual(cfg.get("danmu_webhook_api_key"), "legacy-webhook")

    def test_danmu_settings_form_saves_danmu_settings(self):
        form = MultiDict(
            {
                "drama_emby_base_url": "http://emby",
                "drama_emby_api_key": "emby-key",
                "drama_emby_user_id": "user-1",
                "drama_emby_library_ids": "lib1,lib2",
                "drama_danmu_api_enabled": "on",
                "drama_danmu_api_base_url": "http://danmu.local/",
                "drama_danmu_api_key": "danmu-key",
                "drama_danmu_webhook_api_key": "webhook-key",
                "drama_danmu_api_timeout_seconds": "30",
                "drama_danmu_webhook_cooldown_minutes": "180",
                "drama_danmu_trigger_detail_events": "ItemViewed, item.info",
                "drama_danmu_trigger_play_events": "PlaybackStart, playback.start",
                "drama_danmu_trigger_progress_events": "PlaybackProgress, playback.progress",
                "drama_danmu_tv_download_scope": "current_season",
                "drama_danmu_next_episode_enabled": "on",
                "drama_danmu_next_episode_progress_percent": "88",
            }
        )
        form.setlist("drama_danmu_excluded_library_id", ["lib-x", "lib-y"])
        with app_module.app.test_request_context("/emby_manage", method="POST", data=form):
            cfg = app_module._danmu_auto_download_cfg_from_form({})

        self.assertTrue(cfg.get("danmu_api_enabled"))
        self.assertEqual(cfg.get("danmu_api_base_url"), "http://danmu.local")
        self.assertEqual(cfg.get("danmu_api_key"), "danmu-key")
        self.assertEqual(cfg.get("danmu_webhook_api_key"), "webhook-key")
        self.assertEqual(cfg.get("danmu_api_timeout_seconds"), 30)
        self.assertEqual(cfg.get("danmu_webhook_cooldown_minutes"), 180)
        self.assertEqual(cfg.get("danmu_trigger_detail_events"), "ItemViewed,item.info")
        self.assertEqual(cfg.get("danmu_trigger_play_events"), "PlaybackStart,playback.start")
        self.assertEqual(cfg.get("danmu_trigger_progress_events"), "PlaybackProgress,playback.progress")
        self.assertEqual(cfg.get("danmu_tv_download_scope"), "current_season")
        self.assertTrue(cfg.get("danmu_next_episode_enabled"))
        self.assertEqual(cfg.get("danmu_next_episode_progress_percent"), 88)
        self.assertEqual(cfg.get("danmu_excluded_library_ids"), "lib-x,lib-y")

    def test_danmu_webhook_ignores_excluded_library(self):
        cfg = self._runtime_cfg(danmu_excluded_library_ids="lib-excluded")
        payload = {
            "Event": "PlaybackStart",
            "Item": {
                "Id": "movie-1",
                "Type": "Movie",
                "Name": "Excluded Movie",
                "CollectionFolderId": "lib-excluded",
            },
        }

        with patch.object(app_module, "load_config", return_value=cfg), patch.object(
            app_module,
            "_call_danmu_auto_import",
            side_effect=AssertionError("excluded library must not submit danmu task"),
        ):
            resp = self.client.post("/api/danmu_webhook/emby?api_key=webhook-key", json=payload)

        body = resp.get_json()
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(body.get("status"), "ignored")
        self.assertEqual(body.get("library_id"), "lib-excluded")

    def test_emby_settings_form_does_not_store_danmu_settings(self):
        form = MultiDict(
            {
                "drama_emby_base_url": "http://emby",
                "drama_emby_api_key": "emby-key",
                "drama_danmu_api_enabled": "on",
                "drama_danmu_api_base_url": "http://danmu.local/",
                "drama_danmu_api_key": "danmu-key",
            }
        )
        with app_module.app.test_request_context("/emby_manage", method="POST", data=form):
            cfg = app_module._emby_gap_cfg_from_form({})

        self.assertNotIn("danmu_api_enabled", cfg)
        self.assertNotIn("danmu_api_base_url", cfg)
        self.assertNotIn("danmu_api_key", cfg)

    def test_danmu_webhook_movie_playback_prefers_keyword_import(self):
        payload = {
            "Event": "playback.start",
            "Item": {
                "Type": "Movie",
                "Name": "Inception",
                "Id": "movie-1",
                "ProviderIds": {"Tmdb": "27205"},
            },
        }
        calls = []

        def fake_post(url, **kwargs):
            calls.append({"url": url, "params": dict(kwargs.get("params") or {})})
            return _FakeResp(202, {"message": "ok", "taskId": "task-1"})

        with patch.object(app_module, "load_config", return_value=self._runtime_cfg()), \
             patch.object(app_module, "_requests_post", side_effect=fake_post), \
             patch.object(app_module, "_append_emby_manage_log"), \
             patch.object(app_module, "_enrich_danmu_media_info_with_emby_detail", side_effect=lambda cfg, info: (info, "")):
            resp = self.client.post("/api/danmu_webhook/emby?api_key=webhook-key", json=payload)

        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data.get("success"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["url"], "http://danmu.local/api/control/import/auto")
        self.assertEqual(calls[0]["params"].get("searchType"), "keyword")
        self.assertEqual(calls[0]["params"].get("searchTerm"), "Inception")
        self.assertEqual(calls[0]["params"].get("mediaType"), "movie")
        self.assertEqual(calls[0]["params"].get("api_key"), "danmu-key")

    def test_danmu_webhook_tv_episode_submits_all_seasons(self):
        payload = {
            "Event": "playback.start",
            "Item": {
                "Type": "Episode",
                "SeriesName": "Three-Body",
                "SeriesId": "series-100",
                "ParentIndexNumber": 1,
                "IndexNumber": 2,
                "ProviderIds": {"Tmdb": "12345"},
            },
        }
        calls = []

        def fake_post(url, **kwargs):
            calls.append(dict(kwargs.get("params") or {}))
            return _FakeResp(202, {"message": "ok", "taskId": f"task-s{len(calls)}"})

        with patch.object(app_module, "load_config", return_value=self._runtime_cfg()), \
             patch.object(app_module, "_requests_post", side_effect=fake_post), \
             patch.object(app_module, "_append_emby_manage_log"), \
             patch.object(app_module, "_enrich_danmu_media_info_with_emby_detail", side_effect=lambda cfg, info: (info, "")), \
             patch.object(app_module, "_resolve_series_seasons_for_danmu", return_value=([1, 2, 3], "")):
            resp = self.client.post("/api/danmu_webhook/emby?api_key=webhook-key", json=payload)

        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data.get("success"))
        self.assertEqual(len(calls), 3)
        self.assertEqual([call.get("season") for call in calls], ["1", "2", "3"])
        self.assertTrue(all(call.get("searchType") == "keyword" for call in calls))
        self.assertTrue(all(call.get("searchTerm") == "Three-Body" for call in calls))
        self.assertTrue(all(call.get("mediaType") == "tv_series" for call in calls))

    def test_danmu_webhook_tv_episode_single_episode_scope(self):
        payload = {
            "Event": "playback.start",
            "Item": {
                "Type": "Episode",
                "SeriesName": "Three-Body",
                "SeriesId": "series-100",
                "ParentIndexNumber": 2,
                "IndexNumber": 8,
                "ProviderIds": {"Tmdb": "12345"},
            },
        }
        calls = []

        def fake_post(url, **kwargs):
            calls.append(dict(kwargs.get("params") or {}))
            return _FakeResp(202, {"message": "ok", "taskId": "task-ep"})

        cfg = self._runtime_cfg(danmu_tv_download_scope="single_episode")
        with patch.object(app_module, "load_config", return_value=cfg), \
             patch.object(app_module, "_requests_post", side_effect=fake_post), \
             patch.object(app_module, "_append_emby_manage_log"), \
             patch.object(app_module, "_enrich_danmu_media_info_with_emby_detail", side_effect=lambda cfg, info: (info, "")), \
             patch.object(app_module, "_resolve_series_seasons_for_danmu") as resolve_seasons:
            resp = self.client.post("/api/danmu_webhook/emby?api_key=webhook-key", json=payload)

        self.assertEqual(resp.status_code, 200)
        data = resp.get_json() or {}
        self.assertTrue(data.get("success"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].get("searchType"), "keyword")
        self.assertEqual(calls[0].get("season"), "2")
        self.assertEqual(calls[0].get("episode"), "8")
        resolve_seasons.assert_not_called()

    def test_danmu_webhook_tv_episode_current_season_scope(self):
        payload = {
            "Event": "playback.start",
            "Item": {
                "Type": "Episode",
                "SeriesName": "Three-Body",
                "SeriesId": "series-100",
                "ParentIndexNumber": 2,
                "IndexNumber": 8,
                "ProviderIds": {"Tmdb": "12345"},
            },
        }
        calls = []

        def fake_post(url, **kwargs):
            calls.append(dict(kwargs.get("params") or {}))
            return _FakeResp(202, {"message": "ok", "taskId": "task-s2"})

        cfg = self._runtime_cfg(danmu_tv_download_scope="current_season")
        with patch.object(app_module, "load_config", return_value=cfg), \
             patch.object(app_module, "_requests_post", side_effect=fake_post), \
             patch.object(app_module, "_append_emby_manage_log"), \
             patch.object(app_module, "_enrich_danmu_media_info_with_emby_detail", side_effect=lambda cfg, info: (info, "")), \
             patch.object(app_module, "_resolve_series_seasons_for_danmu") as resolve_seasons:
            resp = self.client.post("/api/danmu_webhook/emby?api_key=webhook-key", json=payload)

        self.assertEqual(resp.status_code, 200)
        data = resp.get_json() or {}
        self.assertTrue(data.get("success"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].get("searchType"), "keyword")
        self.assertEqual(calls[0].get("season"), "2")
        self.assertNotIn("episode", calls[0])
        resolve_seasons.assert_not_called()

    def test_danmu_webhook_progress_below_threshold_skips(self):
        payload = {
            "Event": "playback.progress",
            "Item": {
                "Type": "Episode",
                "SeriesName": "Three-Body",
                "SeriesId": "series-100",
                "ParentIndexNumber": 1,
                "IndexNumber": 2,
                "ProviderIds": {"Tmdb": "12345"},
            },
            "ProgressPercentage": 60,
        }
        calls = []

        def fake_post(url, **kwargs):
            calls.append(dict(kwargs.get("params") or {}))
            return _FakeResp(202, {"message": "ok", "taskId": "task-next"})

        cfg = self._runtime_cfg(
            danmu_next_episode_enabled=True,
            danmu_next_episode_progress_percent=85,
        )
        with patch.object(app_module, "load_config", return_value=cfg), \
             patch.object(app_module, "_requests_post", side_effect=fake_post), \
             patch.object(app_module, "_append_emby_manage_log"), \
             patch.object(app_module, "_enrich_danmu_media_info_with_emby_detail", side_effect=lambda cfg, info: (info, "")):
            resp = self.client.post("/api/danmu_webhook/emby?api_key=webhook-key", json=payload)

        self.assertEqual(resp.status_code, 202)
        data = resp.get_json() or {}
        self.assertEqual(data.get("status"), "skipped")
        self.assertEqual(len(calls), 0)

    def test_danmu_webhook_progress_submits_next_episode(self):
        payload = {
            "Event": "playback.progress",
            "Item": {
                "Type": "Episode",
                "SeriesName": "Three-Body",
                "SeriesId": "series-100",
                "ParentIndexNumber": 1,
                "IndexNumber": 2,
                "ProviderIds": {"Tmdb": "12345"},
            },
            "ProgressPercentage": 92,
        }
        calls = []

        def fake_post(url, **kwargs):
            calls.append(dict(kwargs.get("params") or {}))
            return _FakeResp(202, {"message": "ok", "taskId": "task-next"})

        cfg = self._runtime_cfg(
            danmu_next_episode_enabled=True,
            danmu_next_episode_progress_percent=85,
        )
        with patch.object(app_module, "load_config", return_value=cfg), \
             patch.object(app_module, "_requests_post", side_effect=fake_post), \
             patch.object(app_module, "_append_emby_manage_log"), \
             patch.object(app_module, "_resolve_next_episode_for_danmu", return_value=(1, 3, "")), \
             patch.object(app_module, "_enrich_danmu_media_info_with_emby_detail", side_effect=lambda cfg, info: (info, "")):
            resp = self.client.post("/api/danmu_webhook/emby?api_key=webhook-key", json=payload)

        self.assertEqual(resp.status_code, 200)
        data = resp.get_json() or {}
        self.assertTrue(data.get("success"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].get("season"), "1")
        self.assertEqual(calls[0].get("episode"), "3")
        self.assertEqual(calls[0].get("searchType"), "keyword")

    def test_danmu_webhook_movie_keyword_fallback_to_tmdb(self):
        payload = {
            "Event": "playback.start",
            "Item": {
                "Type": "Movie",
                "Name": "Inception",
                "Id": "movie-1",
                "ProviderIds": {"Tmdb": "27205"},
            },
        }
        calls = []

        def fake_post(url, **kwargs):
            params = dict(kwargs.get("params") or {})
            calls.append(params)
            if params.get("searchType") == "keyword":
                return _FakeResp(401, {"message": "keyword failed"})
            return _FakeResp(202, {"message": "ok", "taskId": "task-tmdb"})

        with patch.object(app_module, "load_config", return_value=self._runtime_cfg()), \
             patch.object(app_module, "_requests_post", side_effect=fake_post), \
             patch.object(app_module, "_append_emby_manage_log"), \
             patch.object(app_module, "_enrich_danmu_media_info_with_emby_detail", side_effect=lambda cfg, info: (info, "")):
            resp = self.client.post("/api/danmu_webhook/emby?api_key=webhook-key", json=payload)

        self.assertEqual(resp.status_code, 200)
        data = resp.get_json() or {}
        self.assertTrue(data.get("success"))
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].get("searchType"), "keyword")
        self.assertEqual(calls[1].get("searchType"), "tmdb")
        self.assertEqual(calls[1].get("searchTerm"), "27205")

    def test_danmu_webhook_cooldown_skips_second_call(self):
        payload = {
            "Event": "playback.start",
            "Item": {
                "Type": "Movie",
                "Name": "Inception",
                "Id": "movie-1",
                "ProviderIds": {"Tmdb": "27205"},
            },
        }
        calls = []

        def fake_post(url, **kwargs):
            calls.append(dict(kwargs.get("params") or {}))
            return _FakeResp(202, {"message": "ok", "taskId": "task-1"})

        cfg = self._runtime_cfg(danmu_webhook_cooldown_minutes=60)
        with patch.object(app_module, "load_config", return_value=cfg), \
             patch.object(app_module, "_requests_post", side_effect=fake_post), \
             patch.object(app_module, "_append_emby_manage_log"), \
             patch.object(app_module, "_enrich_danmu_media_info_with_emby_detail", side_effect=lambda cfg, info: (info, "")):
            first = self.client.post("/api/danmu_webhook/emby?api_key=webhook-key", json=payload)
            second = self.client.post("/api/danmu_webhook/emby?api_key=webhook-key", json=payload)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 202)
        second_data = second.get_json() or {}
        self.assertEqual(second_data.get("status"), "skipped")
        self.assertEqual(len(calls), 1)
