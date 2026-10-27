import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts import update_drama_calendar_env as drama_env
from scripts.update_drama_calendar_env import (
    _fetch_mp_ranking_boards,
    _mp_ranking_item_type,
    _mp_ranking_region,
    _mp_ranking_air_status,
    MP_RANKING_BOARDS,
)


class MpRankingSourceTestCase(unittest.TestCase):
    def test_item_type_normalization(self):
        self.assertEqual(_mp_ranking_item_type({"type": "电影"}), "movie")
        self.assertEqual(_mp_ranking_item_type({"type": "电视剧"}), "tv")
        self.assertEqual(_mp_ranking_item_type({"type": "动画"}), "animation")
        self.assertEqual(_mp_ranking_item_type({"type": "综艺"}), "variety")
        self.assertEqual(_mp_ranking_item_type({"type": "movie"}), "movie")
        self.assertEqual(_mp_ranking_item_type({"type": "TV"}), "tv")
        # 缺 type 时兜底为 tv
        self.assertEqual(_mp_ranking_item_type({}), "tv")
        # 用 category 兜底
        self.assertEqual(_mp_ranking_item_type({"category": "电影"}), "movie")
        self.assertEqual(_mp_ranking_item_type({"category": "综艺"}), "variety")

    def test_region_normalization(self):
        self.assertEqual(_mp_ranking_region(["CN"]), "大陆")
        self.assertEqual(_mp_ranking_region(["HK"]), "港台")
        self.assertEqual(_mp_ranking_region(["TW"]), "港台")
        self.assertEqual(_mp_ranking_region(["JP"]), "日韩")
        self.assertEqual(_mp_ranking_region(["KR"]), "日韩")
        self.assertEqual(_mp_ranking_region(["US"]), "欧美")
        self.assertEqual(_mp_ranking_region(["CN", "US"]), "大陆|欧美")
        self.assertEqual(_mp_ranking_region(None), "")
        self.assertEqual(_mp_ranking_region(["IN"]), "其他")

    def test_air_status_normalization(self):
        self.assertEqual(_mp_ranking_air_status({"type": "电视剧", "status": "Returning Series"}), "airing")
        self.assertEqual(_mp_ranking_air_status({"type": "电视剧", "status": "Ended"}), "ended")
        self.assertEqual(_mp_ranking_air_status({"type": "电视剧", "status": "Planned"}), "upcoming")
        self.assertEqual(_mp_ranking_air_status({"type": "电视剧", "status": "In Production"}), "upcoming")

    def test_movie_air_status_uses_airing_for_released(self):
        # 电影：已上映=在映（airing），未上映=即将播（upcoming）
        self.assertEqual(_mp_ranking_air_status({"type": "电影", "release_date": "2020-01-01"}), "airing")
        self.assertEqual(_mp_ranking_air_status({"type": "电影", "release_date": "2099-01-01"}), "upcoming")
        self.assertEqual(_mp_ranking_air_status({"type": "电影"}), "unknown")

    def test_region_from_overview(self):
        # 豆瓣榜无 origin_country，从 overview「2026 / 韩国 / 剧情…」解析地区
        from scripts.update_drama_calendar_env import _region_from_overview
        self.assertEqual(_region_from_overview("2026 / 韩国 / 剧情 动作 / 罗泓轸"), "日韩")
        self.assertEqual(_region_from_overview("2026 / 美国 / 惊悚 恐怖"), "欧美")
        self.assertEqual(_region_from_overview("2026 / 中国大陆 / 剧情"), "大陆")
        self.assertEqual(_region_from_overview("2026 / 香港 / 动作"), "港台")
        self.assertEqual(_region_from_overview(""), "")
        self.assertEqual(_region_from_overview("2026 / 剧情"), "")

    def test_mp_full_date(self):
        from scripts.update_drama_calendar_env import _mp_full_date
        self.assertEqual(_mp_full_date("05.17", "2026"), "2026-05-17")
        self.assertEqual(_mp_full_date("12.1", "2026"), "2026-12-01")
        self.assertEqual(_mp_full_date("2026-05-17", "2026"), "2026-05-17")
        self.assertEqual(_mp_full_date("", "2026"), "")
        self.assertEqual(_mp_full_date("05.17", ""), "05.17")

    def test_douban_board_meta_carries_poster_and_aliases(self):
        """豆瓣榜条目无 tmdb_id，但 poster_path/译名/overview 地区必须进 meta。"""
        def fake_get(url, params=None, timeout=15):
            page = int((params or {}).get("page", 1))
            if page > 1:
                return Mock(status_code=200, json=Mock(return_value={"data": []}))
            data = [{
                "title": "魔法少女小圆：沃普尔吉斯的回天", "type": "电影", "year": "2026",
                "tmdb_id": None, "douban_id": "36179101",
                "poster_path": "https://img2.doubanio.com/p.webp",
                "en_title": "Mahou Shoujo Madoka Magica",
                "original_title": "劇場版マギア",
                "overview": "2026 / 日本 / 动画 奇幻 / 新房昭之",
                "release_date": "08.28",
            }]
            return Mock(status_code=200, json=Mock(return_value={"data": data}))

        with patch("scripts.update_drama_calendar_env.requests.get", side_effect=fake_get):
            result, _, meta = _fetch_mp_ranking_boards("https://mp.example.com", "token", timeout=15, min_year=0)
        mv = meta["魔法少女小圆：沃普尔吉斯的回天"]
        self.assertEqual(mv["poster"], "https://img2.doubanio.com/p.webp")
        self.assertIn("Mahou Shoujo Madoka Magica", mv["aliases"])
        self.assertIn("劇場版マギア", mv["aliases"])
        self.assertEqual(mv["region"], "日韩")  # overview 解析
        self.assertEqual(mv["first_air_date"], "2026-08-28")  # 短日期补年份

    def test_fetch_boards_filter_rules(self):
        """类别/地区/状态入库过滤规则。"""
        def fake_get(url, params=None, timeout=15):
            page = int((params or {}).get("page", 1))
            if page > 1:
                return Mock(status_code=200, json=Mock(return_value={"data": []}))
            data = [
                {"title": "国产在播剧", "type": "电视剧", "year": 2026, "origin_country": ["CN"], "status": "Returning Series"},
                {"title": "美剧已完结", "type": "电视剧", "year": 2026, "origin_country": ["US"], "status": "Ended"},
                {"title": "日本动漫", "type": "动漫", "year": 2026, "origin_country": ["JP"], "status": "Returning Series"},
                {"title": "欧美电影", "type": "电影", "year": 2026, "origin_country": ["US"], "release_date": "2020-01-01"},
            ]
            return Mock(status_code=200, json=Mock(return_value={"data": data}))

        # 只收：电视剧 + 大陆/日韩 + 在播/即将播
        with patch("scripts.update_drama_calendar_env.requests.get", side_effect=fake_get):
            result, _, meta = _fetch_mp_ranking_boards(
                "https://mp.example.com", "token", timeout=15, min_year=0,
                categories="tv", regions="大陆,日韩", air_statuses="airing,upcoming",
            )
        self.assertEqual(result.get("mp_ranking_tv"), ["国产在播剧"])
        self.assertNotIn("mp_ranking_movie", result)
        self.assertNotIn("mp_ranking_animation", result)
        self.assertEqual(meta.get("日本动漫"), None)

        # 不传过滤参数 = 全收
        with patch("scripts.update_drama_calendar_env.requests.get", side_effect=fake_get):
            result_all, _, _ = _fetch_mp_ranking_boards("https://mp.example.com", "token", timeout=15, min_year=0)
        self.assertIn("国产在播剧", result_all.get("mp_ranking_tv", []))
        self.assertIn("美剧已完结", result_all.get("mp_ranking_tv", []))
        self.assertIn("日本动漫", result_all.get("mp_ranking_animation", []))
        self.assertIn("欧美电影", result_all.get("mp_ranking_movie", []))

    def test_fetch_boards_splits_by_type_and_filters_min_year(self):
        # 构造 8 榜响应：每榜第一页返回一批混合条目，第二页返回空（触发 break）
        def fake_get(url, params=None, timeout=15):
            page = int((params or {}).get("page", 1))
            if page > 1:
                return Mock(status_code=200, json=Mock(return_value={"data": []}))
            data = [
                {"title": " 新剧甲 ", "type": "电视剧", "year": 2026, "tmdb_id": 111,
                 "origin_country": ["CN"], "first_air_date": "2026-01-15",
                 "last_air_date": "2026-10-15", "status": "Returning Series"},
                {"title": "新电影乙", "type": "电影", "year": 2026, "tmdb_id": 222,
                 "origin_country": ["US"], "release_date": "2026-10-01", "status": "Released"},
                {"title": "长青老剧", "type": "电视剧", "year": 2008, "tmdb_id": 333,
                 "origin_country": ["US"], "status": "Ended"},
                {"title": "新动漫丙", "type": "动漫", "year": 2025, "tmdb_id": 444,
                 "origin_country": ["JP"], "status": "Returning Series"},
                {"title": "综艺丁", "type": "综艺", "year": 2026, "tmdb_id": 555,
                 "origin_country": ["KR"], "status": "Returning Series"},
                {"title": "无年份", "type": "电视剧"},
                {"title": "新剧甲", "type": "电视剧", "year": 2026, "tmdb_id": 111},  # 重复
            ]
            return Mock(status_code=200, json=Mock(return_value={"data": data}))

        with patch("scripts.update_drama_calendar_env.requests.get", side_effect=fake_get):
            result, url, meta = _fetch_mp_ranking_boards(
                "https://mp.example.com", "token", timeout=15, min_year=2024
            )

        self.assertIn("https://mp.example.com/api/v1/recommend/*", url)
        # 长青老剧(2008) 被 min_year 过滤掉
        self.assertIn("新剧甲", result["mp_ranking_tv"])
        self.assertNotIn("长青老剧", result["mp_ranking_tv"])
        self.assertIn("新电影乙", result["mp_ranking_movie"])
        self.assertIn("新动漫丙", result["mp_ranking_animation"])
        self.assertIn("综艺丁", result["mp_ranking_variety"])
        # 无年份条目不过滤（year 解析失败视为未知，保留）
        self.assertIn("无年份", result["mp_ranking_tv"])
        # 去重：新剧甲只出现一次
        self.assertEqual(result["mp_ranking_tv"].count("新剧甲"), 1)
        # meta 字段
        self.assertEqual(meta["新剧甲"]["tmdb_id"], 111)
        self.assertEqual(meta["新剧甲"]["region"], "大陆")
        self.assertEqual(meta["新剧甲"]["air_status"], "airing")
        self.assertEqual(meta["新电影乙"]["region"], "欧美")
        self.assertEqual(meta["新电影乙"]["air_status"], "airing")  # 已上映的电影 = 在映

    def test_fetch_boards_empty_on_network_error(self):
        def fake_get(url, params=None, timeout=15):
            raise ConnectionError("boom")

        with patch("scripts.update_drama_calendar_env.requests.get", side_effect=fake_get):
            result, _, meta = _fetch_mp_ranking_boards("https://mp.example.com", "token", timeout=15, min_year=0)
        self.assertEqual(result, {})
        self.assertEqual(meta, {})

    def test_fetch_boards_ended_grace_days(self):
        """完结宽限天数：ended 且 last_air_date 超期的剔除；近期完结/缺日期/未完结保留；0=不过滤。"""
        import datetime as _dt
        today = _dt.date.today()
        old_date = (today - _dt.timedelta(days=600)).isoformat()
        recent_date = (today - _dt.timedelta(days=3)).isoformat()

        def fake_get(url, params=None, timeout=15):
            page = int((params or {}).get("page", 1))
            if page > 1:
                return Mock(status_code=200, json=Mock(return_value={"data": []}))
            data = [
                {"title": "完结老剧", "type": "电视剧", "year": 2025, "status": "Ended",
                 "last_air_date": old_date},
                {"title": "刚完结剧", "type": "电视剧", "year": 2026, "status": "Ended",
                 "last_air_date": recent_date},
                {"title": "完结缺日期", "type": "电视剧", "year": 2025, "status": "Ended"},
                {"title": "在播剧", "type": "电视剧", "year": 2026, "status": "Returning Series",
                 "last_air_date": old_date},
                {"title": "短日期完结剧", "type": "电视剧", "year": str(today.year - 1),
                 "status": "Ended", "last_air_date": "05.17"},
            ]
            return Mock(status_code=200, json=Mock(return_value={"data": data}))

        with patch("scripts.update_drama_calendar_env.requests.get", side_effect=fake_get):
            result, _, _ = _fetch_mp_ranking_boards(
                "https://mp.example.com", "token", timeout=15, min_year=0, ended_grace_days=14,
            )
        tv = result.get("mp_ranking_tv", [])
        self.assertNotIn("完结老剧", tv)
        self.assertIn("刚完结剧", tv)
        self.assertIn("完结缺日期", tv)  # 缺 last_air_date 无法证明超期，保留
        self.assertIn("在播剧", tv)    # 非 ended 不受宽限天数影响
        self.assertNotIn("短日期完结剧", tv)  # "05.17" 短日期补年份=去年，超期剔除

        # 0 = 不过滤
        with patch("scripts.update_drama_calendar_env.requests.get", side_effect=fake_get):
            result_all, _, _ = _fetch_mp_ranking_boards(
                "https://mp.example.com", "token", timeout=15, min_year=0, ended_grace_days=0,
            )
        self.assertIn("完结老剧", result_all.get("mp_ranking_tv", []))

        # 状态白名单与宽限天数叠加：ended 被白名单放行但仍受超期剔除
        with patch("scripts.update_drama_calendar_env.requests.get", side_effect=fake_get):
            result2, _, _ = _fetch_mp_ranking_boards(
                "https://mp.example.com", "token", timeout=15, min_year=0,
                air_statuses="ended", ended_grace_days=14,
            )
        tv2 = result2.get("mp_ranking_tv", [])
        self.assertNotIn("完结老剧", tv2)
        self.assertIn("刚完结剧", tv2)
        self.assertNotIn("在播剧", tv2)

    def test_fetch_boards_movie_older_than_days(self):
        """电影上映超期闸：上映超阈值剔除（含「05.15」短格式补年份），
        近期/缺日期保留，剧集不受影响，0=不过滤。"""
        import datetime as _dt
        today = _dt.date.today()
        old_full = (today - _dt.timedelta(days=530)).isoformat()
        recent_full = (today - _dt.timedelta(days=30)).isoformat()

        def fake_get(url, params=None, timeout=15):
            page = int((params or {}).get("page", 1))
            if page > 1:
                return Mock(status_code=200, json=Mock(return_value={"data": []}))
            data = [
                {"title": "老电影完整日期", "type": "电影", "year": "2025", "release_date": old_full},
                # 阿姆鲁姆案例：豆瓣榜 release_date 短格式 "05.15"，补年份=去年，超期
                {"title": "阿姆鲁姆短日期", "type": "电影", "year": str(today.year - 1), "release_date": "05.15"},
                {"title": "新上映电影", "type": "电影", "year": "2026", "release_date": recent_full},
                {"title": "缺日期电影", "type": "电影", "year": "2026"},
                {"title": "在播剧", "type": "电视剧", "year": "2026", "status": "Returning Series"},
            ]
            return Mock(status_code=200, json=Mock(return_value={"data": data}))

        with patch("scripts.update_drama_calendar_env.requests.get", side_effect=fake_get):
            result, _, _ = _fetch_mp_ranking_boards(
                "https://mp.example.com", "token", timeout=15, min_year=0,
                movie_older_than_days=365,
            )
        movie = result.get("mp_ranking_movie", [])
        self.assertNotIn("老电影完整日期", movie)
        self.assertNotIn("阿姆鲁姆短日期", movie)
        self.assertIn("新上映电影", movie)
        self.assertIn("缺日期电影", movie)  # 缺 release_date 无法证明超期，保留
        self.assertIn("在播剧", result.get("mp_ranking_tv", []))  # 剧集不受电影超期闸影响

        # 0 = 不过滤
        with patch("scripts.update_drama_calendar_env.requests.get", side_effect=fake_get):
            result_all, _, _ = _fetch_mp_ranking_boards(
                "https://mp.example.com", "token", timeout=15, min_year=0,
                movie_older_than_days=0,
            )
        self.assertIn("阿姆鲁姆短日期", result_all.get("mp_ranking_movie", []))

    def test_undecided_titles_selection(self):
        """完结复核候选：unknown/缺状态/ended 的剧集条目入选；airing/upcoming 与电影排除。"""
        from scripts.update_drama_calendar_env import _mp_ranking_undecided_titles
        titles = {
            "mp_ranking_tv": ["豆瓣剧无状态", "在播剧", "完结缺日期剧"],
            "mp_ranking_movie": ["豆瓣电影无状态"],
            "mp_ranking_animation": ["豆瓣动画无状态"],
        }
        meta = {
            "豆瓣剧无状态": {"air_status": "unknown"},
            "在播剧": {"air_status": "airing"},
            "完结缺日期剧": {"air_status": "ended"},
            "豆瓣电影无状态": {"air_status": "unknown"},
            "豆瓣动画无状态": {},  # meta 缺 air_status 字段也算判定不了
        }
        self.assertEqual(
            _mp_ranking_undecided_titles(titles, meta),
            ["完结缺日期剧", "豆瓣剧无状态", "豆瓣动画无状态"],
        )

    def test_cut_titles_from_sources(self):
        """就地剔除：命中条目移除，空来源整个删除，未命中不受影响。"""
        from scripts.update_drama_calendar_env import _cut_titles_from_sources
        titles = {
            "mp_ranking_tv": ["甲", "乙"],
            "mp_ranking_animation": ["丙"],
            "mp_ranking_movie": ["丁"],
        }
        _cut_titles_from_sources(titles, {"甲", "丙"})
        self.assertEqual(titles, {"mp_ranking_tv": ["乙"], "mp_ranking_movie": ["丁"]})
        # 空 cut 不动
        _cut_titles_from_sources(titles, set())
        self.assertEqual(titles, {"mp_ranking_tv": ["乙"], "mp_ranking_movie": ["丁"]})


class SinkItemMetaTestCase(unittest.TestCase):
    """sink 落库时把 item_meta 的字段（地区/首播/完结/在播状态）写进条目，并用 meta 里的 tmdb_id 补身份。"""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.library_path = os.path.join(self.tmpdir.name, 'drama_library.json')

    def _run_sink(self):
        return drama_env._update_drama_library_from_sources(
            self.library_path,
            ['新剧甲'],
            {'mp_ranking_tv': ['新剧甲']},
            ['mp_ranking_tv'],
            dry_run=False,
            tmdb_api_key='k',
            tmdb_language='zh-CN',
            tmdb_region='CN',
            tmdb_timeout=5,
            tmdb_year_tolerance=2,
            tmdb_min_score=70,
            item_meta={'新剧甲': {
                'tmdb_id': 111,
                'region': '大陆',
                'first_air_date': '2026-01-15',
                'last_air_date': '2026-10-15',
                'air_status': 'airing',
            }},
        )

    def test_meta_fields_written_and_tmdb_id_used(self):
        with patch.object(drama_env, '_resolve_library_identity',
                          return_value=(None, 'unresolved')) as mock_resolver:
            self._run_sink()
        # meta 提供了 tmdb_id，不应触发 TMDB 身份解析
        self.assertEqual(mock_resolver.call_count, 0)
        items = drama_env.drama_library.load_library(self.library_path)['items']
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item['tmdbid'], 111)
        self.assertEqual(item['region'], '大陆')
        self.assertEqual(item['first_air_date'], '2026-01-15')
        self.assertEqual(item['last_air_date'], '2026-10-15')
        self.assertEqual(item['air_status'], 'airing')
        self.assertEqual(item['status'], 'ongoing')

    def test_stale_item_without_fields_gets_enriched(self):
        """博客源/手动等非 MP 榜存量条目（有 tmdbid 但缺字段）由末尾补齐步骤补字段。"""
        drama_env.drama_library.save_library({'version': 1, 'updated_at': '', 'items': [{
            'title': '博客剧', 'tmdbid': 999, 'media_type': 'tv', 'category': 'tv',
            'year': '2026', 'sources': ['calendar'], 'aliases': [], 'status': 'ongoing',
        }]}, self.library_path)
        with patch.object(drama_env, '_tmdb_enrich_fields', return_value={
            'region': '大陆', 'first_air_date': '2026-01-01',
            'last_air_date': '2026-10-01', 'air_status': 'airing',
        }):
            drama_env._update_drama_library_from_sources(
                self.library_path, ['博客剧'], {'calendar': ['博客剧']}, ['calendar'],
                dry_run=False, tmdb_api_key='k', tmdb_language='zh-CN', tmdb_region='CN',
                tmdb_timeout=5, tmdb_year_tolerance=2, tmdb_min_score=70,
            )
        item = drama_env.drama_library.load_library(self.library_path)['items'][0]
        self.assertEqual(item['region'], '大陆')
        self.assertEqual(item['first_air_date'], '2026-01-01')
        self.assertEqual(item['last_air_date'], '2026-10-01')
        self.assertEqual(item['air_status'], 'airing')


class SinkCalendarFilterTestCase(unittest.TestCase):
    """自定义源（calendar）入库过滤：类别/地区/状态白名单不命中直接砍掉。"""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.library_path = os.path.join(self.tmpdir.name, 'drama_library.json')

    def _run(self, resolved, **filters):
        with patch.object(drama_env, '_resolve_library_identity',
                          return_value=(resolved, 'ok')):
            return drama_env._update_drama_library_from_sources(
                self.library_path, ['博客剧'], {'calendar': ['博客剧']}, ['calendar'],
                dry_run=False, tmdb_api_key='k', tmdb_language='zh-CN', tmdb_region='CN',
                tmdb_timeout=5, tmdb_year_tolerance=2, tmdb_min_score=70, **filters)

    def _resolved(self, **kw):
        base = {'tmdbid': 111, 'name': '博客剧', 'year': '2026',
                'region': '大陆', 'air_status': 'airing'}
        base.update(kw)
        return base

    def test_region_filter_cuts_non_matching(self):
        self._run(self._resolved(region='大陆'), calendar_regions='日韩')
        self.assertEqual(len(drama_env.drama_library.load_library(self.library_path)['items']), 0)

    def test_region_filter_keeps_matching(self):
        self._run(self._resolved(region='大陆'), calendar_regions='大陆')
        self.assertEqual(len(drama_env.drama_library.load_library(self.library_path)['items']), 1)

    def test_status_filter_cuts_non_matching(self):
        self._run(self._resolved(air_status='airing'), calendar_air_statuses='upcoming,ended')
        self.assertEqual(len(drama_env.drama_library.load_library(self.library_path)['items']), 0)

    def test_category_filter_cuts_non_matching(self):
        # calendar 条目类别是 tv，配 movie 白名单应被砍掉
        self._run(self._resolved(), calendar_categories='movie')
        self.assertEqual(len(drama_env.drama_library.load_library(self.library_path)['items']), 0)

    def test_empty_filters_keep_all(self):
        self._run(self._resolved())
        self.assertEqual(len(drama_env.drama_library.load_library(self.library_path)['items']), 1)


class TmdbNullCachePenetrationTestCase(unittest.TestCase):
    """旧版 TMDB 缓存遗留 finished=null（查询失败占位）时，必须穿透重查而非 return None。"""

    def test_null_finished_cache_penetrates(self):
        cache = {'items': {f'zh-CN|CN|0|某剧': {'ts': drama_env.time.time(),
                                                 'finished': None, 'finished_date': '', 'note': 'tmdb_no_match'}}}
        with patch.object(drama_env, '_tmdb_fetch_finish_state',
                          return_value=(False, None, 'tmdb_rechecked', True)):
            finished, _date, note = drama_env._resolve_tmdb_finish_state(
                '某剧', api_key='k', language='zh-CN', region='CN', timeout=5,
                cache=cache, cache_ttl_hours=24, reference_year=None,
                year_tolerance=2, min_confidence_score=70, stale_finished_days=14)
        # 穿透重查：返回 False（未完结），而不是 None
        self.assertIs(finished, False)
        self.assertEqual(note, 'tmdb_rechecked')


class DeprecatedSourceCleanupTestCase(unittest.TestCase):
    """来源收敛后，存量条目上废弃来源（猫眼/豆瓣直抓）的标签自动摘除：
    命中本次写入的换新来源标签，未命中的清出名单（manual 等非废弃来源保留）。"""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.library_path = os.path.join(self.tmpdir.name, 'drama_library.json')
        self._write_library([
            {'title': '旧片甲', 'tmdbid': 1, 'media_type': 'movie', 'category': 'movie',
             'year': '2026', 'sources': ['maoyan'], 'aliases': [], 'status': 'ongoing'},
            {'title': '旧剧乙', 'tmdbid': 2, 'media_type': 'tv', 'category': 'tv',
             'year': '2026', 'sources': ['douban'], 'aliases': [], 'status': 'ongoing'},
            {'title': '手动丙', 'tmdbid': 3, 'media_type': 'tv', 'category': 'tv',
             'year': '2026', 'sources': ['douban', 'manual'], 'aliases': [], 'status': 'ongoing'},
        ])

    def _write_library(self, items):
        drama_env.drama_library.save_library(
            {'version': 1, 'updated_at': '', 'items': items}, self.library_path)

    def test_deprecated_tags_migrated(self):
        with patch.object(drama_env, '_resolve_library_identity',
                          return_value=({'tmdbid': 1, 'name': '旧片甲', 'year': '2026'}, 'ok')):
            drama_env._update_drama_library_from_sources(
                self.library_path, ['旧片甲'],
                {'mp_ranking_movie': ['旧片甲']}, ['mp_ranking', 'calendar'],
                dry_run=False, tmdb_api_key='k', tmdb_language='zh-CN', tmdb_region='CN',
                tmdb_timeout=5, tmdb_year_tolerance=2, tmdb_min_score=70)
        items = {it['title']: it for it in drama_env.drama_library.load_library(self.library_path)['items']}
        # 旧片甲：命中本次写入，旧 maoyan 标签换成 mp_ranking_movie
        self.assertEqual(items['旧片甲']['sources'], ['mp_ranking_movie'])
        # 旧剧乙：只有废弃标签且未命中 -> 清出名单
        self.assertNotIn('旧剧乙', items)
        # 手动丙：废弃标签摘掉，manual 保留
        self.assertEqual(items['手动丙']['sources'], ['manual'])


class TmdbBadResponseGuardTestCase(unittest.TestCase):
    """TMDB 偶发返回 200 + 非 dict body（如字面 null，代理/CDN 异常）：
    完结判定/电影首映/身份解析/落库全链路都不能因 NoneType.get 炸掉整轮写入。"""

    @staticmethod
    def _resp(json_obj):
        resp = Mock()
        resp.status_code = 200
        resp.content = b'x'
        resp.json.return_value = json_obj
        resp.raise_for_status.return_value = None
        return resp

    def test_finish_state_null_detail_no_crash(self):
        search = self._resp({'results': [{'id': 1, 'name': '某剧', 'popularity': 100}]})
        detail = self._resp(None)
        with patch.object(drama_env, '_tmdb_request_get', side_effect=[search, detail]):
            finished, _date, note, _has_next = drama_env._tmdb_fetch_finish_state(
                '某剧', api_key='k', language='zh-CN', region='CN', timeout=5,
                reference_year=None, year_tolerance=2, min_confidence_score=70)
        self.assertIsNone(finished)
        self.assertEqual(note, 'tmdb_bad_response')

    def test_movie_release_null_detail_no_crash(self):
        search = self._resp({'results': [{'id': 9, 'name': '某电影', 'popularity': 100}]})
        detail = self._resp(None)
        with patch.object(drama_env, '_tmdb_request_get', side_effect=[search, detail]):
            release, note = drama_env._tmdb_fetch_movie_release_date(
                '某电影', api_key='k', language='zh-CN', region='CN', timeout=5,
                reference_year=None, year_tolerance=2, min_confidence_score=70)
        self.assertIsNone(release)
        self.assertEqual(note, 'tmdb_movie_bad_response')

    def test_pick_best_result_skips_non_dict_items(self):
        results = [None, {'id': 1, 'name': '某剧', 'popularity': 100}, ['x']]
        picked, score, _reason = drama_env._tmdb_pick_best_result(
            '某剧', results, preferred_region='CN', reference_year=None, year_tolerance=2)
        self.assertIsNotNone(picked)
        self.assertGreater(score, 0)

    def test_sink_resolver_exception_does_not_crash(self):
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        library_path = os.path.join(tmpdir.name, 'drama_library.json')
        drama_env.drama_library.save_library(
            {'version': 1, 'updated_at': '', 'items': []}, library_path)
        with patch.object(drama_env, '_resolve_library_identity',
                          side_effect=AttributeError("'NoneType' object has no attribute 'get'")):
            summary = drama_env._update_drama_library_from_sources(
                library_path, ['新剧甲'],
                {'mp_ranking_tv': ['新剧甲']}, ['mp_ranking_tv'],
                dry_run=False, tmdb_api_key='k', tmdb_language='zh-CN', tmdb_region='CN',
                tmdb_timeout=5, tmdb_year_tolerance=2, tmdb_min_score=70)
        # 解析失败不炸整轮：条目按 pending 落库
        items = drama_env.drama_library.load_library(library_path)['items']
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['title'], '新剧甲')
        self.assertEqual(items[0]['status'], 'pending')
        self.assertEqual(len(summary.get('added') or []), 1)


    def test_sink_blacklist_pending_entry_does_not_crash(self):
        """黑名单标题 + TMDB 解析失败（resolved=None）走 else 落库分支：
        upsert 返回 None 不能炸 _apply_item_meta，条目不入名单。"""
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        library_path = os.path.join(tmpdir.name, 'drama_library.json')
        drama_env.drama_library.save_library(
            {'version': 1, 'updated_at': '', 'items': [], 'blacklist': [{'title': '黑剧甲'}]},
            library_path)
        with patch.object(drama_env, '_resolve_library_identity',
                          return_value=(None, 'tmdb_no_match')):
            summary = drama_env._update_drama_library_from_sources(
                library_path, ['黑剧甲'],
                {'mp_ranking_tv': ['黑剧甲']}, ['mp_ranking_tv'],
                dry_run=False, tmdb_api_key='k', tmdb_language='zh-CN', tmdb_region='CN',
                tmdb_timeout=5, tmdb_year_tolerance=2, tmdb_min_score=70)
        items = drama_env.drama_library.load_library(library_path)['items']
        self.assertEqual(len(items), 0)
        self.assertNotIn('黑剧甲', [str(x) for x in summary.get('added') or []])
        self.assertTrue(any('黑名单' in str(x) for x in summary.get('pending') or []))


class TmdbNamedListTestCase(unittest.TestCase):
    """博客「TMDB 命名格式」清单（upcoming-tmdb 汇总页）解析与入库。"""

    LIST_HTML = """
    <h2>追剧名单（TMDB 精确匹配）</h2>
    <h2>TMDB 命名格式</h2>
    <pre><code># 国产剧
小城良方 (2026) {tmdb-285625}
把黑夜点燃 (2026) {tmdb-288328}

# 定档电影
小羊肖恩3：怪兽来袭 (2026) {tmdb-1477104}

# 在映电影
鲸口脱险 (2026) {tmdb-1255833}
</code></pre>
    """

    def test_extract_entries(self):
        entries = drama_env.extract_tmdb_named_entries(self.LIST_HTML)
        self.assertEqual(len(entries), 4)
        by_title = {e["title"]: e for e in entries}
        self.assertEqual(by_title["小城良方"]["category"], "tv")
        self.assertEqual(by_title["小城良方"]["tmdb_id"], 285625)
        self.assertEqual(by_title["小城良方"]["year"], "2026")
        self.assertEqual(by_title["小羊肖恩3：怪兽来袭"]["category"], "movie")
        self.assertEqual(by_title["鲸口脱险"]["tmdb_id"], 1255833)

    def test_extract_empty_without_list_section(self):
        self.assertEqual(drama_env.extract_tmdb_named_entries("<p>普通日历页</p>"), [])
        self.assertEqual(drama_env.extract_tmdb_named_entries(""), [])

    def test_mixed_fetch_collects_list_without_keywords(self):
        """清单页条目不过上线/开播关键词，全部收录；日历页照常解析。"""
        calendar_html = "<p>《日历剧甲》上线</p>"
        pages = {
            "https://blog.example/upcoming-tmdb/": self.LIST_HTML,
            "https://blog.example/zhuiju-rili/": calendar_html,
        }
        with patch.object(drama_env, "fetch_text", side_effect=pages.__getitem__):
            titles, _lines, _states, _short, list_meta = drama_env.fetch_calendar_posts_mixed(
                list(pages), ["上线", "开播"], ["完结"], ["未完结"])
        self.assertIn("小城良方", titles)
        self.assertIn("鲸口脱险", titles)
        self.assertIn("日历剧甲", titles)
        self.assertEqual(list_meta["小城良方"]["tmdb_id"], 285625)
        self.assertEqual(list_meta["鲸口脱险"]["category"], "movie")

    def test_sink_list_movie_keeps_movie_category(self):
        """清单电影（来源 calendar + meta category=movie）落库必须是 movie，
        不能被 calendar 来源的 tv 推导覆盖。"""
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        library_path = os.path.join(tmpdir.name, 'drama_library.json')
        drama_env.drama_library.save_library(
            {'version': 1, 'updated_at': '', 'items': []}, library_path)
        summary = drama_env._update_drama_library_from_sources(
            library_path, ['鲸口脱险'],
            {'calendar': ['鲸口脱险']}, ['calendar'],
            dry_run=False, tmdb_api_key='', tmdb_language='zh-CN', tmdb_region='CN',
            tmdb_timeout=5, tmdb_year_tolerance=2, tmdb_min_score=70,
            item_meta={'鲸口脱险': {'tmdb_id': 1255833, 'category': 'movie', 'year': '2026'}},
        )
        items = drama_env.drama_library.load_library(library_path)['items']
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['category'], 'movie')
        self.assertEqual(items[0]['media_type'], 'movie')
        self.assertEqual(items[0]['tmdbid'], 1255833)
        self.assertEqual(len(summary.get('added') or []), 1)


if __name__ == "__main__":
    unittest.main()

