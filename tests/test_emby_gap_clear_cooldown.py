"""查漏补缺「清除冷却」action 测试。

冷却记录存于 emby_gap_fill_state.json 的 requested 表（key=剧集ID:S季），
界面上冷却中的条目提供「清除冷却」按钮（action=clear_emby_gap_cooldown），
清除后可立即重新提交补缺。
"""
from unittest.mock import patch

import app.app as app_module


def _client():
    app_module.app.config['TESTING'] = True
    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session['logged_in'] = True
    return client


def _post(client, **form):
    return client.post('/emby_manage', data=form, follow_redirects=False)


def test_clear_cooldown_removes_requested_entry(tmp_path):
    state = {'requested': {'591381:S04': 1791787412.7, '591299:S01': 1791791129.6}}
    saved = []
    with patch.object(app_module, '_load_emby_gap_fill_state_data',
                      return_value=dict(state, requested=dict(state['requested']))), \
         patch.object(app_module, '_save_emby_gap_fill_state_data',
                      side_effect=lambda s: saved.append(s)), \
         patch.object(app_module, '_append_emby_gap_fill_log'):
        resp = _post(_client(), action='clear_emby_gap_cooldown',
                     emby_series_id='591381', emby_title='英雄',
                     emby_season='4', emby_season_label='S04')
    assert resp.status_code in (301, 302)
    assert saved, '状态必须被保存'
    requested = saved[-1]['requested']
    assert '591381:S04' not in requested
    assert requested.get('591299:S01') == 1791791129.6, '其它剧的冷却不得受影响'


def test_clear_cooldown_missing_entry_is_noop(tmp_path):
    state = {'requested': {'591299:S01': 1791791129.6}}
    saved = []
    with patch.object(app_module, '_load_emby_gap_fill_state_data',
                      return_value=dict(state, requested=dict(state['requested']))), \
         patch.object(app_module, '_save_emby_gap_fill_state_data',
                      side_effect=lambda s: saved.append(s)), \
         patch.object(app_module, '_append_emby_gap_fill_log'):
        resp = _post(_client(), action='clear_emby_gap_cooldown',
                     emby_series_id='591381', emby_title='英雄',
                     emby_season='4', emby_season_label='S04')
    assert resp.status_code in (301, 302)
    assert saved[-1]['requested'].get('591299:S01') == 1791791129.6


def test_clear_cooldown_rejects_missing_params():
    called = []
    with patch.object(app_module, '_save_emby_gap_fill_state_data',
                      side_effect=lambda s: called.append(s)):
        resp = _post(_client(), action='clear_emby_gap_cooldown',
                     emby_series_id='', emby_title='', emby_season='')
    assert resp.status_code in (301, 302)
    assert not called, '参数不足时不得写状态文件'
