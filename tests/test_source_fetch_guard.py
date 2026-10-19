"""单源抓取护栏：任一来源网络异常不应让整轮写入失败，且失败来源存量条目必须保留。"""
import json
import sys
from unittest.mock import patch

import pytest
import requests

from scripts import update_drama_calendar_env as drama

POST = "https://blog.example/2026-10-10-calendar.html"
PAGES = {POST: "<p>《日历剧》上线</p>"}


def test_guard_returns_fallback_and_records_failed_key():
    failed = set()

    def boom(*_a, **_kw):
        raise requests.ReadTimeout("Read timed out. (read timeout=20)")

    result = drama._guarded_source_fetch("豆瓣美剧", [], boom, "http://x", fail_key="douban", failed=failed)
    assert result == []
    assert failed == {"douban"}

    ok = drama._guarded_source_fetch("豆瓣美剧", [], lambda *_a, **_kw: ["某剧"], "http://x", fail_key="douban", failed=failed)
    assert ok == ["某剧"]
    assert failed == {"douban"}  # 成功不新增


def _run_main(library_path):
    argv = [
        "update_drama_calendar_env.py",
        "--source", "calendar", "--source", "douban",
        "--post-url", POST,
        "--append",
        "--drama-library-file", str(library_path),
        "--remove-finished-after-days", "-1",
        "--no-short-drama-online-verify",
    ]
    with patch.object(sys, "argv", argv), \
         patch.object(drama, "fetch_text", side_effect=PAGES.__getitem__), \
         patch.object(
             drama, "fetch_douban_collection_titles",
             side_effect=requests.ReadTimeout("m.douban.com Read timed out. (read timeout=20)"),
         ):
        return drama.main()


def test_douban_timeout_does_not_fail_whole_run_and_preserves_existing_entries(tmp_path):
    library_path = tmp_path / "drama_library.json"
    library_path.write_text(json.dumps({
        "items": [{
            "title": "豆瓣存量剧",
            "tmdbid": 0,
            "media_type": "tv",
            "category": "tv",
            "year": 0,
            "sources": ["douban"],
            "aliases": [],
            "status": "ongoing",
            "added_at": "2026-10-01T00:00:00",
            "finished_at": "",
        }]
    }, ensure_ascii=False), encoding="utf-8")

    rc = _run_main(library_path)

    assert rc == 0, "豆瓣单源超时不应让整轮写入返回非零"
    data = json.loads(library_path.read_text(encoding="utf-8"))
    titles = {item["title"]: item for item in data["items"]}
    assert "日历剧" in titles, "日历来源应照常写入"
    assert "豆瓣存量剧" in titles, "失败来源的存量条目必须原样保留"
    assert "douban" in titles["豆瓣存量剧"]["sources"], "失败来源的标签不应被摘"


def test_douban_success_still_replaces_managed_scope(tmp_path):
    """对照组：豆瓣抓取成功时，受管替换语义不变（旧条目未出现则摘标签）。"""
    library_path = tmp_path / "drama_library.json"
    library_path.write_text(json.dumps({
        "items": [{
            "title": "豆瓣旧剧",
            "tmdbid": 0,
            "media_type": "tv",
            "category": "tv",
            "year": 0,
            "sources": ["douban"],
            "aliases": [],
            "status": "ongoing",
            "added_at": "2026-10-01T00:00:00",
            "finished_at": "",
        }]
    }, ensure_ascii=False), encoding="utf-8")

    argv = [
        "update_drama_calendar_env.py",
        "--source", "douban",
        "--append",
        "--drama-library-file", str(library_path),
        "--remove-finished-after-days", "-1",
        "--no-short-drama-online-verify",
    ]
    with patch.object(sys, "argv", argv), \
         patch.object(drama, "fetch_douban_collection_titles", return_value=["豆瓣新剧"]):
        rc = drama.main()

    assert rc == 0
    data = json.loads(library_path.read_text(encoding="utf-8"))
    titles = {item["title"]: item for item in data["items"]}
    assert "豆瓣新剧" in titles
    old = titles.get("豆瓣旧剧")
    assert old is None or "douban" not in old["sources"], "成功时受管替换语义不变"
