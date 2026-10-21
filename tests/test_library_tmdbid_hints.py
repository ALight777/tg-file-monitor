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

    def test_hints_cover_title_and_aliases_skip_pending_and_finished(self):
        self._write([
            {"title": "好一个乖乖女", "tmdbid": 338103, "media_type": "tv", "category": "tv",
             "year": "2026", "sources": ["calendar"], "aliases": ["Good Girl"], "status": "ongoing"},
            {"title": "清单电影", "tmdbid": 555, "media_type": "movie", "category": "movie",
             "year": "2026", "sources": ["calendar"], "aliases": [], "status": "ongoing"},
            {"title": "待定剧", "tmdbid": 0, "media_type": "tv", "category": "tv",
             "year": "2026", "sources": ["calendar"], "aliases": [], "status": "pending"},
            {"title": "完结剧", "tmdbid": 777, "media_type": "tv", "category": "tv",
             "year": "2020", "sources": ["calendar"], "aliases": [], "status": "finished"},
        ])
        hints = drama_env._collect_library_tmdbid_hints(self.path)
        self.assertEqual(hints.get(_norm("好一个乖乖女")),
                         {"tmdbid": 338103, "media_type": "电视剧"})
        # 别名也产出提示，指向同一身份
        self.assertEqual(hints.get(_norm("Good Girl")),
                         {"tmdbid": 338103, "media_type": "电视剧"})
        # 电影类别映射为 MP 的「电影」类型
        self.assertEqual(hints.get(_norm("清单电影")),
                         {"tmdbid": 555, "media_type": "电影"})
        # 无 tmdbid（pending）与已完结（非 active）条目不产出提示
        self.assertNotIn(_norm("待定剧"), hints)
        self.assertNotIn(_norm("完结剧"), hints)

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


if __name__ == "__main__":
    unittest.main()
