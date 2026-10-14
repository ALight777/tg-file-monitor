"""查漏补缺 TMDB 详情并发预热配置测试。

tmdb_prefetch_workers 控制逐条汇总前并发预热 TMDB 剧集详情缓存的线程数：
0 = 关闭预热（回到串行），上限 16，默认 8。
"""
import app.app as app_module


def test_tmdb_prefetch_workers_default():
    cfg = app_module._normalize_emby_gap_fill_config({})
    assert cfg["tmdb_prefetch_workers"] == 8


def test_tmdb_prefetch_workers_clamped():
    cfg = app_module._normalize_emby_gap_fill_config({"tmdb_prefetch_workers": 99})
    assert cfg["tmdb_prefetch_workers"] == 16
    cfg = app_module._normalize_emby_gap_fill_config({"tmdb_prefetch_workers": -3})
    assert cfg["tmdb_prefetch_workers"] == 0


def test_tmdb_prefetch_workers_accepts_string_and_zero():
    cfg = app_module._normalize_emby_gap_fill_config({"tmdb_prefetch_workers": "4"})
    assert cfg["tmdb_prefetch_workers"] == 4
    cfg = app_module._normalize_emby_gap_fill_config({"tmdb_prefetch_workers": "0"})
    assert cfg["tmdb_prefetch_workers"] == 0


def test_tmdb_prefetch_workers_invalid_falls_back():
    cfg = app_module._normalize_emby_gap_fill_config({"tmdb_prefetch_workers": "abc"})
    assert cfg["tmdb_prefetch_workers"] == 8
    cfg = app_module._normalize_emby_gap_fill_config({"tmdb_prefetch_workers": ""})
    assert cfg["tmdb_prefetch_workers"] == 8
