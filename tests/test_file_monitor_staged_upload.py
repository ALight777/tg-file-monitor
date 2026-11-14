import hashlib
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import file_monitor as fm


@pytest.fixture
def staging(tmp_path, monkeypatch):
    source = tmp_path / 'source.mp4'
    source.write_bytes(b'complete movie content')
    account = tmp_path / 'cloud'
    inbox = account / 'inbox' / 'series'
    inbox.mkdir(parents=True)
    monkeypatch.setattr(fm, 'CONFIG_DIR', str(tmp_path / 'config'))
    monkeypatch.setattr(fm, '_ensure_cloudfs_destination_ready', lambda path: str(account))
    monkeypatch.setattr(fm, '_cloudfs_destination_status', lambda path: (True, str(account)))
    monkeypatch.setattr(fm, '_cloudfs_account_root', lambda path: str(account))
    monkeypatch.setattr(fm, '_cloudfs_mount_key', lambda path: str(account) if str(path).startswith(str(account)) else '')
    monkeypatch.setattr(fm, 'log_message', lambda *args, **kwargs: None)
    client = Mock()
    client.confirm_remote_persistence.return_value = (False, 'still uploading')
    # A plain Mock answers any attribute with a truthy Mock, which the
    # fs_files_cooling_down guard reads as "rate-limited right now" and would
    # silently bypass confirm_remote_persistence. Declare "not cooling" so the
    # mock matches the real Client115 contract.
    client.fs_files_cooling_down.return_value = False
    return source, account, inbox, client


def test_upload_stays_outside_watched_inbox_until_backend_confirms(staging):
    source, account, inbox, client = staging
    for _ in range(2):
        assert not fm.perform_local_action(str(source), source.name, str(inbox), 'copy', 'rename', client_115=client)
    assert not (inbox / source.name).exists()
    stages = list((account / '.tg-file-monitor-staging').rglob('*.mp4'))
    assert len(stages) == 1
    assert stages[0].read_bytes() == source.read_bytes()
    expected = client.confirm_remote_persistence.call_args.args[1][source.name]
    assert expected == {'size': source.stat().st_size, 'sha1': hashlib.sha1(source.read_bytes()).hexdigest().upper()}
    old_stat = stages[0].stat().st_mtime_ns
    assert not fm.perform_local_action(str(source), source.name, str(inbox), 'copy', 'rename', client_115=client)
    assert stages[0].stat().st_mtime_ns == old_stat
    client.confirm_remote_persistence.return_value = (True, 'verified')
    assert fm.perform_local_action(str(source), source.name, str(inbox), 'copy', 'rename', client_115=client)
    assert (inbox / source.name).read_bytes() == source.read_bytes()
    assert source.exists()
    # Symedia moves the published file. The stable journal prevents re-upload.
    (inbox / source.name).unlink()
    assert fm.perform_local_action(str(source), source.name, str(inbox), 'copy', 'rename', client_115=client)
    assert not (inbox / source.name).exists()
    assert not list((account / '.tg-file-monitor-staging').rglob('*.mp4'))


def test_move_retains_source_until_cloud_confirmed(staging):
    source, _, inbox, client = staging
    assert not fm.perform_local_action(str(source), source.name, str(inbox), 'move', 'rename', client_115=client)
    assert source.exists()
    client.confirm_remote_persistence.return_value = (True, 'verified')
    assert fm.perform_local_action(str(source), source.name, str(inbox), 'move', 'rename', client_115=client)
    assert not source.exists()
    assert (inbox / source.name).exists()


def test_backend_error_retains_same_pending_upload(staging):
    source, account, inbox, client = staging
    client.confirm_remote_persistence.side_effect = RuntimeError('HTTP 405')
    assert not fm.perform_local_action(str(source), source.name, str(inbox), 'copy', 'rename', client_115=client)
    assert source.exists() and not (inbox / source.name).exists()
    assert len(list((account / '.tg-file-monitor-staging').rglob('*.mp4'))) == 1


def test_rename_failure_never_falls_back_to_copy(staging):
    source, account, inbox, client = staging
    client.confirm_remote_persistence.return_value = (True, 'verified')
    with patch.object(fm.os, 'rename', side_effect=OSError('cannot rename')), patch.object(fm.shutil, 'move') as move:
        assert not fm.perform_local_action(str(source), source.name, str(inbox), 'move', 'rename', client_115=client)
    move.assert_not_called()
    assert source.exists()
    assert len(list((account / '.tg-file-monitor-staging').rglob('*.mp4'))) == 1


def test_conflict_during_upload_does_not_overwrite(staging):
    source, _, inbox, client = staging
    assert not fm.perform_local_action(str(source), source.name, str(inbox), 'copy', 'rename', client_115=client)
    (inbox / source.name).write_bytes(b'other media')
    client.confirm_remote_persistence.return_value = (True, 'verified')
    assert not fm.perform_local_action(str(source), source.name, str(inbox), 'copy', 'rename', client_115=client)
    assert (inbox / source.name).read_bytes() == b'other media'


def test_no_client_falls_back_to_mount_view_confirmation(staging):
    """Instances without a 115 cookie must not stall forever.

    The old behaviour hard-failed every transfer on a 115 mount when no
    client was wired.  The mount-view fallback (same path as non-115 mounts)
    confirms the staged copy is visible with the expected size and publishes.
    """
    source, account, inbox, _ = staging
    assert fm.perform_local_action(str(source), source.name, str(inbox), 'copy', 'rename')
    assert (inbox / source.name).read_bytes() == source.read_bytes()
    # copy keeps the source; staging is cleaned up after publishing.
    assert source.exists()
    assert not list((account / '.tg-file-monitor-staging').rglob('*.mp4'))


def test_source_change_during_confirmation_is_not_published(staging):
    source, _, inbox, client = staging
    def confirm(*args):
        source.write_bytes(b'changed source')
        return True, 'old file uploaded'
    client.confirm_remote_persistence.side_effect = confirm
    assert not fm.perform_local_action(str(source), source.name, str(inbox), 'copy_and_delete', 'rename', client_115=client)
    assert source.read_bytes() == b'changed source'
    assert not (inbox / source.name).exists()


def test_incomplete_qb_files_are_excluded(tmp_path):
    (tmp_path / 'episode.mp4.!qB').write_bytes(b'incomplete')
    (tmp_path / 'episode2.mp4').write_bytes(b'complete')
    assert fm._is_incomplete_download_name('episode.mp4.!qB')
    assert [rel for _, rel in fm._iter_allowed_directory_files(str(tmp_path), [])] == ['episode2.mp4']


def test_account_root_keeps_115_account_inside_shared_mount():
    assert fm._cloudfs_account_root('/CloudNAS/115open/我的接收/待归档') == '/CloudNAS/115open'


def test_missing_stage_copy_is_restaged_instead_of_looping_forever(staging):
    """A journal row without its staged file must upload again, not stall.

    Production hit this after a CloudDrive restart dropped the staged copy: the
    journal still claimed it existed, so ``_publish_cloudfs_file`` skipped the
    upload and retried the cloud confirmation forever.
    """
    source, account, inbox, client = staging
    assert not fm.perform_local_action(str(source), source.name, str(inbox), 'copy', 'rename', client_115=client)
    staged = list((account / '.tg-file-monitor-staging').rglob('*.mp4'))
    assert len(staged) == 1
    staged[0].unlink()

    assert not fm.perform_local_action(str(source), source.name, str(inbox), 'copy', 'rename', client_115=client)
    staged = list((account / '.tg-file-monitor-staging').rglob('*.mp4'))
    assert len(staged) == 1
    assert staged[0].read_bytes() == source.read_bytes()

    client.confirm_remote_persistence.return_value = (True, 'verified')
    assert fm.perform_local_action(str(source), source.name, str(inbox), 'copy', 'rename', client_115=client)
    assert (inbox / source.name).read_bytes() == source.read_bytes()
