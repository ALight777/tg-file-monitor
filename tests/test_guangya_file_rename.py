from unittest.mock import patch

import pytest

from app.api_guangya import ClientGuangya


@pytest.mark.parametrize(('name', 'expected'), [
    ('09~4K.mp4', (0, 9)),
    ('09-4K.mp4', (0, 9)),
    ('09_4K.mp4', (0, 9)),
    ('09.4K.mp4', (0, 9)),
    ('09 4K.mp4', (0, 9)),
    ('09.mp4', (0, 9)),
    ('07-4K.高码率.mp4', (0, 7)),
    ('22.4K.高码率.mp4', (0, 22)),
    ('S01E04.mp4', (1, 4)),
    ('s2e7.mkv', (2, 7)),
    ('S01E01-E02.mkv', (1, 1)),
    ('Where.the.Mask.Ends.2026.S01E16.2160p.WEB-DL.mkv', (1, 16)),
    ('E03.mp4', (0, 3)),
    ('EP12.mkv', (0, 12)),
    ('第8集.mp4', (0, 8)),
    ('玉簟秋 S01E07.mp4', (1, 7)),
    ('4K.高码率.mp4', (0, 0)),
    ('2160p.WEB-DL.mkv', (0, 0)),
    ('预告片.mp4', (0, 0)),
    ('1080.mp4', (0, 0)),
])
def test_parse_episode_number(name, expected):
    assert ClientGuangya._parse_episode_number(name) == expected


@pytest.mark.parametrize(('folder', 'expected'), [
    ('嫁金钗 (2026)', ('嫁金钗', '2026')),
    ('嫁金钗（2026）', ('嫁金钗', '2026')),
    ('嫁金钗 2026', ('嫁金钗', '2026')),
    ('1917 (2019)', ('1917', '2019')),
    ('无年份剧名', ('无年份剧名', '')),
])
def test_split_title_year(folder, expected):
    assert ClientGuangya._split_title_year(folder) == expected


@pytest.mark.parametrize(('name', 'expected'), [
    ('Season 1', 1),
    ('Season 02', 2),
    ('S01', 1),
    ('S2', 2),
    ('第三季', 3),
    ('第12季', 12),
    ('嫁金钗 (2026)', 0),
])
def test_season_from_dir_name(name, expected):
    assert ClientGuangya._season_from_dir_name(name) == expected


def _listing(items):
    return {'code': 0, 'data': {'list': [
        {'fileId': item['id'], 'fileName': item['name'], 'resType': 2 if item.get('is_dir') else 1}
        for item in items
    ]}}


def _client_with_folder(items_by_parent):
    client = ClientGuangya(access_token='token')

    def fake_fs_files(parent_id='', page=0, page_size=100):
        return _listing(items_by_parent.get(parent_id, []))

    return client, fake_fs_files


def test_rename_uses_title_and_episode_without_year():
    client, fake_fs = _client_with_folder({
        'folder': [
            {'id': 'f1', 'name': '09~4K.mp4'},
            {'id': 'f2', 'name': '07-4K.高码率.mp4'},
            {'id': 'f3', 'name': 'S01E15.mkv'},
            {'id': 'f4', 'name': 'readme.txt'},
        ],
    })
    with patch.object(client, 'fs_files', side_effect=fake_fs), \
         patch.object(client, '_post', return_value={'code': 0}) as post:
        result = client.rename_files_with_title('folder', '嫁金钗 (2026)')
    assert result['renamed'] == 3
    names = {call.args[1]['newName'] for call in post.call_args_list}
    assert names == {'嫁金钗 S01E09.mp4', '嫁金钗 S01E07.mp4', '嫁金钗 S01E15.mkv'}
    assert all(call.args[0] == '/userres/v1/file/rename' for call in post.call_args_list)


def test_season_subdirectory_drives_season_number():
    client, fake_fs = _client_with_folder({
        'folder': [{'id': 'd1', 'name': 'Season 2', 'is_dir': True}],
        'd1': [{'id': 'f1', 'name': '03-4K.mp4'}],
    })
    with patch.object(client, 'fs_files', side_effect=fake_fs), \
         patch.object(client, '_post', return_value={'code': 0}) as post:
        result = client.rename_files_with_title('folder', '尚公主 (2026)')
    assert result['renamed'] == 1
    assert post.call_args.args[1] == {'fileId': 'f1', 'newName': '尚公主 S02E03.mp4'}


def test_single_video_without_episode_becomes_title_with_year():
    client, fake_fs = _client_with_folder({
        'folder': [{'id': 'f1', 'name': 'HD 1080p.mkv'}],
    })
    with patch.object(client, 'fs_files', side_effect=fake_fs), \
         patch.object(client, '_post', return_value={'code': 0}) as post:
        result = client.rename_files_with_title('folder', '玉簟秋 (2026)')
    assert result['renamed'] == 1
    assert post.call_args.args[1]['newName'] == '玉簟秋 (2026).mkv'


def test_multi_video_without_episode_is_skipped():
    client, fake_fs = _client_with_folder({
        'folder': [
            {'id': 'f1', 'name': '花絮.mp4'},
            {'id': 'f2', 'name': '预告.mp4'},
        ],
    })
    with patch.object(client, 'fs_files', side_effect=fake_fs), \
         patch.object(client, '_post', return_value={'code': 0}) as post:
        result = client.rename_files_with_title('folder', '莫语者 (2026)')
    assert result['renamed'] == 0
    assert result['skipped'] == 2
    post.assert_not_called()


def test_already_standard_name_is_not_renamed():
    client, fake_fs = _client_with_folder({
        'folder': [{'id': 'f1', 'name': '嫁金钗 S01E09.mp4'}],
    })
    with patch.object(client, 'fs_files', side_effect=fake_fs), \
         patch.object(client, '_post', return_value={'code': 0}) as post:
        result = client.rename_files_with_title('folder', '嫁金钗 (2026)')
    assert result['renamed'] == 0
    assert result['skipped'] == 1
    post.assert_not_called()


def test_conflicting_target_name_is_skipped_not_overwritten():
    client, fake_fs = _client_with_folder({
        'folder': [
            {'id': 'f1', 'name': '09~4K.mp4'},
            {'id': 'f2', 'name': '嫁金钗 S01E09.mp4'},
        ],
    })
    with patch.object(client, 'fs_files', side_effect=fake_fs), \
         patch.object(client, '_post', return_value={'code': 0}) as post:
        result = client.rename_files_with_title('folder', '嫁金钗 (2026)')
    assert result['conflicts'] == 1
    assert result['renamed'] == 0
    post.assert_not_called()


def test_rename_failure_does_not_abort_remaining_files():
    client, fake_fs = _client_with_folder({
        'folder': [
            {'id': 'f1', 'name': '01-4K.mp4'},
            {'id': 'f2', 'name': '02-4K.mp4'},
        ],
    })
    with patch.object(client, 'fs_files', side_effect=fake_fs), \
         patch.object(client, '_post', side_effect=[{'code': 1, 'msg': '失败'}, {'code': 0}]):
        result = client.rename_files_with_title('folder', '嫁金钗 (2026)')
    assert result['failed'] == 1
    assert result['renamed'] == 1


def test_transfer_success_triggers_rename_with_title_folder():
    from app import bot_monitor

    client = ClientGuangya(access_token='token')
    link = 'https://www.guangyapan.com/s/share_abc'
    with patch.object(client, '_share_access_token', return_value=('access', '')), \
         patch.object(client, '_share_files_list', return_value=([{'id': 'e1', 'name': 'E01.mkv', 'is_dir': False}], '')), \
         patch.object(client, 'ensure_folder_path', return_value=('named', '')), \
         patch.object(client, '_post', return_value={'code': 0}), \
         patch.object(client, 'rename_files_with_title', return_value={'renamed': 1}) as rename:
        result = client.receive_share_link(link, target_cid='target', accept_all=True, folder_name='嫁金钗 (2026)')
    assert result['success']
    assert result['rename'] == {'renamed': 1}
    rename.assert_called_once_with('named', '嫁金钗 (2026)')


def test_transfer_without_title_folder_does_not_rename():
    client = ClientGuangya(access_token='token')
    link = 'https://www.guangyapan.com/s/share_abc'
    with patch.object(client, '_share_access_token', return_value=('access', '')), \
         patch.object(client, '_post', return_value={'code': 0}), \
         patch.object(client, 'rename_files_with_title') as rename:
        result = client.receive_share_link(link, target_cid='target', file_ids=['e1'])
    assert result['success']
    assert 'rename' not in result
    rename.assert_not_called()


def test_rename_exception_never_fails_transfer():
    client = ClientGuangya(access_token='token')
    link = 'https://www.guangyapan.com/s/share_abc'
    with patch.object(client, '_share_access_token', return_value=('access', '')), \
         patch.object(client, '_share_files_list', return_value=([{'id': 'e1', 'name': 'E01.mkv', 'is_dir': False}], '')), \
         patch.object(client, 'ensure_folder_path', return_value=('named', '')), \
         patch.object(client, '_post', return_value={'code': 0}), \
         patch.object(client, 'rename_files_with_title', side_effect=RuntimeError('boom')):
        result = client.receive_share_link(link, target_cid='target', accept_all=True, folder_name='剧名')
    assert result['success']
    assert result['rename']['failed'] == 1
