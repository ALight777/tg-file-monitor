"""查漏补缺「整季缺失检测」测试。

断档推断只能发现同季内集号空洞，发现不了整季缺失（Emby 一集都没有）。
_detect_emby_missing_whole_seasons 用 TMDB 季列表做锚点：TMDB 有且已开播、
Emby Episode 索引里一集都没有的季 → 整季记缺失，缺集号取 TMDB 季详情。
"""
from unittest.mock import patch

import app.app as app_module


def _ep(season, number):
    return {"ParentIndexNumber": season, "IndexNumber": number}


def _tv_detail(seasons):
    return {"id": 243875, "name": "测试剧", "seasons": seasons}


def _season(sn, count, air_date):
    return {"season_number": sn, "episode_count": count, "air_date": air_date}


def _season_detail(numbers_with_dates):
    return {
        "air_date": "2024-09-01",
        "episodes": [
            {"episode_number": n, "air_date": d}
            for n, d in numbers_with_dates
        ],
    }


PAST = "2024-09-26"
FUTURE = "2099-01-01"


def _run(items, tv_detail, season_details=None, only_aired=True):
    details = season_details or {}
    with patch.object(
        app_module, "_tmdb_fetch_tv_season_detail",
        side_effect=lambda key, tv_id, sn, language="zh-CN": details.get(sn),
    ):
        return app_module._detect_emby_missing_whole_seasons(
            items, tv_detail,
            only_aired=only_aired, tmdb_api_key="k", tmdb_language="zh-CN",
        )


def test_whole_season_missing_detected():
    """乔治和曼迪场景：Emby 只有 S02/S03，TMDB 有 S01 → S01 整季缺失。"""
    items = [_ep(2, n) for n in (1, 2, 3)] + [_ep(3, 1)]
    tv = _tv_detail([
        _season(1, 22, PAST),
        _season(2, 22, PAST),
        _season(3, 5, PAST),
    ])
    details = {1: _season_detail([(n, "2024-10-%02d" % min(n, 28)) for n in range(1, 23)])}
    counts, numbers = _run(items, tv, details)
    assert counts == {1: 22}
    assert numbers[1] == list(range(1, 23))


def test_present_season_skipped():
    items = [_ep(1, 1), _ep(2, 1)]
    tv = _tv_detail([_season(1, 10, PAST), _season(2, 10, PAST)])
    counts, numbers = _run(items, tv)
    assert counts == {}


def test_unaired_season_skipped():
    items = [_ep(1, 1)]
    tv = _tv_detail([_season(1, 10, PAST), _season(2, 10, FUTURE)])
    counts, _ = _run(items, tv, {2: _season_detail([(1, FUTURE)])})
    assert counts == {}, '未开播季不得报缺失'


def test_unknown_air_date_skipped():
    items = [_ep(1, 1)]
    tv = _tv_detail([_season(2, 10, None)])
    counts, _ = _run(items, tv, {2: _season_detail([(n, PAST) for n in range(1, 11)])})
    assert counts == {}, '开播日期未知的季不得报缺失'


def test_specials_season_zero_skipped():
    items = [_ep(1, 1)]
    tv = _tv_detail([_season(0, 5, PAST), _season(1, 10, PAST)])
    counts, _ = _run(items, tv)
    assert counts == {}


def test_airing_season_only_counts_aired():
    """播出中的季整季未入库：只算已播出的集。"""
    items = [_ep(1, 1)]
    tv = _tv_detail([_season(1, 10, PAST), _season(2, 12, PAST)])
    # S02 已播 3 集，其余未播
    details = {2: _season_detail([(1, PAST), (2, PAST), (3, PAST), (4, FUTURE), (5, FUTURE)])}
    counts, numbers = _run(items, tv, details)
    assert counts == {2: 3}
    assert numbers[2] == [1, 2, 3]


def test_only_aired_false_counts_all_episodes():
    items = [_ep(1, 1)]
    tv = _tv_detail([_season(2, 12, PAST)])
    details = {2: _season_detail([(1, PAST), (2, FUTURE), (3, FUTURE)])}
    counts, numbers = _run(items, tv, details, only_aired=False)
    assert counts == {2: 3}


def test_season_detail_unavailable_no_false_positive():
    items = [_ep(1, 1)]
    tv = _tv_detail([_season(2, 10, PAST)])
    counts, numbers = _run(items, tv, {})  # 季详情返回 None
    assert counts == {}, '季详情不可用时宁漏勿误'


def test_bad_tv_detail_returns_empty():
    assert _run([_ep(1, 1)], None) == ({}, {})
    assert _run([_ep(1, 1)], {}) == ({}, {})
    assert _run([_ep(1, 1)], {"seasons": "bad"}) == ({}, {})


def test_series_with_zero_episodes_flags_all_aired_seasons():
    """整部剧一集都没有（占位条目）：所有已开播季都是整季缺失。"""
    tv = _tv_detail([_season(1, 2, PAST), _season(2, 2, FUTURE)])
    details = {1: _season_detail([(1, PAST), (2, PAST)])}
    counts, _ = _run([], tv, details)
    assert counts == {1: 2}


def test_whole_season_detect_config_default_on_and_off():
    cfg = app_module._normalize_emby_gap_fill_config({})
    assert cfg["whole_season_detect"] is True
    cfg_off = app_module._normalize_emby_gap_fill_config({"whole_season_detect": "false"})
    assert cfg_off["whole_season_detect"] is False
    cfg_off2 = app_module._normalize_emby_gap_fill_config({"whole_season_detect": False})
    assert cfg_off2["whole_season_detect"] is False
