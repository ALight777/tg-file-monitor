# -*- coding: utf-8 -*-
import os
import sys

_APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app"))
if _APP_DIR not in sys.path:
    sys.path.append(_APP_DIR)

import share_folder_cleaner as sfc


class TestCleanMediaFolderName:
    def test_strips_quality_tags(self):
        assert sfc.clean_media_folder_name("玫瑰战争4K HDR 高码率") == "玫瑰战争"

    def test_strips_resolution_and_codec(self):
        assert sfc.clean_media_folder_name("某某剧 2160P H.265 10-bit DDP5.1") == "某某剧"

    def test_keeps_year(self):
        assert sfc.clean_media_folder_name("玫瑰战争 2025 4K") == "玫瑰战争 2025"

    def test_keeps_season_info(self):
        assert sfc.clean_media_folder_name("某某剧 第二季 4K HDR") == "某某剧 第二季"
        assert sfc.clean_media_folder_name("某某剧 S01 1080P") == "某某剧 S01"

    def test_strips_noise_brackets(self):
        assert sfc.clean_media_folder_name("玫瑰战争【4K HDR】") == "玫瑰战争"
        assert sfc.clean_media_folder_name("玫瑰战争[4K高码率](60fps)") == "玫瑰战争"

    def test_keeps_meaningful_brackets(self):
        assert sfc.clean_media_folder_name("某某剧 (导演剪辑版)") == "某某剧 导演剪辑版"

    def test_clean_name_returns_empty_when_unchanged(self):
        assert sfc.clean_media_folder_name("玫瑰战争") == "玫瑰战争"

    def test_empty_input(self):
        assert sfc.clean_media_folder_name("") == ""
        assert sfc.clean_media_folder_name("   ") == ""


class TestExtractYear:
    def test_finds_year(self):
        assert sfc.extract_year("玫瑰战争 2025") == "2025"

    def test_no_year(self):
        assert sfc.extract_year("玫瑰战争") == ""


class TestBuildCleanFolderName:
    def test_no_change_returns_empty(self):
        assert sfc.build_clean_folder_name("玫瑰战争", tmdb_api_key="") == ""

    def test_clean_without_year_when_no_tmdb_key(self):
        assert sfc.build_clean_folder_name("玫瑰战争4K HDR 高码率", tmdb_api_key="") == "玫瑰战争"

    def test_append_year_disabled(self):
        name = sfc.build_clean_folder_name("玫瑰战争4K 2025", tmdb_api_key="", append_year=False)
        assert name == "玫瑰战争 2025"

    def test_existing_year_skips_lookup(self):
        # 原名已含年份时不再查 TMDB，也不重复追加
        name = sfc.build_clean_folder_name("玫瑰战争 2025 4K HDR", tmdb_api_key="")
        assert name == "玫瑰战争 2025"

    def test_lookup_year_with_mock(self, monkeypatch):
        monkeypatch.setattr(sfc, "lookup_media_year", lambda title, key, **kw: "2025")
        name = sfc.build_clean_folder_name("玫瑰战争4K HDR 高码率", tmdb_api_key="dummy")
        assert name == "玫瑰战争 (2025)"


class TestResolveTmdbApiKey:
    def test_from_drama_calendar(self):
        assert sfc.resolve_tmdb_api_key({"drama_calendar": {"tmdb_api_key": " k1 "}}) == "k1"

    def test_from_env(self, monkeypatch):
        monkeypatch.setenv("TMDB_API_KEY", "env-key")
        assert sfc.resolve_tmdb_api_key({}) == "env-key"

    def test_empty(self, monkeypatch):
        monkeypatch.delenv("TMDB_API_KEY", raising=False)
        assert sfc.resolve_tmdb_api_key({}) == ""
