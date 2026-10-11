import json
import tempfile
from pathlib import Path

import pytest

from app.avdb_module import AvdbClient, AvdbApiError, run_avdb_automation


class Response:
    status_code = 200
    reason = 'OK'
    text = ''

    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


class Pages:
    def __init__(self, fail_second=False):
        self.calls = []
        self.downloads = []
        self.fail_second = fail_second
        self.pages = [
            [{'tid': 300-i, 'title': 'item', 'section': '国内成人', 'post_time': '2026-10-07'} for i in range(100)],
            [{'tid': 200-i, 'title': 'item', 'section': '国内成人', 'post_time': '2026-10-07'} for i in range(3)],
        ]

    def request(self, method, url, **kwargs):
        params = kwargs.get('params', {})
        self.calls.append((url, params))
        if url.endswith('/download/manul'):
            self.downloads.append(params['tid'])
            return Response({'code': 0})
        assert url.endswith('/automation/torrents'), 'must never use unbounded endpoint'
        second = 'cursor' in params
        if second and self.fail_second:
            raise RuntimeError('page interrupted')
        return Response({'code': 0, 'data': {
            'items': self.pages[int(second)], 'snapshot': 300,
            'next_cursor': None if second else 201,
        }})


def config(mode='since_date'):
    return {'api_key': 'test', 'base_url': 'https://avdb.example', 'downloader': '115',
            'save_path': '/国内', 'whitelist_keywords': '', 'section_whitelist': '国内成人',
            'scan_mode': mode, 'start_date': '2026-10-07'}


def test_multi_page_stream_and_server_filters():
    session = Pages()
    with tempfile.TemporaryDirectory() as d:
        result = run_avdb_automation(config(), state_file=d+'/state.json', log_file=d+'/log', session=session)
        assert result['summary']['submitted'] == 103
        assert len(set(session.downloads)) == 103
        searches = [params for url, params in session.calls if url.endswith('/automation/torrents')]
        assert searches[0] == {'keyword': '', 'sections': '["国内成人"]', 'start_date': '2026-10-07', 'page_size': 100}
        assert searches[1]['cursor'] == 201
        assert searches[1]['snapshot'] == 300
        assert len(result['items'][0]['candidates']) == 10


def test_page_failure_preserves_accepted_downloads_and_retry_does_not_duplicate():
    session = Pages(fail_second=True)
    with tempfile.TemporaryDirectory() as d:
        args = dict(state_file=d+'/state.json', log_file=d+'/log', session=session)
        first = run_avdb_automation(config(), **args)
        assert first['summary']['failed'] == 1
        assert len(json.loads(Path(d+'/state.json').read_text())['submitted_tids']) == 100
        session.fail_second = False
        second = run_avdb_automation(config(), **args)
        assert second['summary']['submitted'] == 3
        assert len(session.downloads) == 103


def test_baseline_is_committed_only_after_all_pages_and_no_historical_downloads():
    session = Pages(fail_second=True)
    with tempfile.TemporaryDirectory() as d:
        args = dict(state_file=d+'/state.json', log_file=d+'/log', session=session)
        run_avdb_automation(config('incremental'), **args)
        assert json.loads(Path(d+'/state.json').read_text())['keyword_baselines'] == {}
        session.fail_second = False
        result = run_avdb_automation(config('incremental'), **args)
        assert result['summary']['submitted'] == 0
        state = json.loads(Path(d+'/state.json').read_text())
        assert state['keyword_baselines']['']['resource_count'] == 103
        session.pages[0].insert(0, {'tid': 301, 'title': 'new', 'section': '国内成人'})
        session.pages[0].pop()
        result = run_avdb_automation(config('incremental'), **args)
        assert result['summary']['submitted'] == 1
        assert session.downloads == [301]


def test_missing_paging_contract_fails_without_legacy_fallback():
    class OldServer:
        calls = []
        def request(self, method, url, **kwargs):
            self.calls.append(url)
            return Response({'code': 0, 'data': []})
    session = OldServer()
    with pytest.raises(AvdbApiError, match='分页接口'):
        list(AvdbClient('https://avdb.example', 'test', session=session).iter_torrent_pages(''))
    assert session.calls == ['https://avdb.example/api/v1/automation/torrents']


def test_repeating_cursor_stops_instead_of_infinite_scan():
    class Repeating(Pages):
        def request(self, method, url, **kwargs):
            return Response({'data': {'items': [{'tid': 200}], 'snapshot': 300, 'next_cursor': 200}})
    with pytest.raises(AvdbApiError, match='游标'):
        list(AvdbClient('https://avdb.example', 'test', session=Repeating()).iter_torrent_pages(''))


def _large_child_result(config, trigger, result_queue):
    result_queue.put({'ok': True, 'message': 'x' * 200000})


def test_child_result_larger_than_pipe_buffer_is_received(monkeypatch):
    import app.app as application
    monkeypatch.setattr(application, '_avdb_child_entry', _large_child_result)
    result = application._run_avdb_in_child_process({}, 'test')
    assert result['ok']
    assert len(result['message']) == 200000
