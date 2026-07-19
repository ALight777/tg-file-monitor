import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app.app as app_module
from app.avdb_module import (
    AvdbClient,
    candidate_in_date_range,
    candidate_matches_sections,
    extract_torrent_candidates,
    extract_section_options,
    load_avdb_state,
    normalize_avdb_config,
    run_avdb_automation,
)


class _Response:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.reason = "OK" if status_code < 400 else "Error"
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self):
        return self._payload


class _Session:
    def __init__(self, search_payload=None):
        self.calls = []
        self.search_payload = search_payload or {
            "data": [{"tid": 101, "number": "TEST-001", "title": "示例资源", "release_date": "2026-07-10"}]
        }

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if url.endswith("/api/v1/articles/torrents"):
            return _Response(self.search_payload)
        if url.endswith("/api/v1/articles/download/manul"):
            return _Response({"success": True, "message": "任务已添加"})
        if url.endswith("/api/v1/stats"):
            return _Response({"articles": 1})
        return _Response({"detail": "not found"}, 404)


class AvdbAutomationTestCase(unittest.TestCase):
    def test_client_uses_api_key_and_real_manul_path(self):
        session = _Session()
        client = AvdbClient("https://avdb.example/", "secret", session=session)

        client.manual_download(123, "115", "/downloads")

        method, url, kwargs = session.calls[0]
        self.assertEqual(method, "GET")
        self.assertEqual(url, "https://avdb.example/api/v1/articles/download/manul")
        self.assertEqual(kwargs["headers"]["X-API-Key"], "secret")
        self.assertEqual(kwargs["params"]["tid"], 123)

    def test_extract_candidates_supports_nested_response(self):
        candidates = extract_torrent_candidates({
            "data": {
                "release_date": "2026-07-01T12:00:00Z",
                "items": [
                    {"tid": "12", "number": "ABC-012", "title": "A"},
                    {"article_tid": 13, "code": "ABC-013", "name": "B"},
                    {"tid": 12, "title": "duplicate"},
                ]
            }
        })

        self.assertEqual([item["tid"] for item in candidates], [12, 13])
        self.assertEqual(candidates[1]["number"], "ABC-013")
        self.assertEqual(candidates[0]["date"], "2026-07-01")

    def test_extract_candidates_supports_live_torrent_shape(self):
        candidates = extract_torrent_candidates({
            "code": 0,
            "message": "操作成功",
            "data": [{
                "id": 3636365,
                "number": "MDX-0269",
                "post_time": "2026-07-19 20:13:14",
                "title": "AI enhanced example",
                "download_url": "magnet:?xt=urn:btih:0123456789abcdef",
                "size_mb": 4096.0,
                "seeders": 66,
                "site": "example",
                "section": "国内成人",
                "category": "国产无码",
            }],
        })
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["tid"], 3636365)
        self.assertEqual(candidates[0]["date"], "2026-07-19")
        self.assertEqual(candidates[0]["size_text"], "4096.0 MB")
        self.assertEqual(candidates[0]["section"], "国内成人")
        self.assertEqual(candidates[0]["category"], "国产无码")
        self.assertTrue(candidates[0]["magnet"].startswith("magnet:?"))

    def test_section_whitelist_uses_exact_case_insensitive_match(self):
        candidate = {"section": "国内成人", "category": "国产无码"}
        self.assertTrue(candidate_matches_sections(candidate, "国内成人"))
        self.assertTrue(candidate_matches_sections(candidate, "国内成人\n亚洲有码"))
        self.assertFalse(candidate_matches_sections(candidate, "国内"))
        self.assertFalse(candidate_matches_sections(candidate, "国产无码"))
        self.assertTrue(candidate_matches_sections(candidate, ""))

    def test_extract_section_options_groups_same_alias_across_sites(self):
        options = extract_section_options({
            "tables": [
                {"alias": "国内成人", "site": "色花堂", "count": 75},
                {"alias": "亚洲有码", "site": "色花堂", "count": 90},
                {"alias": "国内成人", "site": "x1080x", "count": 8},
            ]
        })
        self.assertEqual([item["name"] for item in options], ["亚洲有码", "国内成人"])
        domestic = options[1]
        self.assertEqual(domestic["count"], 83)
        self.assertEqual(domestic["sites"], ["色花堂", "x1080x"])

    def test_date_range_is_strict_and_normalized(self):
        self.assertTrue(candidate_in_date_range({"date": "2026/07/10"}, "2026-07-01", "2026-07-31"))
        self.assertFalse(candidate_in_date_range({"date": "2026-08-01"}, "2026-07-01", "2026-07-31"))
        self.assertFalse(candidate_in_date_range({"date": ""}, "2026-07-01", "2026-07-31"))

    def test_legacy_number_list_migrates_to_keyword_config(self):
        cfg = normalize_avdb_config({
            "watch_codes": "actor-a\nactor-b",
            "max_downloads_per_code": 2,
        })
        self.assertEqual(cfg["whitelist_keywords"], "actor-a\nactor-b")
        self.assertEqual(cfg["max_downloads_per_keyword"], 2)
        self.assertNotIn("watch_codes", cfg)

    def test_automation_submits_once_and_persists_dedup(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_file = str(Path(tmpdir) / "state.json")
            log_file = str(Path(tmpdir) / "avdb.log")
            cfg = {
                "base_url": "https://avdb.example",
                "api_key": "secret",
                "downloader": "115",
                "save_path": "/downloads",
                "whitelist_keywords": "TEST",
                "scan_mode": "full",
                "max_downloads_per_keyword": 3,
            }
            session = _Session()

            first = run_avdb_automation(
                cfg,
                state_file=state_file,
                log_file=log_file,
                trigger="test",
                session=session,
            )
            second = run_avdb_automation(
                cfg,
                state_file=state_file,
                log_file=log_file,
                trigger="test",
                session=session,
            )

            self.assertTrue(first["ok"])
            self.assertEqual(first["summary"]["submitted"], 1)
            self.assertEqual(second["summary"]["submitted"], 0)
            self.assertEqual(second["summary"]["skipped"], 1)
            state = load_avdb_state(state_file)
            self.assertIn("101", state["submitted_tids"])
            download_calls = [call for call in session.calls if call[1].endswith("/download/manul")]
            self.assertEqual(len(download_calls), 1)

    def test_since_date_mode_filters_older_and_missing_date(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            session = _Session({
                "data": [
                    {"tid": 201, "title": "inside", "release_date": "2026-07-15"},
                    {"tid": 202, "title": "older", "release_date": "2026-06-30"},
                    {"tid": 203, "title": "missing"},
                ]
            })
            result = run_avdb_automation(
                {
                    "base_url": "https://avdb.example",
                    "api_key": "secret",
                    "downloader": "115",
                    "save_path": "/downloads",
                    "whitelist_keywords": "actor-a",
                    "scan_mode": "since_date",
                    "start_date": "2026-07-01",
                    "max_downloads_per_keyword": 10,
                },
                state_file=str(Path(tmpdir) / "state.json"),
                log_file=str(Path(tmpdir) / "avdb.log"),
                session=session,
            )
            self.assertEqual(result["summary"]["submitted"], 1)
            download_tids = [
                call[2]["params"]["tid"]
                for call in session.calls
                if call[1].endswith("/download/manul")
            ]
            self.assertEqual(download_tids, [201])

    def test_since_date_mode_requires_start_date(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            session = _Session()
            result = run_avdb_automation(
                {
                    "base_url": "https://avdb.example",
                    "api_key": "secret",
                    "downloader": "115",
                    "save_path": "/downloads",
                    "whitelist_keywords": "actor-a",
                    "scan_mode": "since_date",
                },
                state_file=str(Path(tmpdir) / "state.json"),
                log_file=str(Path(tmpdir) / "avdb.log"),
                session=session,
            )
            self.assertFalse(result["ok"])
            self.assertIn("必须配置开始日期", result["message"])
            self.assertEqual(session.calls, [])

    def test_incremental_mode_builds_baseline_then_submits_only_new_resource(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_file = str(Path(tmpdir) / "state.json")
            log_file = str(Path(tmpdir) / "avdb.log")
            session = _Session({"data": [{"tid": 301, "title": "existing"}]})
            cfg = {
                "base_url": "https://avdb.example",
                "api_key": "secret",
                "downloader": "115",
                "save_path": "/downloads",
                "whitelist_keywords": "actor-a",
                "scan_mode": "incremental",
                "max_downloads_per_keyword": 10,
            }

            baseline = run_avdb_automation(cfg, state_file=state_file, log_file=log_file, session=session)
            self.assertEqual(baseline["summary"]["submitted"], 0)
            self.assertEqual(baseline["items"][0]["status"], "baseline")

            session.search_payload = {
                "data": [
                    {"tid": 302, "title": "new"},
                    {"tid": 301, "title": "existing"},
                ]
            }
            incremental = run_avdb_automation(cfg, state_file=state_file, log_file=log_file, session=session)
            self.assertEqual(incremental["summary"]["submitted"], 1)
            download_tids = [
                call[2]["params"]["tid"]
                for call in session.calls
                if call[1].endswith("/download/manul")
            ]
            self.assertEqual(download_tids, [302])

    def test_full_mode_submits_historical_resources_up_to_limit(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            session = _Session({"data": [{"tid": 401}, {"tid": 402}, {"tid": 403}]})
            result = run_avdb_automation(
                {
                    "base_url": "https://avdb.example",
                    "api_key": "secret",
                    "downloader": "115",
                    "save_path": "/downloads",
                    "whitelist_keywords": "actor-a",
                    "scan_mode": "full",
                    "max_downloads_per_keyword": 2,
                },
                state_file=str(Path(tmpdir) / "state.json"),
                log_file=str(Path(tmpdir) / "avdb.log"),
                session=session,
            )
            self.assertEqual(result["summary"]["submitted"], 2)

    def test_section_whitelist_filters_before_incremental_baseline(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            session = _Session({
                "data": [
                    {"tid": 501, "section": "国内成人", "title": "allowed"},
                    {"tid": 502, "section": "亚洲有码", "title": "blocked"},
                ]
            })
            state_file = str(Path(tmpdir) / "state.json")
            result = run_avdb_automation(
                {
                    "base_url": "https://avdb.example",
                    "api_key": "secret",
                    "downloader": "115",
                    "save_path": "/downloads",
                    "whitelist_keywords": "AI增强",
                    "section_whitelist": "国内成人",
                    "scan_mode": "incremental",
                },
                state_file=state_file,
                log_file=str(Path(tmpdir) / "avdb.log"),
                session=session,
            )
            self.assertEqual(result["items"][0]["status"], "baseline")
            self.assertIn("当前 1 条资源", result["items"][0]["message"])
            state = load_avdb_state(state_file)
            self.assertEqual(state["seen_tids"], ["501"])

    def test_avdb_page_saves_config_and_keeps_existing_key(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            state_path = Path(tmpdir) / "state.json"
            log_path = Path(tmpdir) / "avdb.log"
            config_path.write_text(json.dumps({
                "telegram": {"api_id": 1, "api_hash": "hash", "session_name": "telegram_monitor"},
                "channels_to_forward": [],
                "restricted_channels": [],
                "file_monitoring_tasks": [],
                "bot": {"token": ""},
                "avdb": {"api_key": "existing-key"},
            }), encoding="utf-8")

            with patch.object(app_module, "CONFIG_FILE", str(config_path)), \
                 patch.object(app_module, "AVDB_STATE_FILE", str(state_path)), \
                 patch.object(app_module, "AVDB_LOG_FILE", str(log_path)):
                client = app_module.app.test_client()
                with client.session_transaction() as sess:
                    sess["logged_in"] = True

                page_response = client.get("/avdb")
                self.assertEqual(page_response.status_code, 200)
                self.assertIn("AVdb 自动下载", page_response.get_data(as_text=True))

                response = client.post("/avdb", data={
                    "action": "save",
                    "enabled": "",
                    "base_url": "https://avdb.example/",
                    "api_key": "",
                    "downloader": "115",
                    "save_path": "/AV",
                    "whitelist_keywords": "演员A\n厂牌B",
                    "section_whitelist": "国内成人\n中文字幕",
                    "scan_mode": "since_date",
                    "start_date": "2026-07-01",
                    "interval_minutes": "15",
                    "timeout_seconds": "10",
                    "max_downloads_per_keyword": "5",
                })

            self.assertEqual(response.status_code, 302)
            saved = json.loads(config_path.read_text(encoding="utf-8"))["avdb"]
            self.assertEqual(saved["api_key"], "existing-key")
            self.assertEqual(saved["base_url"], "https://avdb.example")
            self.assertEqual(saved["interval_minutes"], 15)
            self.assertEqual(saved["whitelist_keywords"], "演员A\n厂牌B")
            self.assertEqual(saved["section_whitelist"], "国内成人\n中文字幕")
            self.assertEqual(saved["scan_mode"], "since_date")
            self.assertEqual(saved["start_date"], "2026-07-01")
            self.assertNotIn("end_date", saved)
            self.assertEqual(saved["max_downloads_per_keyword"], 5)

    def test_sections_api_returns_grouped_options(self):
        cfg = {
            "avdb": {
                "base_url": "https://avdb.example",
                "api_key": "secret",
                "section_whitelist": "国内成人",
            }
        }
        with patch("app.app.load_config", return_value=cfg), \
             patch.object(AvdbClient, "stats", return_value={
                 "tables": [
                     {"alias": "国内成人", "site": "色花堂", "count": 10},
                     {"alias": "国内成人", "site": "x1080x", "count": 2},
                     {"alias": "三级写真", "site": "色花堂", "count": 4},
                 ]
             }):
            client = app_module.app.test_client()
            with client.session_transaction() as sess:
                sess["logged_in"] = True
            response = client.get("/api/avdb/sections")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["selected"], ["国内成人"])
        self.assertEqual(payload["sections"][0]["name"], "国内成人")
        self.assertEqual(payload["sections"][0]["count"], 12)


if __name__ == "__main__":
    unittest.main()
