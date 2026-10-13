"""补缺选种偏好：最低做种数过滤 + 版本偏好关键词 + 做种数权重。

真实背景：补缺自动下载经常抓到没人做种的死种（下不动）。挑选逻辑原来只把
seeders 当作最后的 tiebreaker，既无门槛也无版本偏好。新增
`moviepilot_min_seeders`（低于门槛直接不参与挑选）与
`moviepilot_prefer_keywords`（逗号分隔、越靠前越优先），并把做种数权重提前。
"""
import unittest
from unittest.mock import Mock, patch

from app.app import (
    _moviepilot_search_and_download_missing_episodes,
    _normalize_emby_gap_fill_config,
)


def make_cfg(**gap_overrides):
    gap = {}
    gap.update(gap_overrides)
    return {
        "emby_gap_fill": gap,
        "moviepilot_sync": {
            "enabled": True,
            "base_url": "http://moviepilot:3000",
            "api_token": "mp-token",
        },
    }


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


def heroes_item(title, seeders):
    torrent = {
        "title": title,
        "enclosure": "https://site/download/x.torrent",
        "seeders": seeders,
        "size": 2 * 1024 * 1024 * 1024,
    }
    return {"torrent_info": torrent, "meta_info": {"name": "Heroes", "year": "2006"}}


def run_sync(cfg, items):
    with patch("app.app.requests.get", return_value=search_response(items)), \
         patch("app.app.requests.post", return_value=download_response()) as download_post:
        result = _moviepilot_search_and_download_missing_episodes(
            cfg, title="英雄", year="2006", season=4,
            missing_episode_numbers=[2], tmdb_id="", original_title="Heroes",
        )
    picked = None
    if download_post.called:
        picked = download_post.call_args.kwargs["json"]["torrent_in"].get("title")
    return result, picked


class GapFillMinSeedersTestCase(unittest.TestCase):
    def test_dead_torrent_is_skipped_and_healthy_one_picked(self):
        cfg = make_cfg(moviepilot_min_seeders=3)
        items = [
            heroes_item("Heroes.S04E02.1080p.dead", 0),
            heroes_item("Heroes.S04E02.1080p.alive", 9),
        ]
        result, picked = run_sync(cfg, items)
        self.assertTrue(result.get("ok"))
        self.assertEqual(picked, "Heroes.S04E02.1080p.alive")

    def test_all_below_threshold_blocks_with_message(self):
        cfg = make_cfg(moviepilot_min_seeders=5)
        items = [heroes_item("Heroes.S04E02.1080p.a", 1), heroes_item("Heroes.S04E02.720p.b", 2)]
        result, picked = run_sync(cfg, items)
        self.assertFalse(result.get("ok"))
        self.assertFalse(picked)
        self.assertIn("做种数低于 5", result.get("message") or "")

    def test_zero_threshold_keeps_old_behaviour(self):
        cfg = make_cfg(moviepilot_min_seeders=0)
        result, picked = run_sync(cfg, [heroes_item("Heroes.S04E02.1080p.dead", 0)])
        self.assertTrue(result.get("ok"))
        self.assertEqual(picked, "Heroes.S04E02.1080p.dead")


class GapFillSeedersWeightTestCase(unittest.TestCase):
    def test_more_seeders_wins_over_year_match(self):
        # 做种数权重提前：高做种但标题不含年份的资源应赢过低做种含年份的。
        cfg = make_cfg()
        items = [
            heroes_item("Heroes.S04E02.2006.1080p", 1),
            heroes_item("Heroes.S04E02.WEB-DL", 30),
        ]
        result, picked = run_sync(cfg, items)
        self.assertTrue(result.get("ok"))
        self.assertEqual(picked, "Heroes.S04E02.WEB-DL")


class GapFillPreferKeywordsTestCase(unittest.TestCase):
    def test_keyword_hit_wins_over_seeders(self):
        cfg = make_cfg(moviepilot_prefer_keywords="WEB-DL, 1080p")
        items = [
            heroes_item("Heroes.S04E02.BluRay.1080p", 99),
            heroes_item("Heroes.S04E02.WEB-DL.1080p", 5),
        ]
        result, picked = run_sync(cfg, items)
        self.assertTrue(result.get("ok"))
        self.assertEqual(picked, "Heroes.S04E02.WEB-DL.1080p")

    def test_keyword_order_matters(self):
        cfg = make_cfg(moviepilot_prefer_keywords="2160p,1080p")
        items = [
            heroes_item("Heroes.S04E02.1080p", 50),
            heroes_item("Heroes.S04E02.2160p", 2),
        ]
        result, picked = run_sync(cfg, items)
        self.assertTrue(result.get("ok"))
        self.assertEqual(picked, "Heroes.S04E02.2160p")

    def test_no_keyword_match_falls_back_to_seeders(self):
        cfg = make_cfg(moviepilot_prefer_keywords="2160p")
        items = [
            heroes_item("Heroes.S04E02.720p", 1),
            heroes_item("Heroes.S04E02.1080p", 12),
        ]
        result, picked = run_sync(cfg, items)
        self.assertTrue(result.get("ok"))
        self.assertEqual(picked, "Heroes.S04E02.1080p")

    def test_success_message_shows_picked_torrent(self):
        cfg = make_cfg()
        result, _ = run_sync(cfg, [heroes_item("Heroes.S04E02.1080p", 20)])
        self.assertIn("Heroes.S04E02.1080p", result.get("message") or "")
        self.assertIn("做种 20", result.get("message") or "")


class GapFillPreferenceConfigTestCase(unittest.TestCase):
    def test_defaults(self):
        cfg = _normalize_emby_gap_fill_config({})
        self.assertEqual(cfg["moviepilot_min_seeders"], 0)
        self.assertEqual(cfg["moviepilot_prefer_keywords"], "")

    def test_values_normalized(self):
        cfg = _normalize_emby_gap_fill_config({
            "moviepilot_min_seeders": "5",
            "moviepilot_prefer_keywords": "  1080p, WEB-DL  ",
        })
        self.assertEqual(cfg["moviepilot_min_seeders"], 5)
        self.assertEqual(cfg["moviepilot_prefer_keywords"], "1080p, WEB-DL")

    def test_invalid_min_seeders_falls_back_to_zero(self):
        cfg = _normalize_emby_gap_fill_config({"moviepilot_min_seeders": "abc"})
        self.assertEqual(cfg["moviepilot_min_seeders"], 0)


class GapFillSavePathTestCase(unittest.TestCase):
    """补缺下载目录可指定：配置 moviepilot_save_path 后随下载提交传给 MP。

    真实需求（2026-10-13）：补缺 PT 下载需要落到指定目录（与 Emby 媒体库/
    整理目录对齐），此前提交只带 torrent_in，一律走 MP 默认目录。
    """

    def run_gap(self, cfg):
        items = [heroes_item("Heroes.S04E02.1080p", 9)]
        with patch("app.app.requests.get", return_value=search_response(items)), \
             patch("app.app.requests.post", return_value=download_response()) as download_post:
            result = _moviepilot_search_and_download_missing_episodes(
                cfg, title="英雄", year="2006", season=4,
                missing_episode_numbers=[2], tmdb_id="", original_title="Heroes",
            )
        payload = download_post.call_args.kwargs["json"] if download_post.called else {}
        return result, payload

    def test_save_path_passed_when_configured(self):
        result, payload = self.run_gap(make_cfg(moviepilot_save_path="/downloads/补缺"))
        self.assertTrue(result.get("ok"))
        self.assertEqual(payload.get("save_path"), "/downloads/补缺")

    def test_save_path_absent_when_empty(self):
        result, payload = self.run_gap(make_cfg())
        self.assertTrue(result.get("ok"))
        self.assertNotIn("save_path", payload)

    def test_save_path_config_defaults_and_strip(self):
        cfg = _normalize_emby_gap_fill_config({})
        self.assertEqual(cfg["moviepilot_save_path"], "")
        cfg = _normalize_emby_gap_fill_config({"moviepilot_save_path": "  /downloads/补缺  "})
        self.assertEqual(cfg["moviepilot_save_path"], "/downloads/补缺")


if __name__ == "__main__":
    unittest.main()
