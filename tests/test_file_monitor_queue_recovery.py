"""Regressions for stalled 115 metadata starving upload monitoring."""
import tempfile
import threading
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

import file_monitor
from app import api_115


def test_metadata_timeout_releases_operation_lock(tmp_path):
    release = threading.Event()
    calls = []

    class RawClient:
        def fs_files(self, payload, **kwargs):
            calls.append(kwargs)
            release.wait(10)
            return {"state": True, "data": []}

    client = api_115.Client115.__new__(api_115.Client115)
    client.p115_client = RawClient()
    try:
        with patch.object(api_115, "_P115_API_CALL_TIMEOUT_SECONDS", 5), patch.object(
            api_115, "_P115_OPERATION_LOCK_FILE", str(tmp_path / "115.lock")
        ):
            result = client.list_folder_items("123")
            assert not result["success"]
            assert calls == [{"timeout": 5}]
            # Another operation must be able to enter after the hung call times out.
            with api_115._P115SerializedOperation("next", wait_seconds=1):
                pass
    finally:
        release.set()


def test_persistence_path_lookup_gets_network_timeout():
    calls = []

    class RawClient:
        def fs_dir_getid(self, payload, **kwargs):
            calls.append(kwargs)
            raise TimeoutError("TLS handshake timed out")

    client = api_115.Client115.__new__(api_115.Client115)
    client.p115_client = RawClient()
    result, detail = file_monitor._confirm_cloudfs_staging_persistence(
        client, "/CloudNAS/115open", "/CloudNAS/115open/staging", {"episode.mkv": 12}
    )
    assert not result
    assert "TLS handshake timed out" in detail
    assert calls == [{"timeout": api_115._P115_API_CALL_TIMEOUT_SECONDS}]


def test_upload_file_is_scheduled_while_local_workers_are_full():
    submitted = []
    ticks = [0]

    class StopMonitor(BaseException):
        pass

    class Executor:
        def __init__(self, max_workers, thread_name_prefix):
            self.name = thread_name_prefix

        def submit(self, fn, *args):
            submitted.append((self.name, fn, args))
            return Future()

    def next_scan(_seconds):
        ticks[0] += 10
        if ticks[0] >= 30:
            raise StopMonitor()

    with tempfile.TemporaryDirectory() as directory:
        Path(directory, "episode.mkv").write_bytes(b"complete episode")
        config = {"file_monitoring_tasks": [{
            "source_dir": directory, "destination_dir": "/unused", "action": "copy",
            "enable_second_transfer": True, "stable_time": 1,
        }]}
        with patch.object(file_monitor, "load_config", return_value=config), patch.object(
            file_monitor, "ThreadPoolExecutor", Executor
        ), patch.object(file_monitor, "_file_monitor_pending_kind_count",
                        side_effect=lambda pending, kind: 2 if kind == "local" else 0), patch.object(
            file_monitor.time, "monotonic", side_effect=lambda: ticks[0]
        ), patch.object(file_monitor.time, "sleep", side_effect=next_scan):
            try:
                file_monitor.monitor_files()
            except StopMonitor:
                pass
    assert len(submitted) == 1
    assert submitted[0][0] == "file-sync"
    assert submitted[0][2][1] == "episode.mkv"


def test_file_existing_before_monitor_start_is_scheduled_immediately(tmp_path):
    submitted = []

    class StopMonitor(BaseException):
        pass

    class Executor:
        def __init__(self, max_workers, thread_name_prefix):
            self.name = thread_name_prefix

        def submit(self, fn, *args):
            submitted.append((self.name, fn, args))
            return Future()

    source = tmp_path / "backlog"
    source.mkdir()
    existing = source / "before-start.mkv"
    existing.write_bytes(b"already present")
    old_timestamp = file_monitor.time.time() - 3600
    import os
    os.utime(existing, (old_timestamp, old_timestamp))
    config = {"file_monitoring_tasks": [{
        "source_dir": str(source), "destination_dir": str(tmp_path / "dest"),
        "action": "copy", "enable_second_transfer": True, "stable_time": 60,
    }]}

    with patch.object(file_monitor, "load_config", return_value=config), patch.object(
        file_monitor, "ThreadPoolExecutor", Executor
    ), patch.object(file_monitor, "_file_monitor_pending_kind_count", return_value=0), patch.object(
        file_monitor.time, "monotonic", return_value=0
    ), patch.object(file_monitor.time, "sleep", side_effect=StopMonitor):
        try:
            file_monitor.monitor_files()
        except StopMonitor:
            pass

    assert len(submitted) == 1
    assert submitted[0][2][1] == "before-start.mkv"
