"""补缺身份校验的 TMDB 别名扩充。

真实背景（5.7 生产，2026-10-13）：Emby 条目「重生之门」的 OriginalTitle
被刮削成中文名本身，MoviePilot 搜索把该剧资源识别为「Be Reborn(2022)」
（TMDB 200737 的英文名），纯按 Emby 中文名 + OriginalTitle 校验必然误杀，
补缺被「已阻止错配下载」拦下，而 MP 手动搜索明明能搜到。修复：条目带
TMDB ID 时用 TMDB 的中/英文名 + 原名扩充可接受身份列表。
"""
import unittest
from unittest.mock import Mock, patch

from app.app import (
    _moviepilot_search_and_download_missing_episodes,
    _moviepilot_tmdb_enriched_titles,
)


def make_cfg(**gap_overrides):
    gap = {}
    gap.update(gap_overrides)
    return {
        "emby_gap_fill": gap,
        "tmdb_api_key": "tmdb-key",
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


def be_reborn_item(title, seeders=9):
    torrent = {
        "title": title,
        "enclosure": "https://site/download/x.torrent",
        "seeders": seeders,
        "size": 2 * 1024 * 1024 * 1024,
    }
    return {"torrent_info": torrent, "meta_info": {"name": "Be Reborn", "year": "2022"}}


def wrong_show_item(title, name="The Door", year="2009"):
    torrent = {
        "title": title,
        "enclosure": "https://site/download/y.torrent",
        "seeders": 20,
        "size": 2 * 1024 * 1024 * 1024,
    }
    return {"torrent_info": torrent, "meta_info": {"name": name, "year": year}}


TMDB_ZH = {"name": "重生之门", "original_name": "重生之门"}
TMDB_EN = {"name": "Be Reborn", "original_name": "重生之门"}


def fake_tmdb_detail(api_key, tv_id, language="zh-CN"):
    if str(tv_id) != "200737":
        return None
    return TMDB_EN if language == "en-US" else TMDB_ZH


class TmdbEnrichedTitlesTestCase(unittest.TestCase):
    def test_enriches_with_zh_en_and_original_names(self):
        with patch("app.app._tmdb_fetch_tv_detail", side_effect=fake_tmdb_detail):
            titles = _moviepilot_tmdb_enriched_titles(make_cfg(), "200737", ["重生之门"])
        self.assertIn("重生之门", titles)
        self.assertIn("bereborn", titles)

    def test_no_tmdb_id_or_key_keeps_original_list(self):
        with patch("app.app._tmdb_fetch_tv_detail") as fetch:
            self.assertEqual(
                _moviepilot_tmdb_enriched_titles(make_cfg(), "", ["重生之门"]),
                ["重生之门"],
            )
            cfg = make_cfg()
            cfg["tmdb_api_key"] = ""
            self.assertEqual(
                _moviepilot_tmdb_enriched_titles(cfg, "200737", ["重生之门"]),
                ["重生之门"],
            )
        fetch.assert_not_called()

    def test_tmdb_failure_keeps_original_list(self):
        with patch("app.app._tmdb_fetch_tv_detail", return_value=None):
            titles = _moviepilot_tmdb_enriched_titles(make_cfg(), "200737", ["重生之门"])
        self.assertEqual(titles, ["重生之门"])


class GapFillTmdbAliasAcceptanceTestCase(unittest.TestCase):
    def run_gap(self, cfg, items, **kwargs):
        params = dict(title="重生之门", year="2022", season=1,
                      missing_episode_numbers=[19], tmdb_id="200737",
                      original_title="重生之门")
        params.update(kwargs)
        with patch("app.app._tmdb_fetch_tv_detail", side_effect=fake_tmdb_detail), \
             patch("app.app.requests.get", return_value=search_response(items)), \
             patch("app.app.requests.post", return_value=download_response()) as download_post:
            result = _moviepilot_search_and_download_missing_episodes(cfg, **params)
        picked = None
        if download_post.called:
            picked = download_post.call_args.kwargs["json"]["torrent_in"].get("title")
        return result, picked

    def test_english_tmdb_name_accepted_for_chinese_emby_entry(self):
        # 复现生产场景：MP 只识别出「Be Reborn(2022)」，Emby 只有中文名。
        result, picked = self.run_gap(
            make_cfg(), [be_reborn_item("Be.Reborn.2022.S01E19.WEB-DL")]
        )
        self.assertTrue(result.get("ok"), result.get("message"))
        self.assertEqual(picked, "Be.Reborn.2022.S01E19.WEB-DL")

    def test_wrong_year_still_rejected(self):
        # 名字对但年份不符仍拒绝（同年名剧集保护）。
        item = be_reborn_item("Be.Reborn.2020.S01E19.WEB-DL")
        item["meta_info"]["year"] = "2020"
        result, picked = self.run_gap(make_cfg(), [item])
        self.assertFalse(result.get("ok"))
        self.assertFalse(picked)

    def test_unrelated_shows_still_blocked(self):
        result, picked = self.run_gap(
            make_cfg(), [wrong_show_item("The.Door.2009.S01E19.1080p")]
        )
        self.assertFalse(result.get("ok"))
        self.assertFalse(picked)
        self.assertIn("已阻止错配下载", result.get("message") or "")

    def test_without_tmdb_id_behaves_as_before(self):
        # 没有 TMDB ID 时不发 TMDB 请求、不接受英文名（保持原有严格行为）。
        result, picked = self.run_gap(
            make_cfg(), [be_reborn_item("Be.Reborn.2022.S01E19.WEB-DL")], tmdb_id=""
        )
        self.assertFalse(result.get("ok"))
        self.assertFalse(picked)


if __name__ == "__main__":
    unittest.main()
