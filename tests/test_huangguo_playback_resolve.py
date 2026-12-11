# -*- coding: utf-8 -*-
"""Tests for Huangguo playback stream URL resolution."""
import os
import sys

_APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app"))
if _APP_DIR not in sys.path:
    sys.path.append(_APP_DIR)

from huangguo_module import (
    build_playback_api_url,
    extract_playback_ids,
    resolve_playback_stream_url,
)


class _Resp:
    def __init__(self, url="", payload=None):
        self.url = url
        self._payload = payload or {}

    def json(self):
        return self._payload


def test_extract_playback_ids_plain_video():
    assert extract_playback_ids("https://huangguoai.io/video/12163/") == ("12163", None)


def test_extract_playback_ids_with_episode():
    assert extract_playback_ids("https://283.dsqqahhno.cc/video/7326/ep-8/") == ("7326", 8)
    assert extract_playback_ids("https://example.cc/video/7326/ep8/") == ("7326", 8)


def test_extract_playback_ids_rejects_non_video():
    assert extract_playback_ids("https://huangguoai.io/detail/12163/") is None
    assert extract_playback_ids("") is None


def test_build_playback_api_url():
    assert build_playback_api_url("https://huangguoai.io", "12163") == \
        "https://huangguoai.io/api/videos/12163/playback"
    assert build_playback_api_url("https://huangguoai.io/", "7326", 8) == \
        "https://huangguoai.io/api/videos/7326/episodes/8/playback"


def test_resolve_follows_redirect_and_returns_main_stream():
    calls = {}

    def fake_get(url, **kwargs):
        calls["get"] = url
        return _Resp(url="https://26d.gitiecgad.cc/video/12163/")

    def fake_post(url, json=None, headers=None, **kwargs):
        calls["post"] = url
        calls["origin"] = headers.get("Origin")
        return _Resp(payload={
            "data": {
                "streams": {
                    "main": "https://cdn.example.com/main.m3u8?auth_key=abc",
                    "hevc": "https://cdn.example.com/hevc.m3u8",
                }
            }
        })

    url = resolve_playback_stream_url(
        "https://283.dsqqahhno.cc/video/12163/",
        http_get=fake_get,
        http_post=fake_post,
    )
    assert url == "https://cdn.example.com/main.m3u8?auth_key=abc"
    assert calls["post"] == "https://26d.gitiecgad.cc/api/videos/12163/playback"
    assert calls["origin"] == "https://26d.gitiecgad.cc"


def test_resolve_episode_url_uses_episode_api():
    def fake_get(url, **kwargs):
        return _Resp(url=url)

    def fake_post(url, **kwargs):
        assert url.endswith("/api/videos/7326/episodes/8/playback")
        return _Resp(payload={"data": {"streams": {"main": "https://cdn.example.com/x.m3u8"}}})

    url = resolve_playback_stream_url(
        "https://huangguoai.io/video/7326/ep-8/",
        http_get=fake_get,
        http_post=fake_post,
    )
    assert url == "https://cdn.example.com/x.m3u8"


def test_resolve_failure_returns_empty():
    def boom(url, **kwargs):
        raise RuntimeError("network down")

    assert resolve_playback_stream_url(
        "https://huangguoai.io/video/12163/", http_get=boom, http_post=boom
    ) == ""
    assert resolve_playback_stream_url(
        "https://huangguoai.io/detail/1/", http_get=boom, http_post=boom
    ) == ""
