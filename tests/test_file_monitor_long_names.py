from pathlib import Path
from unittest.mock import Mock, patch

import pytest

import file_monitor


@pytest.mark.parametrize("name", ["普通标题.mp4", "091726_100.mp4", "a" * 220 + ".mkv"])
def test_short_names_are_unchanged(name):
    assert file_monitor._shorten_sync_name(name) == name


@pytest.mark.parametrize("stem", ["电影" * 100, "🎬" * 100, "a" * 400])
def test_utf8_limit_preserves_extension_and_stable_media_sidecar_stem(stem):
    video = file_monitor._shorten_sync_name(stem + ".mp4")
    nfo = file_monitor._shorten_sync_name(stem + ".nfo")
    assert len(video.encode("utf-8")) <= 240
    assert video.endswith(".mp4")
    assert Path(video).stem == Path(nfo).stem
    assert len((Path(video).stem + "-mediainfo.json").encode("utf-8")) <= 255
    assert file_monitor._shorten_sync_name(video) == video


def test_different_long_names_with_same_prefix_do_not_merge():
    names = [file_monitor._shorten_sync_name("影" * 100 + ending + ".mp4") for ending in ["甲", "乙"]]
    assert len(set(names)) == 2


def test_long_extension_or_dotted_directory_cannot_bypass_limit():
    result = file_monitor._shorten_sync_name("folder." + "影" * 100)
    assert len(result.encode("utf-8")) <= 240


def test_rule_output_and_legacy_affixes_are_limited_last():
    task = {
        "sync_rename_rules": [{"pattern": "^title", "replacement": "影" * 100}],
        "sync_name_prefix": "前缀",
        "sync_name_suffix": "后缀",
    }
    result = file_monitor._organized_filename("title.mp4", task)
    assert result.startswith("前缀")
    assert result.endswith(".mp4")
    assert len(result.encode("utf-8")) <= 240


def test_inherited_directory_title_is_limited_before_move(tmp_path):
    source = tmp_path / ("影" * 84)  # Legal directory, illegal 256-byte .mp4 name.
    source.mkdir()
    (source / "G2403.mp4").write_bytes(b"video")
    target = tmp_path / "destination"
    assert file_monitor.perform_local_action(
        str(source), source.name, str(target), "move", "rename",
        extension_whitelist=["mp4"], sync_inherit_parent_name_for_alnum_single_file=True,
    )
    files = list(target.iterdir())
    assert len(files) == 1
    assert files[0].read_bytes() == b"video"
    assert len(files[0].name.encode("utf-8")) <= 240
    assert not source.exists()


def test_copy_long_requested_name_uses_short_temp_file_and_verifies_before_delete(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    target = tmp_path / "destination"
    requested = "🎬" * 100 + ".mp4"
    assert file_monitor.perform_local_action(str(source), requested, str(target), "copy_and_delete", "rename")
    assert not source.exists()
    assert len(list(target.iterdir())) == 1
    result = next(target.iterdir())
    assert result.read_bytes() == b"video"
    assert len(result.name.encode("utf-8")) <= 240
    assert len(Path(file_monitor._temporary_target_path(str(result))).name.encode()) <= 255


@pytest.mark.parametrize("action", ["move", "copy_and_delete"])
@pytest.mark.parametrize("extensions", [[], ["mp4", "nfo"]])
def test_directory_sync_limits_nested_components_and_tracks_post_rule_targets(tmp_path, action, extensions):
    source = tmp_path / "source"
    nested = source / ("目" * 84)
    nested.mkdir(parents=True)
    stem = "影" * 80
    (nested / (stem + ".mp4")).write_bytes(b"video")
    (nested / (stem + ".nfo")).write_bytes(b"metadata")
    destination = tmp_path / "destination"
    rules = [{"pattern": "^" + stem, "replacement": "替" * 100}]
    assert file_monitor.perform_local_action(
        str(source), source.name, str(destination), action, "rename",
        extension_whitelist=extensions, sync_rename_rules=rules,
    )
    video = next(destination.rglob("*.mp4"))
    nfo = next(destination.rglob("*.nfo"))
    assert video.read_bytes() == b"video"
    assert nfo.read_bytes() == b"metadata"
    assert video.stem == nfo.stem
    assert video.name.startswith("替")  # Rules still match the original long name.
    assert all(len(part.encode("utf-8")) <= 240 for part in video.relative_to(destination).parts)
    assert not source.exists()


def test_keyword_routing_uses_title_before_shortening(tmp_path):
    source = tmp_path / ("影" * 76 + "关键字.mp4")
    source.write_bytes(b"video")
    destination = tmp_path / "destination"
    task = {"enable_second_transfer": False, "sync_keyword_routes": [{"keyword": "关键字", "destination": "routed"}]}
    result = file_monitor.process_stable_item(
        str(source), source.name, str(destination), "copy", "rename", task, True, False, {"size": 5}, None, 0,
    )
    assert result["success"]
    assert len(list((destination / "routed").glob("*.mp4"))) == 1


def test_recording_group_survives_shortening_of_timestamp_suffix(tmp_path):
    host = "播" * 72
    source = tmp_path / (host + "2026-09-19T12_00_00.mp4")
    source.write_bytes(b"video")
    destination = tmp_path / "destination"
    task = {"enable_second_transfer": False, "group_recordings_by_prefix": True}
    result = file_monitor.process_stable_item(
        str(source), source.name, str(destination), "copy", "rename", task, True, False, {"size": 5}, None, 0,
    )
    assert result["success"]
    assert len(list((destination / host).glob("*.mp4"))) == 1


def test_duplicate_suffix_stays_bounded_and_does_not_overwrite(tmp_path):
    original = "影" * 100 + ".mp4"
    first = Path(file_monitor.resolve_destination_path(str(tmp_path), original))
    first.write_bytes(b"first")
    second = Path(file_monitor.resolve_destination_path(str(tmp_path), original))
    assert first != second
    assert len(second.name.encode()) <= 240
    assert first.read_bytes() == b"first"


def test_atomic_publish_confirms_shortened_relative_paths(tmp_path):
    source = tmp_path / "source"
    nested = source / ("目" * 84)
    nested.mkdir(parents=True)
    (nested / ("影" * 80 + ".mp4")).write_bytes(b"video")
    destination = tmp_path / "destination"
    destination.mkdir()

    def confirm(_client, _mount, stage, expected, **_kwargs):
        assert len(expected) == 1
        for relative in expected:
            assert all(len(part.encode()) <= 240 for part in Path(relative).parts)
            assert (Path(stage) / relative).read_bytes() == b"video"
        return True, "verified"

    with patch.object(file_monitor, "_wait_for_cloudfs_staging_persistence", side_effect=confirm):
        result = file_monitor._atomic_publish_directory(
            str(source), source.name, str(destination), "rename", remove_source=True,
        )
    assert Path(result["target_path"]).is_dir()
    assert not source.exists()


def test_115_transfer_finds_original_source_folder_and_sends_short_target_names(tmp_path):
    source = tmp_path / ("目" * 84)
    source.mkdir()
    names = ["影" * 80 + ending + ".mp4" for ending in ["甲", "乙"]]
    for name in names:
        (source / name).write_bytes(b"video")
    source_client = Mock()

    def list_source(cid, **_kwargs):
        if cid == "source-root":
            return {"success": True, "items": [{"id": "original-folder", "name": source.name, "is_dir": True}]}
        assert cid == "original-folder"
        return {"success": True, "items": [
            {"id": str(index), "name": name, "size": 5, "sha1": "A" * 40, "is_dir": False}
            for index, name in enumerate(names, 1)
        ]}

    source_client.list_folder_items.side_effect = list_source
    target_client = Mock()
    target_client.ensure_folder_path.return_value = {"success": True, "cid": "destination-folder"}
    target_client.check_file_exists.return_value = {"success": True, "can_transfer": True, "already_exists": True, "transferred": True}
    task = {
        "source_115_account": "secondary", "target_115_account": "primary",
        "source_client_115": source_client, "source_cid": "source-root",
        "enable_second_transfer": True, "target_cid": "destination-root",
    }
    result = file_monitor.process_stable_item(
        str(source), source.name, str(tmp_path / "destination"), "copy", "rename",
        task, False, True, {"size": 10}, target_client, 0,
    )
    assert result["success"]
    assert target_client.check_file_exists.call_count == 2
    sent_names = [call.args[2] for call in target_client.check_file_exists.call_args_list]
    assert len(set(sent_names)) == 2
    assert all(len(name.encode()) <= 240 for name in sent_names)
    assert all((source / name).exists() for name in names)
    source_client.delete_items.assert_not_called()
