"""Regressions for the netcup stall: wedged workers and non-115 CloudFS mounts.

Production symptoms (2026-10-12): the file monitor logged
"检测到稳定递归" 30754 times while submitting nothing for 43+ minutes, because
two workers were stuck in an uninterruptible FUSE request (D state) and held
both ``file_monitor_local_workers`` slots.  At the same time a file destined for
``/CloudNAS/123云盘`` could never publish, because the persistence gate always
asked the 115 API about a 123云盘 staging path.
"""
import os
import threading
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

import file_monitor as fm


def _pending_entry(path, kind="local", started_at=0.0):
    return {
        "filepath": path,
        "filename": os.path.basename(path),
        "executor_kind": kind,
        "started_at": started_at,
    }


# ---------------------------------------------------------------- watchdog ---


def test_wedged_worker_stops_reserving_a_slot():
    fm._file_monitor_stuck_task_log_state.clear()
    future = Future()
    pending = {future: _pending_entry("/downloads/黄果短剧/stalled-series")}
    assert fm._file_monitor_pending_kind_count(pending, "local") == 1

    with patch.object(fm, "_FILE_MONITOR_STUCK_TASK_TIMEOUT_SECONDS", 60), patch.object(
        fm.time, "monotonic", return_value=3600.0
    ), patch.object(fm, "log_message") as logged:
        stale = fm._file_monitor_prune_stale_pending(pending)

    assert len(stale) == 1
    assert pending[future]["stuck"] is True
    # The slot is released, so the rest of the queue can proceed.
    assert fm._file_monitor_pending_kind_count(pending, "local") == 0
    assert fm._file_monitor_pending_kind_count(pending, "fast") == 0
    assert logged.call_count == 1
    assert "卡死" in logged.call_args[0][0]


def test_fresh_and_finished_tasks_keep_their_slots():
    fm._file_monitor_stuck_task_log_state.clear()
    running = Future()
    done = Future()
    done.set_result(True)
    pending = {
        running: _pending_entry("/downloads/黄果短剧/fresh-series"),
        done: _pending_entry("/downloads/黄果短剧/finished-series"),
    }
    with patch.object(fm, "_FILE_MONITOR_STUCK_TASK_TIMEOUT_SECONDS", 60), patch.object(
        fm.time, "monotonic", return_value=30.0
    ), patch.object(fm, "log_message") as logged:
        assert fm._file_monitor_prune_stale_pending(pending) == []

    assert "stuck" not in pending[running]
    assert fm._file_monitor_pending_kind_count(pending, "local") == 2
    logged.assert_not_called()


def test_legacy_pending_entry_without_start_time_is_stamped():
    fm._file_monitor_stuck_task_log_state.clear()
    future = Future()
    entry = _pending_entry("/downloads/黄果短剧/legacy-series")
    entry.pop("started_at")
    pending = {future: entry}
    with patch.object(fm.time, "monotonic", return_value=100.0), patch.object(fm, "log_message"):
        assert fm._file_monitor_prune_stale_pending(pending) == []
    assert entry["started_at"] == 100.0
    assert "stuck" not in entry


def test_saturated_pool_is_reported_instead_of_silent():
    fm._file_monitor_slot_full_log_state.clear()
    pending = {
        Future(): _pending_entry("/downloads/黄果短剧/a"),
        Future(): _pending_entry("/downloads/黄果短剧/b"),
    }
    with patch.object(fm.time, "monotonic", return_value=600.0), patch.object(
        fm, "log_message"
    ) as logged:
        fm._file_monitor_log_slot_exhausted("local", pending, 2)
    assert logged.call_count == 1
    message = logged.call_args[0][0]
    assert "槽位已满" in message
    assert "2/2" in message

    with patch.object(fm.time, "monotonic", return_value=601.0), patch.object(
        fm, "log_message"
    ) as logged:
        fm._file_monitor_log_slot_exhausted("local", pending, 2)
    logged.assert_not_called()


# --------------------------------------------------- non-115 mount routing ---


def test_mount_routing_is_legacy_until_configured():
    """An unconfigured deployment must keep asking 115 for every mount."""
    fm._set_cloudfs_115_mount_roots([])
    assert fm._cloudfs_mount_is_115("/CloudNAS/123云盘")
    assert fm._cloudfs_mount_is_115("/CloudNAS/115open")


def test_mount_routing_distinguishes_clouddrive_accounts():
    try:
        roots = fm._set_cloudfs_115_mount_roots(["/CloudNAS/115open"])
        assert roots == {"/CloudNAS/115open"}
        assert fm._cloudfs_mount_is_115("/CloudNAS/115open")
        assert fm._cloudfs_mount_is_115("/CloudNAS/115open/我的接收/待归档")
        assert not fm._cloudfs_mount_is_115("/CloudNAS/123云盘")
        assert not fm._cloudfs_mount_is_115("/CloudNAS/123云盘/av/tg")
        assert not fm._cloudfs_mount_is_115("/CloudNAS/damaowan")
    finally:
        fm._set_cloudfs_115_mount_roots([])


def test_115_mount_roots_come_from_config_and_environment():
    with patch.dict(os.environ, {"CLOUDFS_REQUIRED_MOUNT": "/CloudNAS/115open"}, clear=False):
        roots = fm._cloudfs_115_mount_roots_from_config(
            {"cloudfs_115_mount_roots": ["/CloudNAS/115open小号"]}
        )
    assert "/CloudNAS/115open小号" in roots
    assert "/CloudNAS/115open" in roots


def test_non_115_mount_never_queries_the_115_api(tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "episode.mkv").write_bytes(b"0123456789")

    class ExplodingClient:
        def fs_dir_getid(self, *args, **kwargs):  # pragma: no cover - must not run
            raise AssertionError("115 API must not be queried for a 123云盘 mount")

    try:
        fm._set_cloudfs_115_mount_roots(["/CloudNAS/115open"])
        confirmed, detail = fm._confirm_cloudfs_staging_persistence(
            ExplodingClient(),
            "/CloudNAS/123云盘",
            str(stage),
            {"episode.mkv": {"size": 10}},
        )
    finally:
        fm._set_cloudfs_115_mount_roots([])
    assert confirmed
    assert "挂载" in detail


def test_mount_level_confirmation_detects_missing_and_truncated_files(tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    confirmed, detail = fm._confirm_cloudfs_mount_staging_persistence(
        str(stage), {"episode.mkv": {"size": 10}}
    )
    assert not confirmed
    assert "尚不可见" in detail

    (stage / "episode.mkv").write_bytes(b"0123")
    confirmed, detail = fm._confirm_cloudfs_mount_staging_persistence(
        str(stage), {"episode.mkv": {"size": 10}}
    )
    assert not confirmed

    (stage / "episode.mkv").write_bytes(b"0123456789")
    confirmed, detail = fm._confirm_cloudfs_mount_staging_persistence(
        str(stage), {"episode.mkv": {"size": 10}}
    )
    assert confirmed


def test_115_mount_still_uses_the_115_api(tmp_path):
    calls = []

    class RawClient:
        def fs_dir_getid(self, payload, **kwargs):
            calls.append(payload)
            return {"state": True, "data": {"cid": "abc"}}

    class Client:
        p115_client = RawClient()

        def list_folder_items(self, cid, offset=0, limit=1150):
            return {"success": True, "items": [
                {"name": "episode.mkv", "size": 10, "sha1": "", "is_dir": False},
            ]}

    try:
        fm._set_cloudfs_115_mount_roots(["/CloudNAS/115open"])
        confirmed, detail = fm._confirm_cloudfs_staging_persistence(
            Client(), "/CloudNAS/115open", "/CloudNAS/115open/staging",
            {"episode.mkv": {"size": 10}},
        )
    finally:
        fm._set_cloudfs_115_mount_roots([])
    assert confirmed
    assert calls == [{"path": "/staging"}]


# ------------------------------------------- verified stage fingerprint cache --


def test_stage_metadata_cache_is_reused_then_invalidated(tmp_path):
    source = tmp_path / "剧集.mp4"
    source.write_bytes(b"episode payload")
    stage = tmp_path / "series-abc"
    stage.mkdir()
    target = stage / "剧集.mp4"
    target.write_bytes(source.read_bytes())

    with fm._atomic_stage_metadata_cache_lock:
        fm._atomic_stage_metadata_cache.clear()

    # Nothing remembered yet -> the caller must hash the file once.
    assert fm._atomic_stage_cached_metadata(str(stage), "剧集.mp4", str(source), str(target)) == {}

    metadata = {"size": source.stat().st_size, "sha1": "ABCDEF"}
    fm._atomic_stage_remember_metadata(str(stage), "剧集.mp4", str(source), str(target), metadata)
    assert fm._atomic_stage_cached_metadata(
        str(stage), "剧集.mp4", str(source), str(target)
    ) == metadata

    # A truncated staged copy is never reused.
    target.write_bytes(b"episode")
    assert fm._atomic_stage_cached_metadata(str(stage), "剧集.mp4", str(source), str(target)) == {}
    target.write_bytes(source.read_bytes())

    # A source edit invalidates the reuse even when the size is unchanged.
    source.write_bytes(b"changed payload")
    bumped = source.stat().st_mtime_ns + 1_000_000
    os.utime(source, ns=(bumped, bumped))
    assert fm._atomic_stage_cached_metadata(str(stage), "剧集.mp4", str(source), str(target)) == {}


def test_stage_metadata_cache_ignores_unverified_entries(tmp_path):
    source = tmp_path / "a.mp4"
    source.write_bytes(b"payload")
    stage = tmp_path / "series-x"
    stage.mkdir()
    target = stage / "a.mp4"
    target.write_bytes(b"payload")
    with fm._atomic_stage_metadata_cache_lock:
        fm._atomic_stage_metadata_cache.clear()
    fm._atomic_stage_remember_metadata(str(stage), "a.mp4", str(source), str(target), {"size": 7, "sha1": ""})
    assert fm._atomic_stage_cached_metadata(str(stage), "a.mp4", str(source), str(target)) == {}


def test_atomic_publish_skips_rehash_on_second_attempt(tmp_path, monkeypatch):
    """A retry that waits for CloudFS must not re-read staged episodes."""
    import file_monitor

    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "剧集 第01集.mp4").write_bytes(b"episode one payload")
    account = tmp_path / "cloud"
    destination = account / "inbox"
    destination.mkdir(parents=True)
    monkeypatch.setattr(file_monitor, "CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(file_monitor, "_ensure_cloudfs_destination_ready", lambda path: str(account))
    monkeypatch.setattr(file_monitor, "_cloudfs_destination_status", lambda path: (True, str(account)))
    monkeypatch.setattr(file_monitor, "_cloudfs_mount_key", lambda path: str(account))
    monkeypatch.setattr(file_monitor, "log_message", lambda *args, **kwargs: None)
    with file_monitor._atomic_stage_metadata_cache_lock:
        file_monitor._atomic_stage_metadata_cache.clear()

    hashes = []
    original = file_monitor._verify_file_integrity_with_metadata_once

    def counting_verify(source_path, target_path):
        hashes.append(str(source_path))
        return original(source_path, target_path)

    client = type("Client", (), {"fs_dir_getid": None})()
    monkeypatch.setattr(
        file_monitor,
        "_wait_for_cloudfs_staging_persistence",
        lambda *args, **kwargs: (False, "still uploading"),
    )
    try:
        file_monitor._set_cloudfs_115_mount_roots(["/CloudNAS/115open"])
        with patch.object(file_monitor, "_verify_file_integrity_with_metadata_once", counting_verify):
            for _ in range(2):
                try:
                    file_monitor._atomic_publish_directory(
                        str(source_dir),
                        "剧集",
                        str(destination),
                        "rename",
                        client_115=client,
                    )
                except RuntimeError:
                    pass
    finally:
        file_monitor._set_cloudfs_115_mount_roots([])

    # First pass hashes the staged copy, the second pass reuses the cache.
    assert len(hashes) == 1


def test_stage_metadata_cache_is_thread_safe_under_concurrent_writes(tmp_path):
    source = tmp_path / "b.mp4"
    source.write_bytes(b"payload-two")
    stage = tmp_path / "series-y"
    stage.mkdir()
    target = stage / "b.mp4"
    target.write_bytes(b"payload-two")
    with fm._atomic_stage_metadata_cache_lock:
        fm._atomic_stage_metadata_cache.clear()

    def worker():
        for _ in range(50):
            fm._atomic_stage_remember_metadata(
                str(stage), "b.mp4", str(source), str(target), {"size": 11, "sha1": "ZZ"}
            )
            fm._atomic_stage_cached_metadata(str(stage), "b.mp4", str(source), str(target))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert fm._atomic_stage_cached_metadata(
        str(stage), "b.mp4", str(source), str(target)
    ) == {"size": 11, "sha1": "ZZ"}
