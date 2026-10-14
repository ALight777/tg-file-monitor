"""清除冷却立即生效：渲染前按实时 requested 状态重算冷却标记。

调度器快照 last_missing_items 的 cooldown_active 是扫描时刻计算的，
清除冷却或冷却到期后快照不会自动更新 → 页面仍显示冷却中/被隐藏。
_refresh_gap_missing_cooldown_flags 用最新 state.requested 重算。
"""
import time

import app.app as app_module


def _item(sid="s1", season=4, cooldown_active=True, remaining=20.0):
    return {
        "series_id": sid,
        "title": "英雄",
        "season": season,
        "season_label": f"S{season:02d}",
        "missing_episodes": 3,
        "cooldown_active": cooldown_active,
        "cooldown_remaining_hours": remaining,
    }


def test_cleared_cooldown_becomes_visible():
    """快照标记冷却中，但 requested 已无该 key → 重算后不再是冷却。"""
    items = [_item()]
    out = app_module._refresh_gap_missing_cooldown_flags(items, {}, 24)
    assert out[0]["cooldown_active"] is False
    assert out[0]["cooldown_remaining_hours"] == 0


def test_active_cooldown_preserved():
    """requested 里刚提交 → 仍是冷却，剩余时间按实时重算。"""
    now = time.time()
    items = [_item(remaining=24.0)]
    out = app_module._refresh_gap_missing_cooldown_flags(
        items, {"s1:S04": now - 3600}, 24,
    )
    assert out[0]["cooldown_active"] is True
    assert 22.0 <= out[0]["cooldown_remaining_hours"] <= 23.1


def test_expired_cooldown_cleared():
    """提交时间早于冷却窗口 → 冷却自然到期，标记清除。"""
    now = time.time()
    items = [_item()]
    out = app_module._refresh_gap_missing_cooldown_flags(
        items, {"s1:S04": now - 25 * 3600}, 24,
    )
    assert out[0]["cooldown_active"] is False


def test_cooldown_disabled_means_never_active():
    now = time.time()
    items = [_item()]
    out = app_module._refresh_gap_missing_cooldown_flags(
        items, {"s1:S04": now - 60}, 0,
    )
    assert out[0]["cooldown_active"] is False


def test_last_submitted_at_refreshed_from_live_state():
    now = time.time()
    items = [_item(cooldown_active=False, remaining=0)]
    out = app_module._refresh_gap_missing_cooldown_flags(
        items, {"s1:S04": now - 100}, 24,
    )
    assert out[0]["last_submitted_at"]


def test_filter_after_refresh_hides_only_live_cooldown():
    """与 _filter_visible_gap_missing_items 联动：清掉的那条恢复可见。"""
    now = time.time()
    items = [_item("s1", 4), _item("s2", 1)]
    refreshed = app_module._refresh_gap_missing_cooldown_flags(
        items, {"s2:S01": now - 100}, 24,
    )
    visible, hidden = app_module._filter_visible_gap_missing_items(refreshed, False)
    assert hidden == 1
    assert [v["series_id"] for v in visible] == ["s1"]
