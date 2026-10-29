# -*- coding: utf-8 -*-
"""播放访问记录（谁/哪个入口/放了什么）相关测试。"""

import time

from app.play_proxy import (
    PlayAccessLog,
    _extract_emby_token,
)


def test_extract_token_from_query():
    t = _extract_emby_token("/emby/videos/abc/stream.mkv?api_key=tok123&static=true", {})
    assert t == "tok123"


def test_extract_token_from_header():
    t = _extract_emby_token("/emby/videos/abc/stream.mkv", {"X-Emby-Token": "hdr_tok"})
    assert t == "hdr_tok"


def test_extract_token_missing():
    assert _extract_emby_token("/emby/videos/abc/stream.mkv", {}) == ""


def test_extract_token_from_authorization_header():
    auth = 'MediaBrowser Client="SenPlayer", Device="iPhone", Token="abcdef0123456789"'
    t = _extract_emby_token("/emby/videos/abc/stream.mkv", {"X-Emby-Authorization": auth})
    assert t == "abcdef0123456789"


def test_resolve_item_name_formats_episode(monkeypatch):
    """剧集拼 剧名 S01E12 集名；电影拼 片名 (年份)。"""
    from app import play_proxy

    class _Resp:
        status_code = 200
        def __init__(self, items):
            self._items = items
        def json(self):
            return {"Items": self._items}

    play_proxy._pp_item_name_cache.clear()
    monkeypatch.setattr(play_proxy.requests, "get",
                        lambda *a, **kw: _Resp([{"Name": "第12集", "SeriesName": "藏锋",
                                                 "ParentIndexNumber": 1, "IndexNumber": 12}]))
    assert play_proxy._resolve_emby_item_name("http://emby:8096", "k", "item1") == "藏锋 S01E12 第12集"

    play_proxy._pp_item_name_cache.clear()
    monkeypatch.setattr(play_proxy.requests, "get",
                        lambda *a, **kw: _Resp([{"Name": "敦煌英雄", "ProductionYear": 2026}]))
    assert play_proxy._resolve_emby_item_name("http://emby:8096", "k", "item2") == "敦煌英雄 (2026)"


def test_resolve_user_by_session_matches_now_playing(monkeypatch):
    from app import play_proxy
    fake_sessions = [
        {"UserName": "路人甲", "NowPlayingItem": {"Id": "other"}},
        {"UserName": "张三", "NowPlayingItem": {"Id": "item1"}},
    ]
    play_proxy._pp_sessions_cache.clear()

    class _Resp:
        status_code = 200
        def json(self):
            return fake_sessions

    monkeypatch.setattr(play_proxy.requests, "get", lambda *a, **kw: _Resp())
    name = play_proxy._resolve_user_by_session("http://emby:8096", "adminkey", "item1")
    assert name == "张三"


def test_resolve_user_by_session_matches_device_id(monkeypatch):
    """令牌失效时按 deviceId 匹配会话用户（item 无会话时）。"""
    from app import play_proxy
    play_proxy._pp_sessions_cache.clear()

    class _Resp:
        status_code = 200
        def json(self):
            return [
                {"UserName": "home", "DeviceId": "dev-android"},
                {"UserName": "zhuangmiao", "DeviceId": "dev-iphone-1"},
            ]

    monkeypatch.setattr(play_proxy.requests, "get", lambda *a, **kw: _Resp())
    name = play_proxy._resolve_user_by_session("http://emby:8096", "adminkey", "itemX", "dev-iphone-1")
    assert name == "zhuangmiao"


def test_resolve_user_by_session_device_ambiguous_returns_empty(monkeypatch):
    """同 deviceId 出现多个不同用户名且无播放指示 → 放弃，不猜。"""
    from app import play_proxy
    play_proxy._pp_sessions_cache.clear()

    class _Resp:
        status_code = 200
        def json(self):
            return [
                {"UserName": "张三", "DeviceId": "dev1"},
                {"UserName": "李四", "DeviceId": "dev1"},
            ]

    monkeypatch.setattr(play_proxy.requests, "get", lambda *a, **kw: _Resp())
    assert play_proxy._resolve_user_by_session("http://emby:8096", "adminkey", "", "dev1") == ""


def test_extract_device_id_from_query():
    from app.play_proxy import _extract_emby_device_id
    t = _extract_emby_device_id("/emby/videos/abc/stream.mkv?deviceId=dev-123&api_key=tok", {})
    assert t == "dev-123"


def test_extract_device_id_from_authorization_header():
    from app.play_proxy import _extract_emby_device_id
    auth = 'MediaBrowser Client="SenPlayer", Device="iPhone", DeviceId="dev-abc-999", Token="tok123"'
    assert _extract_emby_device_id("/emby/videos/abc/stream.mkv", {"X-Emby-Authorization": auth}) == "dev-abc-999"


def test_resolve_user_by_session_no_match_returns_empty(monkeypatch):
    """item 不匹配任何会话时必须返回空（宁可未识别，不可错标他人）。"""
    from app import play_proxy
    play_proxy._pp_sessions_cache.clear()

    class _Resp:
        status_code = 200
        def json(self):
            return [{"UserName": "李四", "NowPlayingItem": {"Id": "zzz"}}]

    monkeypatch.setattr(play_proxy.requests, "get", lambda *a, **kw: _Resp())
    name = play_proxy._resolve_user_by_session("http://emby:8096", "adminkey", "itemX")
    assert name == ""



def test_access_log_record_and_recent(tmp_path):
    log = PlayAccessLog(str(tmp_path / "access.json"))
    log.record("emby-主", "tok1", "张三", "Emby/1.0", "1.2.3.4", "item1", "英雄本色", "302直链")
    rec = log.recent()
    assert len(rec) == 1
    r = rec[0]
    assert r["entry"] == "emby-主"
    assert r["user"] == "张三"
    assert r["item_name"] == "英雄本色"
    assert r["action"] == "302直链"
    assert "token" not in r  # 对外不暴露令牌


def test_access_log_dedup_merges_within_window(tmp_path):
    log = PlayAccessLog(str(tmp_path / "access.json"))
    for _ in range(3):
        log.record("emby-主", "tok1", "张三", "UA", "1.2.3.4", "item1", "片名", "302直链")
    rec = log.recent()
    assert len(rec) == 1
    assert rec[0]["count"] == 3


def test_access_log_dedup_expired_creates_new(tmp_path):
    log = PlayAccessLog(str(tmp_path / "access.json"))
    log.record("e", "tok", "u", "ua", "ip", "item1", "n", "302直链")
    # 手工把上一条时间戳改到窗口之外
    log._records[0]["ts"] = time.time() - 400
    log.record("e", "tok", "u", "ua", "ip", "item1", "n", "302直链")
    assert len(log.recent()) == 2


def test_access_log_persists_across_instances(tmp_path):
    path = str(tmp_path / "access.json")
    PlayAccessLog(path).record("e", "tok", "李四", "ua", "ip", "i", "n", "本地回源")
    log2 = PlayAccessLog(path)
    rec = log2.recent()
    assert len(rec) == 1
    assert rec[0]["user"] == "李四"


def test_access_log_ring_buffer_limit(tmp_path):
    log = PlayAccessLog(str(tmp_path / "access.json"), max_entries=10)
    for i in range(15):
        log.record("e", f"tok{i}", "u", "ua", "ip", f"item{i}", "n", "透传反代")
    assert len(log.recent(100)) == 10


def test_access_log_dedup_distinguishes_ip(tmp_path):
    """同令牌同片但不同客户端 IP → 不合并（防不同观众串计数）。"""
    log = PlayAccessLog(str(tmp_path / "access.json"))
    log.record("e", "tok", "u", "ua", "1.1.1.1", "item1", "n", "302直链")
    log.record("e", "tok", "u", "ua", "2.2.2.2", "item1", "n", "302直链")
    assert len(log.recent()) == 2


def test_access_log_backfills_user_for_same_token(tmp_path):
    """旧记录未识别，同令牌后来识别出用户名 → 自动回填旧记录。"""
    log = PlayAccessLog(str(tmp_path / "access.json"))
    log.record("e", "tok1", "", "ua", "1.1.1.1", "itemA", "片A", "302直链")
    log._records[0]["ts"] = time.time() - 400  # 移出合并窗口
    log.record("e", "tok1", "王五", "ua", "1.1.1.1", "itemB", "片B", "302直链")
    rec = log.recent()
    assert len(rec) == 2
    by_item = {r["item_id"]: r for r in rec}
    assert by_item["itemA"]["user"] == "王五"
    assert by_item["itemB"]["user"] == "王五"

