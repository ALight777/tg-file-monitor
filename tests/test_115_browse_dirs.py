"""配置页 115 目录浏览器 API (/api/115/browse_dirs) 测试。"""
import pytest

import app.app as app_module


@pytest.fixture
def client(monkeypatch):
    app_module.app.config['TESTING'] = True
    c = app_module.app.test_client()
    with c.session_transaction() as session:
        session['logged_in'] = True
    return c


def _fake_client115(captured, items):
    class FakeClient:
        def __init__(self, cookie=None):
            captured['cookie'] = cookie

        def list_folder_items(self, cid, offset=0, limit=200):
            captured['cid'] = cid
            return {'success': True, 'items': items}

    return FakeClient


def test_browse_dirs_requires_cookie(client, monkeypatch):
    monkeypatch.setattr(app_module, 'load_config', lambda: {})
    resp = client.post('/api/115/browse_dirs', json={'cid': '0'})
    assert resp.status_code == 400
    assert resp.get_json()['error'] == 'NO_COOKIE'


def test_browse_dirs_filters_and_sorts_dirs(client, monkeypatch):
    monkeypatch.setattr(app_module, 'load_config',
                        lambda: {'115_cookie': 'UID=main'})
    captured = {}
    items = [
        {'id': '222', 'name': '剧集', 'is_dir': True},
        {'id': 'f999', 'name': '电影.mkv', 'is_dir': False},
        {'id': '111', 'name': '电影', 'is_dir': True},
    ]
    monkeypatch.setattr(app_module, 'Client115', _fake_client115(captured, items))

    resp = client.post('/api/115/browse_dirs', json={'cid': 'U_1_0'})
    data = resp.get_json()
    assert resp.status_code == 200
    assert data['success'] is True
    assert data['cid'] == '0'  # U_ 前缀已剥
    assert captured['cookie'] == 'UID=main'
    # 只保留目录并按名称排序（Unicode 码位序：剧 < 电）
    assert data['dirs'] == [
        {'cid': '222', 'name': '剧集'},
        {'cid': '111', 'name': '电影'},
    ]


def test_browse_dirs_secondary_account_uses_secondary_cookie(client, monkeypatch):
    monkeypatch.setattr(app_module, 'load_config', lambda: {
        '115_cookie': 'UID=main',
        '115_secondary_cookie': 'UID=sub',
    })
    captured = {}
    monkeypatch.setattr(app_module, 'Client115', _fake_client115(captured, []))

    resp = client.post('/api/115/browse_dirs',
                       json={'cid': '123', 'account': 'secondary'})
    assert resp.status_code == 200
    assert captured['cookie'] == 'UID=sub'
    assert captured['cid'] == '123'


def test_browse_dirs_explicit_cookie_overrides_config(client, monkeypatch):
    monkeypatch.setattr(app_module, 'load_config',
                        lambda: {'115_cookie': 'UID=main'})
    captured = {}
    monkeypatch.setattr(app_module, 'Client115', _fake_client115(captured, []))

    resp = client.post('/api/115/browse_dirs',
                       json={'cid': '0', 'cookie': 'UID=unsaved'})
    assert resp.status_code == 200
    assert captured['cookie'] == 'UID=unsaved'


def test_browse_dirs_list_failure_propagates(client, monkeypatch):
    monkeypatch.setattr(app_module, 'load_config',
                        lambda: {'115_cookie': 'UID=main'})

    class FailClient:
        def __init__(self, cookie=None):
            pass

        def list_folder_items(self, cid, offset=0, limit=200):
            return {'success': False, 'message': '读取目录失败: 登录失效',
                    'error': 'FS_FILES_FAILED', 'error_code': 401}

    monkeypatch.setattr(app_module, 'Client115', FailClient)
    resp = client.post('/api/115/browse_dirs', json={'cid': '0'})
    assert resp.status_code == 401
    assert resp.get_json()['success'] is False
