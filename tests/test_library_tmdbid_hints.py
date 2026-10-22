"""总名单 tmdbid hints + 清单 from_list 标记的回归测试。

背景：清单（博客「TMDB 命名格式」汇总页）条目多为待播续集/翻拍，与已完结
老剧同名（如「好一个乖乖女」2025 老版 vs 清单 2026 版 {tmdb-338103}）。
MP 同步按标题/Emby 同名条目解析身份会订错版本；app 侧自动完结清理按标题
判完结会误删清单条目，下一轮又被清单加回来，形成抖动。
修复：清单条目落库打 from_list 标记（prune 跳过），MP 同步用总名单里的
权威 tmdbid（hint）替代标题搜索/同名复用。
"""
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts import update_drama_calendar_env as drama_env


def _response(data, status=200):
    return Mock(status_code=status, json=Mock(return_value=data))


def _norm(title):
    return drama_env._normalize_title_for_match(title)


class CollectLibraryTmdbidHintsTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.path = os.path.join(self.tmpdir.name, "drama_library.json")

    def _write(self, items):
        drama_env.drama_library.save_library(
            {"version": 1, "updated_at": "", "items": items}, self.path)

    def test_hints_cover_title_and_aliases_skip_finished(self):
        self._write([
            {"title": "好一个乖乖女", "tmdbid": 338103, "media_type": "tv", "category": "tv",
             "year": "2026", "sources": ["calendar"], "aliases": ["Good Girl"], "status": "ongoing"},
            {"title": "清单电影", "tmdbid": 555, "media_type": "movie", "category": "movie",
             "year": "2026", "sources": ["calendar"], "aliases": [], "status": "ongoing"},
            {"title": "待定剧", "tmdbid": 0, "media_type": "tv", "category": "tv",
             "year": "2026", "sources": ["calendar"], "aliases": [], "status": "pending"},
            {"title": "无身份条目", "tmdbid": 0, "media_type": "tv", "category": "tv",
             "year": "", "sources": ["calendar"], "aliases": [], "status": "pending"},
            {"title": "完结剧", "tmdbid": 777, "media_type": "tv", "category": "tv",
             "year": "2020", "sources": ["calendar"], "aliases": [], "status": "finished"},
        ])
        hints = drama_env._collect_library_tmdbid_hints(self.path)
        self.assertEqual(hints.get(_norm("好一个乖乖女")),
                         {"tmdbid": 338103, "media_type": "电视剧", "year": "2026"})
        # 别名也产出提示，指向同一身份
        self.assertEqual(hints.get(_norm("Good Girl")),
                         {"tmdbid": 338103, "media_type": "电视剧", "year": "2026"})
        # 电影类别映射为 MP 的「电影」类型
        self.assertEqual(hints.get(_norm("清单电影")),
                         {"tmdbid": 555, "media_type": "电影", "year": "2026"})
        # 无 tmdbid 但有年份的 pending 条目：产出纯年份提示（同名消歧用）
        self.assertEqual(hints.get(_norm("待定剧")),
                         {"tmdbid": 0, "media_type": "电视剧", "year": "2026"})
        # 既无 tmdbid 又无年份的条目不产出提示；已完结（非 active）条目不产出
        self.assertNotIn(_norm("无身份条目"), hints)
        self.assertNotIn(_norm("完结剧"), hints)

    def test_hint_year_falls_back_to_first_air_date(self):
        self._write([
            {"title": "只有首播日期的剧", "tmdbid": 0, "media_type": "tv", "category": "tv",
             "year": "", "first_air_date": "2026-02-17", "sources": ["mp_ranking_tv"],
             "aliases": [], "status": "ongoing"},
        ])
        hints = drama_env._collect_library_tmdbid_hints(self.path)
        self.assertEqual(hints.get(_norm("只有首播日期的剧")),
                         {"tmdbid": 0, "media_type": "电视剧", "year": "2026"})

    def test_missing_or_empty_library_yields_empty_hints(self):
        self.assertEqual(drama_env._collect_library_tmdbid_hints(""), {})
        self.assertEqual(
            drama_env._collect_library_tmdbid_hints(os.path.join(self.tmpdir.name, "none.json")),
            {})


class FromListFlagTestCase(unittest.TestCase):
    """item_meta 带 from_list=True 的条目落库写标记；下一轮 meta 里没有了要清掉。"""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.path = os.path.join(self.tmpdir.name, "drama_library.json")

    def _sink(self, item_meta):
        with patch.object(drama_env, "_resolve_library_identity",
                          return_value=(None, "unresolved")):
            return drama_env._update_drama_library_from_sources(
                self.path, ["清单剧"], {"calendar": ["清单剧"]}, ["calendar"],
                dry_run=False, tmdb_api_key="k", tmdb_language="zh-CN", tmdb_region="CN",
                tmdb_timeout=5, tmdb_year_tolerance=2, tmdb_min_score=70,
                item_meta=item_meta)

    def _item(self):
        return drama_env.drama_library.load_library(self.path)["items"][0]

    def test_flag_written_then_cleared(self):
        self._sink({"清单剧": {"tmdb_id": 338103, "category": "tv", "from_list": True}})
        item = self._item()
        self.assertEqual(item["tmdbid"], 338103)
        self.assertIs(item.get("from_list"), True)

        # 下一轮该标题不再是清单条目（无 from_list 标记的 meta）→ 历史标记被清除
        self._sink({"清单剧": {"air_status": "airing"}})
        self.assertNotIn("from_list", self._item())

    def test_flag_cleared_when_title_leaves_meta_channel(self):
        self._sink({"清单剧": {"tmdb_id": 338103, "category": "tv", "from_list": True}})
        self.assertIs(self._item().get("from_list"), True)
        # 下一轮完全没有 meta（如改走普通日历文章）→ 标记同样被清除
        self._sink(None)
        self.assertNotIn("from_list", self._item())


class SimpleSyncTmdbidHintTestCase(unittest.TestCase):
    """非全季分支：hint 命中时跳过标题搜索，直接按权威 tmdbid 订阅。"""

    def test_hint_skips_title_search_and_uses_hint_identity(self):
        hint_identity = {"tmdbid": 338103, "name": "好一个乖乖女", "year": "2026",
                         "exclude_titles": []}
        with patch.object(drama_env, "_resolve_tmdb_identity_by_id_for_sync",
                          return_value=(hint_identity, "tmdbid=338103,source=library_hint")) as by_id, \
             patch.object(drama_env, "_resolve_tmdb_tv_identity_for_sync") as tv_search, \
             patch.object(drama_env, "_resolve_tmdb_movie_identity_for_sync") as movie_search, \
             patch.object(drama_env.requests, "post",
                          return_value=_response({"success": True, "message": "ok"})) as post:
            result = drama_env._sync_moviepilot_subscriptions(
                ["好一个乖乖女"], enabled=True, base_url="http://mp", api_token="t",
                tmdb_api_key="k",
                tmdbid_hints={_norm("好一个乖乖女"): {"tmdbid": 338103, "media_type": "电视剧"}})
        by_id.assert_called_once()
        tv_search.assert_not_called()
        movie_search.assert_not_called()
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["tmdbid"], 338103)
        self.assertEqual(body["media_id"], "338103")
        self.assertEqual(body["media_source"], "themoviedb")
        self.assertEqual(body["type"], "电视剧")
        self.assertEqual(result["added"], 1)

    def test_hint_detail_failure_falls_back_to_title_search(self):
        with patch.object(drama_env, "_resolve_tmdb_identity_by_id_for_sync",
                          return_value=(None, "tmdb_detail_error:Timeout")), \
             patch.object(drama_env, "_resolve_tmdb_tv_identity_for_sync",
                          return_value=({"tmdbid": 111, "name": "好一个乖乖女", "year": "2025",
                                         "exclude_titles": []}, "ok")) as tv_search, \
             patch.object(drama_env.requests, "post",
                          return_value=_response({"success": True, "message": "ok"})) as post:
            result = drama_env._sync_moviepilot_subscriptions(
                ["好一个乖乖女"], enabled=True, base_url="http://mp", api_token="t",
                tmdb_api_key="k",
                tmdbid_hints={_norm("好一个乖乖女"): {"tmdbid": 338103, "media_type": "电视剧"}})
        # 单条同步是「新增」语境，hint 明细拉取失败回退标题搜索，不阻断本轮
        tv_search.assert_called_once()
        self.assertEqual(post.call_args.kwargs["json"]["tmdbid"], 111)
        self.assertEqual(result["added"], 1)


class AllSeasonsTmdbidHintTestCase(unittest.TestCase):
    """全季分支：清单权威 tmdbid 优先于 Emby/订阅里的同名身份。

    复现「好一个乖乖女」事故：Emby 里有 2025 老版（tmdb 111），清单要订的是
    2026 版（tmdb 338103）。无 hint 时 known 复用会把订阅绑回老剧；同名阻断
     guard 也会以「刮削身份不一致」暂缓。hint 命中时必须订新版本。
    """

    def setUp(self):
        self.subscriptions = []
        self.history = []
        self.series = [{"Id": "old", "Name": "好一个乖乖女", "Type": "Series",
                        "Status": "Ended", "ProviderIds": {"Tmdb": "111"},
                        "ProductionYear": "2025"}]
        self.episodes = {"old": []}
        self.kwargs = dict(enabled=True, base_url="http://mp", api_token="t",
                           tmdb_api_key="k", all_seasons=True,
                           emby_base_url="http://emby", emby_api_key="e",
                           emby_user_id="a" * 32, emby_library_ids="",
                           tmdbid_hints={_norm("好一个乖乖女"):
                                         {"tmdbid": 338103, "media_type": "电视剧"}})

    def _get(self, url, **kwargs):
        if url.endswith("/subscribe/list"):
            return _response(self.subscriptions)
        if url.endswith("/subscribe/history/电视剧"):
            return _response(self.history)
        if url.endswith("/subscribe/history/电影"):
            return _response(getattr(self, "movie_history", []))
        if "api.themoviedb.org" in url:
            # plan_title 按 hint 身份拉季列表：id 必须与 hint 一致
            return _response({"id": 338103,
                              "seasons": [{"season_number": 1, "episode_count": 12}],
                              "status": "In Production"})
        if "/Users/" in url:
            return _response({"Items": self.series, "TotalRecordCount": len(self.series)})
        if "/Shows/" in url:
            items = self.episodes[url.split("/")[-2]]
            return _response({"Items": items, "TotalRecordCount": len(items)})
        self.fail(url)

    def test_hint_beats_same_name_known_identity(self):
        hint_identity = {"tmdbid": 338103, "name": "好一个乖乖女", "year": "2026",
                         "exclude_titles": []}
        with patch.object(drama_env, "_resolve_tmdb_identity_by_id_for_sync",
                          return_value=(hint_identity, "ok")), \
             patch.object(drama_env, "_resolve_tmdb_tv_identity_for_sync") as tv_search, \
             patch.object(drama_env.requests, "get", side_effect=self._get), \
             patch.object(drama_env.requests, "post",
                          return_value=_response({"success": True})) as post:
            result = drama_env._sync_moviepilot_subscriptions(["好一个乖乖女"], **self.kwargs)
        tv_search.assert_not_called()
        self.assertEqual(result["added"], 1)
        body = post.call_args.kwargs["json"]
        # 订的是清单指定的 2026 版，不是 Emby 同名老剧的 111
        self.assertEqual(body["tmdbid"], 338103)
        self.assertEqual(body["season"], 1)
        self.assertEqual(body["year"], "2026")

    def test_hint_detail_failure_defers_without_title_search(self):
        with patch.object(drama_env, "_resolve_tmdb_identity_by_id_for_sync",
                          return_value=(None, "tmdb_detail_error:Timeout")), \
             patch.object(drama_env, "_resolve_tmdb_tv_identity_for_sync") as tv_search, \
             patch.object(drama_env.requests, "get", side_effect=self._get), \
             patch.object(drama_env.requests, "post") as post:
            result = drama_env._sync_moviepilot_subscriptions(["好一个乖乖女"], **self.kwargs)
        # 权威身份拉取失败不能退化成标题搜索（那正是要规避的撞名场景）
        tv_search.assert_not_called()
        post.assert_not_called()
        self.assertEqual(result["failed"], 1)
        self.assertIn("338103", result["failures"][0])

    def test_without_hint_known_binds_same_name_old_version(self):
        """对照组：无 hint 时 known 复用把订阅绑到 Emby 同名老剧（即本次修复前的事故行为）。"""
        kwargs = dict(self.kwargs)
        kwargs.pop("tmdbid_hints")

        def get(url, **kw):
            if "api.themoviedb.org" in url:
                # known 路径命中 Emby 同名条目（tmdb 111），按老版身份拉季列表
                return _response({"id": 111,
                                  "seasons": [{"season_number": 1, "episode_count": 24}],
                                  "status": "Ended"})
            return self._get(url, **kw)

        with patch.object(drama_env.requests, "get", side_effect=get), \
             patch.object(drama_env.requests, "post",
                          return_value=_response({"success": True})) as post:
            result = drama_env._sync_moviepilot_subscriptions(["好一个乖乖女"], **kwargs)
        self.assertEqual(result["added"], 1)
        self.assertEqual(post.call_args.kwargs["json"]["tmdbid"], 111)


class SeasonSuffixMoviePreserveTestCase(unittest.TestCase):
    """电影条目的结尾数字是续集编号，季数后缀清理必须按 meta 类别保留原题。"""

    def test_movie_titles_preserved_tv_still_stripped(self):
        titles = ["潜伏6", "杀人者的购物中心2", "双喜"]
        mp_meta = {"潜伏6": {"category": "movie", "tmdb_id": 1291595},
                   "杀人者的购物中心2": {"category": "tv"}}
        preserved = drama_env._season_suffix_preserve_movies(titles, mp_meta, {})
        self.assertEqual(preserved, ["潜伏6"])
        result, changed = drama_env._normalize_series_season_suffix_titles(
            titles, preserve_titles=preserved)
        # 电影续集保留原题；电视剧仍剥季号；无数字原样
        self.assertEqual(result, ["潜伏6", "杀人者的购物中心", "双喜"])
        self.assertEqual(changed, 1)

    def test_list_meta_also_preserves(self):
        preserved = drama_env._season_suffix_preserve_movies(
            ["床下有人4"], {}, {"床下有人4": {"category": "movie"}})
        self.assertEqual(preserved, ["床下有人4"])

    def test_no_meta_no_preserve(self):
        self.assertEqual(drama_env._season_suffix_preserve_movies(["潜伏6"], None, {}), [])


class MetaReferenceYearTestCase(unittest.TestCase):
    def test_year_extraction(self):
        self.assertEqual(drama_env._meta_reference_year({"year": "2025"}), 2025)
        self.assertEqual(drama_env._meta_reference_year({"year": 2026}), 2026)
        self.assertEqual(drama_env._meta_reference_year({"first_air_date": "2026-08-19"}), 2026)
        self.assertIsNone(drama_env._meta_reference_year({}))
        self.assertIsNone(drama_env._meta_reference_year(None))
        self.assertIsNone(drama_env._meta_reference_year({"year": "abc"}))


class MovieResolverReferenceYearTestCase(unittest.TestCase):
    """同名不同年：《双喜》2025（豆瓣榜）vs 2010（老片），参考年份决定选谁。"""

    @staticmethod
    def _search_resp():
        resp = Mock()
        resp.content = b"x"
        resp.raise_for_status = Mock()
        resp.json.return_value = {"results": [
            {"id": 2010, "title": "双喜", "release_date": "2010-06-01", "popularity": 30},
            {"id": 2025, "title": "双喜", "release_date": "2025-02-17", "popularity": 5},
        ]}
        return resp

    def _resolve(self, reference_year):
        with patch.object(drama_env, "_tmdb_request_get", return_value=self._search_resp()), \
             patch.object(drama_env, "_tmdb_enrich_fields", return_value={}), \
             patch.object(drama_env, "_tmdb_containing_title_conflicts", return_value=[]):
            return drama_env._resolve_tmdb_movie_identity_for_sync(
                "双喜", api_key="k", language="zh-CN", region="CN", timeout=5,
                year_tolerance=2, min_confidence_score=10,
                reference_year=reference_year)

    def test_reference_year_picks_same_name_new_film(self):
        resolved, note = self._resolve(2025)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved["tmdbid"], 2025)
        self.assertEqual(resolved["year"], "2025")

    def test_without_reference_year_picks_popular_old_film(self):
        # 无参考年份时老片热度高胜出——正是本次修复前的误订行为
        resolved, _note = self._resolve(None)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved["tmdbid"], 2010)


class LibraryIdentityCacheYearKeyTestCase(unittest.TestCase):
    """身份解析缓存键含参考年份：同名不同年是两个解析问题，互不污染。"""

    def test_cache_key_includes_reference_year(self):
        cache = {}
        identity = {"tmdbid": 2025, "name": "双喜", "year": "2025"}
        with patch.object(drama_env, "_resolve_tmdb_movie_identity_for_sync",
                          return_value=(identity, "ok")) as resolver:
            drama_env._resolve_library_identity(
                "双喜", "movie", tmdb_api_key="k", tmdb_language="zh-CN", tmdb_region="CN",
                tmdb_timeout=5, tmdb_year_tolerance=2, tmdb_min_score=10,
                identity_cache=cache, reference_year=2025)
            drama_env._resolve_library_identity(
                "双喜", "movie", tmdb_api_key="k", tmdb_language="zh-CN", tmdb_region="CN",
                tmdb_timeout=5, tmdb_year_tolerance=2, tmdb_min_score=10,
                identity_cache=cache, reference_year=2010)
            # 同一年份第二次命中缓存，不再解析
            drama_env._resolve_library_identity(
                "双喜", "movie", tmdb_api_key="k", tmdb_language="zh-CN", tmdb_region="CN",
                tmdb_timeout=5, tmdb_year_tolerance=2, tmdb_min_score=10,
                identity_cache=cache, reference_year=2025)
        self.assertEqual(resolver.call_count, 2)
        self.assertIn("movie|双喜|2025", cache)
        self.assertIn("movie|双喜|2010", cache)


class AllSeasonsYearHintTestCase(unittest.TestCase):
    """无 tmdbid 的年份提示：known 同名条目年份冲突时放弃复用，搜索按年份加权。"""

    def setUp(self):
        self.subscriptions = []
        self.history = []
        # Emby 里的同名老片（2010，tmdb 111）
        self.series = [{"Id": "old", "Name": "双喜", "Type": "Movie",
                        "ProviderIds": {"Tmdb": "111"}, "ProductionYear": "2010"}]
        self.kwargs = dict(enabled=True, base_url="http://mp", api_token="t",
                           tmdb_api_key="k", all_seasons=True,
                           emby_base_url="http://emby", emby_api_key="e",
                           emby_user_id="a" * 32, emby_library_ids="",
                           tmdbid_hints={_norm("双喜"):
                                         {"tmdbid": 0, "media_type": "电影", "year": "2026"}})

    def _get(self, url, **kwargs):
        if url.endswith("/subscribe/list"):
            return _response(self.subscriptions)
        if url.endswith("/subscribe/history/电视剧"):
            return _response(self.history)
        if url.endswith("/subscribe/history/电影"):
            return _response(getattr(self, "movie_history", []))
        if "/Users/" in url:
            return _response({"Items": self.series, "TotalRecordCount": len(self.series)})
        self.fail(url)

    def test_year_conflict_discards_known_and_searches_with_year(self):
        new_identity = {"tmdbid": 999, "name": "双喜", "year": "2026",
                        "type": "电影", "exclude_titles": []}
        with patch.object(drama_env, "_resolve_tmdb_tv_identity_for_sync",
                          return_value=(None, "tmdb_no_match")) as tv_search, \
             patch.object(drama_env, "_resolve_tmdb_movie_identity_for_sync",
                          return_value=(new_identity, "ok")) as movie_search, \
             patch.object(drama_env.requests, "get", side_effect=self._get), \
             patch.object(drama_env.requests, "post",
                          return_value=_response({"success": True})) as post:
            result = drama_env._sync_moviepilot_subscriptions(["双喜"], **self.kwargs)
        # 两个搜索都收到了名单提供的参考年份
        self.assertEqual(tv_search.call_args.kwargs.get("reference_year"), 2026)
        self.assertEqual(movie_search.call_args.kwargs.get("reference_year"), 2026)
        # 订的是年份加权选出的 2026 新片，不是 Emby 同名老片 111
        self.assertEqual(result["added"], 1)
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["tmdbid"], 999)
        self.assertEqual(body["type"], "电影")
        self.assertEqual(body["year"], "2026")

    def test_matching_year_keeps_known_reuse(self):
        """对照：年份不冲突时 known 复用照旧（Emby 同名同 ID 直接按库存身份）。"""
        self.series[0]["ProviderIds"] = {"Tmdb": "999"}
        self.series[0]["ProductionYear"] = "2026"
        with patch.object(drama_env, "_resolve_tmdb_tv_identity_for_sync") as tv_search, \
             patch.object(drama_env.requests, "get", side_effect=self._get), \
             patch.object(drama_env.requests, "post",
                          return_value=_response({"success": True})) as post:
            result = drama_env._sync_moviepilot_subscriptions(["双喜"], **self.kwargs)
        tv_search.assert_not_called()
        # 电影已在库（同 ID 匹配）→ library_complete，不重复订阅
        self.assertEqual(result["library_complete"], 1)
        post.assert_not_called()


class MpRankingMetaCategoryTestCase(unittest.TestCase):
    """MP 榜单 meta 必须带 category：续集编号保号（潜伏6 不剥成第一部）依赖它。"""

    def test_meta_carries_category_and_preserves_sequel(self):
        payload = [{"title": "潜伏6", "type": "电影", "year": "2026",
                    "release_date": "2026-08-21", "tmdb_id": None}]
        with patch.object(drama_env.requests, "get",
                          return_value=_response(payload)):
            titles, _url, meta = drama_env._fetch_mp_ranking_boards("http://mp", "t")
        self.assertIn("潜伏6", titles.get("mp_ranking_movie") or [])
        self.assertEqual(meta["潜伏6"].get("category"), "movie")
        preserved = drama_env._season_suffix_preserve_movies(
            titles["mp_ranking_movie"], meta, {})
        self.assertEqual(preserved, ["潜伏6"])


class IdentityYearConflictHealTestCase(unittest.TestCase):
    """存量条目年份与来源 meta 参考年份冲突（同名撞老片/第一部）→ 带年份重解析纠正。"""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.path = os.path.join(self.tmpdir.name, "drama_library.json")

    def _write_existing(self, year):
        drama_env.drama_library.save_library({"items": [
            {"title": "活色生香", "tmdbid": 267, "media_type": "movie", "category": "movie",
             "year": year, "sources": ["calendar"], "aliases": [],
             "status": "finished", "added_at": "2026-10-20 18:32:09"},
        ]}, self.path)

    def _sink(self):
        return drama_env._update_drama_library_from_sources(
            self.path, ["活色生香"], {"calendar": ["活色生香"]}, ["calendar"],
            dry_run=False, tmdb_api_key="k", tmdb_language="zh-CN", tmdb_region="CN",
            tmdb_timeout=5, tmdb_year_tolerance=2, tmdb_min_score=70,
            item_meta={"活色生香": {"first_air_date": "2026-10-01", "category": "movie"}})

    def _item(self):
        return drama_env.drama_library.load_library(self.path)["items"][0]

    def test_conflict_triggers_reresolution_and_overwrites(self):
        self._write_existing("1997")
        resolved = {"tmdbid": 1766670, "name": "活色生香", "year": "2026", "type": "电影"}
        with patch.object(drama_env, "_resolve_library_identity",
                          return_value=(resolved, "tmdb_movie_id=1766670")) as resolver:
            self._sink()
        resolver.assert_called_once()
        # 参考年份来自 meta（2026），不是旧身份的年份
        self.assertEqual(resolver.call_args.kwargs.get("reference_year"), 2026)
        item = self._item()
        self.assertEqual(item["tmdbid"], 1766670)
        self.assertEqual(item["year"], "2026")
        # 只纠正身份字段；状态沿用既有 sink 语义（本轮完结检查未命中会复活，
        # 与是否冲突纠正无关）
        self.assertNotEqual(item["tmdbid"], 267)

    def test_no_conflict_no_reresolution(self):
        self._write_existing("2026")
        with patch.object(drama_env, "_resolve_library_identity") as resolver:
            self._sink()
        resolver.assert_not_called()
        self.assertEqual(self._item()["tmdbid"], 267)

    def test_conflict_helper(self):
        self.assertTrue(drama_env._identity_year_conflicts(
            {"year": "1997"}, {"first_air_date": "2026-10-01"}, 2))
        self.assertFalse(drama_env._identity_year_conflicts(
            {"year": "2025"}, {"first_air_date": "2026-10-01"}, 2))
        # 任一侧缺年份保守不动
        self.assertFalse(drama_env._identity_year_conflicts(
            {"year": ""}, {"first_air_date": "2026-10-01"}, 2))
        self.assertFalse(drama_env._identity_year_conflicts(
            {"year": "1997"}, {}, 2))


if __name__ == "__main__":
    unittest.main()
