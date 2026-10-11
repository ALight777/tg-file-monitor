from unittest.mock import patch

import pytest
import requests

import app.app as app_module
from scripts import update_drama_calendar_env as drama


@pytest.mark.parametrize("title,expected", [
    ("Doctor X：白色黑手党时代", "Doctor X：白色黑手党时代"),
    ("Shōgun", "Shōgun"),
    ("S.W.A.T.", "SWAT"),
    ("【Sex】", "Sex"),
    ("你好[世界]", "你好世界"),
    ("谁在撒谎", "谁在撒谎"),
    ("24", "24"),
    ("모범택시", "모범택시"),
    ("カルテット", "カルテット"),
    ("™€‡", ""),
    ("›‹„", ""),
    ("‰", ""),
])
def test_web_and_scraper_preserve_letters_and_reject_symbol_only_titles(title, expected):
    assert app_module._clean_extracted_title(title) == expected
    assert drama._clean_extracted_title(title) == expected


def test_utf8_page_is_not_corrupted_by_incorrect_auto_detection():
    raw = '<meta charset="utf-8"><p>《花开锦绣》开播</p>'
    response = requests.Response()
    response.status_code = 200
    response._content = raw.encode("utf-8")
    response.encoding = "ISO-8859-1"
    with patch.object(drama.requests, "get", return_value=response), patch.object(
        requests.Response, "apparent_encoding", "ptcp154",
    ):
        assert drama.fetch_text("https://blog.example/") == raw


@pytest.mark.parametrize("header", [True, False])
def test_legacy_gb18030_pages_respect_declared_encoding(header):
    raw = '<meta charset="gb18030"><p>《你好世界》开播</p>'
    response = requests.Response()
    response.status_code = 200
    response._content = raw.encode("gb18030")
    response.encoding = "ISO-8859-1"
    if header:
        response.headers["Content-Type"] = "text/html; charset=gb18030"
    with patch.object(drama.requests, "get", return_value=response), patch.object(
        requests.Response, "apparent_encoding", "windows-1252",
    ):
        assert drama.fetch_text("https://blog.example/") == raw


def test_historical_symbol_entries_cannot_be_reintroduced_by_append():
    regex = "^(?=.*Doctor X).*$|^(?=.*™€‡).*$|^(?=.*谁在撒谎).*$|^(?=.*‹).*$"
    expected = ["Doctor X", "谁在撒谎"]
    assert drama._extract_titles_from_regex_value(regex) == expected
    assert app_module._extract_titles_from_regex_value(regex) == expected
