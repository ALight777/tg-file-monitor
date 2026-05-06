import unittest
import asyncio
import requests
from types import SimpleNamespace
from unittest.mock import patch

from app import bot_monitor
from app.api_guangya import ClientGuangya, GuangyaAuthError


class BotMonitorShareLinkTestCase(unittest.TestCase):
    class _FakeResponse:
        def __init__(self, status_code=200, payload=None):
            self.status_code = status_code
            self._payload = payload or {}

        def raise_for_status(self):
            if self.status_code >= 400:
                raise requests.HTTPError(response=self)

        def json(self):
            return self._payload

    def test_non_115_url_with_hyphenated_query_is_not_detected_as_115_share_code(self):
        text = "https://youtu.be/dQw4w9WgXcQ?si=abcdefgh-ijkl"
        self.assertEqual(bot_monitor._extract_115_share_link(text), "")

    def test_guangya_share_link_is_detected_without_confusing_115(self):
        text = "光鸭 https://www.guangyapan.com/s/1893155134174773347_adzhLI8EdLN_2AxM cid=123"
        self.assertEqual(
            bot_monitor._extract_guangya_share_link(text),
            "https://www.guangyapan.com/s/1893155134174773347_adzhLI8EdLN_2AxM",
        )
        self.assertEqual(bot_monitor._extract_115_share_link(text), "")

    def test_guangya_url_is_classified_before_generic_downloader(self):
        self.assertTrue(bot_monitor._is_guangya_url("https://www.guangyapan.com/s/1898927247726780509_aeWVVxu726g3waa-"))
        self.assertFalse(bot_monitor._is_guangya_url("https://example.com/s/1898927247726780509_aeWVVxu726g3waa-"))

    def test_guangya_target_cid_accepts_dedicated_or_cid_alias(self):
        config = {"guangya_target_cid": "default"}
        self.assertEqual(bot_monitor._extract_guangya_target_cid("gy=abc_123", config), "abc_123")
        self.assertEqual(bot_monitor._extract_guangya_target_cid("cid=456", config), "456")
        self.assertEqual(bot_monitor._extract_guangya_target_cid("", config), "default")

    def test_guangya_target_path_can_be_used_instead_of_cid(self):
        config = {"guangya_target_path": "影视/电视剧"}
        self.assertEqual(bot_monitor._extract_guangya_target_path("gypath=电影/华语", {}), "电影/华语")
        self.assertEqual(bot_monitor._extract_guangya_target_path("", config), "影视/电视剧")

    def test_guangya_resolves_folder_path_by_walking_directories(self):
        client = ClientGuangya(access_token="token")

        def fake_fs_files(parent_id="", page=0, page_size=100):
            if parent_id == "":
                return {"msg": "success", "data": {"list": [
                    {"fileId": "dir-movie", "fileName": "电影", "resType": 2},
                ]}}
            if parent_id == "dir-movie":
                return {"msg": "success", "data": {"list": [
                    {"fileId": "dir-cn", "fileName": "华语", "resType": 2},
                ]}}
            return {"msg": "success", "data": {"list": []}}

        with patch.object(client, "fs_files", side_effect=fake_fs_files):
            folder_id, err = client.resolve_folder_path("电影/华语")

        self.assertEqual(folder_id, "dir-cn")
        self.assertEqual(err, "")

    def test_guangya_resolves_system_folder_aliases(self):
        client = ClientGuangya(access_token="token")

        def fake_fs_files(parent_id="", page=0, page_size=100):
            return {"msg": "success", "data": {"list": [
                {"fileId": "dir-share", "fileName": "来自：分享", "resType": 2},
            ]}}

        with patch.object(client, "fs_files", side_effect=fake_fs_files):
            folder_id, err = client.resolve_folder_path("分享")

        self.assertEqual(folder_id, "dir-share")
        self.assertEqual(err, "")

    def test_guangya_file_list_uses_current_userres_endpoint(self):
        client = ClientGuangya(access_token="token")
        with patch.object(
            client.session,
            "post",
            return_value=self._FakeResponse(payload={"msg": "success", "data": {"list": []}}),
        ) as post_mock:
            data = client.fs_files(parent_id="dir")

        self.assertEqual(data.get("msg"), "success")
        self.assertEqual(
            post_mock.call_args.args[0],
            "https://api.guangyapan.com/userres/v1/file/get_file_list",
        )

    def test_guangya_file_list_falls_back_when_current_endpoint_404s(self):
        client = ClientGuangya(access_token="token")
        with patch.object(
            client.session,
            "post",
            side_effect=[
                self._FakeResponse(status_code=404),
                self._FakeResponse(payload={"msg": "success", "data": {"records": [
                    {"fileId": "dir-cn", "fileName": "华语", "resType": 2},
                ]}}),
            ],
        ) as post_mock:
            data = client.fs_files()

        self.assertEqual(len(post_mock.call_args_list), 2)
        self.assertEqual(
            post_mock.call_args_list[1].args[0],
            "https://api.guangyapan.com/nd.bizuserres.s/v1/file/fs_files",
        )
        self.assertEqual(ClientGuangya._extract_items(data)[0]["fileId"], "dir-cn")

    def test_guangya_auth_401_refreshes_access_token_and_retries(self):
        client = ClientGuangya(access_token="old-token", refresh_token="refresh-token")
        with patch.object(
            client.session,
            "post",
            side_effect=[
                self._FakeResponse(status_code=401),
                self._FakeResponse(payload={"msg": "success", "data": {"list": []}}),
            ],
        ) as post_mock, patch(
            "app.api_guangya.requests.post",
            return_value=self._FakeResponse(payload={
                "data": {
                    "access_token": "new-token",
                    "refresh_token": "new-refresh",
                }
            }),
        ) as refresh_mock:
            data = client.fs_files()

        self.assertEqual(data.get("msg"), "success")
        self.assertEqual(len(post_mock.call_args_list), 2)
        refresh_mock.assert_called_once()
        self.assertEqual(client.access_token, "new-token")
        self.assertEqual(client.refresh_token_value, "new-refresh")
        self.assertEqual(client.session.headers.get("authorization"), "Bearer new-token")

    def test_guangya_auth_401_without_refresh_token_has_friendly_error(self):
        client = ClientGuangya(access_token="old-token")
        with patch.object(
            client.session,
            "post",
            return_value=self._FakeResponse(status_code=401),
        ):
            with self.assertRaises(GuangyaAuthError) as ctx:
                client.fs_files()

        self.assertIn("Access Token 已失效", str(ctx.exception))

    def test_guangya_folder_auth_error_is_not_reported_as_path_parse_error(self):
        class FakeClient:
            def resolve_folder_path(self, folder_path):
                raise GuangyaAuthError("光鸭 Access Token 已失效")

        folder_id, err = bot_monitor._resolve_guangya_target_cid(
            FakeClient(),
            "",
            {"guangya_target_path": "分享"},
        )

        self.assertEqual(folder_id, "")
        self.assertEqual(err, "光鸭 Access Token 已失效")
        self.assertNotIn("解析光鸭目录路径失败", err)

    def test_guangya_client_parses_share_id_from_share_url(self):
        share_id, code = ClientGuangya.parse_share_link(
            "https://www.guangyapan.com/s/1893155134174773347_adzhLI8EdLN_2AxM"
        )
        self.assertEqual(share_id, "1893155134174773347_adzhLI8EdLN_2AxM")
        self.assertEqual(code, "")

    def test_guangya_receive_share_needs_selection_for_multi_items(self):
        client = ClientGuangya(access_token="token")
        with patch.object(client, "_share_access_token", return_value=("access", "")), \
             patch.object(client, "_share_files_list", return_value=([
                 {"id": "file-1", "name": "A.mkv", "size": 1, "is_dir": False},
                 {"id": "file-2", "name": "B.mkv", "size": 2, "is_dir": False},
             ], "")):
            result = client.receive_share_link(
                "https://www.guangyapan.com/s/share_abc",
                target_cid="target",
            )
        self.assertTrue(result.get("need_select"))
        self.assertEqual([item["id"] for item in result.get("items")], ["file-1", "file-2"])

    def test_guangya_receive_share_restores_selected_files(self):
        client = ClientGuangya(access_token="token")
        with patch.object(client, "_share_access_token", return_value=("access", "")), \
             patch.object(client, "_post", return_value={"msg": "success"}) as post_mock:
            result = client.receive_share_link(
                "https://www.guangyapan.com/s/share_abc",
                target_cid="target",
                file_ids=["file-2"],
            )
        self.assertTrue(result.get("success"))
        post_mock.assert_called_once_with(
            "/userres/v1/restore_share",
            {"accessToken": "access", "fileIds": ["file-2"], "parentId": "target"},
        )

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
