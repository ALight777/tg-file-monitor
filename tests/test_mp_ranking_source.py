import unittest
from unittest.mock import Mock, patch

from scripts.update_drama_calendar_env import (
    _fetch_mp_ranking_boards,
    _mp_ranking_item_type,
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

    def test_fetch_boards_splits_by_type_and_filters_min_year(self):
        # 构造 8 榜响应：每榜第一页返回一批混合条目，第二页返回空（触发 break）
        def fake_get(url, params=None, timeout=15):
            page = int((params or {}).get("page", 1))
            if page > 1:
                return Mock(status_code=200, json=Mock(return_value={"data": []}))
            data = [
                {"title": " 新剧甲 ", "type": "电视剧", "year": 2026},
                {"title": "新电影乙", "type": "电影", "year": 2026},
                {"title": "长青老剧", "type": "电视剧", "year": 2008},
                {"title": "新动漫丙", "type": "动漫", "year": 2025},
                {"title": "综艺丁", "type": "综艺", "year": 2026},
                {"title": "无年份", "type": "电视剧"},
                {"title": "新剧甲", "type": "电视剧", "year": 2026},  # 重复
            ]
            return Mock(status_code=200, json=Mock(return_value={"data": data}))

        with patch("scripts.update_drama_calendar_env.requests.get", side_effect=fake_get):
            result, url = _fetch_mp_ranking_boards(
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

    def test_fetch_boards_empty_on_network_error(self):
        def fake_get(url, params=None, timeout=15):
            raise ConnectionError("boom")

        with patch("scripts.update_drama_calendar_env.requests.get", side_effect=fake_get):
            result, _ = _fetch_mp_ranking_boards("https://mp.example.com", "token", timeout=15, min_year=0)
        self.assertEqual(result, {})


if __name__ == "__main__":
    unittest.main()
