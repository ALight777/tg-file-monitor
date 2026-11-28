import unittest
from unittest.mock import Mock, patch

import app.app as app_module


class Lsp115DetailParserTestCase(unittest.TestCase):
    def setUp(self):
        try:
            app_module._DETAIL_NESTED_115_CACHE.clear()
        except Exception:
            pass

    def _response(self, url, text, ok=True):
        resp = Mock()
        resp.ok = ok
        resp.url = url
        resp.text = text
        return resp

    def test_hdhive_sort_prefers_complete_larger_pack_for_auto_transfer(self):
        update_item = {
            "title": "天地剑心 更新至32集 4K HDR 119.88GB",
            "full_url": "https://115cdn.com/s/update-32?password=1111#",
            "is_unlocked": True,
            "is_official": False,
            "unlock_points": 0,
        }
        complete_item = {
            "title": "天地剑心 全36集 4K HDR 131.25GB",
            "full_url": "https://115cdn.com/s/complete-36?password=2222#",
            "is_unlocked": True,
            "is_official": False,
            "unlock_points": 0,
        }
        sorted_items = app_module._sort_hdhive_resources([update_item, complete_item])
        self.assertEqual(sorted_items[0].get("full_url"), "https://115cdn.com/s/complete-36?password=2222#")

    def test_nested_lsp115_detail_resolves_115_link(self):
        html = """
        <h1>飞驰人生3 (2026)</h1>
        <p><a href="https://115cdn.com/s/right?password=o190#">🔗 查看链接</a></p>
        """
        with patch("app.app._requests_get", return_value=self._response("https://telegra.ph/飞驰人生3-2026-04-29", html)):
            result = app_module._resolve_nested_115_urls(
                "https://telegra.ph/飞驰人生3-2026-04-29",
                expected_title="飞驰人生3",
            )
        self.assertEqual(result, ["https://115cdn.com/s/right?password=o190#"])

    def test_nested_lsp115_detail_keeps_links_even_when_title_differs(self):
        html = """
        <h1>逃学威龙 (1991)</h1>
        <p><a href="https://115cdn.com/s/wrong?password=bad#">🔗 查看链接</a></p>
        """
        with patch("app.app._requests_get", return_value=self._response("https://telegra.ph/wrong", html)):
            result = app_module._resolve_nested_115_urls(
                "https://telegra.ph/wrong",
                expected_title="飞驰人生3",
            )
        self.assertEqual(result, ["https://115cdn.com/s/wrong?password=bad#"])

    def test_nested_lsp115_detail_caches_title_and_size_meta(self):
        detail_url = "https://telegra.ph/玫瑰的故事-218T-01-18"
        html = """
        <h1>玫瑰的故事 2.18T</h1>
        <p><a href="https://115cdn.com/s/rose?password=abcd#">🔗 查看链接</a></p>
        """
        with patch("app.app._requests_get", return_value=self._response(detail_url, html)):
            nested_urls = app_module._resolve_nested_115_urls(detail_url, expected_title="玫瑰的故事")

        self.assertEqual(nested_urls, ["https://115cdn.com/s/rose?password=abcd#"])
        meta = app_module._get_cached_detail_meta(detail_url)
        self.assertEqual(meta.get("size_text"), "2.18 TB")
        self.assertIn("玫瑰的故事", meta.get("title", ""))

    def test_lsp115_message_size_survives_detail_without_size(self):
        detail_url = "https://telegra.ph/家业-2026-05-21-3"
        app_module._remember_detail_meta(detail_url, title="家业 (2026)", size_text="152 GB")
        html = """
        <h1>家业 (2026)</h1>
        <p>📂 家业 (1-36)</p>
        <p><a href="https://115cdn.com/s/home?password=u598#">🔗 查看链接</a></p>
        """
        with patch("app.app._requests_get", return_value=self._response(detail_url, html)):
            nested_urls = app_module._resolve_nested_115_urls(detail_url, expected_title="家业")

        self.assertEqual(nested_urls, ["https://115cdn.com/s/home?password=u598#"])
        meta = app_module._get_cached_detail_meta(detail_url)
        self.assertEqual(meta.get("size_text"), "152 GB")

    def test_extract_detail_page_candidates_filters_relevant_links(self):
        html = """
        <a href="https://example.com/about">关于我们</a>
        <a href="/jump/123">点击跳转</a>
        <a href="https://115cdn.com/s/direct?password=abcd">分享</a>
        """
        candidates = app_module._extract_detail_page_candidates("https://telegra.ph/test-page", html)
        self.assertEqual(
            candidates,
            [
                "https://telegra.ph/jump/123",
                "https://115cdn.com/s/direct?password=abcd",
            ],
        )


if __name__ == "__main__":
    unittest.main()
