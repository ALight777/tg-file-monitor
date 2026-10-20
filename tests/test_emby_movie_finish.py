import datetime
import os
import tempfile
import unittest
from unittest.mock import patch

import app.app as app_module
from app import drama_library


class EmbyMovieFinishTestCase(unittest.TestCase):
    """电影入库满 N 天判完结：Emby complete + DateCreated 距今 >= days -> finished。"""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.lib_path = os.path.join(self.tmpdir.name, 'drama_library.json')
        self._write_library([{
            'title': '电影甲', 'tmdbid': 123, 'media_type': 'movie', 'category': 'movie',
            'year': '2026', 'sources': ['mp_ranking_movie'], 'aliases': [], 'status': 'ongoing',
        }])

    def _write_library(self, items):
        drama_library.save_library({'version': 1, 'updated_at': '', 'items': items}, self.lib_path)

    def _movie_entry(self):
        item = {'media_type': 'movie', 'tmdb_id': 123, 'title': '电影甲'}
        key = 'movie:123:0'
        return (item, key, ('emby-library', 'sig', key))

    def _run(self, status):
        with patch.object(app_module, 'DRAMA_LIBRARY_FILE', self.lib_path):
            app_module._mark_finished_for_emby_movie_aged(
                [self._movie_entry()], {'movie:123:0': status}, days=14)

    def _status(self, state='complete', days_ago=15):
        created = (datetime.datetime.now() - datetime.timedelta(days=days_ago)).strftime('%Y-%m-%dT%H:%M:%SZ')
        return {'state': state, 'count': 1, 'date_created': created, 'label': 'Emby 已入库'}

    def test_movie_complete_aged_finishes(self):
        self._run(self._status(days_ago=15))
        item = drama_library.load_library(self.lib_path)['items'][0]
        self.assertEqual(item['status'], 'finished')

    def test_movie_complete_recent_not_finished(self):
        self._run(self._status(days_ago=5))
        item = drama_library.load_library(self.lib_path)['items'][0]
        self.assertEqual(item['status'], 'ongoing')

    def test_movie_not_in_library_not_finished(self):
        self._run(self._status(state='none'))
        item = drama_library.load_library(self.lib_path)['items'][0]
        self.assertEqual(item['status'], 'ongoing')

    def test_movie_without_date_not_finished(self):
        self._run({'state': 'complete', 'count': 1})
        item = drama_library.load_library(self.lib_path)['items'][0]
        self.assertEqual(item['status'], 'ongoing')

    def test_days_disabled_skips(self):
        with patch.object(app_module, 'DRAMA_LIBRARY_FILE', self.lib_path):
            app_module._mark_finished_for_emby_movie_aged(
                [self._movie_entry()], {'movie:123:0': self._status(days_ago=15)}, days=0)
        item = drama_library.load_library(self.lib_path)['items'][0]
        self.assertEqual(item['status'], 'ongoing')


if __name__ == '__main__':
    unittest.main()
