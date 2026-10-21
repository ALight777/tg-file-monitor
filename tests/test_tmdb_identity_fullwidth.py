import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch

from scripts import update_drama_calendar_env as drama_env


def _write_library(path, items):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump({'items': items}, f, ensure_ascii=False)


def _read_library(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


class FullwidthNormalizeTestCase(unittest.TestCase):
    """TMDB 中文名常用全角字符（坠落２：死点），归一化必须归一为半角再比较。"""

    def test_fullwidth_digit_and_colon_normalized(self):
        self.assertEqual(
            drama_env._normalize_title_for_match('坠落2：死点'),
            drama_env._normalize_title_for_match('坠落２：死点'),
        )

    def test_fullwidth_letters_normalized(self):
        self.assertEqual(
            drama_env._normalize_title_for_match('Ａｂｃ'),
            drama_env._normalize_title_for_match('abc'),
        )

    def test_fullwidth_title_scores_exact(self):
        result = {
            'id': 1101412,
            'title': '坠落２：死点',
            'original_title': 'Fall 2: Deadpoint',
            'release_date': '2026-09-01',
            'popularity': 3.5,
        }
        picked, score, reason = drama_env._tmdb_pick_best_result(
            '坠落2：死点', [result],
            preferred_region='CN', reference_year=None, year_tolerance=2,
        )
        self.assertEqual(picked['id'], 1101412)
        self.assertGreaterEqual(score, drama_env.TMDB_MIN_CONFIDENCE_SCORE)
        self.assertIn('exact_title', reason)

    def test_original_title_fallback_scores_exact(self):
        # 中文名完全不同，但原名命中也应视为标题命中
        result = {
            'id': 999,
            'title': '死点坠落',
            'original_title': '坠落2：死点',
            'popularity': 1.0,
        }
        picked, score, reason = drama_env._tmdb_pick_best_result(
            '坠落2：死点', [result],
            preferred_region='CN', reference_year=None, year_tolerance=2,
        )
        self.assertEqual(picked['id'], 999)
        self.assertGreaterEqual(score, drama_env.TMDB_MIN_CONFIDENCE_SCORE)
        self.assertIn('exact_title', reason)


class IdentityNegativeCacheTtlTestCase(unittest.TestCase):
    """身份解析失败结果只缓存 24h；旧格式缓存（无 ts）视为过期立即重试。"""

    def _call(self, cache):
        return drama_env._resolve_library_identity(
            '坠落2：死点', 'movie',
            tmdb_api_key='k', tmdb_language='zh-CN', tmdb_region='CN',
            tmdb_timeout=5, tmdb_year_tolerance=2, tmdb_min_score=70,
            identity_cache=cache,
        )

    def test_stale_negative_cache_without_ts_retries(self):
        cache = {'movie|坠落2：死点|0': {'resolved': None, 'reason': 'tmdb_movie_low_confidence(score=10)'}}
        resolved_payload = {'tmdbid': 1101412, 'name': '坠落２：死点', 'year': '2026'}
        with patch.object(drama_env, '_resolve_tmdb_movie_identity_for_sync',
                          return_value=(resolved_payload, 'ok')) as mock_resolver:
            resolved, reason = self._call(cache)
        self.assertEqual(mock_resolver.call_count, 1)
        self.assertEqual(resolved['tmdbid'], 1101412)
        self.assertEqual(reason, 'ok')
        self.assertIn('ts', cache['movie|坠落2：死点|0'])

    def test_fresh_negative_cache_hits(self):
        cache = {'movie|坠落2：死点|0': {
            'resolved': None, 'reason': 'tmdb_movie_no_match', 'ts': time.time(),
        }}
        with patch.object(drama_env, '_resolve_tmdb_movie_identity_for_sync') as mock_resolver:
            resolved, reason = self._call(cache)
        self.assertEqual(mock_resolver.call_count, 0)
        self.assertIsNone(resolved)
        self.assertTrue(reason.startswith('cache:'))

    def test_positive_cache_never_expires(self):
        payload = {'tmdbid': 1101412, 'name': '坠落２：死点', 'year': '2026'}
        cache = {'movie|坠落2：死点|0': {'resolved': payload, 'reason': 'ok', 'ts': 1}}
        with patch.object(drama_env, '_resolve_tmdb_movie_identity_for_sync') as mock_resolver:
            resolved, _reason = self._call(cache)
        self.assertEqual(mock_resolver.call_count, 0)
        self.assertEqual(resolved['tmdbid'], 1101412)


class SinkRetryExistingPendingTestCase(unittest.TestCase):
    """存量 pending 条目（tmdbid 缺失）必须随本轮重试身份解析并原地补全。"""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.library_path = os.path.join(self.tmpdir.name, 'drama_library.json')

    def _run_sink(self):
        return drama_env._update_drama_library_from_sources(
            self.library_path,
            ['坠落2：死点'],
            {'maoyan': ['坠落2：死点']},
            ['maoyan'],
            dry_run=False,
            tmdb_api_key='k',
            tmdb_language='zh-CN',
            tmdb_region='CN',
            tmdb_timeout=5,
            tmdb_year_tolerance=2,
            tmdb_min_score=70,
        )

    def test_existing_pending_item_re_resolved_in_place(self):
        _write_library(self.library_path, [{
            'title': '坠落2：死点', 'tmdbid': None, 'media_type': 'movie',
            'category': 'movie', 'year': '', 'sources': ['maoyan'],
            'aliases': [], 'status': 'pending',
        }])
        resolved_payload = {'tmdbid': 1101412, 'name': '坠落２：死点', 'year': '2026'}
        with patch.object(drama_env, '_resolve_library_identity',
                          return_value=(resolved_payload, 'ok')) as mock_resolver:
            summary = self._run_sink()
        self.assertEqual(mock_resolver.call_count, 1)
        items = _read_library(self.library_path)['items']
        self.assertEqual(len(items), 1)
        item = items[0]
        # 原地补全：标题不动，tmdbid/年份/状态补上，规范名进别名
        self.assertEqual(item['title'], '坠落2：死点')
        self.assertEqual(item['tmdbid'], 1101412)
        self.assertEqual(item['year'], '2026')
        self.assertEqual(item['status'], 'ongoing')
        # NFKC 等价的规范名不重复进别名
        self.assertEqual(item['aliases'], [])
        self.assertTrue(summary.get('resolved_existing'))

    def test_existing_pending_item_gains_alias_for_distinct_canonical_name(self):
        _write_library(self.library_path, [{
            'title': '坠落2：死点', 'tmdbid': None, 'media_type': 'movie',
            'category': 'movie', 'year': '', 'sources': ['maoyan'],
            'aliases': [], 'status': 'pending',
        }])
        resolved_payload = {'tmdbid': 1101412, 'name': '死点坠落', 'year': '2026'}
        with patch.object(drama_env, '_resolve_library_identity',
                          return_value=(resolved_payload, 'ok')):
            self._run_sink()
        item = _read_library(self.library_path)['items'][0]
        self.assertEqual(item['tmdbid'], 1101412)
        self.assertIn('死点坠落', item['aliases'])

    def test_existing_item_with_tmdbid_not_re_resolved(self):
        _write_library(self.library_path, [{
            'title': '坠落2：死点', 'tmdbid': 1101412, 'media_type': 'movie',
            'category': 'movie', 'year': '2026', 'sources': ['maoyan'],
            'aliases': [], 'status': 'ongoing',
        }])
        with patch.object(drama_env, '_resolve_library_identity') as mock_resolver:
            summary = self._run_sink()
        self.assertEqual(mock_resolver.call_count, 0)
        self.assertEqual(summary['updated'], 1)


if __name__ == '__main__':
    unittest.main()
