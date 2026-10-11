import ast
import logging
from typing import Optional
import unittest
from unittest.mock import Mock

from scripts.patch_moviepilot_emby_series_identity import patch


class SeriesIdentityTest(unittest.TestCase):
    def lookup(self, pages):
        # Exercise the injected lookup itself without importing the MP runtime.
        source = '''class Emby:
    def __get_emby_series_id_by_name(self, name: str, year: str) -> Optional[str]:
        url = f"{self._host}emby/Items"
        return "title-fallback"
    def get_movies(self):
        pass
    def calls(self):
        self.__get_emby_series_id_by_name(title, year)
        self.__get_emby_series_id_by_name(title, year)
'''
        client = Mock()
        client.get_res.side_effect = [Mock(json=Mock(return_value=p)) for p in pages]
        ns = dict(Optional=Optional, MediaSource=str, RequestUtils=lambda: client,
                  logger=logging.getLogger(__name__),
                  _is_115_series_path=lambda p: p.startswith(('/media/电视剧/', '/media/动漫/')))
        exec(compile(ast.parse(patch(source)), '<patched>', 'exec'), ns)
        instance = ns['Emby']()
        instance._host = 'http://emby/'
        instance._apikey = 'test'
        return instance._Emby__get_emby_series_id_by_name, client

    def test_alias_matches_identity_and_excludes_other_cloud(self):
        lookup, client = self.lookup([{'Items': [
            {'Id': 'wrong', 'ProviderIds': {'Tmdb': '999'}, 'Path': '/media/电视剧/a'},
            {'Id': 'duck', 'ProviderIds': {'Tmdb': '253797'}, 'Path': '/media/光鸭/a'},
            {'Id': 'correct', 'Name': '不同译名', 'ProviderIds': {'Tmdb': '253797'},
             'Path': '/media/电视剧/a'},
        ]}])
        self.assertEqual(lookup('原名', '2025', 'themoviedb', '253797'), 'correct')
        params = client.get_res.call_args.args[1]
        self.assertNotIn('SearchTerm', params)
        self.assertEqual(params['AnyProviderIdEquals'], 'tmdb.253797')

    def test_explicit_identity_never_falls_back_to_title(self):
        lookup, _ = self.lookup([{'Items': [], 'TotalRecordCount': 0}])
        self.assertEqual(lookup('原名', '2025', 'themoviedb', '253797'), '')

    def test_paginates_past_other_sources(self):
        lookup, client = self.lookup([
            {'Items': [{'Id': 'duck', 'ProviderIds': {'Tmdb': '1'}, 'Path': '/media/光鸭/a'}],
             'TotalRecordCount': 2},
            {'Items': [{'Id': 'ok', 'ProviderIds': {'tmdb': '1'}, 'Path': '/media/动漫/a'}],
             'TotalRecordCount': 2},
        ])
        self.assertEqual(lookup('a', None, 'themoviedb', '1'), 'ok')
        self.assertEqual(client.get_res.call_args.args[1]['StartIndex'], 1)

    def test_no_identity_preserves_title_lookup(self):
        lookup, client = self.lookup([])
        self.assertEqual(lookup('a', None), 'title-fallback')
        client.get_res.assert_not_called()
