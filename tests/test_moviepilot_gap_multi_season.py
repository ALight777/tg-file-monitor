"""补缺三重修复的回归测试：

1. 剧首播年 vs 季播出年误杀：Emby 条目的 ProductionYear 是剧首播年（Heroes=2006），
   而 MP 对单季资源的识别年是该季播出年（S04=2009），单值年份比对会把正主单季
   资源误杀。有 TMDB ID 时改为区间校验（first_air_date ~ last_air_date+1）。
2. 多关键词合并召回：第一个关键词命中非目标季资源（S01）就 break，会永远搜不到
   第二个关键词（英文原名）才召回的目标季资源（S04）。改为按轮合并去重，并在已
   覆盖全部缺集时提前结束。
3. S01-04 季范围解析：全季大包「Heroes S01-04 Complete」此前只识别出 S01，
   导致目标季被判为不覆盖。
"""
import unittest
from unittest.mock import Mock, patch

import app.app as app_module
from app.app import (
    _moviepilot_filter_identity,
    _moviepilot_tmdb_accepted_years,
    _moviepilot_torrent_episode_coverage,
)


def make_cfg():
    return {
        "emby_gap_fill": {},
        "moviepilot_sync": {
            "enabled": True,
            "base_url": "http://moviepilot:3000",
            "api_token": "mp-token",
        },
    }


def response(payload):
    resp = Mock()
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.json.return_value = payload
    return resp


def item(title, seeders=10, year="2009", name="Heroes"):
    torrent = {
        "title": title,
        "enclosure": f"https://site/dl/{title}.torrent",
        "seeders": seeders,
        "size": 2 * 1024 * 1024 * 1024,
    }
    return {"torrent_info": torrent, "meta_info": {"name": name, "year": year}}


HEROES_YEARS = {"2006", "2007", "2008", "2009", "2010", "2011"}


class AcceptedYearsTestCase(unittest.TestCase):
    def test_years_from_tmdb_air_dates(self):
        detail = {"first_air_date": "2006-09-25", "last_air_date": "2010-02-08"}
        with patch.object(app_module, "_tmdb_fetch_tv_detail", return_value=detail):
            years = _moviepilot_tmdb_accepted_years({"tmdb_api_key": "k"}, "1639")
        self.assertEqual(years, HEROES_YEARS)

    def test_missing_key_or_id_returns_empty(self):
        self.assertEqual(_moviepilot_tmdb_accepted_years({}, "1639"), set())
        self.assertEqual(_moviepilot_tmdb_accepted_years({"tmdb_api_key": "k"}, ""), set())

    def test_season_year_inside_range_passes_identity(self):
        rows = [item("Heroes 2009 S04 Complete", year="2009")]
        verified, _ = _moviepilot_filter_identity(
            rows, expected_tmdb_id="", accepted_titles=["heroes"],
            expected_year="2006", accepted_years=HEROES_YEARS,
        )
        self.assertEqual(len(verified), 1)

    def test_year_outside_range_still_rejected(self):
        """同年名但明显是另一部作品（2002 年电影）仍要被区间拦下。"""
        rows = [item("Heroes 2002 1080p BluRay", year="2002")]
        verified, rejected = _moviepilot_filter_identity(
            rows, expected_tmdb_id="", accepted_titles=["heroes"],
            expected_year="2006", accepted_years=HEROES_YEARS,
        )
        self.assertEqual(verified, [])
        self.assertEqual(len(rejected), 1)

    def test_empty_range_falls_back_to_single_year_match(self):
        rows = [item("Heroes 2009 S04 Complete", year="2009")]
        verified, _ = _moviepilot_filter_identity(
            rows, expected_tmdb_id="", accepted_titles=["heroes"],
            expected_year="2006", accepted_years=None,
        )
        self.assertEqual(verified, [])


class CoverageSeasonRangeTestCase(unittest.TestCase):
    def test_s01_04_range_pack_matches_target_season(self):
        _, pack = _moviepilot_torrent_episode_coverage(
            {"title": "Heroes S01-04 2006-2009 Complete 1080p Amazon WEB-DL"}, 4)
        self.assertTrue(pack)

    def test_range_without_target_season_still_excluded(self):
        cov, pack = _moviepilot_torrent_episode_coverage(
            {"title": "Heroes S01-02 Complete 1080p"}, 4)
        self.assertEqual(cov, set())
        self.assertFalse(pack)


class SeasonKeywordFirstTestCase(unittest.TestCase):
    def test_season_qualified_keyword_is_searched_first(self):
        """裸剧名召回常被 S01 资源占满（生产实测 70 条里 8 条 S01、0 条目标季），
        季号限定关键词（Heroes S04）必须排最前，一轮命中即提前结束。"""
        cfg = make_cfg()
        round1 = {"success": True, "data": [item("Heroes 2009 S04 Complete", year="2009")]}
        get = Mock(side_effect=[response(round1)])
        post = Mock(return_value=response({"success": True, "data": {"download_id": "dl-1"}}))
        with patch.object(app_module, "_moviepilot_tmdb_accepted_years", return_value=HEROES_YEARS), \
             patch.object(app_module, "_moviepilot_tmdb_enriched_titles",
                          side_effect=lambda cfg_, tid, titles: titles), \
             patch.object(app_module, "_moviepilot_maybe_start_pack_file_selection"), \
             patch("app.app.requests.get", get), \
             patch("app.app.requests.post", post):
            result = app_module._moviepilot_search_and_download_missing_episodes(
                cfg, title="英雄", year="2006", season=4,
                missing_episode_numbers=[2], tmdb_id="1639", original_title="Heroes",
            )
        self.assertTrue(result.get("ok"), result)
        first_keyword = get.call_args_list[0].kwargs["params"]["keyword"]
        self.assertEqual(first_keyword, "Heroes S04")
        # 第一轮已覆盖缺集，不应再发宽关键词请求
        self.assertEqual(get.call_count, 1)


class SearchMergeTestCase(unittest.TestCase):
    def test_later_keywords_merged_when_gap_not_covered(self):
        """季号限定轮只命中非目标季资源时不得停止，否则永远搜不到后续轮次召回的 S04。"""
        cfg = make_cfg()
        round1 = {"success": True, "data": [item("Heroes 2006 S01 Complete", year="2006")]}
        round2 = {"success": True, "data": [item("Heroes 2009 S04 Complete", year="2009")]}
        round3 = {"success": True, "data": []}
        get = Mock(side_effect=[response(round1), response(round2), response(round3)])
        post = Mock(return_value=response({"success": True, "data": {"download_id": "dl-1"}}))
        with patch.object(app_module, "_moviepilot_tmdb_accepted_years", return_value=HEROES_YEARS), \
             patch.object(app_module, "_moviepilot_tmdb_enriched_titles",
                          side_effect=lambda cfg_, tid, titles: titles), \
             patch.object(app_module, "_moviepilot_maybe_start_pack_file_selection"), \
             patch("app.app.requests.get", get), \
             patch("app.app.requests.post", post):
            result = app_module._moviepilot_search_and_download_missing_episodes(
                cfg, title="英雄", year="2006", season=4,
                missing_episode_numbers=[2], tmdb_id="1639", original_title="Heroes",
            )
        self.assertTrue(result.get("ok"), result)
        picked = post.call_args.kwargs["json"]["torrent_in"].get("title")
        self.assertEqual(picked, "Heroes 2009 S04 Complete")
        # 第二轮已覆盖缺集，第三轮关键词不应再发请求
        self.assertEqual(get.call_count, 2)


if __name__ == "__main__":
    unittest.main()
