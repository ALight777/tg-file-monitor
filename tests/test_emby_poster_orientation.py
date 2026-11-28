"""Automatic poster direction must follow Emby metadata through preview and save."""
import threading
from unittest.mock import Mock, patch

import pytest
from PIL import Image

import app.app as app_module


@pytest.mark.parametrize('requested,item,source,expected', [
    ('auto', {'Type': 'Movie', 'PrimaryImageAspectRatio': 1.78}, None, 'landscape'),
    ('auto', {'Type': 'Movie', 'PrimaryImageAspectRatio': .67, 'Width': 1920, 'Height': 1080}, None, 'portrait'),
    ('auto', {'Type': 'Movie', 'Width': 1920, 'Height': 1080}, None, 'portrait'),
    ('auto', {'Type': 'Series'}, {'Type': 'Episode', 'Width': 1920, 'Height': 1080}, 'portrait'),
    ('auto', {'Type': 'Folder'}, {'Type': 'Movie', 'Width': 1920, 'Height': 1080}, 'portrait'),
    ('auto', {'Type': 'Folder'}, {'Type': 'Video', 'Width': 1080, 'Height': 1920}, 'portrait'),
    ('auto', {'Type': 'Folder'}, {'Type': 'Video', 'Width': 1920, 'Height': 1080}, 'landscape'),
    ('auto', {'Type': 'Folder'}, {'Type': 'Video'}, 'landscape'),
    ('auto', {'Type': 'Movie', 'PrimaryImageAspectRatio': 'invalid'}, None, 'portrait'),
    ('auto', {'Type': 'Movie', 'PrimaryImageAspectRatio': 'Infinity'}, None, 'portrait'),
    ('auto', {'Type': 'Movie', 'PrimaryImageAspectRatio': 'NaN'}, None, 'portrait'),
    ('portrait', {'Type': 'Movie', 'PrimaryImageAspectRatio': 1.78}, None, 'portrait'),
    ('landscape', {'Type': 'Series', 'PrimaryImageAspectRatio': .67}, None, 'landscape'),
])
def test_resolve_orientation(requested, item, source, expected):
    assert app_module._resolve_emby_poster_image_mode(requested, item, source) == expected


def test_new_defaults_preserve_explicit_and_legacy_choices():
    assert app_module._normalize_emby_gap_fill_config({})['poster_scheduler_image_mode'] == 'auto'
    for mode in ('auto', 'portrait', 'landscape'):
        cfg = app_module._normalize_emby_gap_fill_config({'poster_scheduler_image_mode': mode})
        assert cfg['poster_scheduler_image_mode'] == mode
    assert app_module._normalize_emby_poster_image_mode('both') == 'portrait'
    with app_module.app.test_request_context('/', method='POST', data={
        'drama_emby_poster_scheduler_image_mode': 'auto',
    }):
        config = app_module._emby_gap_cfg_from_form({'poster_scheduler_image_mode': 'landscape'})
    assert config['poster_scheduler_image_mode'] == 'auto'


@pytest.fixture
def preview_runtime(tmp_path, monkeypatch):
    runtime = {'base_url': 'http://emby', 'api_key': 'key', 'user_id': 'user', 'emby_cfg': {}}
    monkeypatch.setattr(app_module, 'CONFIG_DIR', str(tmp_path))
    monkeypatch.setattr(app_module, 'EMBY_POSTER_PREVIEW_DIR', str(tmp_path / 'previews'))
    monkeypatch.setattr(app_module, '_EMBY_POSTER_SCHEDULER_STOP_EVENT', threading.Event())
    monkeypatch.setattr(app_module.PosterGuard, 'pace', lambda *a, **kw: None)
    monkeypatch.setattr(app_module, 'load_config', lambda: {})
    monkeypatch.setattr(app_module, '_resolve_emby_poster_api_runtime', lambda config: (runtime, ''))
    monkeypatch.setattr(app_module, '_emby_find_ffmpeg_executable', lambda: '/usr/bin/ffmpeg')
    monkeypatch.setattr(app_module, '_emby_poster_media_inputs', lambda *a: ['http://emby/video'])
    monkeypatch.setattr(app_module, '_append_emby_manage_log', lambda *a: None)

    def extract(_ffmpeg, _input, output, _position, *, width, height, **kwargs):
        Image.new('RGB', (width, height)).save(output, 'JPEG')
        return True, ''

    monkeypatch.setattr(app_module, '_emby_extract_poster_frame', extract)
    return runtime


@pytest.mark.parametrize('ratio,expected,size', [(1.78, 'landscape', (1920, 1080)), (.67, 'portrait', (1000, 1500))])
def test_auto_preview_api_persists_resolved_dimensions(preview_runtime, monkeypatch, ratio, expected, size):
    item = {'Id': 'movie', 'Type': 'Movie', 'PrimaryImageAspectRatio': ratio}
    monkeypatch.setattr(app_module, '_emby_fetch_poster_item_detail', lambda *a: (item, ''))
    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session['logged_in'] = True
    # Omitting the mode must also use the new default.
    response = client.post('/api/emby/poster/preview', json={'item_id': 'movie'})
    assert response.status_code == 200
    payload = response.get_json()
    assert payload['requested_image_mode'] == 'auto'
    assert payload['image_mode'] == expected
    assert (payload['width'], payload['height']) == size
    metadata, image_path, err = app_module._load_emby_poster_preview(payload['token'])
    assert not err
    assert metadata['image_mode'] == expected
    assert metadata['image_type'] == 'Primary'
    assert metadata['sidecar_filename'] == 'poster.jpg'
    with Image.open(image_path) as image:
        assert image.size == size


def test_auto_folder_scheduler_saves_resolved_source_orientation(preview_runtime, monkeypatch):
    item = {'Id': 'folder', 'Type': 'Folder'}
    source = {'Id': 'video', 'Type': 'Video', 'Width': 1920, 'Height': 1080}
    monkeypatch.setattr(app_module, '_emby_fetch_poster_item_detail', lambda *a: (item, ''))
    monkeypatch.setattr(app_module, '_emby_select_folder_poster_source', lambda *a: (source, ''))
    monkeypatch.setattr(app_module, '_emby_enrich_poster_storage_detail', lambda *a: item)
    with patch.object(app_module, '_save_emby_poster_sidecar', return_value=({}, '')) as save:
        assert app_module._process_scheduled_poster_candidate(
            preview_runtime, {'poster_scheduler_image_mode': 'auto'}, Mock(), {'id': 'folder'})
    assert save.call_args.kwargs['image_mode'] == 'landscape'
    assert save.call_args.kwargs['replace_existing'] is None


def test_auto_scan_keeps_requested_mode_and_skips_existing_poster():
    payload = {'TotalRecordCount': 2, 'Items': [
        {'Id': 'missing', 'Type': 'Movie'},
        {'Id': 'existing', 'Type': 'Movie', 'ImageTags': {'Primary': 'tag'}},
    ]}
    with patch.object(app_module, '_emby_request_json', return_value=(True, payload, '')):
        result, err = app_module._emby_fetch_poster_candidates('http://emby', 'key', 'user', image_mode='auto')
    assert not err
    assert [item['id'] for item in result['items']] == ['missing']
    assert result['items'][0]['missing_image_modes'] == ['auto']


@pytest.mark.parametrize('configured_mode', ['auto', 'portrait', 'landscape'])
def test_orientation_controls_render_and_keep_saved_config(configured_mode):
    from html.parser import HTMLParser

    class Selects(HTMLParser):
        def __init__(self):
            super().__init__()
            self.current = None
            self.options = {}

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == 'select':
                self.current = attrs.get('id')
                self.options[self.current] = []
            if tag == 'option' and self.current:
                self.options[self.current].append((attrs.get('value'), 'selected' in attrs))

        def handle_endtag(self, tag):
            if tag == 'select':
                self.current = None

    cfg = app_module._normalize_emby_gap_fill_config({'poster_scheduler_image_mode': configured_mode})
    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session['logged_in'] = True
    context = {'emby_cfg': cfg, 'library_notify_state': {}, 'library_notify_cfg': {}, 'wxpusher_cfg': {}}
    with patch.object(app_module, 'load_config', return_value={}), \
         patch.object(app_module, '_build_emby_manage_context', return_value=context):
        response = client.get('/emby_manage?tab=poster')
        settings_response = client.get('/emby_manage?tab=settings')
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    parser = Selects()
    parser.feed(body)
    assert [value for value, _ in parser.options['embyPosterImageMode']] == ['auto', 'portrait', 'landscape']
    assert settings_response.status_code == 200
    parser.feed(settings_response.get_data(as_text=True))
    settings = parser.options['drama_emby_poster_scheduler_image_mode']
    assert [value for value, selected in settings if selected] == [configured_mode]
    assert 'embyPosterBatchAuto' in body
    js_body = client.get('/static/pages/emby_manage.js').get_data(as_text=True)
    assert '/static/pages/emby_manage.js' in body
    assert "selectTargetMode('auto')" in js_body
