from app.services import emby_series_merge_service as svc


def test_find_split_series_same_library_tvdb_priority():
    items = [
        {
            "Id": "1",
            "Name": "听见你的爱",
            "Path": "/media/电视剧/国产剧/听见你的爱 (2026) {tmdb-346519}",
            "ProviderIds": {"Tmdb": "346519"},
            "PresentationUniqueKey": "tmdb-series-346519-zh-d05b3971e9da4dba8aca14db91669878",
        },
        {
            "Id": "2",
            "Name": "听见你的爱",
            "Path": "/media/光鸭/电视剧/国产剧/听见你的爱 (2026) {tmdb-346519}",
            "ProviderIds": {"Tmdb": "346519", "Tvdb": "486838"},
            "PresentationUniqueKey": "486838-zh-d05b3971e9da4dba8aca14db91669878",
        },
    ]
    targets = svc.find_same_library_split_series_targets(items)
    assert len(targets) == 1
    assert targets[0]["id"] == "1"
    assert targets[0]["missing_key"] == "tvdb"
    assert targets[0]["ref_id"] == "486838"


def test_find_split_series_same_library_imdb_fallback():
    items = [
        {
            "Id": "10",
            "Name": "人鱼",
            "Path": "/media/电视剧/国产剧/人鱼 (2026) {tmdb-273119}",
            "ProviderIds": {"Tmdb": "273119"},
            "PresentationUniqueKey": "tmdb-series-273119-zh-d05b3971e9da4dba8aca14db91669878",
        },
        {
            "Id": "11",
            "Name": "人鱼",
            "Path": "/media/光鸭/电视剧/国产剧/人鱼 (2026) {tmdb-273119}",
            "ProviderIds": {"Tmdb": "273119", "Imdb": "tt32247369"},
            "PresentationUniqueKey": "tt32247369-zh-d05b3971e9da4dba8aca14db91669878",
        },
    ]
    targets = svc.find_same_library_split_series_targets(items)
    assert len(targets) == 1
    assert targets[0]["id"] == "10"
    assert targets[0]["missing_key"] == "imdb"


def test_ignores_cross_library_and_already_merged():
    items = [
        # Cross-library split (different 32-hex library hash) -> ignore
        {
            "Id": "20",
            "Name": "绑架游戏",
            "ProviderIds": {"Tmdb": "320513"},
            "PresentationUniqueKey": "tmdb-series-320513-zh-b8b46715b540483d9ffe0efcbfaa0aeb",
        },
        {
            "Id": "21",
            "Name": "绑架游戏",
            "ProviderIds": {"Tmdb": "320513", "Tvdb": "478255"},
            "PresentationUniqueKey": "478255-zh-ac3002fc9c1440c698ad3c6d95a93015",
        },
        # Already merged (same PresentationUniqueKey) -> ignore
        {
            "Id": "30",
            "Name": "新聊斋",
            "ProviderIds": {"Tmdb": "284200", "Tvdb": "464989"},
            "PresentationUniqueKey": "464989-zh-d05b3971e9da4dba8aca14db91669878",
        },
        {
            "Id": "31",
            "Name": "新聊斋",
            "ProviderIds": {"Tmdb": "284200", "Tvdb": "464989"},
            "PresentationUniqueKey": "464989-zh-d05b3971e9da4dba8aca14db91669878",
        },
    ]
    assert svc.find_same_library_split_series_targets(items) == []


def test_auto_fix_respects_cooldown_and_preserves_images(monkeypatch, tmp_path):
    logs = []
    posts = []

    class DummyResp:
        status_code = 204

    class DummyApp:
        CONFIG_DIR = str(tmp_path)

        @staticmethod
        def _normalize_emby_gap_fill_config(raw):
            return {"base_url": "http://emby.local:8096", "api_key": "k"}

        @staticmethod
        def _emby_request_json(base_url, api_key, path, params=None, timeout=30):
            return (
                True,
                {
                    "Items": [
                        {
                            "Id": "100",
                            "Name": "飞到我心上",
                            "Path": "/media/电视剧/国产剧/飞到我心上",
                            "ProviderIds": {"Tmdb": "286988", "Imdb": "tt36982718"},
                            "PresentationUniqueKey": "tt36982718-zh-d05b3971e9da4dba8aca14db91669878",
                        },
                        {
                            "Id": "101",
                            "Name": "飞到我心上",
                            "Path": "/media/光鸭/电视剧/国产剧/飞到我心上",
                            "ProviderIds": {"Tmdb": "286988", "Imdb": "tt36982718", "Tvdb": "474041"},
                            "PresentationUniqueKey": "474041-zh-d05b3971e9da4dba8aca14db91669878",
                        },
                    ]
                },
                "",
            )

        @staticmethod
        def _requests_post(url, params=None, headers=None, data=b"", timeout=20, proxy_scope=None):
            posts.append((url, dict(params or {})))
            return DummyResp()

        @staticmethod
        def _emby_manage_log_line(level, action, message, **fields):
            return f"[{level}] [{action}] {message} {fields}"

        @staticmethod
        def _append_emby_manage_log(lines):
            logs.extend(lines)

    monkeypatch.setattr(svc, "_app", lambda: DummyApp)

    # First run triggers refresh preserving images
    r1 = svc._auto_fix_emby_series_splits({"emby_gap_fill": {}}, now_ts=1_000_000.0)
    assert r1["ok"] is True
    assert len(r1["refreshed"]) == 1
    assert len(posts) == 1
    url, params = posts[0]
    assert url == "http://emby.local:8096/emby/Items/100/Refresh"
    assert params["ReplaceAllMetadata"] == "true"
    assert params["ReplaceAllImages"] == "false"
    assert params["ImageRefreshMode"] == "Default"
    assert len(logs) == 1

    # Within interval -> skipped
    r2 = svc._auto_fix_emby_series_splits({"emby_gap_fill": {}}, now_ts=1_000_000.0 + 3600)
    assert r2["skipped"] is True
    assert r2["reason"] == "interval_not_reached"
    assert len(posts) == 1

    # After 24h interval but still within 72h cooldown -> cooldown skipped
    r3 = svc._auto_fix_emby_series_splits({"emby_gap_fill": {}}, now_ts=1_000_000.0 + 25 * 3600)
    assert r3["ok"] is True
    assert r3["cooldown_skipped"] == 1
    assert len(r3["refreshed"]) == 0
    assert len(posts) == 1

    # After 72h cooldown -> retries
    r4 = svc._auto_fix_emby_series_splits({"emby_gap_fill": {}}, now_ts=1_000_000.0 + 73 * 3600)
    assert r4["ok"] is True
    assert len(r4["refreshed"]) == 1
    assert len(posts) == 2
