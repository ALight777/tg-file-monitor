import unittest
from unittest.mock import Mock, patch

import app.app as app_module
from app import drama_subscriptions as subscriptions


class DramaSubscriptionsTest(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()
        with self.client.session_transaction() as session:
            session['logged_in'] = True
        app_module._DRAMA_SUBSCRIPTIONS_CACHE.clear()
        self.config = {'drama_calendar': {'moviepilot_sync': {'enabled': True, 'base_url': 'http://mp', 'api_token': 'secret'}}}

    def test_cards_support_old_and_new_moviepilot_ids_and_distinct_seasons(self):
        cards = subscriptions.subscription_cards([
            {'name': '电影', 'type': '电影', 'tmdbid': 1, 'poster': '/movie.jpg'},
            {'name': '剧集', 'type': '电视剧', 'media_source': 'tmdb', 'media_id': '2', 'season': 1},
            {'name': '剧集', 'type': '电视剧', 'media_source': 'themoviedb', 'media_id': '2', 'season': 2},
            {'name': '重复剧集', 'type': '电视剧', 'tmdbid': 2, 'season': 1},
            {'name': '豆瓣订阅', 'type': '电影', 'media_source': 'douban', 'media_id': '3'},
            {'name': '音乐', 'type': '音乐'},
        ])
        self.assertEqual(len(cards), 4)
        self.assertEqual(cards[0]['poster'], 'https://image.tmdb.org/t/p/w342/movie.jpg')
        self.assertEqual(cards[1]['tmdb_url'], 'https://www.themoviedb.org/tv/2')
        self.assertEqual(cards[3]['tmdb_id'], 0)

    def test_poster_urls_are_limited_to_tmdb(self):
        for url in ['https://example.com/p.jpg', '//evil/p.jpg', 'javascript:alert(1)', 'https://image.tmdb.org.evil/t/p/w500/p.jpg']:
            self.assertEqual(subscriptions.tmdb_poster(url), '')
        self.assertEqual(subscriptions.tmdb_poster('https://image.tmdb.org/t/p/w500/p.jpg'), 'https://image.tmdb.org/t/p/w342/p.jpg')

    def test_poster_lookup_rejects_ambiguous_titles_and_people(self):
        get = Mock(return_value=Mock(status_code=200))
        get.return_value.json.return_value = {'results': [
            {'id': 1, 'name': '同名', 'media_type': 'person', 'poster_path': '/person.jpg'},
            {'id': 2, 'title': '同名', 'media_type': 'movie', 'poster_path': '/movie.jpg'},
            {'id': 3, 'name': '同名', 'media_type': 'tv', 'poster_path': '/tv.jpg'},
        ]}
        result = subscriptions.resolve_poster(get, 'key', 'zh-CN', title='同名')
        self.assertEqual(result['poster'], '')
        get.return_value.json.return_value['results'].pop()
        result = subscriptions.resolve_poster(get, 'key', 'zh-CN', title='同名')
        self.assertEqual(result['media_type'], 'movie')
        self.assertTrue(result['poster'].endswith('/movie.jpg'))

    def test_empty_moviepilot_list_is_not_replaced_with_local_whitelist(self):
        with patch.object(app_module, 'load_config', return_value=self.config), patch.object(app_module, '_watch_calendar_subscription_items', return_value=([], '')), patch.object(app_module.drama_library, 'load_library') as local:
            result = self.client.get('/api/drama_calendar/subscriptions').get_json()
        self.assertEqual(result['source'], 'moviepilot')
        self.assertEqual(result['items'], [])
        local.assert_not_called()

    def test_unavailable_moviepilot_falls_back_to_current_whitelist_only(self):
        library = {'version': 1, 'updated_at': '', 'items': []}
        app_module.drama_library.upsert_item(library, '本机订阅', source='manual', media_type='tv', tmdbid=42)
        with patch.object(app_module, 'load_config', return_value=self.config), patch.object(app_module, '_watch_calendar_subscription_items', return_value=([], 'timeout')), patch.object(app_module.drama_library, 'load_library', return_value=library):
            result = self.client.get('/api/drama_calendar/subscriptions').get_json()
        self.assertEqual(result['source'], 'local')
        self.assertEqual(result['items'][0]['title'], '本机订阅')
        self.assertEqual(result['items'][0]['tmdb_id'], 42)
        self.assertEqual(result['items'][0]['tmdb_url'], 'https://www.themoviedb.org/tv/42')
        self.assertTrue(result['message'])

    def test_read_api_caches_and_refreshes_without_leaking_tokens(self):
        item = {'name': '电影', 'type': '电影', 'tmdbid': 1, 'poster': '/movie.jpg', 'username': 'private'}
        with patch.object(app_module, 'load_config', return_value=self.config), patch.object(app_module, '_watch_calendar_subscription_items', return_value=([item], '')) as fetch:
            for url in ['/api/drama_calendar/subscriptions', '/api/drama_calendar/subscriptions', '/api/drama_calendar/subscriptions?refresh=1']:
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn('secret', response.get_data(as_text=True))
                self.assertNotIn('private', response.get_data(as_text=True))
            self.assertEqual(fetch.call_count, 2)

    def test_endpoints_require_login(self):
        client = app_module.app.test_client()
        for url in ['/api/drama_calendar/subscriptions', '/api/drama_calendar/subscription_poster?title=test']:
            self.assertEqual(client.get(url).status_code, 302)

    def test_tmdb_error_preserves_placeholder(self):
        get = Mock(side_effect=OSError('offline'))
        result = subscriptions.resolve_poster(get, 'key', 'zh-CN', title='电影', kind='movie', tmdb_id=123)
        self.assertEqual(result['poster'], '')
        self.assertTrue(result['message'])


class EmbySubscriptionStateTest(unittest.TestCase):
    def setUp(self):
        self.card = {'media_type': 'tv', 'tmdb_id': 10, 'season': 2, 'total_episode': 4}
        self.series = {'Id': 'series', 'Type': 'Series', 'ProviderIds': {'Tmdb': '10'}}

    def test_actual_episodes_exclude_wrong_season_missing_and_duplicates(self):
        episodes = [
            {'Id': 'a', 'ParentIndexNumber': 2, 'IndexNumber': 1, 'IndexNumberEnd': 2},
            {'Id': 'b', 'ParentIndexNumber': 2, 'IndexNumber': 2},
            {'Id': 'c', 'ParentIndexNumber': 1, 'IndexNumber': 3},
            {'Id': 'd', 'ParentIndexNumber': 2, 'IndexNumber': 3, 'IsMissing': True},
            {'Id': 'e', 'ParentIndexNumber': 2, 'IndexNumber': 4, 'LocationType': 'Virtual'},
        ]
        request = Mock(side_effect=[(True, {'Items': [self.series], 'TotalRecordCount': 1}, ''), (True, {'Items': episodes, 'TotalRecordCount': 5}, '')])
        state = subscriptions.emby_library_status(request, 'http://emby', 'key', '', self.card)
        self.assertEqual(state['episodes'], [1, 2])
        self.assertEqual(state['state'], 'partial')
        self.assertEqual(request.call_args_list[0].args[2], '/Items')
        self.assertNotIn('UserId', request.call_args_list[1].kwargs['params'])

    def test_errors_are_unknown_not_empty(self):
        request = Mock(side_effect=[(True, {'Items': [self.series]}, ''), (False, {}, 'timeout')])
        state = subscriptions.emby_library_status(request, 'http://emby', 'key', 'user', self.card)
        self.assertEqual(state['state'], 'unknown')
        self.assertEqual(request.call_args_list[0].args[2], '/Users/user/Items')

    def test_conflicting_provider_id_is_not_a_match(self):
        request = Mock(return_value=(True, {'Items': [{**self.series, 'ProviderIds': {'Tmdb': '99'}}]}, ''))
        state = subscriptions.emby_library_status(request, 'http://emby', 'key', '', self.card)
        self.assertEqual(state['state'], 'none')
        self.assertEqual(request.call_count, 1)

    def test_noncontiguous_episodes_do_not_mark_season_complete(self):
        episodes = [{'Id': str(i), 'ParentIndexNumber': 2, 'IndexNumber': i} for i in [1, 2, 4, 5]]
        request = Mock(side_effect=[(True, {'Items': [self.series]}, ''), (True, {'Items': episodes}, '')])
        state = subscriptions.emby_library_status(request, 'http://emby', 'key', '', self.card)
        self.assertEqual(state['state'], 'partial')
        self.assertEqual(app_module._watch_calendar_library_meta({'total_episode': 4, 'completed_episode': 4, '_library_known': True, '_library_episode_numbers': [1, 2, 4, 5]}, [3])['state'], 'none')
        self.assertEqual(app_module._watch_calendar_library_meta({'total_episode': 4, 'completed_episode': 4, '_library_known': True, '_library_episode_numbers': []}, [1])['state'], 'none')

    def test_movie_presence_and_failed_requests(self):
        card = {'media_type': 'movie', 'tmdb_id': 10}
        request = Mock(return_value=(True, {'Items': [{'Id': 'movie', 'Type': 'Movie', 'ProviderIds': {'Tmdb': '10'}}]}, ''))
        self.assertEqual(subscriptions.emby_library_status(request, 'http://emby', 'key', '', card)['state'], 'complete')
        request.return_value = (False, {}, 'offline')
        self.assertEqual(subscriptions.emby_library_status(request, 'http://emby', 'key', '', card)['state'], 'unknown')

    def test_status_cache_refresh_and_no_automatic_user_selection(self):
        app_module._DRAMA_SUBSCRIPTIONS_CACHE.clear()
        config = {'drama_calendar': {'emby_gap_fill': {'base_url': 'http://emby', 'api_key': 'key'}}}
        first = {'state': 'partial', 'episodes': [1], 'count': 1, 'label': 'Emby 1/4 集'}
        second = {'state': 'partial', 'episodes': [1, 3], 'count': 2, 'label': 'Emby 2/4 集'}
        with patch.object(subscriptions, 'emby_library_status', side_effect=[first, second]) as fetch, patch.object(app_module, '_emby_resolve_user_id') as resolve:
            a = app_module._drama_emby_library_states(config, [self.card])
            b = app_module._drama_emby_library_states(config, [self.card])
            c = app_module._drama_emby_library_states(config, [self.card], force_refresh=True)
        self.assertEqual(a, b)
        self.assertEqual(c['tv:10:2']['episodes'], [1, 3])
        self.assertEqual(fetch.call_count, 2)
        resolve.assert_not_called()

    def test_status_endpoint_requires_auth_and_valid_list(self):
        client = app_module.app.test_client()
        self.assertEqual(client.post('/api/drama_calendar/library_status', json={'items': []}).status_code, 302)
        with client.session_transaction() as session:
            session['logged_in'] = True
        self.assertEqual(client.post('/api/drama_calendar/library_status', json={'items': [None]}).status_code, 400)
        with patch.object(app_module, '_drama_emby_library_states', return_value={}) as lookup:
            self.assertEqual(client.post('/api/drama_calendar/library_status', json={'items': [self.card], 'refresh': True}).status_code, 200)
            self.assertTrue(lookup.call_args.kwargs['force_refresh'])
