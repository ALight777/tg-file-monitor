"""Local poster writes remain available during remote-video protection pauses."""
import fcntl
import json
import threading
import time
from unittest.mock import Mock, patch

import pytest

import app.app as app_module
from app.poster_guard import PosterGuard


@pytest.fixture
def local_save(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, 'CONFIG_DIR', str(tmp_path))
    monkeypatch.setattr(app_module, '_append_emby_manage_log', lambda *args: None)
    runtime = {'base_url': 'http://emby', 'api_key': 'key', 'user_id': 'user', 'emby_cfg': {}}
    movie_dir = tmp_path / 'movie'
    movie_dir.mkdir()
    item = {'Id': 'movie', 'Type': 'Movie', 'Path': str(movie_dir / 'movie.strm')}
    image = tmp_path / 'preview.jpg'
    image.write_bytes(b'local-poster')
    metadata = {'item_id': 'movie', 'image_mode': 'portrait', 'emby_applied_at': time.time(),
                'server_signature': app_module._emby_poster_server_signature('http://emby', 'key')}
    monkeypatch.setattr(app_module, 'load_config', lambda: {})
    monkeypatch.setattr(app_module, '_resolve_emby_poster_api_runtime', lambda *args: (runtime, ''))
    monkeypatch.setattr(app_module, '_load_emby_poster_preview', lambda *args: (metadata, str(image), ''))
    monkeypatch.setattr(app_module, '_emby_enrich_poster_storage_detail', lambda *args: item)
    monkeypatch.setattr(app_module, '_emby_fetch_primary_image_info', lambda *args, **kw: ({}, ''))
    monkeypatch.setattr(app_module, '_delete_emby_poster_preview', lambda *args: None)
    # An already uploaded preview can be retried to write its local sidecar.
    monkeypatch.setattr(app_module, '_emby_fetch_poster_item_detail', lambda *args: ({**item, 'ImageTags': {'Primary': 'tag'}}, ''))
    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session['logged_in'] = True
    return client, runtime, item, image, movie_dir


def test_manual_local_save_succeeds_during_cooldown_and_active_scan(local_save, tmp_path):
    client, _, _, _, directory = local_save
    state_path = tmp_path / 'emby_poster_guard.json'
    original = json.dumps({'blocked_until': time.time() + 3600,
                           'next_item_at': time.time() + 3600, 'items': {}})
    state_path.write_text(original)
    with open(tmp_path / 'emby_poster_guard.lock', 'a') as scan_lock:
        fcntl.flock(scan_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with patch.object(app_module.PosterGuard, 'pace', side_effect=AssertionError('local save was paced')):
            response = client.post('/api/emby/poster/apply', json={'token': 'a' * 32, 'item_id': 'movie'})
    assert response.status_code == 200, response.json
    assert response.json['success'] and not response.json.get('partial')
    assert (directory / 'poster.jpg').read_bytes() == b'local-poster'
    assert state_path.read_text() == original


def test_local_save_preserves_conflict_confirmation(local_save, tmp_path):
    client, _, _, _, directory = local_save
    (directory / 'poster.jpg').write_bytes(b'existing-poster')
    response = client.post('/api/emby/poster/apply', json={'token': 'a' * 32, 'item_id': 'movie'})
    assert response.status_code == 409
    assert response.json['conflict'] == 'poster_exists'
    assert (directory / 'poster.jpg').read_bytes() == b'existing-poster'
    assert not (tmp_path / 'emby_poster_guard.json').exists()


def test_duplicate_save_uses_separate_busy_response_and_releases_lock(local_save):
    client, *_ = local_save
    with app_module._emby_local_poster_write():
        response = client.post('/api/emby/poster/apply', json={'token': 'a' * 32, 'item_id': 'movie'})
    assert response.status_code == 409
    assert response.json['code'] == 'poster_save_busy'
    assert not response.json.get('paused')
    response = client.post('/api/emby/poster/apply', json={'token': 'a' * 32, 'item_id': 'movie'})
    assert response.status_code == 200


@pytest.mark.parametrize('error', ['HTTP 405', 'HTTP 429', 'disk full'])
def test_automatic_local_write_failure_does_not_pause_remote_reads(local_save, tmp_path, monkeypatch, error):
    _, runtime, item, image, _ = local_save
    guard = PosterGuard(str(tmp_path / 'emby_poster_guard.json'), threading.Event(),
                        policy={'failure_threshold': 1})
    monkeypatch.setattr(app_module, '_emby_fetch_poster_item_detail', lambda *args: (item, ''))
    monkeypatch.setattr(app_module, '_create_emby_poster_preview', lambda *args, **kw: ({'token': 'a' * 32, 'image_mode': 'portrait'}, ''))
    monkeypatch.setattr(app_module, '_emby_poster_preview_paths', lambda *args: (str(image), ''))
    monkeypatch.setattr(app_module, '_emby_upload_primary_image', lambda *args, **kw: (True, ''))

    def fail_save(*args, **kwargs):
        assert app_module.ACTIVE_POSTER_GUARD.get() is None
        return {}, error

    monkeypatch.setattr(app_module, '_save_emby_poster_sidecar', fail_save)
    token = app_module.ACTIVE_POSTER_GUARD.set(guard)
    try:
        assert not app_module._process_scheduled_poster_candidate(runtime, {}, guard, {'id': 'movie'})
        assert app_module.ACTIVE_POSTER_GUARD.get() is guard
        assert not guard.state.get('blocked_until')
        assert not guard.state['items']
        assert guard.state['consecutive_failures'] == 0
    finally:
        app_module.ACTIVE_POSTER_GUARD.reset(token)


def test_automatic_save_rechecks_manual_poster_before_upload(local_save, monkeypatch):
    _, runtime, item, _, _ = local_save
    monkeypatch.setattr(app_module, '_create_emby_poster_preview', lambda *args, **kw: ({'token': 'a' * 32}, ''))
    with patch.object(app_module, '_emby_fetch_poster_item_detail', side_effect=[
        (item, ''), ({**item, 'ImageTags': {'Primary': 'manually-saved'}}, ''),
    ]), patch.object(app_module, '_emby_upload_primary_image') as upload:
        assert app_module._process_scheduled_poster_candidate(runtime, {}, Mock(), {'id': 'movie'})
    upload.assert_not_called()


def test_local_write_restores_read_guard_even_on_exception(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, 'CONFIG_DIR', str(tmp_path))
    guard = object()
    token = app_module.ACTIVE_POSTER_GUARD.set(guard)
    try:
        with pytest.raises(ValueError):
            with app_module._emby_local_poster_write():
                assert app_module.ACTIVE_POSTER_GUARD.get() is None
                raise ValueError('save failed')
        assert app_module.ACTIVE_POSTER_GUARD.get() is guard
        with app_module._emby_local_poster_write():
            pass
    finally:
        app_module.ACTIVE_POSTER_GUARD.reset(token)


@pytest.mark.parametrize('status', [405, 429])
def test_manual_emby_upload_error_does_not_change_cloud_cooldown(local_save, tmp_path, monkeypatch, status):
    client, _, item, image, _ = local_save
    metadata = {'item_id': 'movie', 'image_mode': 'portrait',
                'server_signature': app_module._emby_poster_server_signature('http://emby', 'key')}
    monkeypatch.setattr(app_module, '_load_emby_poster_preview', lambda *args: (metadata, str(image), ''))
    monkeypatch.setattr(app_module, '_emby_fetch_poster_item_detail', lambda *args: (item, ''))
    state_path = tmp_path / 'emby_poster_guard.json'
    original = json.dumps({'blocked_until': time.time() + 3600, 'items': {}})
    state_path.write_text(original)
    with patch.object(app_module, '_requests_post') as post:
        post.return_value.status_code = status
        post.return_value.text = 'Emby rejected image'
        response = client.post('/api/emby/poster/apply', json={'token': 'a' * 32, 'item_id': 'movie'})
    assert response.status_code == 502
    assert str(status) in response.json['message']
    assert not response.json.get('paused')
    assert post.call_count == 1
    assert state_path.read_text() == original
