"""海报补全对失效媒体（404 / 文件损坏）的终态判定与自动移除。"""
import threading
from unittest.mock import patch

import app.app as app_module
from app.poster_guard import PosterGuard


def make_guard(tmp_path):
    return PosterGuard(str(tmp_path / 'guard.json'), threading.Event())


RUNTIME = {'base_url': 'http://emby', 'api_key': 'key', 'user_id': 'uid', 'emby_cfg': {}}


def base_cfg(**extra):
    cfg = {'poster_scheduler_image_mode': 'auto',
           'poster_scheduler_replace_existing': False,
           'poster_scheduler_remove_dead_items': False}
    cfg.update(extra)
    return cfg


def run_candidate(guard, cfg, item_type='Movie', error='moov atom not found'):
    candidate = {'id': '123', 'type': item_type}
    item = {'Id': '123', 'Name': '测试媒体', 'Type': item_type}
    with patch.object(app_module, '_emby_fetch_poster_item_detail', return_value=(item, '')), \
         patch.object(app_module, '_emby_item_has_image_type', return_value=False), \
         patch.object(app_module, '_create_emby_poster_preview', return_value=({}, error)), \
         patch.object(app_module, '_emby_delete_item', return_value=(True, '')) as delete, \
         patch.object(app_module, '_append_emby_manage_log'):
        success = app_module._process_scheduled_poster_candidate(RUNTIME, cfg, guard, candidate)
    return success, candidate, delete


def test_terminal_error_matches_404_stream_and_corrupt_container():
    assert app_module._is_terminal_poster_candidate_error(
        'http://emby/Videos/918027/stream?Static=true Server returned 404 Not Found')
    assert app_module._is_terminal_poster_candidate_error(
        'mov,mp4,m4a,3gp,3g2,mj2 @ 0x600e37ef0900] moov atom not found')
    assert app_module._is_terminal_poster_candidate_error(
        '/CloudNAS/123云盘/av/tg/x.mp4: Invalid data found when processing input')
    assert not app_module._is_terminal_poster_candidate_error('FFmpeg 截帧超时')
    assert not app_module._is_terminal_poster_candidate_error('HTTP 405')


def test_dead_media_error_excludes_transient_timeouts():
    assert app_module._emby_dead_media_error('Server returned 404 Not Found')
    assert app_module._emby_dead_media_error('moov atom not found')
    assert app_module._emby_dead_media_error('No such file or directory')
    assert not app_module._emby_dead_media_error('FFmpeg 截帧超时')
    assert not app_module._emby_dead_media_error('媒体读取超时，无法生成任何预览画面')
    assert not app_module._emby_dead_media_error('')


def test_dead_movie_is_deleted_when_option_enabled(tmp_path):
    guard = make_guard(tmp_path)
    success, candidate, delete = run_candidate(
        guard, base_cfg(poster_scheduler_remove_dead_items=True), item_type='Movie',
        error='Server returned 404 Not Found')
    assert not success
    assert candidate.get('_removed') is True
    assert candidate.get('_terminal_failure') is True
    assert delete.call_count == 1
    assert delete.call_args.args[:3] == ('http://emby', 'key', '123')


def test_dead_movie_is_kept_when_option_disabled(tmp_path):
    guard = make_guard(tmp_path)
    success, candidate, delete = run_candidate(guard, base_cfg(), item_type='Movie')
    assert not success
    assert '_removed' not in candidate
    delete.assert_not_called()


def test_series_with_dead_episode_is_never_deleted(tmp_path):
    # 剧集只是某个分集坏了，删除整个剧集会误伤整季内容。
    guard = make_guard(tmp_path)
    success, candidate, delete = run_candidate(
        guard, base_cfg(poster_scheduler_remove_dead_items=True), item_type='Series')
    assert not success
    assert '_removed' not in candidate
    assert candidate.get('_terminal_failure') is True
    delete.assert_not_called()
