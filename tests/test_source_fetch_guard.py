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
