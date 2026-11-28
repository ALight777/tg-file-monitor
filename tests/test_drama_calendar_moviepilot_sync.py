import json
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts import update_drama_calendar_env as drama_env
from scripts.update_drama_calendar_env import (
    _collect_added_titles,
    _guard_moviepilot_tv_subscription_states,
    _remove_moviepilot_subscriptions_by_titles,
    _resolve_tmdb_tv_identity_for_sync,
    _sync_moviepilot_subscriptions,
)


def _read_json(path):
    """按路径重开文件读取（save_library 走原子替换，旧句柄会读到过期 inode）。"""
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _mock_json_response(status_code, payload=None, text=""):
    resp = Mock()
    resp.status_code = status_code
    if isinstance(payload, Exception):
        resp.json.side_effect = payload
    else:
        resp.json.return_value = payload
    resp.text = text
    return resp


class DramaLibraryFinishedMarkTestCase(unittest.TestCase):
    """完结检出回写总名单：海报墙「完结保留 N 天」角标依赖 status/finished_at。"""

    def _write_library(self, items):
        tmp = tempfile.NamedTemporaryFile("w+", suffix=".json", delete=False)
        json.dump({"version": 1, "items": items, "blacklist": []}, tmp, ensure_ascii=False)
        tmp.close()
        return tmp.name

    def test_sink_marks_finished_and_keeps_detected_finished(self):
        path = self._write_library([
            {"title": "完结剧", "tmdbid": 101, "media_type": "tv", "category": "tv", "year": "2020",
             "sources": ["calendar"], "aliases": [], "added_at": "2026-01-01 00:00:00",
             "status": "ongoing", "finished_at": None},
            {"title": "复播剧", "tmdbid": 102, "media_type": "tv", "category": "tv", "year": "2019",
             "sources": ["calendar"], "aliases": [], "added_at": "2026-01-01 00:00:00",
             "status": "finished", "finished_at": "2026-02-01 00:00:00"},
        ])
        summary = drama_env._update_drama_library_from_sources(
            path,
            ["完结剧", "复播剧"],
            {"calendar": ["完结剧", "复播剧"]},
            ["calendar"],
            dry_run=False,
            finished_map={"完结剧": "2026-10-15"},
        )
        self.assertEqual(summary.get("marked_finished"), 1)
        data = _read_json(path)
        items = {i["title"]: i for i in data["items"]}
        # 检出完结：标记 finished + finished_at 用 TMDB 完结日期（保留天数从该日期倒计）
        self.assertEqual(items["完结剧"]["status"], "finished")
        self.assertEqual(items["完结剧"]["finished_at"], "2026-10-15 00:00:00")
        # 本次完结检查未命中的旧 finished 条目：复活 ongoing（复播/续订场景）
        self.assertEqual(items["复播剧"]["status"], "ongoing")
        self.assertIsNone(items["复播剧"]["finished_at"])

    def test_sink_finished_map_matches_alias(self):
        path = self._write_library([
            {"title": "伊甸之东", "tmdbid": 20960, "media_type": "tv", "category": "tv", "year": "2008",
             "sources": ["calendar"], "aliases": ["伊甸园之东"], "added_at": "2026-01-01 00:00:00",
             "status": "ongoing", "finished_at": None},
        ])
        drama_env._update_drama_library_from_sources(
            path,
            ["伊甸园之东"],
            {"calendar": ["伊甸园之东"]},
            ["calendar"],
            dry_run=False,
            finished_map={"伊甸园之东": "2026-10-01"},
        )
        data = _read_json(path)
        self.assertEqual(data["items"][0]["status"], "finished")
        self.assertEqual(data["items"][0]["finished_at"], "2026-10-01 00:00:00")


    def test_collect_library_titles_excludes_finished_no_mp_readd_loop(self):
        """完结保留期内的条目不得再进 MP 同步名单，否则 MP 删订阅->调度又加回形成循环。"""
        path = self._write_library([
            {"title": "完结保留剧", "tmdbid": 101, "media_type": "tv", "category": "tv", "year": "2020",
             "sources": ["calendar"], "aliases": [], "added_at": "2026-01-01 00:00:00",
             "status": "finished", "finished_at": "2026-10-18 00:00:00"},
            {"title": "在播剧", "tmdbid": 102, "media_type": "tv", "category": "tv", "year": "2026",
             "sources": ["calendar"], "aliases": [], "added_at": "2026-01-01 00:00:00",
             "status": "ongoing", "finished_at": None},
        ])
        self.assertEqual(drama_env._collect_library_titles(path), ["在播剧"])
        self.assertEqual(
            sorted(drama_env._collect_library_titles(path, include_finished=True)),
            ["在播剧", "完结保留剧"])


    def test_match_terms_include_finished_for_tg_monitor(self):
        """TG 频道监控（match_terms/build_match_regex）继续命中完结保留条目，MP 同步（active_items 默认）排除。"""
        from app import drama_library
        path = self._write_library([
            {"title": "完结保留剧", "tmdbid": 101, "media_type": "tv", "category": "tv", "year": "2020",
             "sources": ["calendar"], "aliases": ["完结剧别名"], "added_at": "2026-01-01 00:00:00",
             "status": "finished", "finished_at": "2026-10-18 00:00:00"},
            {"title": "在播剧", "tmdbid": 102, "media_type": "tv", "category": "tv", "year": "2026",
             "sources": ["calendar"], "aliases": [], "added_at": "2026-01-01 00:00:00",
             "status": "ongoing", "finished_at": None},
        ])
        data = drama_library.load_library(path)
        # TG 监控链：完结保留条目仍参与频道匹配（含别名）
        self.assertEqual(sorted(drama_library.match_terms(data)), ["在播剧", "完结保留剧", "完结剧别名"])
        self.assertIn("完结保留剧", drama_library.build_match_regex(data))
        # MP 同步链：默认排除完结
        self.assertEqual([i["title"] for i in drama_library.active_items(data)], ["在播剧"])
        self.assertEqual(
            sorted(i["title"] for i in drama_library.active_items(data, include_finished=True)),
            ["在播剧", "完结保留剧"])


class TmdbStaleFinishedTestCase(unittest.TestCase):
    """末集停播判完结：TMDB 把已完结剧挂成 Returning Series 时（如黑岛监狱 S1E16
    播完 21 天 status 仍是在播），末集播出超 N 天且无下一集排期 → 视为完结。"""

    def _mock_tmdb(self, detail):
        def fake_get(url, params=None, headers=None, timeout=8):
            resp = Mock()
            resp.status_code = 200
            resp.content = b'{}'
            if 'search/tv' in url:
                query = (params or {}).get('query') or '黑岛监狱'
                resp.json.return_value = {"results": [{
                    "id": 335024, "name": query, "original_name": query,
                    "first_air_date": "2026-09-23", "popularity": 10,
                }]}
            else:
                resp.json.return_value = detail
            resp.raise_for_status = lambda: None
            return resp
        return fake_get

    def _detail(self, status, last_air, next_ep, last_ep_date):
        return {
            "status": status, "last_air_date": last_air,
            "next_episode_to_air": next_ep,
            "last_episode_to_air": {"air_date": last_ep_date, "season_number": 1, "episode_number": 16},
        }

    def test_stale_finished_when_no_next_episode(self):
        import datetime as _dt
        last = (_dt.date.today() - _dt.timedelta(days=21)).isoformat()
        with patch.object(drama_env, "_tmdb_request_get",
                          side_effect=self._mock_tmdb(self._detail("Returning Series", last, None, last))):
            finished, date, note, has_next = drama_env._tmdb_fetch_finish_state(
                "黑岛监狱", "k", "zh-CN", "CN", 8, None, 2, 0, stale_finished_days=14)
        self.assertTrue(finished)
        self.assertEqual(date.isoformat(), last)
        self.assertIn("stale_finished", note)
        self.assertFalse(has_next)

    def test_returning_with_next_episode_not_finished(self):
        """有下一集排期的在播剧（含冬歇）不误判。"""
        import datetime as _dt
        last = (_dt.date.today() - _dt.timedelta(days=30)).isoformat()
        with patch.object(drama_env, "_tmdb_request_get",
                          side_effect=self._mock_tmdb(self._detail("Returning Series", last, {"air_date": "2026-11-01"}, last))):
            finished, _date, _note, has_next = drama_env._tmdb_fetch_finish_state(
                "在播剧", "k", "zh-CN", "CN", 8, None, 2, 0, stale_finished_days=14)
        self.assertFalse(finished)
        self.assertTrue(has_next)

    def test_stale_rule_disabled_by_zero(self):
        import datetime as _dt
        last = (_dt.date.today() - _dt.timedelta(days=60)).isoformat()
        with patch.object(drama_env, "_tmdb_request_get",
                          side_effect=self._mock_tmdb(self._detail("Returning Series", last, None, last))):
            finished, _d, _n, _h = drama_env._tmdb_fetch_finish_state(
                "老剧", "k", "zh-CN", "CN", 8, None, 2, 0, stale_finished_days=0)
        self.assertFalse(finished)

    def test_cache_hit_applies_stale_rule(self):
        """缓存的「未完结+无下一集」条目在末集超龄后命中即判完结，不等 24h 缓存过期。"""
        import datetime as _dt
        last = (_dt.date.today() - _dt.timedelta(days=21)).isoformat()
        cache = {"items": {"zh-CN|CN|0|黑岛监狱": {
            "ts": __import__('time').time(), "finished": False, "finished_date": last,
            "note": "tmdb_status=returning series", "has_next_episode": False,
        }}}
        finished, date, note = drama_env._resolve_tmdb_finish_state(
            "黑岛监狱", api_key="k", language="zh-CN", region="CN", timeout=8,
            cache=cache, cache_ttl_hours=24, reference_year=None,
            year_tolerance=2, min_confidence_score=0, stale_finished_days=14)
        self.assertTrue(finished)
        self.assertEqual(date.isoformat(), last)

    def test_ended_status_still_first_priority(self):
        with patch.object(drama_env, "_tmdb_request_get",
                          side_effect=self._mock_tmdb(self._detail("Ended", "2026-10-01", None, "2026-10-01"))):
            finished, date, note, _h = drama_env._tmdb_fetch_finish_state(
                "完结剧", "k", "zh-CN", "CN", 8, None, 2, 0, stale_finished_days=14)
        self.assertTrue(finished)
        self.assertIn("tmdb_status=ended", note)

    def test_legacy_cache_without_next_ep_flag_refetches(self):
        """旧版缓存没有「下一集排期」字段：穿透重查一次，让停播判定立即生效。"""
        import datetime as _dt
        last = (_dt.date.today() - _dt.timedelta(days=21)).isoformat()
        cache = {"items": {"zh-CN|CN|0|黑岛监狱": {
            "ts": __import__('time').time(), "finished": False, "finished_date": last,
            "note": "tmdb_status=returning series",
        }}}
        with patch.object(drama_env, "_tmdb_request_get",
                          side_effect=self._mock_tmdb(self._detail("Returning Series", last, None, last))) as mock_get:
            finished, date, _note = drama_env._resolve_tmdb_finish_state(
                "黑岛监狱", api_key="k", language="zh-CN", region="CN", timeout=8,
                cache=cache, cache_ttl_hours=24, reference_year=None,
                year_tolerance=2, min_confidence_score=0, stale_finished_days=14)
        self.assertTrue(mock_get.called)
        self.assertTrue(finished)


class DramaLibraryStockPruneTestCase(unittest.TestCase):
    """存量清理：名单既有条目即使掉出榜单也按期复检——完结超期/首映超期移除，
    完结未到期补 finished 标记（海报墙「完结保留 N 天」角标）。"""

    def _write_library(self, items):
        tmp = tempfile.NamedTemporaryFile("w+", suffix=".json", delete=False)
        json.dump({"version": 1, "items": items, "blacklist": []}, tmp, ensure_ascii=False)
        tmp.close()
        return tmp.name

    def _run_prune(self, path, finish_results=None, release_results=None):
        import datetime as _dt
        finish_results = finish_results or {}
        release_results = release_results or {}
        with patch.object(drama_env, "_resolve_tmdb_finish_state_batch",
                          return_value=(finish_results, {}, False)) as m_finish, \
             patch.object(drama_env, "_resolve_tmdb_movie_release_date_batch",
                          return_value=(release_results, {}, False)) as m_release:
            return drama_env._prune_library_stock_by_tmdb(
                path,
                remove_finished_days=7,
                movie_older_than_days=365,
                finish_detect_mode="hybrid",
                tmdb_enabled=True,
                tmdb_api_key="k",
                tmdb_language="zh-CN",
                tmdb_region="CN",
                tmdb_timeout=8,
                tmdb_cache={},
                tmdb_cache_ttl_hours=24,
                tmdb_year_tolerance=2,
                tmdb_min_score=0,
                tmdb_max_workers=4,
                dry_run=False,
            )

    def test_stock_prune_removes_expired_and_marks_retained(self):
        import datetime as _dt
        today = _dt.date.today()
        expired_date = today - _dt.timedelta(days=30)
        recent_date = today - _dt.timedelta(days=3)
        old_movie_date = today - _dt.timedelta(days=400)
        path = self._write_library([
            {"title": "完结超期剧", "tmdbid": 1, "media_type": "tv", "category": "tv",
             "sources": ["calendar"], "aliases": [], "status": "finished",
             "finished_at": f"{expired_date.isoformat()} 00:00:00"},
            {"title": "完结保留剧", "tmdbid": 2, "media_type": "tv", "category": "tv",
             "sources": ["calendar"], "aliases": [], "status": "ongoing", "finished_at": None},
            {"title": "在播剧", "tmdbid": 3, "media_type": "tv", "category": "tv",
             "sources": ["calendar"], "aliases": [], "status": "ongoing", "finished_at": None},
            {"title": "老电影", "tmdbid": 4, "media_type": "movie", "category": "movie",
             "sources": ["maoyan_web_movie"], "aliases": [], "status": "ongoing", "finished_at": None},
        ])
        removed, finished_map, _dirty = self._run_prune(
            path,
            finish_results={
                ("完结超期剧", 0): (True, expired_date, "ended"),
                ("完结保留剧", 0): (True, recent_date, "ended"),
                ("在播剧", 0): (False, None, "returning"),
            },
            release_results={"老电影": (old_movie_date, "release")},
        )
        self.assertEqual([t for t, _d in removed], ["完结超期剧", "老电影"])
        self.assertEqual(finished_map, {"完结保留剧": recent_date.isoformat()})
        data = _read_json(path)
        items = {i["title"]: i for i in data["items"]}
        self.assertNotIn("完结超期剧", items)
        self.assertNotIn("老电影", items)
        self.assertEqual(items["完结保留剧"]["status"], "finished")
        self.assertEqual(items["完结保留剧"]["finished_at"], f"{recent_date.isoformat()} 00:00:00")
        self.assertEqual(items["在播剧"]["status"], "ongoing")

    def test_stock_prune_disabled_when_both_thresholds_off(self):
        path = self._write_library([
            {"title": "老电影", "tmdbid": 4, "media_type": "movie", "category": "movie",
             "sources": ["manual"], "aliases": [], "status": "ongoing", "finished_at": None},
        ])
        with patch.object(drama_env, "_resolve_tmdb_finish_state_batch") as m_finish, \
             patch.object(drama_env, "_resolve_tmdb_movie_release_date_batch") as m_release:
            removed, finished_map, dirty = drama_env._prune_library_stock_by_tmdb(
                path,
                remove_finished_days=-1,
                movie_older_than_days=-1,
                finish_detect_mode="hybrid",
                tmdb_enabled=True,
                tmdb_api_key="k",
                tmdb_language="zh-CN",
                tmdb_region="CN",
                tmdb_timeout=8,
                tmdb_cache={},
                tmdb_cache_ttl_hours=24,
                tmdb_year_tolerance=2,
                tmdb_min_score=0,
                tmdb_max_workers=4,
                dry_run=False,
            )
        self.assertEqual((removed, finished_map, dirty), ([], {}, False))
        m_finish.assert_not_called()
        m_release.assert_not_called()


class DramaCalendarMoviePilotSyncTestCase(unittest.TestCase):
    def test_collect_added_titles_returns_only_new_items(self):
        added = _collect_added_titles(
            ["剧A", "剧B", "剧B"],
            ["剧A", "剧C", "剧D", "剧C"],
        )
        self.assertEqual(added, ["剧C", "剧D"])




    def test_sync_skips_when_disabled(self):
        result = _sync_moviepilot_subscriptions(
            ["示例剧"],
            enabled=False,
            base_url="http://127.0.0.1:3000",
            api_token="token",
            timeout=10,
        )

        self.assertTrue(result.get("skipped"))
        self.assertEqual(result.get("message"), "未启用 moviepilot-sync")

    def test_sync_skips_when_missing_required_config(self):
        result = _sync_moviepilot_subscriptions(
            ["示例剧"],
            enabled=True,
            base_url="",
            api_token="",
            timeout=10,
        )
        self.assertTrue(result.get("skipped"))
        self.assertIn("moviepilot-url", str(result.get("message")))

    @patch("scripts.update_drama_calendar_env.requests.post")
    def test_sync_counts_added_existing_and_failed(self, mock_post):
        mock_post.side_effect = [
            _mock_json_response(200, {"success": True, "message": "新增订阅成功"}),
            _mock_json_response(200, {"success": True, "message": "订阅已存在"}),
            _mock_json_response(500, {"detail": "服务异常"}),
        ]

        result = _sync_moviepilot_subscriptions(
            ["剧A", "剧A", "剧B", "剧C"],
            enabled=True,
            base_url="127.0.0.1:3000",
            api_token="abc123",
            timeout=12,
        )

        self.assertFalse(result.get("skipped"))
        self.assertEqual(result.get("attempted"), 3)
        self.assertEqual(result.get("added"), 1)
        self.assertEqual(result.get("existing"), 1)
        self.assertEqual(result.get("failed"), 1)
        self.assertEqual(mock_post.call_count, 3)

        first_call = mock_post.call_args_list[0]
        self.assertEqual(first_call.kwargs.get("params"), {"token": "abc123"})
        self.assertEqual(first_call.kwargs.get("timeout"), 12)
        self.assertEqual(
            first_call.args[0],
            "http://127.0.0.1:3000/api/v1/subscribe/",
        )

    @patch("scripts.update_drama_calendar_env.requests.post")
    @patch("scripts.update_drama_calendar_env._tmdb_request_get")
    def test_sync_uses_tmdbid_when_tmdb_match(self, mock_tmdb_get, mock_post):
        mock_tmdb_get.return_value = _mock_json_response(
            200,
            {
                "results": [
                    {
                        "id": 95299,
                        "name": "白莲花度假村",
                        "original_name": "The White Lotus",
                        "first_air_date": "2021-07-11",
                        "origin_country": ["US"],
                        "popularity": 99,
                    }
                ]
            },
        )
        mock_post.return_value = _mock_json_response(200, {"success": True, "message": "新增订阅成功"})

        result = _sync_moviepilot_subscriptions(
            ["白莲花度假村"],
            enabled=True,
            base_url="127.0.0.1:3000",
            api_token="abc123",
            timeout=12,
            tmdb_api_key="tmdb-key",
            tmdb_language="zh-CN",
            tmdb_region="US",
            tmdb_timeout=8,
            tmdb_year_tolerance=2,
            tmdb_min_score=10,
        )

        self.assertFalse(result.get("skipped"))
        self.assertEqual(result.get("attempted"), 1)
        self.assertEqual(result.get("tmdb_enriched"), 1)
        self.assertEqual(result.get("failed"), 0)

        first_call = mock_post.call_args_list[0]
        payload = first_call.kwargs.get("json") or {}
        self.assertEqual(payload.get("tmdbid"), 95299)
        self.assertEqual(payload.get("media_source"), "themoviedb")
        self.assertEqual(payload.get("media_id"), "95299")
        self.assertEqual(payload.get("name"), "白莲花度假村")
        self.assertEqual(payload.get("year"), "2021")

    @patch("scripts.update_drama_calendar_env.requests.post")
    @patch("scripts.update_drama_calendar_env._tmdb_request_get")
    def test_sync_fallbacks_when_tmdb_no_match(self, mock_tmdb_get, mock_post):
        mock_tmdb_get.return_value = _mock_json_response(200, {"results": []})
        mock_post.return_value = _mock_json_response(200, {"success": True, "message": "新增订阅成功"})

        result = _sync_moviepilot_subscriptions(
            ["未知剧名"],
            enabled=True,
            base_url="127.0.0.1:3000",
            api_token="abc123",
            timeout=12,
            tmdb_api_key="tmdb-key",
        )

        self.assertFalse(result.get("skipped"))
        self.assertEqual(result.get("attempted"), 1)
        self.assertEqual(result.get("tmdb_enriched"), 0)
        self.assertEqual(result.get("tmdb_miss"), 1)
        self.assertEqual(result.get("failed"), 0)

        first_call = mock_post.call_args_list[0]
        payload = first_call.kwargs.get("json") or {}
        self.assertEqual(payload.get("name"), "未知剧名")
        self.assertNotIn("tmdbid", payload)

    @patch("scripts.update_drama_calendar_env.requests.post")
    @patch("scripts.update_drama_calendar_env._tmdb_request_get")
    def test_sync_uses_movie_payload_when_tv_miss_but_movie_match(self, mock_tmdb_get, mock_post):
        mock_tmdb_get.side_effect = [
            _mock_json_response(200, {"results": []}),
            _mock_json_response(
                200,
                {
                    "results": [
                        {
                            "id": 1029575,
                            "title": "超级马力欧兄弟大电影",
                            "original_title": "The Super Mario Bros. Movie",
                            "release_date": "2023-04-05",
                            "origin_country": ["US"],
                            "popularity": 100,
                        }
                    ]
                },
            ),
        ]
        mock_post.return_value = _mock_json_response(200, {"success": True, "message": "新增订阅成功"})

        result = _sync_moviepilot_subscriptions(
            ["超级马力欧银河大电影"],
            enabled=True,
            base_url="127.0.0.1:3000",
            api_token="abc123",
            timeout=12,
            tmdb_api_key="tmdb-key",
            tmdb_region="US",
            tmdb_min_score=10,
        )

        self.assertFalse(result.get("skipped"))
        self.assertEqual(result.get("attempted"), 1)
        self.assertEqual(result.get("tmdb_enriched"), 1)
        self.assertEqual(result.get("failed"), 0)

        payload = mock_post.call_args_list[0].kwargs.get("json") or {}
        self.assertEqual(payload.get("type"), "电影")
        self.assertEqual(payload.get("tmdbid"), 1029575)
        self.assertEqual(payload.get("year"), "2023")

    @patch("scripts.update_drama_calendar_env._tmdb_request_get")
    def test_resolve_tmdb_tv_identity_returns_match_payload(self, mock_tmdb_get):
        mock_tmdb_get.return_value = _mock_json_response(
            200,
            {
                "results": [
                    {
                        "id": 131927,
                        "name": "人生切割术",
                        "original_name": "Severance",
                        "first_air_date": "2022-02-17",
                        "origin_country": ["US"],
                        "popularity": 130,
                    }
                ]
            },
        )

        payload, note = _resolve_tmdb_tv_identity_for_sync(
            "人生切割术",
            api_key="tmdb-key",
            language="zh-CN",
            region="US",
            timeout=8,
            year_tolerance=2,
            min_confidence_score=10,
        )

        self.assertIsInstance(payload, dict)
        self.assertEqual(payload.get("tmdbid"), 131927)
        self.assertEqual(payload.get("year"), "2022")
        self.assertIn("tmdbid=", note)

    @patch("scripts.update_drama_calendar_env.requests.post")
    @patch("scripts.update_drama_calendar_env._tmdb_request_get")
    def test_sync_excludes_longer_tmdb_title_collision(self, mock_tmdb_get, mock_post):
        mock_tmdb_get.return_value = _mock_json_response(
            200,
            {
                "results": [
                    {
                        "id": 67868,
                        "name": "老九门",
                        "original_name": "老九门",
                        "first_air_date": "2016-07-04",
                        "origin_country": ["CN"],
                        "popularity": 9,
                    },
                    {
                        "id": 271016,
                        "name": "九门",
                        "original_name": "九门",
                        "first_air_date": "",
                        "origin_country": ["CN"],
                        "popularity": 1,
                    },
                ]
            },
        )
        mock_post.return_value = _mock_json_response(200, {"success": True, "message": "新增订阅成功"})

        result = _sync_moviepilot_subscriptions(
            ["九门"],
            enabled=True,
            base_url="http://moviepilot",
            api_token="token",
            tmdb_api_key="tmdb-key",
            tmdb_region="CN",
        )

        self.assertEqual(result.get("tmdb_enriched"), 1)
        payload = mock_post.call_args.kwargs.get("json") or {}
        self.assertEqual(payload.get("tmdbid"), 271016)
        self.assertEqual(payload.get("exclude"), "老九门")

    @patch("scripts.update_drama_calendar_env._tmdb_request_get")
    def test_resolve_tmdb_tv_identity_rejects_substring_only_match(self, mock_tmdb_get):
        mock_tmdb_get.return_value = _mock_json_response(
            200,
            {
                "results": [
                    {
                        "id": 67868,
                        "name": "老九门",
                        "original_name": "老九门",
                        "first_air_date": "2016-07-04",
                        "origin_country": ["CN"],
                        "popularity": 9,
                    }
                ]
            },
        )

        payload, note = _resolve_tmdb_tv_identity_for_sync(
            "九门",
            api_key="tmdb-key",
            language="zh-CN",
            region="CN",
            timeout=8,
            year_tolerance=2,
            min_confidence_score=70,
        )

        self.assertIsNone(payload)
        self.assertIn("tmdb_non_exact_title", note)

    def test_guard_skips_when_disabled(self):
        result = _guard_moviepilot_tv_subscription_states(
            ["示例剧"],
            enabled=False,
            base_url="http://127.0.0.1:3000",
            api_token="token",
            timeout=10,
        )

        self.assertTrue(result.get("skipped"))
        self.assertEqual(result.get("message"), "未启用 moviepilot-sync")

    @patch("scripts.update_drama_calendar_env.requests.put")
    @patch("scripts.update_drama_calendar_env.requests.get")
    def test_guard_sets_pending_and_running_by_total_episode(self, mock_get, mock_put):
        mock_get.return_value = _mock_json_response(
            200,
            {
                "data": [
                    {"id": 101, "name": "剧A", "type": "电视剧", "state": "R", "total_episode": 1},
                    {"id": 102, "name": "剧B", "type": "电视剧", "state": "P", "total_episode": 2, "lack_episode": 1},
                    {"id": 103, "name": "电影C", "type": "电影", "state": "R", "total_episode": 1},
                ]
            },
        )
        mock_put.side_effect = [
            _mock_json_response(200, {"success": True, "message": "ok"}),
            _mock_json_response(200, {"success": True, "message": "ok"}),
        ]

        result = _guard_moviepilot_tv_subscription_states(
            ["剧A", "剧B", "剧X"],
            enabled=True,
            base_url="127.0.0.1:3000",
            api_token="abc123",
            timeout=12,
            pending_total_episode_le=1,
            resume_total_episode_gt=1,
        )

        self.assertFalse(result.get("skipped"))
        self.assertEqual(result.get("attempted"), 2)
        self.assertEqual(result.get("set_pending"), 1)
        self.assertEqual(result.get("set_running"), 1)
        self.assertEqual(result.get("failed"), 0)
        self.assertEqual(mock_put.call_count, 2)

        first_put = mock_put.call_args_list[0]
        second_put = mock_put.call_args_list[1]
        self.assertEqual(first_put.kwargs.get("params"), {"token": "abc123", "state": "P"})
        self.assertEqual(second_put.kwargs.get("params"), {"token": "abc123", "state": "R"})

    @patch("scripts.update_drama_calendar_env.requests.put")
    @patch("scripts.update_drama_calendar_env.requests.get")
    def test_guard_keeps_completed_wash_subscriptions_running(self, mock_get, mock_put):
        mock_get.return_value = _mock_json_response(
            200,
            {
                "data": [
                    {"id": 201, "name": "已齐集运行洗版剧", "type": "电视剧", "state": "R", "total_episode": 12, "lack_episode": 0, "best_version": 1},
                    {"id": 202, "name": "已齐集暂停洗版剧", "type": "电视剧", "state": "P", "total_episode": 12, "lack_episode": 0, "best_version": 1},
                    {"id": 203, "name": "仍有缺集剧", "type": "电视剧", "state": "P", "total_episode": 12, "lack_episode": 2},
                ]
            },
        )
        mock_put.return_value = _mock_json_response(200, {"success": True, "message": "ok"})

        result = _guard_moviepilot_tv_subscription_states(
            ["已齐集运行洗版剧", "已齐集暂停洗版剧", "仍有缺集剧"],
            enabled=True,
            base_url="127.0.0.1:3000",
            api_token="abc123",
            timeout=12,
        )

        self.assertEqual(result.get("set_pending"), 0)
        self.assertEqual(result.get("set_running"), 2)
        self.assertEqual(mock_put.call_count, 2)
        self.assertEqual(mock_put.call_args_list[0].kwargs.get("params"), {"token": "abc123", "state": "R"})
        self.assertEqual(mock_put.call_args_list[1].kwargs.get("params"), {"token": "abc123", "state": "R"})

    @patch("scripts.update_drama_calendar_env.requests.delete")
    @patch("scripts.update_drama_calendar_env.requests.get")
    def test_guard_deletes_completed_non_wash_subscriptions(self, mock_get, mock_delete):
        mock_get.return_value = _mock_json_response(
            200,
            {"data": [
                {"id": 301, "name": "已完结普通剧", "type": "电视剧", "state": "R", "total_episode": 8, "lack_episode": 0, "best_version": 0},
                {"id": 302, "name": "已完结洗版剧", "type": "电视剧", "state": "P", "total_episode": 8, "lack_episode": 0, "best_version": 1},
            ]},
        )
        mock_delete.return_value = _mock_json_response(200, {"success": True, "message": "ok"})

        result = _guard_moviepilot_tv_subscription_states(
            ["已完结普通剧", "已完结洗版剧"],
            enabled=True,
            base_url="127.0.0.1:3000",
            api_token="abc123",
            timeout=12,
        )

        self.assertEqual(result.get("deleted"), 1)
        self.assertEqual(result.get("set_pending"), 0)
        self.assertEqual(mock_delete.call_count, 1)
        self.assertEqual(
            mock_delete.call_args.kwargs.get("params"),
            {"token": "abc123"},
        )

    @patch("scripts.update_drama_calendar_env.requests.delete")
    @patch("scripts.update_drama_calendar_env.requests.get")
    def test_guard_keeps_fresh_unenumerated_subscription(self, mock_get, mock_delete):
        # 新添加/未开播的季 MP 尚未枚举（total=0、lack=0），绝不能当成“已完结”删除，
        # 否则下一轮同步会重新添加，形成“添加→删除→再添加”死循环。
        mock_get.return_value = _mock_json_response(
            200,
            {"data": [
                {"id": 401, "name": "新季未枚举剧", "type": "电视剧", "state": "R", "total_episode": 0, "lack_episode": 0, "best_version": 0},
            ]},
        )

        result = _guard_moviepilot_tv_subscription_states(
            ["新季未枚举剧"],
            enabled=True,
            base_url="127.0.0.1:3000",
            api_token="abc123",
            timeout=12,
        )

        self.assertEqual(result.get("deleted"), 0)
        self.assertEqual(mock_delete.call_count, 0)

    @patch("scripts.update_drama_calendar_env.requests.delete")
    @patch("scripts.update_drama_calendar_env.requests.get")
    def test_guard_keeps_airing_show_when_finish_checker_says_no(self, mock_get, mock_delete):
        # 在播剧已播集全入库（total>0、lack=0），完结判定为否 → 保留订阅等后续新集。
        mock_get.return_value = _mock_json_response(
            200,
            {"data": [
                {"id": 402, "name": "在播剧", "type": "电视剧", "state": "R", "total_episode": 13, "lack_episode": 0, "best_version": 0},
            ]},
        )

        result = _guard_moviepilot_tv_subscription_states(
            ["在播剧"],
            enabled=True,
            base_url="127.0.0.1:3000",
            api_token="abc123",
            timeout=12,
            finish_checker=lambda title, item=None: False,
        )

        self.assertEqual(result.get("deleted"), 0)
        self.assertEqual(mock_delete.call_count, 0)

    @patch("scripts.update_drama_calendar_env.requests.delete")
    @patch("scripts.update_drama_calendar_env.requests.get")
    def test_guard_deletes_when_finish_checker_confirms_finished(self, mock_get, mock_delete):
        # 完结判定为是 + lack=0 + 非洗版 → 删除（异常安全：checker 抛错视为未完结，不删）。
        mock_get.return_value = _mock_json_response(
            200,
            {"data": [
                {"id": 403, "name": "真完结剧", "type": "电视剧", "state": "R", "total_episode": 16, "lack_episode": 0, "best_version": 0},
                {"id": 404, "name": "判定异常剧", "type": "电视剧", "state": "R", "total_episode": 16, "lack_episode": 0, "best_version": 0},
            ]},
        )
        mock_delete.return_value = _mock_json_response(200, {"success": True, "message": "ok"})

        def checker(title, item=None):
            if title == "判定异常剧":
                raise RuntimeError("tmdb down")
            return True

        result = _guard_moviepilot_tv_subscription_states(
            ["真完结剧", "判定异常剧"],
            enabled=True,
            base_url="127.0.0.1:3000",
            api_token="abc123",
            timeout=12,
            finish_checker=checker,
        )

        self.assertEqual(result.get("deleted"), 1)
        self.assertEqual(mock_delete.call_count, 1)

    @patch("scripts.update_drama_calendar_env.requests.delete")
    @patch("scripts.update_drama_calendar_env.requests.get")
    def test_remove_moviepilot_subscriptions_deletes_tv_and_movie(self, mock_get, mock_delete):
        mock_get.return_value = _mock_json_response(
            200,
            {
                "data": [
                    {"id": 101, "name": "剧A", "type": "电视剧"},
                    {"id": 102, "name": "电影A", "type": "电影"},
                    {"id": 103, "name": "综艺A", "type": "综艺"},
                ]
            },
        )
        mock_delete.side_effect = [
            _mock_json_response(200, {"success": True, "message": "ok"}),
            _mock_json_response(200, {"success": True, "message": "ok"}),
        ]

        result = _remove_moviepilot_subscriptions_by_titles(
            ["剧A", "电影A", "综艺A"],
            enabled=True,
            base_url="127.0.0.1:3000",
            api_token="abc123",
            timeout=12,
        )

        self.assertFalse(result.get("skipped"))
        self.assertEqual(result.get("attempted"), 3)
        self.assertEqual(result.get("deleted"), 2)
        self.assertEqual(result.get("missing"), 1)
        self.assertEqual(mock_delete.call_count, 2)

    def test_series_season_suffix_normalizer_strips_chinese_numeric_suffix(self):
        normalized, changed = drama_env._normalize_series_season_suffix_titles(
            ["问心2", "庆余年 2", "白夜追凶第二季", "请回答1988", "歌手2024", "3体"]
        )

        self.assertEqual(normalized, ["问心", "庆余年", "白夜追凶", "请回答1988", "歌手2024", "3体"])
        self.assertEqual(changed, 3)

    def test_series_season_suffix_normalizer_preserves_movie_sequel_number(self):
        normalized, changed = drama_env._normalize_series_season_suffix_titles(
            ["年会不能停2", "问心2"],
            preserve_titles=["年会不能停2"],
        )

        self.assertEqual(normalized, ["年会不能停2", "问心"])
        self.assertEqual(changed, 1)

    def test_maoyan_movie_numeric_suffix_is_preserved_in_tv_filters(self):
        with tempfile.NamedTemporaryFile("w+", encoding="utf-8", suffix=".json") as tmp:
            json.dump({"version": 1, "items": []}, tmp, ensure_ascii=False)
            tmp.flush()

            argv = [
                "update_drama_calendar_env.py",
                "--source",
                "maoyan",
                "--drama-library-file",
                tmp.name,
                "--remove-movie-premiere-after-days",
                "-1",
                "--no-short-drama-online-verify",
            ]

            raw_html = '<script>window.data={"movieName":"年会不能停2!"}</script>'
            with patch.object(sys, "argv", argv), \
                 patch.object(drama_env, "fetch_text", return_value=raw_html):
                exit_code = drama_env.main()

            self.assertEqual(exit_code, 0)
            data = _read_json(tmp.name)
            titles = [item.get("title") for item in data.get("items", [])]
            self.assertEqual(titles, ["年会不能停2"])
            categories = [item.get("category") for item in data.get("items", [])]
            self.assertEqual(categories, ["movie"])

    def test_tv_filters_moviepilot_sync_uses_title_without_numeric_season_suffix(self):
        with tempfile.NamedTemporaryFile("w+", encoding="utf-8", suffix=".json") as tmp:
            json.dump({"version": 1, "items": []}, tmp, ensure_ascii=False)
            tmp.flush()

            argv = [
                "update_drama_calendar_env.py",
                "--source",
                "douban_domestic",
                "--drama-library-file",
                tmp.name,
                "--append",
                "--moviepilot-sync",
                "--moviepilot-url",
                "http://moviepilot",
                "--moviepilot-token",
                "token",
                "--no-short-drama-online-verify",
            ]

            with patch.object(sys, "argv", argv), \
                 patch.object(drama_env, "fetch_douban_collection_items", return_value=[{"title": "问心2", "id": "1001"}]), \
                 patch.object(drama_env, "_sync_moviepilot_subscriptions", return_value={"skipped": True, "message": "ok"}) as sync_mock, \
                 patch.object(drama_env, "_remove_moviepilot_subscriptions_by_titles", return_value={"skipped": True, "message": "ok"}), \
                 patch.object(drama_env, "_guard_moviepilot_tv_subscription_states", return_value={"skipped": True, "message": "ok"}):
                exit_code = drama_env.main()

            self.assertEqual(exit_code, 0)
            data = _read_json(tmp.name)
            titles = [item.get("title") for item in data.get("items", [])]
            self.assertEqual(titles, ["问心"])
            self.assertEqual(list(sync_mock.call_args.args[0]), ["问心"])

    def test_douban_zero_top_n_fetches_default_first_page_count(self):
        with tempfile.NamedTemporaryFile("w+", encoding="utf-8", suffix=".json") as tmp:
            json.dump(
                {
                    "global": {"whitelist": [], "blacklist": []},
                    "drama": {"whitelist": []},
                    "channels": {},
                },
                tmp,
                ensure_ascii=False,
            )
            tmp.flush()

            argv = [
                "update_drama_calendar_env.py",
                "--source",
                "douban_domestic",
                "--drama-library-file",
                tmp.name,
                "--append",
                "--douban-domestic-top-n",
                "0",
                "--no-short-drama-online-verify",
            ]

            with patch.object(sys, "argv", argv), \
                 patch.object(drama_env, "fetch_douban_collection_items", return_value=[{"title": "前排剧", "id": "1001"}]) as fetch_mock:
                exit_code = drama_env.main()

            self.assertEqual(exit_code, 0)
            fetch_mock.assert_called_once()
            self.assertEqual(fetch_mock.call_args.kwargs.get("count"), drama_env.DOUBAN_DEFAULT_TOP_N)

    def test_tv_filters_append_replaces_previous_titles_from_same_source(self):
        with tempfile.NamedTemporaryFile("w+", encoding="utf-8", suffix=".json") as lib_file, \
             tempfile.NamedTemporaryFile("w+", encoding="utf-8", suffix=".json") as state_file:
            json.dump(
                {
                    "version": 1,
                    "items": [
                        {"title": "闪闪的儿科医生", "tmdbid": None, "media_type": "tv",
                         "category": "tv", "year": "", "sources": ["douban_domestic"],
                         "aliases": [], "added_at": "", "status": "ongoing", "finished_at": None},
                        {"title": "保留剧", "tmdbid": None, "media_type": "tv",
                         "category": "tv", "year": "", "sources": ["custom:个人"],
                         "aliases": [], "added_at": "", "status": "ongoing", "finished_at": None},
                    ],
                },
                lib_file,
                ensure_ascii=False,
            )
            lib_file.flush()

            json.dump({"records": [], "source_titles": {}}, state_file, ensure_ascii=False)
            state_file.flush()

            argv = [
                "update_drama_calendar_env.py",
                "--source",
                "douban_domestic",
                "--drama-library-file",
                lib_file.name,
                "--state-file",
                state_file.name,
                "--append",
                "--no-short-drama-online-verify",
            ]

            with patch.object(sys, "argv", argv), \
                 patch.object(drama_env, "fetch_douban_collection_items", return_value=[{"title": "前排剧", "id": "1001"}]):
                exit_code = drama_env.main()

            self.assertEqual(exit_code, 0)
            data = _read_json(lib_file.name)
            items = {item.get("title"): item for item in data.get("items", [])}
            self.assertIn("前排剧", items)
            self.assertIn("保留剧", items)
            self.assertNotIn("闪闪的儿科医生", items)
            # 保留条目的来源不被本次抓取污染
            self.assertEqual(items["保留剧"].get("sources"), ["custom:个人"])
            self.assertEqual(items["前排剧"].get("sources"), ["douban_domestic"])

    def test_tv_filters_append_prunes_existing_finished_before_moviepilot_sync(self):
        with tempfile.NamedTemporaryFile("w+", encoding="utf-8", suffix=".json") as tmp:
            json.dump(
                {
                    "version": 1,
                    "items": [
                        {"title": "钟馗", "tmdbid": None, "media_type": "tv",
                         "category": "tv", "year": "", "sources": ["douban"],
                         "aliases": [], "added_at": "", "status": "ongoing", "finished_at": None},
                    ],
                },
                tmp,
                ensure_ascii=False,
            )
            tmp.flush()

            def fake_prune(titles, **_kwargs):
                kept = [title for title in titles if title != "钟馗"]
                removed = [(title, 5056) for title in titles if title == "钟馗"]
                return kept, removed, False, {}

            argv = [
                "update_drama_calendar_env.py",
                "--source",
                "douban",
                "--drama-library-file",
                tmp.name,
                "--append",
                "--remove-finished-after-days",
                "0",
                "--tmdb-api-key",
                "tmdb-key",
                "--moviepilot-sync",
                "--moviepilot-url",
                "http://moviepilot",
                "--moviepilot-token",
                "token",
            ]

            with patch.object(sys, "argv", argv), \
                 patch.object(drama_env, "fetch_douban_collection_titles", return_value=["新剧"]), \
                 patch.object(drama_env, "_remove_finished_titles_by_tmdb", side_effect=fake_prune), \
                 patch.object(drama_env, "_resolve_library_identity", return_value=(None, "tmdb_disabled")), \
                 patch.object(drama_env, "_sync_moviepilot_subscriptions", return_value={"skipped": True, "message": "ok"}) as sync_mock, \
                 patch.object(drama_env, "_remove_moviepilot_subscriptions_by_titles", return_value={"skipped": True, "message": "ok"}) as remove_mock, \
                 patch.object(drama_env, "_guard_moviepilot_tv_subscription_states", return_value={"skipped": True, "message": "ok"}) as guard_mock:
                exit_code = drama_env.main()

            self.assertEqual(exit_code, 0)
            data = _read_json(tmp.name)
            titles = [item.get("title") for item in data.get("items", [])]
            self.assertEqual(titles, ["新剧"])

            sync_titles = list(sync_mock.call_args.args[0])
            remove_titles = list(remove_mock.call_args.args[0])
            guard_titles = list(guard_mock.call_args.args[0])
            self.assertEqual(sync_titles, ["新剧"])
            self.assertEqual(remove_titles, ["钟馗"])
            self.assertEqual(guard_titles, ["新剧"])

    def test_tv_filters_source_state_rebuild_keeps_history_out_of_manual(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = f"{tmpdir}/state.json"
            tv_path = f"{tmpdir}/tvchannel_filters.json"
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "records": [],
                        "source_titles": {
                            tv_path: {
                                drama_env.TV_FILTERS_STATE_KEY: {
                                    "douban_domestic": ["旧剧"],
                                    "manual": ["旧剧", "手填剧"],
                                    "douban": ["已移除"],
                                }
                            }
                        },
                    },
                    f,
                    ensure_ascii=False,
                )

            drama_env._update_state_source_titles(
                state_path,
                [tv_path],
                drama_env.TV_FILTERS_STATE_KEY,
                {"calendar": ["新剧"]},
                retained_titles=["新剧", "旧剧", "手填剧"],
            )

            with open(state_path, "r", encoding="utf-8") as f:
                payload = json.load(f)
            source_map = payload["source_titles"][tv_path][drama_env.TV_FILTERS_STATE_KEY]

            self.assertEqual(source_map.get("calendar"), ["新剧"])
            self.assertEqual(source_map.get("douban_domestic"), ["旧剧"])
            self.assertEqual(source_map.get(drama_env.TV_FILTERS_HISTORY_SOURCE_TAG), ["手填剧"])
            self.assertNotIn("manual", source_map)
            self.assertNotIn("douban", source_map)


if __name__ == "__main__":
    unittest.main()
