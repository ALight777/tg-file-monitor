import unittest
import asyncio
from types import SimpleNamespace
from unittest.mock import patch

from app import bot_monitor


class BotMonitorShareLinkTestCase(unittest.TestCase):
    def test_non_115_url_with_hyphenated_query_is_not_detected_as_115_share_code(self):
        text = "https://youtu.be/dQw4w9WgXcQ?si=abcdefgh-ijkl"
        self.assertEqual(bot_monitor._extract_115_share_link(text), "")

    def test_bare_115_share_code_is_still_supported(self):
        text = "115分享码 abcdefgh-ijkl"
        self.assertEqual(bot_monitor._extract_115_share_link(text), "abcdefgh-ijkl")

    def test_lsp115_resource_button_is_detected(self):
        msg = SimpleNamespace(
            message="飞驰人生3 (2026)",
            entities=[],
            media=None,
            reply_markup=SimpleNamespace(rows=[
                SimpleNamespace(buttons=[
                    SimpleNamespace(text="查看资源", url="https://telegra.ph/飞驰人生3-2026-04-29")
                ])
            ]),
        )

        self.assertEqual(
            bot_monitor._extract_lsp115_detail_urls_from_message(msg),
            ["https://telegra.ph/飞驰人生3-2026-04-29"],
        )

    def test_lsp115_resource_button_allows_non_telegra_detail_domain(self):
        detail_url = "https://hongxingyun6.vip/web/#/login?code=kMgDVA1x"
        msg = SimpleNamespace(
            message="啄木鸟 俄罗斯美科学院 合集",
            entities=[],
            media=None,
            reply_markup=SimpleNamespace(rows=[
                SimpleNamespace(buttons=[
                    SimpleNamespace(text="查看资源", url=detail_url)
                ])
            ]),
        )

        self.assertEqual(
            bot_monitor._extract_lsp115_detail_urls_from_message(msg),
            [detail_url],
        )

    def test_lsp115_context_forces_text_detail_url_detection(self):
        detail_url = "https://hongxingyun6.vip/web/#/login?code=kMgDVA1x"
        msg = SimpleNamespace(
            message=(
                "啄木鸟 俄罗斯美科学院 合集\n"
                "频道: @Lsp115\n"
                f"查看资源: {detail_url}"
            ),
            entities=[],
            media=None,
            reply_markup=None,
        )

        self.assertEqual(
            bot_monitor._extract_lsp115_detail_urls_from_message(msg),
            [detail_url],
        )

    def test_plain_view_resource_text_does_not_force_arbitrary_url(self):
        msg = SimpleNamespace(
            message="查看资源: https://example.com/video",
            entities=[],
            media=None,
            reply_markup=None,
        )

        self.assertEqual(bot_monitor._extract_lsp115_detail_urls_from_message(msg), [])

    def test_direct_ed2k_text_with_spaces_is_extracted_whole(self):
        ed2k = "ed2k://|file|[Dorcel] Russian Institute 5 XXX (2005) (HD HEVC).mp4|1712179555|F5978C1A09E7924029CDEEED464B79BE|/"
        self.assertEqual(bot_monitor._extract_direct_resource_links_from_text(ed2k), [ed2k])

    def test_lsp115_detail_uses_self_service_nested_115_resolver(self):
        msg = SimpleNamespace(
            message="https://telegra.ph/飞驰人生3-2026-04-29",
            entities=[],
            media=None,
            reply_markup=None,
        )
        web_app = SimpleNamespace(
            _resolve_pansou_nested_115_urls=lambda url, expected_title="": [
                "https://115cdn.com/s/right?password=o190#"
            ]
        )

        with patch("app.bot_monitor._load_hdhive_app_helpers", return_value=web_app):
            link, source = asyncio.run(bot_monitor._resolve_lsp115_115_link_from_message(msg))

        self.assertEqual(link, "https://115cdn.com/s/right?password=o190#")
        self.assertEqual(source, "https://telegra.ph/飞驰人生3-2026-04-29")

    def test_lsp115_detail_resolves_ed2k_for_115_offline(self):
        ed2k = "ed2k://|file|Example.mkv|123456|ABCDEF1234567890ABCDEF1234567890|/"
        msg = SimpleNamespace(
            message="https://telegra.ph/example-ed2k",
            entities=[],
            media=None,
            reply_markup=None,
        )
        resp = SimpleNamespace(ok=True, url="https://telegra.ph/example-ed2k", text=f"<a href=\"{ed2k}\">查看链接</a>")
        web_app = SimpleNamespace(
            _resolve_pansou_nested_115_urls=lambda url, expected_title="": [],
            _requests_get=lambda *args, **kwargs: resp,
            _pansou_detail_page_candidates=lambda base_url, html_text: [ed2k],
        )

        with patch("app.bot_monitor._load_hdhive_app_helpers", return_value=web_app):
            link, source, link_type = asyncio.run(bot_monitor._resolve_lsp115_resource_link_from_message(msg))

        self.assertEqual(link, ed2k)
        self.assertEqual(source, "https://telegra.ph/example-ed2k")
        self.assertEqual(link_type, "ed2k")

    def test_lsp115_non_telegra_detail_resolves_multiple_ed2k_links(self):
        detail_url = "https://hongxingyun6.vip/web/#/login?code=kMgDVA1x"
        ed2k_1 = "ed2k://|file|Russian Institute 5 XXX (2005).mp4|1712179555|F5978C1A09E7924029CDEEED464B79BE|/"
        ed2k_2 = "ed2k://|file|Russian Institute 6 XXX (2005).mp4|1478403610|140F81396B70C6E45D2295DC3BAE60EC|/"
        msg = SimpleNamespace(
            message="啄木鸟 俄罗斯美科学院 合集",
            entities=[],
            media=None,
            reply_markup=SimpleNamespace(rows=[
                SimpleNamespace(buttons=[
                    SimpleNamespace(text="查看资源", url=detail_url)
                ])
            ]),
        )
        resp = SimpleNamespace(ok=True, url=detail_url, text=f"{ed2k_1}\n{ed2k_2}")
        web_app = SimpleNamespace(
            _resolve_pansou_nested_115_urls=lambda url, expected_title="": [],
            _requests_get=lambda *args, **kwargs: resp,
            _pansou_detail_page_candidates=lambda base_url, html_text: [],
        )

        with patch("app.bot_monitor._load_hdhive_app_helpers", return_value=web_app):
            resources = asyncio.run(bot_monitor._resolve_lsp115_resource_links_from_message(msg))

        self.assertEqual(resources, [
            (ed2k_1, detail_url, "ed2k"),
            (ed2k_2, detail_url, "ed2k"),
        ])


if __name__ == "__main__":
    unittest.main()
