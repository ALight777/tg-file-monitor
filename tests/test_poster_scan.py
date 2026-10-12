import json
import threading
from unittest.mock import Mock, patch
from datetime import datetime, timezone

import pytest
from app.poster_scan import PosterScan
from app.poster_guard import PosterGuard, PosterPaused
import app.app as app_module


def test_completed_baseline_becomes_incremental_and_periodic_review(tmp_path):
    now = [10000.0]
    path = str(tmp_path / 'guard.json')
    def guard():
        return PosterGuard(path, threading.Event(), clock=lambda: now[0])
    first = PosterScan(guard(), ['server', 'portrait'], ['a'], review_hours=1)
    first.save_page({'items': [], 'scanned_count': 500, 'has_more': True, 'next_start_index': 500})
    resumed = PosterScan(guard(), ['server', 'portrait'], ['a'], review_hours=1)
    assert resumed.entry['cursor'] == 500
    assert resumed.since is None
    now[0] = 10050
    resumed.save_page({'items': [], 'scanned_count': 3, 'has_more': False})
    recent = PosterScan(guard(), ['server', 'portrait'], ['a'], review_hours=1)
    assert recent.entry['mode'] == 'recent'
    assert recent.since == 9700
    now[0] += 3601
    reviewed = PosterScan(guard(), ['server', 'portrait'], ['a'], review_hours=1)
    assert reviewed.entry['mode'] == 'full'
    assert reviewed.entry['cursor'] == 0
    different = PosterScan(guard(), ['server', 'landscape'], ['a'], review_hours=1)
    assert different.entry['watermark'] == 0


def test_pending_page_survives_405_and_partial_processing(tmp_path):
    now = [10000.0]
    path = str(tmp_path / 'guard.json')
    guard = PosterGuard(path, threading.Event(), clock=lambda: now[0])
    scan = PosterScan(guard, 'scope', ['a', 'b'])
    scan.save_page({'items': [{'id': 'one'}, {'id': 'two'}], 'scanned_count': 9, 'has_more': True, 'next_start_index': 9})
    scan.acknowledge('one', True)
    with pytest.raises(PosterPaused):
        guard.inspect('HTTP 405')
    restarted = PosterScan(PosterGuard(path, threading.Event(), clock=lambda: now[0]), 'scope', ['a', 'b'])
    assert restarted.entry['cursor'] == 9
    assert [i['id'] for i in restarted.ready_candidates()] == ['two']
    restarted.rotate()
    other = PosterScan(PosterGuard(path, threading.Event()), 'scope', ['a', 'b'])
    assert other.library == 'b'


def test_failed_candidates_are_deferred_and_retained(tmp_path):
    now = [10000.0]
    guard = PosterGuard(str(tmp_path / 'guard.json'), threading.Event(), clock=lambda: now[0])
    scan = PosterScan(guard, 'scope', ['a'])
    scan.save_page({'items': [{'id': 'bad'}, {'id': 'good'}], 'scanned_count': 2, 'has_more': False})
    guard.finish_item('bad', 'timeout')
    scan.acknowledge('bad', False)
    scan.acknowledge('good', True)
    assert not scan.ready_candidates()
    now[0] += 21601
    assert scan.ready_candidates()[0]['id'] == 'bad'


def test_recent_scan_stops_at_watermark_without_requesting_older_pages():
    cutoff = datetime(2026, 10, 6, tzinfo=timezone.utc).timestamp()
    items = [dict(Id='new', Type='Movie', DateCreated='2026-10-07T00:00:00Z'),
             dict(Id='old', Type='Movie', DateCreated='2026-10-05T00:00:00Z')]
    with patch.object(app_module, '_emby_request_json', return_value=(True, {'Items': items, 'TotalRecordCount': 10000}, '')) as fetch:
        result, err = app_module._emby_fetch_poster_candidates('http://emby', 'key', 'user', created_since=cutoff)
    assert not err
    assert [i['id'] for i in result['items']] == ['new']
    assert not result['has_more']
    assert fetch.call_count == 1
    assert fetch.call_args.kwargs['params']['SortBy'] == 'DateCreated,SortName'


def test_scan_limit_below_page_size_is_honored():
    with patch.object(app_module, '_emby_request_json', return_value=(True, {'Items': [], 'TotalRecordCount': 0}, '')) as fetch:
        app_module._emby_fetch_poster_candidates('http://emby', 'key', 'user', scan_limit=7)
    assert fetch.call_args.kwargs['params']['Limit'] == '7'


def test_scheduler_resumes_pending_before_new_scan_after_405(tmp_path):
    config = {'drama_calendar': {'emby_gap_fill': {'poster_scheduler_max_items': 1}}}
    runtime = dict(base_url='http://emby', api_key='key', user_id='u', emby_cfg={})
    page = {'items': [{'id': 'one'}], 'scanned_count': 8, 'has_more': True, 'next_start_index': 8}
    def blocked(runtime, cfg, guard, item):
        guard.inspect('HTTP 405')
    with patch.object(app_module, 'CONFIG_DIR', str(tmp_path)), \
         patch.object(app_module, '_EMBY_POSTER_SCHEDULER_STOP_EVENT', threading.Event()), \
         patch.object(app_module.PosterGuard, 'pace'), \
         patch.object(app_module, '_resolve_emby_poster_api_runtime', return_value=(runtime, '')), \
         patch.object(app_module, '_emby_fetch_poster_candidates', return_value=(page, '')) as fetch, \
         patch.object(app_module, '_process_scheduled_poster_candidate', side_effect=blocked) as process:
        first = app_module._run_emby_poster_scheduler_once(config)
        assert first['paused']
        state_file = tmp_path / 'emby_poster_guard.json'
        state = json.loads(state_file.read_text())
        state['blocked_until'] = 0  # Advance past cooling for this deterministic test.
        state_file.write_text(json.dumps(state))
        process.side_effect = None
        process.return_value = True
        resumed = app_module._run_emby_poster_scheduler_once(config)
        assert resumed['succeeded'] == 1
        assert resumed['next_cursor'] == 8
        assert fetch.call_count == 1
        assert resumed['pending'] == 0


def test_scan_settings_form_roundtrip_and_validation():
    with app_module.app.test_request_context(method='POST', data={
        'drama_emby_poster_scheduler_scan_limit': '123',
        'drama_emby_poster_scheduler_review_hours': '24',
    }):
        cfg = app_module._emby_gap_cfg_from_form({})
    assert cfg['poster_scheduler_scan_limit'] == 123
    assert cfg['poster_scheduler_review_hours'] == 24
    normalized = app_module._normalize_emby_gap_fill_config({
        'poster_scheduler_scan_limit': 0, 'poster_scheduler_review_hours': 'bad'})
    assert normalized['poster_scheduler_scan_limit'] == 0
    assert normalized['poster_scheduler_review_hours'] == 168


def test_pending_item_with_new_poster_does_not_extract():
    runtime = dict(base_url='http://emby', api_key='key', user_id='u', emby_cfg={})
    with patch.object(app_module, '_emby_fetch_poster_item_detail', return_value=(
        {'Id': 'one', 'Type': 'Movie', 'ImageTags': {'Primary': 'new'}}, '')), \
         patch.object(app_module, '_create_emby_poster_preview') as preview:
        from unittest.mock import Mock
        guard = Mock()
        assert app_module._process_scheduled_poster_candidate(runtime, {}, guard, {'id': 'one'})
        preview.assert_not_called()


def test_empty_folder_candidate_is_terminal_and_not_retried():
    runtime = dict(base_url='http://emby', api_key='key', user_id='u', emby_cfg={})
    candidate = {'id': 'folder-1'}
    guard = Mock()
    with patch.object(app_module, '_emby_fetch_poster_item_detail', return_value=(
        {'Id': 'folder-1', 'Type': 'Folder', 'Name': 'empty'}, '')), \
         patch.object(app_module, '_create_emby_poster_preview', return_value=({}, '该文件夹内没有可用于截帧的视频')):
        assert not app_module._process_scheduled_poster_candidate(runtime, {}, guard, candidate)
    assert candidate['_terminal_failure'] is True
    guard.finish_item.assert_called_once_with(
        'folder-1', '该文件夹内没有可用于截帧的视频', terminal=True
    )


def test_missing_emby_item_is_terminal_and_not_retried():
    runtime = dict(base_url='http://emby', api_key='key', user_id='u', emby_cfg={})
    candidate = {'id': 'gone'}
    guard = Mock()
    with patch.object(app_module, '_emby_fetch_poster_item_detail', return_value=(
        {}, 'HTTP 404: 找不到文件')):
        assert not app_module._process_scheduled_poster_candidate(runtime, {}, guard, candidate)
    assert candidate['_terminal_failure'] is True
    guard.finish_item.assert_called_once_with('gone', 'HTTP 404: 找不到文件', terminal=True)


def test_missing_video_stream_404_is_terminal():
    # 源文件已不存在的 404 重试永远不会成功，应按终态处理并从队列丢弃。
    assert app_module._is_terminal_poster_candidate_error(
        '视频截帧失败：https://emby/Videos/gone/stream: Server returned 404 Not Found'
    )
