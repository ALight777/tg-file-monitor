"""MoviePilot 补缺直下链路的 TMDB 身份校验（防止按剧名搜到错配资源并下载）。"""
import unittest
from unittest.mock import Mock, patch

from app.app import (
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


def _search_payload(torrents):
    response = Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = {"success": True, "data": torrents}
    return response


def _download_response(download_id="dl-1"):
    response = Mock()
    response.status_code = 200
    response.raise_for_status.return_value = None
    response.json.return_value = {"success": True, "data": {"download_id": download_id}}
    return response


class MoviepilotGapTmdbGuardTestCase(unittest.TestCase):
    def test_mismatched_tmdb_torrents_are_blocked(self):
        # 搜「英雄」命中《水浒英雄谱》(tmdbid=999)，与条目 tmdb 1639 不一致：必须拒绝下载。
        search = _search_payload([
            {"title": "水浒英雄谱(四) Ying.Xiong.1080p", "enclosure": "wrong-1",
             "seeders": 50, "size": 2 * 1024 * 1024 * 1024},
            {"title": "水浒英雄谱(三) Ying.Xiong.1080p", "enclosure": "wrong-2",
             "seeders": 30, "size": 2 * 1024 * 1024 * 1024},
        ])
        with patch("app.app.requests.get", return_value=search), \
             patch("app.app.requests.post") as download_post:
            result = _moviepilot_search_and_download_missing_episodes(
                DRAMA_CFG,
                title="英雄",
                year="2006",
                season=4,
                missing_episode_numbers=[2],
                tmdb_id="1639",
            )

        self.assertFalse(result.get("ok"))
        self.assertIn("错配", result.get("message", ""))
        self.assertIn("1639", result.get("message", ""))
        download_post.assert_not_called()

    def test_matching_tmdb_torrent_is_downloaded_and_mismatched_ignored(self):
        search = _search_payload([
            {"title": "水浒英雄谱(四) Ying.Xiong.1080p", "enclosure": "wrong",
             "seeders": 50, "size": 2 * 1024 * 1024 * 1024},
            {"title": "英雄.The.Hero.S04E02.1080p", "enclosure": "right",
             "seeders": 10, "size": 2 * 1024 * 1024 * 1024},
        ])
        # torrent 层没有 tmdbid 时走 meta_info 补齐，这里直接给 torrent 加 tmdbid。
        torrents = [
            dict(t) for t in
            [{"title": "水浒英雄谱(四)", "enclosure": "wrong", "seeders": 50,
              "size": 2 * 1024 * 1024 * 1024, "tmdbid": 999},
             {"title": "英雄.The.Hero.S04E02", "enclosure": "right", "seeders": 10,
              "size": 2 * 1024 * 1024 * 1024, "tmdbid": 1639}]
        ]
        search = _search_payload(torrents)
        with patch("app.app.requests.get", return_value=search), \
             patch("app.app.requests.post", return_value=_download_response()) as download_post:
            result = _moviepilot_search_and_download_missing_episodes(
                DRAMA_CFG,
                title="英雄",
                year="2006",
                season=4,
                missing_episode_numbers=[2],
                tmdb_id="1639",
            )

        self.assertTrue(result.get("ok"))
        self.assertEqual(result.get("downloaded"), 1)
        submitted = download_post.call_args.kwargs["json"]
        self.assertEqual(submitted["torrent_in"]["enclosure"], "right")
        self.assertEqual(str(submitted["tmdbid"]), "1639")

    def test_without_expected_tmdb_id_keeps_keyword_behavior(self):
        torrents = [{"title": "Ying.Xiong.S04E02.1080p", "enclosure": "any",
                     "seeders": 10, "size": 2 * 1024 * 1024 * 1024}]
        search = _search_payload(torrents)
        with patch("app.app.requests.get", return_value=search), \
             patch("app.app.requests.post", return_value=_download_response()) as download_post:
            result = _moviepilot_search_and_download_missing_episodes(
                DRAMA_CFG,
                title="英雄",
                year="2006",
                season=4,
                missing_episode_numbers=[2],
                tmdb_id="",
            )

        self.assertTrue(result.get("ok"))
        download_post.assert_called_once()

    def test_single_item_submit_passes_emby_tmdb_id_to_moviepilot(self):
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
        with patch("app.app._get_self_service_runtime", return_value=runtime), \
             patch("app.app._load_emby_gap_fill_state_data", return_value={"requested": {}, "last_run": {}}), \
             patch("app.app._save_emby_gap_fill_state_data"), \
             patch("app.app._append_emby_gap_fill_log"), \
             patch("app.app._emby_fetch_series_tmdb_id", return_value="1639") as fetch_tmdb, \
             patch("app.app._moviepilot_search_and_download_missing_episodes",
                   return_value={"ok": True, "downloaded": 1, "message": "已下载"}) as mp_download:
            result = _submit_emby_gap_item(
                config,
                series_id="591381",
                title="英雄",
                season=4,
                missing_episode_numbers=[2],
                year="2006",
            )

        self.assertTrue(result.get("ok"))
        fetch_tmdb.assert_called_once_with("http://emby:8096", "emby-key", "591381")
        self.assertEqual(mp_download.call_args.kwargs.get("tmdb_id"), "1639")


if __name__ == "__main__":
    unittest.main()
