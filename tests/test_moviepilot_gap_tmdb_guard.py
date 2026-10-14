"""MoviePilot 补缺直下链路的身份校验（防止按剧名搜到错配资源并下载）。

真实案例：Emby 条目 Name=英雄 / OriginalTitle=Heroes / Tmdb=1639，
生产 MP 搜索接口不返回 tmdbid，搜「英雄」会返回蜘蛛侠与《水浒英雄谱》，
后者被识别为 "The Heroes Of The Water Margin"(2006) 并被下载进库。
"""
import unittest
from unittest.mock import Mock, patch

from app.app import (
    _moviepilot_acceptable_titles,
    _moviepilot_filter_identity,
    _moviepilot_normalize_media_title,
    _moviepilot_search_and_download_missing_episodes,
    _submit_emby_gap_item,
)


DRAMA_CFG = {
    "emby_gap_fill": {},
    "moviepilot_sync": {
        "enabled": True,
        "base_url": "http://moviepilot:3000",
        "api_token": "mp-token",
    },
}

HEROES_TITLES = _moviepilot_acceptable_titles("英雄", "Heroes")


def context(title, name, year, **torrent_extra):
    torrent = {"title": title, "enclosure": title, "seeders": 20,
               "size": 2 * 1024 * 1024 * 1024}
    torrent.update(torrent_extra)
    return {"torrent_info": torrent, "meta_info": {"name": name, "year": year}}


def search_response(items):
    response = Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = {"success": True, "data": items}
    return response


def download_response():
    response = Mock()
    response.status_code = 200
    response.raise_for_status.return_value = None
    response.json.return_value = {"success": True, "data": {"download_id": "dl-1"}}
    return response


class MoviepilotGapIdentityTestCase(unittest.TestCase):
    def test_normalize_handles_punctuation_year_and_articles(self):
        self.assertEqual(_moviepilot_normalize_media_title("Heroes (2006)"), "heroes")
        self.assertEqual(_moviepilot_normalize_media_title("The Heroes Of The Water Margin"),
                         "heroesofthewatermargin")
        self.assertEqual(_moviepilot_normalize_media_title("英雄 2006"), "英雄")

    def test_wrong_show_with_same_year_is_rejected(self):
        rows = [
            context("水浒英雄谱(四).The.Heroes.of.the.Water.Mar", "The Heroes Of The Water Margin", "2006"),
            context("水浒英雄谱(三).The.Heroes.of.the.Water.Mar", "The Heroes Of The Water Margin", "2006"),
        ]
        verified, rejected = _moviepilot_filter_identity(
            rows, expected_tmdb_id="1639", accepted_titles=HEROES_TITLES, expected_year="2006")
        self.assertEqual(verified, [])
        self.assertEqual(len(rejected), 2)

    def test_correct_show_is_verified_by_recognized_name_and_year(self):
        rows = [context("Heroes.S03E23.1080p", "Heroes", "2006"),
                context("Heroes.S04E02.1080p", "Heroes", "2006"),
                context("Heroes Reborn S01E01", "Heroes Reborn", "2015")]
        verified, rejected = _moviepilot_filter_identity(
            rows, expected_tmdb_id="1639", accepted_titles=HEROES_TITLES, expected_year="2006")
        self.assertEqual([t["title"] for t in verified],
                         ["Heroes.S03E23.1080p", "Heroes.S04E02.1080p"])
        self.assertEqual(len(rejected), 1)

    def test_same_name_different_year_is_rejected(self):
        rows = [context("Heroes.2015.S01E01", "Heroes", "2015")]
        verified, _ = _moviepilot_filter_identity(
            rows, expected_tmdb_id="", accepted_titles=HEROES_TITLES, expected_year="2006")
        self.assertEqual(verified, [])

    def test_matching_tmdb_id_is_authoritative(self):
        rows = [context("anything.mkv", "完全不相关的名字", "1999", tmdbid=1639)]
        verified, _ = _moviepilot_filter_identity(
            rows, expected_tmdb_id="1639", accepted_titles=HEROES_TITLES, expected_year="2006")
        self.assertEqual(len(verified), 1)

    def test_all_results_wrong_blocks_download_with_reason(self):
        # 只搜到错配资源时：既不下载，也不再回退成旧的关键词匹配。
        wrong = [context("水浒英雄谱(四)", "The Heroes Of The Water Margin", "2006")]
        with patch("app.app.requests.get", return_value=search_response(wrong)), \
             patch("app.app.requests.post") as download_post:
            result = _moviepilot_search_and_download_missing_episodes(
                DRAMA_CFG, title="英雄", year="2006", season=4,
                missing_episode_numbers=[2], tmdb_id="1639", original_title="Heroes")

        self.assertFalse(result.get("ok"))
        self.assertIn("错配", result.get("message", ""))
        self.assertIn("Water Margin", result.get("message", ""))
        download_post.assert_not_called()

    def test_falls_back_to_original_title_keyword_when_first_search_is_wrong(self):
        wrong = [context("水浒英雄谱(四)", "The Heroes Of The Water Margin", "2006")]
        right = [context("Heroes.S04E02.1080p", "Heroes", "2006")]
        with patch("app.app.requests.get", side_effect=[search_response(wrong), search_response(right)]) as search_get, \
             patch("app.app.requests.post", return_value=download_response()) as download_post:
            result = _moviepilot_search_and_download_missing_episodes(
                DRAMA_CFG, title="英雄", year="2006", season=4,
                missing_episode_numbers=[2], tmdb_id="1639", original_title="Heroes")

        self.assertTrue(result.get("ok"))
        self.assertEqual(result.get("downloaded"), 1)
        # 季号限定关键词优先：第一轮英文原名+季号，第二轮中文名+季号
        self.assertEqual(search_get.call_args_list[0].kwargs["params"]["keyword"], "Heroes S04")
        self.assertEqual(search_get.call_args_list[1].kwargs["params"]["keyword"], "英雄 S04")
        self.assertEqual(download_post.call_args.kwargs["json"]["torrent_in"]["title"], "Heroes.S04E02.1080p")

    def test_single_item_submit_passes_identity_to_moviepilot(self):
        config = {
            "drama_calendar": {
                "emby_gap_fill": {
                    "enabled": True,
                    "base_url": "http://emby:8096",
                    "api_key": "emby-key",
                    "user_id": "",
                    "resource_provider": "moviepilot",
                    "request_cooldown_hours": 24,
                },
                "moviepilot_sync": {
                    "enabled": True,
                    "base_url": "http://moviepilot:3000",
                    "api_token": "mp-token",
                },
            },
        }
        runtime = {"enabled": False, "effective_targets": []}
        identity = {"tmdb_id": "1639", "original_title": "Heroes", "name": "英雄", "year": "2006"}
        with patch("app.app._get_self_service_runtime", return_value=runtime), \
             patch("app.app._load_emby_gap_fill_state_data", return_value={"requested": {}, "last_run": {}}), \
             patch("app.app._save_emby_gap_fill_state_data"), \
             patch("app.app._append_emby_gap_fill_log"), \
             patch("app.app._emby_fetch_series_identity", return_value=identity) as fetch_identity, \
             patch("app.app._moviepilot_search_and_download_missing_episodes",
                   return_value={"ok": True, "downloaded": 1, "message": "已下载"}) as mp_download:
            result = _submit_emby_gap_item(
                config, series_id="591381", title="英雄", season=4,
                missing_episode_numbers=[2], year="2006",
            )

        self.assertTrue(result.get("ok"))
        fetch_identity.assert_called_once_with("http://emby:8096", "emby-key", "591381")
        self.assertEqual(mp_download.call_args.kwargs.get("tmdb_id"), "1639")
        self.assertEqual(mp_download.call_args.kwargs.get("original_title"), "Heroes")


if __name__ == "__main__":
    unittest.main()
