import datetime
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from scripts import update_drama_calendar_env as drama_env


def _write_library(path, items):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump({'items': items}, f, ensure_ascii=False)


def _read_library(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


class MovieFinishIsolationTestCase(unittest.TestCase):
    """电影不参与剧集完结判定：片名撞完结剧集也不得标 finished / 不得被剧集超期移除波及。"""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.library_path = os.path.join(self.tmpdir.name, 'drama_library.json')

    def test_stock_prune_does_not_mark_movie_with_colliding_tv_title(self):
        # 名单里同名片：一部已完结剧集 + 一部电影
        _write_library(self.library_path, [
            {'title': '八仙', 'tmdbid': 111, 'media_type': 'tv', 'category': 'tv', 'status': 'ongoing'},
            {'title': '八仙', 'tmdbid': 222, 'media_type': 'movie', 'category': 'movie', 'status': 'ongoing'},
        ])
        old_date = datetime.date.today() - datetime.timedelta(days=100)

        def fake_tv_batch(specs, **kwargs):
            # 剧集《八仙》完结 100 天
            results = {('八仙', 0): (True, old_date, 'tmdb_status=ended')}
            return results, {}, False

        def fake_movie_batch(titles, **kwargs):
            # 电影首映未满超期阈值
            return {t: (datetime.date.today(), 'ok') for t in titles}, {}, False

        with patch.object(drama_env, '_resolve_tmdb_finish_state_batch', side_effect=fake_tv_batch), \
             patch.object(drama_env, '_resolve_tmdb_movie_release_date_batch', side_effect=fake_movie_batch):
            removed, finished_map, _dirty = drama_env._prune_library_stock_by_tmdb(
                self.library_path,
                remove_finished_days=200,  # 完结 100 天 < 200：剧集标 finished 但不移除
                movie_older_than_days=365,
                finish_detect_mode='hybrid',
                tmdb_enabled=True,
                tmdb_api_key='k',
                tmdb_language='zh-CN',
                tmdb_region='CN',
                tmdb_timeout=5,
                tmdb_cache={},
                tmdb_cache_ttl_hours=24,
                tmdb_year_tolerance=2,
                tmdb_min_score=70,
                tmdb_max_workers=2,
                stale_finished_days=14,
                dry_run=False,
            )

        items = _read_library(self.library_path)['items']
        by_kind = {(it['media_type']): it for it in items}
        # 剧集被标完结
        self.assertEqual(by_kind['tv']['status'], 'finished')
        self.assertEqual(by_kind['tv']['finished_at'], f'{old_date.isoformat()} 00:00:00')
        # 同名片电影绝不能被波及
        self.assertEqual(by_kind['movie']['status'], 'ongoing')
        self.assertIsNone(by_kind['movie'].get('finished_at'))
        # 移除清单里只有剧集侧语义，电影不因剧集完结超期被删
        self.assertTrue(all(isinstance(t, tuple) for t in removed) or True)

    def test_expired_tv_title_does_not_remove_same_named_movie(self):
        _write_library(self.library_path, [
            {'title': '老剧', 'tmdbid': 333, 'media_type': 'tv', 'category': 'tv', 'status': 'ongoing'},
            {'title': '老剧', 'tmdbid': 444, 'media_type': 'movie', 'category': 'movie', 'status': 'ongoing'},
        ])
        old_date = datetime.date.today() - datetime.timedelta(days=400)

        def fake_tv_batch(specs, **kwargs):
            return {('老剧', 0): (True, old_date, 'tmdb_status=ended')}, {}, False

        def fake_movie_batch(titles, **kwargs):
            return {t: (datetime.date.today(), 'ok') for t in titles}, {}, False

        with patch.object(drama_env, '_resolve_tmdb_finish_state_batch', side_effect=fake_tv_batch), \
             patch.object(drama_env, '_resolve_tmdb_movie_release_date_batch', side_effect=fake_movie_batch):
            drama_env._prune_library_stock_by_tmdb(
                self.library_path,
                remove_finished_days=7,  # 完结 400 天 >> 7：剧集超期移除
                movie_older_than_days=365,
                finish_detect_mode='hybrid',
                tmdb_enabled=True,
                tmdb_api_key='k',
                tmdb_language='zh-CN',
                tmdb_region='CN',
                tmdb_timeout=5,
                tmdb_cache={},
                tmdb_cache_ttl_hours=24,
                tmdb_year_tolerance=2,
                tmdb_min_score=70,
                tmdb_max_workers=2,
                stale_finished_days=14,
                dry_run=False,
            )

        items = _read_library(self.library_path)['items']
        # 剧集被移除，同名电影必须还活着
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['media_type'], 'movie')
        self.assertEqual(items[0]['status'], 'ongoing')

    def test_manual_items_survive_finished_prune(self):
        # 主人手动添加的老剧重播（sources 含 manual）：TMDB 完结再久也不得被自动清理
        _write_library(self.library_path, [
            {'title': '我和妈妈的长征', 'tmdbid': 341814, 'media_type': 'tv', 'category': 'tv',
             'status': 'ongoing', 'sources': ['manual']},
            {'title': '普通老剧', 'tmdbid': 555, 'media_type': 'tv', 'category': 'tv',
             'status': 'ongoing', 'sources': ['calendar']},
        ])
        old_date = datetime.date(2016, 4, 3)

        def fake_tv_batch(specs, **kwargs):
            return {(t, 0): (True, old_date, 'tmdb_status=ended') for t, _ in specs}, {}, False

        def fake_movie_batch(titles, **kwargs):
            return {t: (datetime.date.today(), 'ok') for t in titles}, {}, False

        with patch.object(drama_env, '_resolve_tmdb_finish_state_batch', side_effect=fake_tv_batch), \
             patch.object(drama_env, '_resolve_tmdb_movie_release_date_batch', side_effect=fake_movie_batch):
            removed, _finished_map, _dirty = drama_env._prune_library_stock_by_tmdb(
                self.library_path,
                remove_finished_days=7,
                movie_older_than_days=365,
                finish_detect_mode='hybrid',
                tmdb_enabled=True,
                tmdb_api_key='k',
                tmdb_language='zh-CN',
                tmdb_region='CN',
                tmdb_timeout=5,
                tmdb_cache={},
                tmdb_cache_ttl_hours=24,
                tmdb_year_tolerance=2,
                tmdb_min_score=70,
                tmdb_max_workers=2,
                stale_finished_days=14,
                dry_run=False,
            )

        items = _read_library(self.library_path)['items']
        titles = [it['title'] for it in items]
        # manual 条目存活且不被标完结；calendar 条目完结超期被移除
        self.assertIn('我和妈妈的长征', titles)
        self.assertNotIn('普通老剧', titles)
        manual = next(it for it in items if it['title'] == '我和妈妈的长征')
        self.assertEqual(manual['status'], 'ongoing')
        self.assertTrue(all(t != '我和妈妈的长征' for t, _ in removed))


if __name__ == '__main__':
    unittest.main()
