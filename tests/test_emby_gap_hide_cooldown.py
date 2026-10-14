"""查漏补缺「默认隐藏冷却中条目」测试。

缺失列表 = 上次扫描快照，其中 cooldown_active=True 的条目（已提交成功、
等下载整理）默认从界面隐藏，?show_cooldown=1 时全部显示。
核心过滤逻辑在 _filter_visible_gap_missing_items。
"""
import app.app as app_module


def _item(name, cooldown=False):
    entry = {"title": name}
    if cooldown:
        entry["cooldown_active"] = True
    return entry


def test_hide_cooldown_entries_by_default():
    items = [_item("英雄", cooldown=True), _item("双峰"), _item("黄果", cooldown=True)]
    visible, hidden = app_module._filter_visible_gap_missing_items(items, False)
    assert [e["title"] for e in visible] == ["双峰"]
    assert hidden == 2


def test_show_cooldown_returns_all_entries():
    items = [_item("英雄", cooldown=True), _item("双峰")]
    visible, hidden = app_module._filter_visible_gap_missing_items(items, True)
    assert len(visible) == 2
    assert hidden == 0


def test_no_cooldown_entries_hides_nothing():
    items = [_item("双峰"), _item("黄果")]
    visible, hidden = app_module._filter_visible_gap_missing_items(items, False)
    assert len(visible) == 2
    assert hidden == 0


def test_empty_and_none_input():
    assert app_module._filter_visible_gap_missing_items(None, False) == ([], 0)
    assert app_module._filter_visible_gap_missing_items([], False) == ([], 0)


def test_non_dict_entries_are_kept():
    items = ["raw-string-entry", _item("英雄", cooldown=True), None]
    visible, hidden = app_module._filter_visible_gap_missing_items(items, False)
    assert visible == ["raw-string-entry", None], '非字典条目必须保留，不得误杀'
    assert hidden == 1


def test_cooldown_false_flag_is_visible():
    items = [{"title": "英雄", "cooldown_active": False}]
    visible, hidden = app_module._filter_visible_gap_missing_items(items, False)
    assert len(visible) == 1
    assert hidden == 0
