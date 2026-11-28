import threading
from unittest.mock import patch

import pytest
from app.poster_guard import PosterGuard, PosterPaused
import app.app as app_module


@pytest.fixture(autouse=True)
def independent_scheduler_stop():
    with patch.object(app_module, '_EMBY_POSTER_SCHEDULER_STOP_EVENT', threading.Event()):
        yield


@pytest.fixture
def guard_path(tmp_path):
    return str(tmp_path / 'guard.json')


def test_405_persists_across_restart_and_doubles_cooldown(guard_path):
    now = [10000.0]
    guard = PosterGuard(guard_path, threading.Event(), clock=lambda: now[0])
    with pytest.raises(PosterPaused):
        guard.inspect('HTTP error 405 Method Not Allowed')
    assert guard.state['blocked_until'] == 13600
    restarted = PosterGuard(guard_path, threading.Event(), clock=lambda: now[0])
    with pytest.raises(PosterPaused):
        restarted.ready()
    now[0] = 13601
    restarted.ready()
    with pytest.raises(PosterPaused):
        restarted.inspect('429 Too Many Requests')
    assert restarted.state['blocked_until'] == 20801


def test_frame_budget_and_interruptible_rate_limit(guard_path):
    stop = threading.Event()
    guard = PosterGuard(guard_path, stop)
    assert guard.before_frame()
    assert not guard.before_frame()
    guard.frames = 0
    with patch.object(stop, 'wait', return_value=True) as wait:
        with pytest.raises(PosterPaused):
            guard.before_frame()
    assert 0 < wait.call_args.args[0] <= 30


def test_failed_item_backoff_and_three_failure_breaker(guard_path):
    guard = PosterGuard(guard_path, threading.Event(), clock=lambda: 10000)
    guard.finish_item('1', 'media timeout')
    assert not guard.before_item('1')
    guard.finish_item('2', 'media timeout')
    with pytest.raises(PosterPaused):
        guard.finish_item('3', 'media timeout')
    assert guard.state['blocked_until'] == 10900
    assert guard.state['items']['1'] == 31600


def test_scheduler_405_stops_batch_and_run_now_cannot_bypass(tmp_path):
    runtime = dict(base_url='http://emby', api_key='key', user_id='user', emby_cfg={})
    page = dict(items=[{'id': '1'}, {'id': '2'}], scanned_count=2, has_more=False)
    config = {'drama_calendar': {'emby_gap_fill': {'poster_scheduler_retry_count': 5}}}
    with patch.object(app_module, 'CONFIG_DIR', str(tmp_path)), \
         patch.object(app_module, '_resolve_emby_poster_api_runtime', return_value=(runtime, '')), \
         patch.object(app_module, '_emby_fetch_poster_candidates', return_value=(page, '')) as fetch, \
         patch.object(app_module, '_emby_fetch_poster_item_detail', return_value=({'Id': '1', 'Type': 'Movie'}, '')), \
         patch.object(app_module, '_create_emby_poster_preview', return_value=({}, 'HTTP 405')) as preview:
        first = app_module._run_emby_poster_scheduler_once(config)
        second = app_module._run_emby_poster_scheduler_once(config)
    assert first['paused'] and second['paused']
    assert preview.call_count == 1
    assert fetch.call_count == 1


def test_ffmpeg_405_does_not_attempt_alternate_source_or_position(tmp_path):
    guard = PosterGuard(str(tmp_path / 'guard.json'), threading.Event())
    token = app_module.ACTIVE_POSTER_GUARD.set(guard)
    try:
        with patch.object(app_module, 'EMBY_POSTER_PREVIEW_DIR', str(tmp_path)), \
             patch.object(app_module, '_emby_find_ffmpeg_executable', return_value='ffmpeg'), \
             patch.object(app_module, '_emby_poster_media_inputs', return_value=['https://a', 'https://b']), \
             patch.object(app_module, '_emby_extract_poster_frame_impl', return_value=(False, 'HTTP 405')) as frame:
            with pytest.raises(PosterPaused):
                app_module._create_emby_poster_preview('http://emby', 'key', 'user', {'Id': '1', 'Type': 'Movie'}, fast_mode=True)
        assert frame.call_count == 1
    finally:
        app_module.ACTIVE_POSTER_GUARD.reset(token)


def test_zero_retry_configuration_is_preserved():
    assert app_module._normalize_emby_gap_fill_config({'poster_scheduler_retry_count': 0})['poster_scheduler_retry_count'] == 0


def test_automatic_scan_uses_metadata_without_cloud_directory_walk(guard_path):
    token = app_module.ACTIVE_POSTER_GUARD.set(PosterGuard(guard_path, threading.Event()))
    try:
        with patch.object(app_module.os.path, 'isdir', side_effect=AssertionError('must not probe FUSE')), \
             patch.object(app_module.os, 'listdir', side_effect=AssertionError('must not list FUSE')):
            item = {'Id': 'folder', 'Type': 'Folder', 'Path': '/CloudNAS/115/folder',
                    'ImageTags': {'Primary': 'tag'}, 'PrimaryImageAspectRatio': 1.8}
            assert app_module._emby_folder_has_image_file(item)
            assert app_module._emby_poster_orientation(item) == 'landscape'
    finally:
        app_module.ACTIVE_POSTER_GUARD.reset(token)


def test_automatic_scan_checks_local_media_sidecars(guard_path):
    token = app_module.ACTIVE_POSTER_GUARD.set(PosterGuard(guard_path, threading.Event()))
    try:
        item = {'Id': 'folder', 'Type': 'Folder', 'Path': '/media/av/tg/folder',
                'ImageTags': {}, 'PrimaryImageAspectRatio': 1.8}
        with patch.object(app_module, '_emby_poster_sidecar_candidates', return_value=[
            {'path': '/media/av/tg/folder', 'source': 'Emby 原始路径'},
            {'path': '/CloudNAS/115open/av/tg/folder', 'source': 'FUSE'},
        ]), patch.object(app_module.os.path, 'isdir', side_effect=lambda path: path == '/media/av/tg/folder'), \
             patch.object(app_module.os, 'listdir', return_value=['poster.jpg']), \
             patch.object(app_module.os.path, 'isfile', return_value=True):
            assert app_module._emby_folder_has_image_file(item, image_mode='landscape')
    finally:
        app_module.ACTIVE_POSTER_GUARD.reset(token)


def test_second_process_is_blocked_before_any_requests(tmp_path):
    import fcntl
    with open(tmp_path / 'emby_poster_guard.lock', 'a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with patch.object(app_module, 'CONFIG_DIR', str(tmp_path)), \
             patch.object(app_module, '_resolve_emby_poster_api_runtime') as resolve:
            result = app_module._run_emby_poster_scheduler_once({})
        assert result['paused']
        resolve.assert_not_called()


def test_policy_zero_and_bounds():
    from app.poster_guard import normalize_poster_policy
    policy = normalize_poster_policy({'item_interval_seconds': 0, 'max_frames': 999,
                                     'cooldown_minutes': 120, 'max_cooldown_minutes': 5,
                                     'failure_threshold': 'bad'})
    assert policy['item_interval_seconds'] == 0
    assert policy['max_frames'] == 10
    assert policy['max_cooldown_minutes'] == 120
    assert policy['failure_threshold'] == 3


def test_manual_custom_policy_shares_auto_breaker(guard_path):
    manual = PosterGuard(guard_path, threading.Event(), clock=lambda: 1000, mode='manual',
                         policy={'cooldown_minutes': 5, 'max_frames': 2, 'frame_interval_seconds': 0})
    assert manual.before_frame() and manual.before_frame()
    assert not manual.before_frame()
    with pytest.raises(PosterPaused):
        manual.inspect('HTTP 405')
    auto = PosterGuard(guard_path, threading.Event(), clock=lambda: 1001)
    with pytest.raises(PosterPaused):
        auto.ready()
    assert auto.state['blocked_until'] == 1300


def test_form_round_trip_independent_policies():
    with app_module.app.test_request_context(method='POST', data={
        'drama_emby_poster_auto_protection_item_interval_seconds': '90',
        'drama_emby_poster_manual_protection_item_interval_seconds': '0',
        'drama_emby_poster_manual_protection_cooldown_minutes': '120',
    }):
        cfg = app_module._emby_gap_cfg_from_form({})
    cfg = app_module._normalize_emby_gap_fill_config(cfg)
    assert cfg['poster_auto_protection']['item_interval_seconds'] == 90
    assert cfg['poster_manual_protection']['item_interval_seconds'] == 0
    assert cfg['poster_manual_protection']['cooldown_minutes'] == 120


def test_manual_405_and_other_mode_cannot_bypass(tmp_path):
    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session['logged_in'] = True
    runtime = dict(base_url='http://emby', api_key='key', user_id='user', emby_cfg={})
    config = {'drama_calendar': {'emby_gap_fill': {'poster_manual_protection': {'cooldown_minutes': 5}}}}
    with patch.object(app_module, 'CONFIG_DIR', str(tmp_path)), \
         patch.object(app_module, 'load_config', return_value=config), \
         patch.object(app_module, '_resolve_emby_poster_api_runtime', return_value=(runtime, '')) as resolve, \
         patch.object(app_module, '_emby_fetch_poster_item_detail', return_value=({'Id': '1', 'Type': 'Movie'}, '')), \
         patch.object(app_module, '_create_emby_poster_preview', return_value=({}, 'HTTP 405')) as preview:
        first = client.post('/api/emby/poster/preview', json={'item_id': '1'})
        second = client.post('/api/emby/poster/preview', json={'item_id': '2'})
        auto = app_module._run_emby_poster_scheduler_once(config)
    assert first.status_code == second.status_code == 429
    assert first.json['code'] == second.json['code'] == 'poster_paused'
    assert auto['paused']
    assert preview.call_count == resolve.call_count == 1


def test_manual_wait_does_not_hold_worker_for_item_interval(tmp_path):
    from app.poster_guard import PosterWait
    now = [1000.0]
    first = PosterGuard(str(tmp_path / 'state.json'), threading.Event(), clock=lambda: now[0], mode='manual',
                        policy={'item_interval_seconds': 42})
    assert first.before_item('1')
    second = PosterGuard(first.path, threading.Event(), clock=lambda: now[0], mode='manual')
    with pytest.raises(PosterWait):
        second.before_item('2')
    assert second.retry_at == 1042


def test_manual_configuration_ui_renders_both_profiles():
    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session['logged_in'] = True
    with patch.object(app_module, 'load_config', return_value={}), \
         patch.object(app_module, '_build_emby_manage_context', return_value={'emby_cfg': app_module._normalize_emby_gap_fill_config({}), 'library_notify_state': {}, 'library_notify_cfg': {}, 'wxpusher_cfg': {}}):
        response = client.get('/emby_manage?tab=settings')
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    for mode in ('auto', 'manual'):
        for field in ('item_interval_seconds', 'max_frames', 'cooldown_minutes', 'failure_threshold'):
            assert f'drama_emby_poster_{mode}_protection_{field}' in body
    js_body = client.get('/static/pages/emby_manage.js').get_data(as_text=True)
    assert '/static/pages/emby_manage.js' in body
    assert 'guardedPosterFetch(previewUrl' in js_body
    assert 'await fetch(applyUrl' in js_body


def test_emby_upload_405_stops_without_cloud_cooldown(guard_path):
    guard = PosterGuard(guard_path, threading.Event(), mode='manual')
    token = app_module.ACTIVE_POSTER_GUARD.set(guard)
    try:
        with patch.object(app_module, '_requests_post') as post:
            post.return_value.status_code = 405
            ok, err = app_module._emby_upload_primary_image('http://emby', 'key', '1', b'image')
        assert not ok and '405' in err
        assert post.call_count == 1
        assert not guard.state.get('blocked_until')
    finally:
        app_module.ACTIVE_POSTER_GUARD.reset(token)
