import json
import os
import tempfile
import unittest
from unittest.mock import patch

import app.app as app_module
from app import drama_library


def _entry(title, tmdbid):
    return ({'media_type': 'tv', 'tmdb_id': tmdbid, 'season': 0, 'title': title},
            f'key-{tmdbid}', f'cache-{tmdbid}')


class EmbyCompleteFinishMarkTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.library_path = os.path.join(self.tmpdir.name, 'drama_library.json')
        self._write_library([
            {'title': '乌鸦学园', 'tmdbid': 298505, 'media_type': 'tv', 'status': 'ongoing'},
            {'title': '在播剧', 'tmdbid': 1001, 'media_type': 'tv', 'status': 'ongoing'},
            {'title': '已完结剧', 'tmdbid': 1002, 'media_type': 'tv', 'status': 'finished',
             'finished_at': '2026-10-01 00:00:00'},
        ])

    def _write_library(self, items):
        with open(self.library_path, 'w', encoding='utf-8') as f:
            json.dump({'items': items}, f, ensure_ascii=False)

    def _read_library(self):
        with open(self.library_path, encoding='utf-8') as f:
            return json.load(f)

    def _run(self, statuses, facts=None):
        entries = [
            _entry('乌鸦学园', 298505),
            _entry('在播剧', 1001),
            _entry('已完结剧', 1002),
        ]
        # (has_next, quiet_days)：乌鸦学园=无排期且末集静默 10 天；在播剧=有排期
        facts = facts or {298505: (False, 10), 1001: (True, 1), 1002: (False, 30)}
        with patch.object(app_module, 'DRAMA_LIBRARY_FILE', self.library_path), \
             patch.object(app_module, '_tmdb_airing_facts', side_effect=lambda tid, key, lang='zh-CN': facts.get(tid)), \
             patch.object(app_module, '_append_drama_calendar_log', lambda lines: None):
            app_module._mark_finished_for_emby_complete(entries, statuses, 'fake-key')

    def test_complete_without_next_episode_is_marked_finished(self):
        statuses = {
            'key-298505': {'state': 'complete', 'count': 10, 'total': 10},
            'key-1001': {'state': 'complete', 'count': 8, 'total': 8},
            'key-1002': {'state': 'complete', 'count': 12, 'total': 12},
        }
        self._run(statuses)
        items = {i['title']: i for i in self._read_library()['items']}
        # 追平且无下一集排期 -> 完结
        self.assertEqual(items['乌鸦学园']['status'], 'finished')
        self.assertTrue(items['乌鸦学园']['finished_at'])
        # 追平但 TMDB 有下一集排期 -> 仍在播（防误判周更剧）
        self.assertEqual(items['在播剧']['status'], 'ongoing')
        # 已完结的保持原 finished_at 不被覆盖
        self.assertEqual(items['已完结剧']['finished_at'], '2026-10-01 00:00:00')

    def test_partial_or_unknown_total_not_marked(self):
        statuses = {
            'key-298505': {'state': 'partial', 'count': 9, 'total': 10},
            'key-1001': {'state': 'complete', 'count': 5, 'total': 0},  # 无总集数不判
            'key-1002': {'state': 'unknown', 'count': 0, 'total': 0},
        }
        self._run(statuses)
        items = {i['title']: i for i in self._read_library()['items']}
        self.assertEqual(items['乌鸦学园']['status'], 'ongoing')
        self.assertEqual(items['在播剧']['status'], 'ongoing')
        self.assertEqual(items['已完结剧']['status'], 'finished')

    def test_tmdb_check_failure_is_conservative(self):
        statuses = {'key-298505': {'state': 'complete', 'count': 10, 'total': 10}}
        entries = [_entry('乌鸦学园', 298505)]
        with patch.object(app_module, 'DRAMA_LIBRARY_FILE', self.library_path), \
             patch.object(app_module, '_tmdb_airing_facts', return_value=None), \
             patch.object(app_module, '_append_drama_calendar_log', lambda lines: None):
            app_module._mark_finished_for_emby_complete(entries, statuses, 'fake-key')
        items = {i['title']: i for i in self._read_library()['items']}
        self.assertEqual(items['乌鸦学园']['status'], 'ongoing')

    def test_recently_aired_complete_is_not_marked(self):
        """把黑夜点燃场景：日更剧 Emby 追平、TMDB 还没挂下一集（无排期），
        但末集才播 1 天、静默期不足，绝不能判完结。"""
        statuses = {'key-298505': {'state': 'complete', 'count': 8, 'total': 8}}
        entries = [_entry('乌鸦学园', 298505)]
        with patch.object(app_module, 'DRAMA_LIBRARY_FILE', self.library_path), \
             patch.object(app_module, '_tmdb_airing_facts', return_value=(False, 1)), \
             patch.object(app_module, '_append_drama_calendar_log', lambda lines: None):
            app_module._mark_finished_for_emby_complete(entries, statuses, 'fake-key')
        items = {i['title']: i for i in self._read_library()['items']}
        self.assertEqual(items['乌鸦学园']['status'], 'ongoing')

    def test_unknown_quiet_days_is_conservative(self):
        """末集日期缺失（quiet_days=None）时不冒险判完结。"""
        statuses = {'key-298505': {'state': 'complete', 'count': 10, 'total': 10}}
        entries = [_entry('乌鸦学园', 298505)]
        with patch.object(app_module, 'DRAMA_LIBRARY_FILE', self.library_path), \
             patch.object(app_module, '_tmdb_airing_facts', return_value=(False, None)), \
             patch.object(app_module, '_append_drama_calendar_log', lambda lines: None):
            app_module._mark_finished_for_emby_complete(entries, statuses, 'fake-key')
        items = {i['title']: i for i in self._read_library()['items']}
        self.assertEqual(items['乌鸦学园']['status'], 'ongoing')


if __name__ == '__main__':
    unittest.main()
