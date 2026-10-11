import importlib.util
import json
import os
from pathlib import Path
from unittest.mock import Mock


spec = importlib.util.spec_from_file_location(
    "episode_guard", Path(__file__).resolve().parents[1] / "scripts/emby_episode_mediainfo_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

VIDEO = {"Type": "Video", "Codec": "hevc"}


def test_symedia_top_level_server_list(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text("other: true\nemby_server:\n- name: emby-home\n"
                      "  host: http://server:8096\n  api_key: sample\nnext_section:\n  host: wrong\n")
    api = guard.Emby(str(config), "user")
    assert api.host == "http://server:8096"
    assert api.key == "sample"


def episode(item_id="1", streams=None, date="2026-09-18T00:00:00Z"):
    return {"Id": item_id, "Path": "/media/TV/episode.strm", "DateCreated": date,
            "MediaStreams": streams or []}


def test_healthy_alternate_and_subtitles_do_not_mask_empty_own_video():
    item = episode(streams=[{"Type": "Subtitle", "Codec": "srt"}])
    item["MediaSources"] = [{"Id": "mediasource_2", "MediaStreams": [VIDEO]}]
    assert guard.needs_probe(item)
    item.pop("MediaStreams")
    assert guard.needs_probe(item)
    item["MediaSources"].append({"Id": "mediasource_1", "MediaStreams": [VIDEO]})
    assert not guard.needs_probe(item)


def test_probe_targets_own_source_and_requires_persisted_result():
    api = object.__new__(guard.Emby)
    api.user_id = "user"
    api.cache_root = "/nonexistent"
    api.detail = Mock(side_effect=[episode(), episode()])
    api.request = Mock(return_value={"MediaSources": [{"MediaStreams": [VIDEO]}]})
    assert api.repair("1")[0] is False
    body = api.request.call_args.kwargs["body"]
    assert body["MediaSourceId"] == "mediasource_1"
    assert body["AutoOpenLiveStream"] is False
    api.detail = Mock(side_effect=[episode(), episode(streams=[VIDEO])])
    assert api.repair("1")[0] is True


def test_rechecks_refreshed_items_keeps_overflow_and_sweeps_old_dates():
    now = guard.created_at(episode()) + 3600
    old = episode("3", date="2020-01-01T00:00:00Z")
    api = Mock()
    api.page.side_effect = [
        {"Items": [episode(), episode("2")], "TotalRecordCount": 3},
        {"Items": [old], "TotalRecordCount": 3},
        {"Items": [old], "TotalRecordCount": 3}]
    api.repair.return_value = (True, "persisted")
    state = {"finished_at": now - 10}
    guard.reconcile(api, state, now=now, recent_days=7, max_items=1, save=Mock())
    assert state["last_run"]["succeeded"] == 1
    assert set(state["pending"]) == {"2", "3"}
    assert state["cursor"] == 0


def test_recent_grace_and_failed_retries_survive_runs():
    now = guard.created_at(episode()) + 60
    api = Mock()
    api.page.side_effect = [
        {"Items": [episode()], "TotalRecordCount": 1},
        {"Items": [], "TotalRecordCount": 1}]
    state = {"pending": {"old": {"attempts": 1, "next_attempt": 0}}}
    api.repair.return_value = (False, "HTTP 503")
    guard.reconcile(api, state, now=now, recent_days=7, max_items=100, save=Mock())
    api.repair.assert_called_once_with("old")
    assert state["pending"]["old"]["attempts"] == 2
    assert state["pending"]["old"]["next_attempt"] > now
    assert state["pending"]["1"]["next_attempt"] == now + 60


def test_failure_logs_do_not_expose_credentials():
    api = object.__new__(guard.Emby)
    api.detail = Mock(side_effect=guard.urllib.error.HTTPError(
        "http://server/?api_key=secret", 503, "unavailable", {}, None))
    assert api.repair("1") == (False, "HTTP 503")


def test_cache_restores_exact_source_but_rejects_replaced_file(tmp_path):
    media = tmp_path / "episode.strm"
    media.write_text("/cloud/video.mkv")
    item = episode()
    item["Path"] = str(media)
    item["MediaSources"] = [{"Id": "mediasource_1", "Size": 123, "RunTimeTicks": 456}]
    root = tmp_path / "cache"
    cache = root / (str(media.with_suffix("")).lstrip("/") + "-mediainfo.json")
    cache.parent.mkdir(parents=True)
    bundle = [{"MediaSourceInfo": {"Size": 123, "RunTimeTicks": 456, "MediaStreams": [VIDEO]}}]
    cache.write_text(json.dumps(bundle))
    assert guard.matching_cache(item, str(root)) == bundle
    api = object.__new__(guard.Emby)
    api.cache_root = str(root)
    api.detail = Mock(side_effect=[item, episode(streams=[VIDEO])])
    api.request = Mock()
    assert api.repair("1") == (True, "restored_streams=1")
    assert api.request.call_args.args[0] == "Items/SyncMediaInfo"
    item["MediaSources"][0]["Size"] = 999
    assert guard.matching_cache(item, str(root)) is None
    item["MediaSources"][0]["Size"] = 123
    os.utime(media, (cache.stat().st_mtime + 10, cache.stat().st_mtime + 10))
    assert guard.matching_cache(item, str(root)) is None
