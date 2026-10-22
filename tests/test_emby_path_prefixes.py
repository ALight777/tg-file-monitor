"""Emby 入库比对路径白名单（path_prefixes）过滤测试。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import drama_subscriptions


def test_path_allowed_no_prefixes_passes_everything():
    assert drama_subscriptions._emby_path_allowed({"Path": "/CloudNAS/guangya/a.mkv"}, [])
    assert drama_subscriptions._emby_path_allowed({}, [])


def test_path_allowed_filters_by_prefix():
    prefixes = ["/CloudNAS/115open/"]
    assert drama_subscriptions._emby_path_allowed({"Path": "/CloudNAS/115open/tv/a/S01E01.mkv"}, prefixes)
    assert not drama_subscriptions._emby_path_allowed({"Path": "/CloudNAS/guangya/tv/a/S01E01.mkv"}, prefixes)
    # Path 缺失保守保留，避免误判缺失触发重复下载
    assert drama_subscriptions._emby_path_allowed({"Path": ""}, prefixes)
    assert drama_subscriptions._emby_path_allowed({}, prefixes)


def test_path_allowed_multiple_prefixes():
    prefixes = ["/CloudNAS/115open/", "/mnt/115/"]
    assert drama_subscriptions._emby_path_allowed({"Path": "/mnt/115/x.mkv"}, prefixes)


def test_parse_prefixes_accepts_fullwidth_comma():
    """全角逗号/分号分隔也要能拆成多条前缀（用户中文输入习惯）。"""
    import app.app as app_mod

    parsed = app_mod._parse_emby_library_ids("/media/电影，/media/电视剧")
    assert parsed == ["/media/电影", "/media/电视剧"]
    parsed2 = app_mod._parse_emby_library_ids("/a;/b；/c,/d")
    assert parsed2 == ["/a", "/b", "/c", "/d"]


def test_path_allowed_falls_back_to_last_segment():
    """Emby 容器挂载根与本机填写根不同：按前缀最后一段目录名整段匹配。"""
    prefixes = ["/CloudNAS/115open"]
    # Emby 里实际是 /media/115open/...，最后一段 115open 整段命中
    assert drama_subscriptions._emby_path_allowed({"Path": "/media/115open/tv/a/S01E01.mkv"}, prefixes)
    # 其它盘不命中
    assert not drama_subscriptions._emby_path_allowed({"Path": "/media/guangya/tv/a/S01E01.mkv"}, prefixes)
    # 同名子串不算整段：115open-backup 不能命中 115open
    assert not drama_subscriptions._emby_path_allowed({"Path": "/media/115open-backup/x.mkv"}, prefixes)


def test_path_allowed_generic_cjk_segment_never_falls_back():
    """纯中文通用库名（电影/电视剧）在每个网盘下都有同名目录，整段兜底会把
    其它盘的文件误判成已入库（警之光 S04 被光鸭 strm 凑满即由此引发），
    这类前缀只走严格前缀匹配。"""
    prefixes = ["/media/电影", "/media/电视剧"]
    assert drama_subscriptions._emby_path_allowed({"Path": "/media/电视剧/欧美剧/a/S01E01.strm"}, prefixes)
    assert not drama_subscriptions._emby_path_allowed({"Path": "/media/光鸭/电视剧/欧美剧/a/S01E01.strm"}, prefixes)
    assert not drama_subscriptions._emby_path_allowed({"Path": "/media/123云盘/电影/b.mkv"}, prefixes)
    # 含数字的网盘目录名（123云盘/115open）仍可享受整段兜底
    prefixes2 = ["/CloudNAS/123云盘"]
    assert drama_subscriptions._emby_path_allowed({"Path": "/media/123云盘/电影/b.mkv"}, prefixes2)


def test_build_tv_status_filters_episodes_by_path(monkeypatch):
    episodes = [
        {"IndexNumber": 1, "ParentIndexNumber": 1, "Path": "/CloudNAS/115open/tv/a/S01E01.mkv"},
        {"IndexNumber": 2, "ParentIndexNumber": 1, "Path": "/CloudNAS/guangya/tv/a/S01E02.mkv"},
        {"IndexNumber": 3, "ParentIndexNumber": 1, "Path": "/CloudNAS/115open/tv/a/S01E03.mkv"},
    ]
    monkeypatch.setattr(drama_subscriptions, "_emby_fetch_all", lambda *a, **k: episodes)
    item = {"media_type": "tv", "tmdb_id": 1, "season": 1, "title": "A", "total_episode": 3}
    status = drama_subscriptions._build_tv_status(
        None, "http://emby", "key", "u1", item, "tv", [{"Id": "s1"}],
        path_prefixes=["/CloudNAS/115open/"],
    )
    assert status["count"] == 2
    assert status["state"] == "partial"


def test_build_tv_status_no_prefix_counts_all(monkeypatch):
    episodes = [
        {"IndexNumber": 1, "ParentIndexNumber": 1, "Path": "/CloudNAS/115open/tv/a/S01E01.mkv"},
        {"IndexNumber": 2, "ParentIndexNumber": 1, "Path": "/CloudNAS/guangya/tv/a/S01E02.mkv"},
    ]
    monkeypatch.setattr(drama_subscriptions, "_emby_fetch_all", lambda *a, **k: episodes)
    item = {"media_type": "tv", "tmdb_id": 1, "season": 1, "title": "A", "total_episode": 2}
    status = drama_subscriptions._build_tv_status(
        None, "http://emby", "key", "u1", item, "tv", [{"Id": "s1"}],
    )
    assert status["count"] == 2
    assert status["state"] == "complete"


def test_app_level_filter_helpers():
    from app.app import _parse_emby_path_prefixes, _emby_filter_items_by_path_prefixes

    prefixes = _parse_emby_path_prefixes("/CloudNAS/115open/, /mnt/115/\n")
    assert prefixes == ["/CloudNAS/115open/", "/mnt/115/"]
    items = [
        {"Path": "/CloudNAS/115open/a.mkv"},
        {"Path": "/CloudNAS/guangya/b.mkv"},
        {"Name": "no-path"},
    ]
    kept = _emby_filter_items_by_path_prefixes(items, prefixes)
    assert len(kept) == 2
    assert kept[0]["Path"].endswith("a.mkv")
    # 未配置白名单时原样返回
    assert len(_emby_filter_items_by_path_prefixes(items, [])) == 3
