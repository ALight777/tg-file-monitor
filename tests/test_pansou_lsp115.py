import unittest
from unittest.mock import Mock, patch

import app.app as app_module


class PanSouLsp115TestCase(unittest.TestCase):
    def setUp(self):
        try:
            app_module._PANSOU_NESTED_115_CACHE.clear()
        except Exception:
            pass

    def _response(self, url, text, ok=True):
        resp = Mock()
        resp.ok = ok
        resp.url = url
        resp.text = text
        return resp

    def test_public_search_only_uses_matching_message_block(self):
        html = """
        <div class="tgme_widget_message_wrap">
          <div class="tgme_widget_message_text">名称: 逃学威龙</div>
          <a href="https://115cdn.com/s/wrong?password=bad#">点击查看</a>
        </div>
        <div class="tgme_widget_message_wrap">
          <div class="tgme_widget_message_text">🎥 <b>飞驰人生3</b> (2026)</div>
          <a href="https://telegram.me/Lsp115">@Lsp115</a>
          <a href="https://telegram.me/sougou115">@sougou115</a>
          <a class="tgme_widget_message_inline_button" href="https://telegra.ph/飞驰人生3-2026-04-29">
            <span>📎 查看资源</span>
          </a>
        </div>
        """
        with patch("app.app._requests_get", return_value=self._response("https://telegram.me/s/Lsp115?q=x", html)) as request_get:
            result = app_module._search_telegram_public_resource_button_urls("Lsp115", "飞驰人生3")
        self.assertEqual(result, ["https://telegra.ph/飞驰人生3-2026-04-29"])
        self.assertTrue(request_get.call_args.args[0].startswith("https://telegram.me/s/"))

    def test_public_search_keeps_complete_pack_beyond_first_eight(self):
        blocks = []
        for idx in range(1, 10):
            blocks.append(f"""
            <div class="tgme_widget_message_wrap">
              <div class="tgme_widget_message_text">天地剑心 更新至{idx + 10}集 4K HDR</div>
              <a class="tgme_widget_message_inline_button" href="https://telegra.ph/天地剑心-更新至{idx + 10}集-4K-HDR-{idx}">
                <span>📎 查看资源</span>
              </a>
            </div>
            """)
        blocks.append("""
        <div class="tgme_widget_message_wrap">
          <div class="tgme_widget_message_text">天地剑心 全36集 4K HDR【131.25GB】</div>
          <a class="tgme_widget_message_inline_button" href="https://telegra.ph/天地剑心-全36集-4K-HDR13125GB-11-09">
            <span>📎 查看资源</span>
          </a>
        </div>
        """)
        html = "\n".join(blocks)
        with patch("app.app._requests_get", return_value=self._response("https://t.me/s/Lsp115?q=x", html)):
            result = app_module._search_telegram_public_resource_button_urls("Lsp115", "天地剑心")

        self.assertEqual(len(result), 10)
        self.assertEqual(result[0], "https://telegra.ph/天地剑心-全36集-4K-HDR13125GB-11-09")

    def test_public_search_caches_size_from_message_block(self):
        detail_url = "https://telegra.ph/玫瑰的故事-218T-01-18"
        html = f"""
        <div class="tgme_widget_message_wrap">
          <div class="tgme_widget_message_text">🎬 玫瑰的故事 2.18T (2024-06-08)</div>
          <a class="tgme_widget_message_inline_button" href="{detail_url}">
            <span>📎 查看资源</span>
          </a>
        </div>
        """
        with patch("app.app._requests_get", return_value=self._response("https://t.me/s/Lsp115?q=x", html)):
            result = app_module._search_telegram_public_resource_button_urls("Lsp115", "玫瑰的故事")

        self.assertEqual(result, [detail_url])
        self.assertEqual(app_module._pansou_cached_detail_size(detail_url), "2.18 TB")

    def test_public_search_falls_back_to_legacy_t_me(self):
        detail_url = "https://telegra.ph/兼容测试-01-01"
        html = f"""
        <div class="tgme_widget_message_wrap">
          <div class="tgme_widget_message_text">兼容测试</div>
          <a class="tgme_widget_message_inline_button" href="{detail_url}">查看资源</a>
        </div>
        """
        unavailable = self._response("https://telegram.me/s/Lsp115?q=x", "", ok=False)
        legacy = self._response("https://t.me/s/Lsp115?q=x", html)

        with patch("app.app._requests_get", side_effect=[unavailable, legacy]) as request_get:
            result = app_module._search_telegram_public_resource_button_urls("Lsp115", "兼容测试")

        self.assertEqual(result, [detail_url])
        self.assertEqual(request_get.call_count, 2)
        self.assertTrue(request_get.call_args_list[1].args[0].startswith("https://t.me/s/"))

    def test_telegram_message_refs_accept_new_and_legacy_domains(self):
        refs = app_module._pansou_telegram_refs_from_obj({
            "new": "https://telegram.me/Lsp115/12345",
            "legacy": "https://t.me/s/sougou115/23456",
            "private": "https://telegram.me/c/987654321/34567",
            "dog": "https://telegram.dog/Lsp115/45678",
        })

        keys = {(str(item.get("peer")), item.get("message_id")) for item in refs}
        self.assertIn(("Lsp115", 12345), keys)
        self.assertIn(("sougou115", 23456), keys)
        self.assertIn(("-100987654321", 34567), keys)
        self.assertIn(("Lsp115", 45678), keys)

    def test_pansou_sort_prefers_complete_pack_over_updating_pack(self):
        update_item = {
            "title": "天地剑心 更新至21集 4K HDR 78.78GB",
            "full_url": "https://115cdn.com/s/update?password=1111#",
            "provider": "pansou",
            "source": "Lsp115",
            "storage_type": "115",
        }
        complete_item = {
            "title": "天地剑心 全36集 4K HDR 131.25GB",
            "full_url": "https://115cdn.com/s/complete?password=2222#",
            "provider": "pansou",
            "source": "Lsp115",
            "storage_type": "115",
        }

        sorted_items = app_module._sort_pansou_resources([update_item, complete_item], "天地剑心", ["115"])

        self.assertEqual(sorted_items[0].get("full_url"), "https://115cdn.com/s/complete?password=2222#")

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

    def test_nested_lsp115_detail_requires_expected_title(self):
        html = """
        <h1>飞驰人生3 (2026)</h1>
        <p><a href="https://115cdn.com/s/right?password=o190#">🔗 查看链接</a></p>
        """
        with patch("app.app._requests_get", return_value=self._response("https://telegra.ph/飞驰人生3-2026-04-29", html)):
            result = app_module._resolve_pansou_nested_115_urls(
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
            result = app_module._resolve_pansou_nested_115_urls(
                "https://telegra.ph/wrong",
                expected_title="飞驰人生3",
            )
        self.assertEqual(result, ["https://115cdn.com/s/wrong?password=bad#"])

    def test_lsp115_detail_size_flows_to_resource(self):
        detail_url = "https://telegra.ph/玫瑰的故事-218T-01-18"
        html = """
        <h1>玫瑰的故事 2.18T</h1>
        <p><a href="https://115cdn.com/s/rose?password=abcd#">🔗 查看链接</a></p>
        """
        with patch("app.app._requests_get", return_value=self._response(detail_url, html)):
            nested_urls = app_module._resolve_pansou_nested_115_urls(detail_url, expected_title="玫瑰的故事")

        resource = app_module._pansou_build_resource_from_url(
            url=nested_urls[0],
            source_url=detail_url,
            title=app_module._pansou_cached_detail_title(detail_url),
            source="Lsp115",
        )
        self.assertEqual(resource.get("size_text"), "2.18 TB")
        self.assertIn("体积: 2.18 TB", resource.get("description"))

    def test_lsp115_message_size_survives_detail_without_size(self):
        detail_url = "https://telegra.ph/家业-2026-05-21-3"
        app_module._pansou_remember_detail_meta(detail_url, title="家业 (2026)", size_text="152 GB")
        html = """
        <h1>家业 (2026)</h1>
        <p>📂 家业 (1-36)</p>
        <p><a href="https://115cdn.com/s/home?password=u598#">🔗 查看链接</a></p>
        """
        with patch("app.app._requests_get", return_value=self._response(detail_url, html)):
            nested_urls = app_module._resolve_pansou_nested_115_urls(detail_url, expected_title="家业")

        resource = app_module._pansou_build_resource_from_url(
            url=nested_urls[0],
            source_url=detail_url,
            title=app_module._pansou_cached_detail_title(detail_url),
            source="Lsp115",
        )
        self.assertEqual(resource.get("size_text"), "152 GB")

    def test_pansou_cloud_types_respect_storage_mode(self):
        # Do not apply strict cloud_types at the PanSou API layer. TG/Lsp115
        # records are often typed loosely and only become 115 links after
        # resolving Telegram buttons/detail pages; local filtering handles the
        # final storage decision.
        self.assertEqual(app_module._pansou_cloud_types_for_storage(["115", "quark"], "any"), [])
        self.assertEqual(app_module._pansou_cloud_types_for_storage(["quark"], "115"), [])
        self.assertEqual(app_module._pansou_cloud_types_for_storage(["quark"], "115_123"), [])

    def test_lsp115_public_results_are_appended_when_other_115_exists(self):
        api_payload = {
            "code": 0,
            "data": {
                "merged_by_type": {
                    "115": [
                        {
                            "url": "https://115.com/s/existing?password=1111#",
                            "note": "飞驰人生3 其它来源",
                            "source": "other115",
                        }
                    ]
                }
            },
        }
        post_resp = Mock()
        post_resp.status_code = 200
        post_resp.json.return_value = api_payload

        with patch("app.app._requests_post", return_value=post_resp), \
             patch("app.app._search_telegram_public_resource_button_urls", return_value=["https://telegra.ph/飞驰人生3-2026-04-29"]), \
             patch("app.app._resolve_pansou_nested_115_urls", return_value=["https://115cdn.com/s/right?password=o190#"]):
            resources, error = app_module._pansou_search_resources(
                base_url="http://pansou:8888",
                keyword="飞驰人生3",
                max_results=5,
                cloud_types=["115"],
                channels=["Lsp115"],
            )

        self.assertEqual(error, "")
        urls = [item.get("full_url") for item in resources]
        self.assertIn("https://115.com/s/existing?password=1111#", urls)
        self.assertIn("https://115cdn.com/s/right?password=o190#", urls)

    def test_all_provider_keeps_pansou_when_hdhive_cache_hits(self):
        captured = {}
        hdhive_item = {
            "slug": "hdhive-slug",
            "title": "飞驰人生3 HDHive",
            "is_unlocked": True,
            "storage_type": "115",
        }
        pansou_item = {
            "title": "飞驰人生3 Lsp115",
            "full_url": "https://115cdn.com/s/right?password=o190#",
            "url": "https://115cdn.com/s/right?password=o190#",
            "provider": "pansou",
            "storage_type": "115",
            "already_owned": True,
            "is_unlocked": True,
        }

        def fake_build(resources, **kwargs):
            captured["resources"] = [dict(item) for item in resources]
            return ([{"title": "展示候选"}], 0, 0)

        payload = {
            "request_id": "req-pansou-all",
            "query": "飞驰人生3",
            "title": "飞驰人生3",
            "type": "电影",
            "targets": ["1"],
            "use_open_api": True,
            "resource_provider": "all",
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "open_api_no_site_fallback": True,
            "advanced_mode": True,
            "storage_mode": "115",
            "pansou_enabled": True,
            "pansou_base_url": "http://pansou:8888",
            "pansou_cloud_types": ["115"],
            "pansou_channels": ["Lsp115"],
        }

        with patch("app.app._pansou_search_resources", return_value=([pansou_item], "")), \
             patch("app.app._self_service_open_api_search_cache_get", return_value={
                 "hit": True,
                 "resources": [hdhive_item],
                 "tmdb_ids": [],
                 "tmdb_calls": 0,
                 "keyword_slug_count": 0,
             }), \
             patch("app.app._build_self_service_interactive_resources", side_effect=fake_build), \
             patch("app.app._set_self_service_result"), \
             patch("app.app._self_service_notify_interactive_ready"), \
             patch("app.app._append_self_service_log"):
            app_module._run_self_service_request(payload)

        providers = [str(item.get("provider") or "") for item in captured.get("resources") or []]
        titles = [str(item.get("title") or "") for item in captured.get("resources") or []]
        self.assertIn("pansou", providers)
        self.assertIn("飞驰人生3 HDHive", titles)
        self.assertIn("飞驰人生3 Lsp115", titles)

    def test_all_provider_interactive_result_displays_pansou_and_hdhive(self):
        captured = {}
        hdhive_item = {
            "slug": "ABCDEFGHIJKLMNOP",
            "title": "飞驰人生3 HDHive",
            "is_unlocked": True,
            "storage_type": "115",
        }
        pansou_item = {
            "title": "飞驰人生3 Lsp115",
            "full_url": "https://115cdn.com/s/right?password=o190#",
            "url": "https://115cdn.com/s/right?password=o190#",
            "provider": "pansou",
            "source": "Lsp115",
            "storage_type": "115",
            "already_owned": True,
            "is_unlocked": True,
        }

        def fake_set_result(request_id, status, message, detail, extras=None):
            captured["status"] = status
            captured["message"] = message
            captured["detail"] = detail
            captured["extras"] = extras or {}

        payload = {
            "request_id": "req-pansou-all-real-builder",
            "query": "飞驰人生3",
            "title": "飞驰人生3",
            "type": "电影",
            "targets": ["1"],
            "use_open_api": True,
            "resource_provider": "all",
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "open_api_no_site_fallback": True,
            "advanced_mode": True,
            "storage_mode": "115",
            "pansou_enabled": True,
            "pansou_base_url": "http://pansou:8888",
            "pansou_cloud_types": ["115"],
            "pansou_channels": ["Lsp115"],
        }

        with patch("app.app._pansou_search_resources", return_value=([pansou_item], "")), \
             patch("app.app._self_service_open_api_search_cache_get", return_value={
                 "hit": True,
                 "resources": [hdhive_item],
                 "tmdb_ids": [],
                 "tmdb_calls": 0,
                 "keyword_slug_count": 0,
             }), \
             patch("app.app._set_self_service_result", side_effect=fake_set_result), \
             patch("app.app._self_service_notify_interactive_ready"), \
             patch("app.app._append_self_service_log"):
            app_module._run_self_service_request(payload)

        self.assertEqual(captured.get("status"), "interactive")
        resources = captured.get("extras", {}).get("resources") or []
        titles = [item.get("title") for item in resources]
        sources = [item.get("source_label") for item in resources]
        self.assertIn("飞驰人生3 HDHive", titles)
        self.assertIn("飞驰人生3 Lsp115", titles)
        self.assertIn("PanSou / Lsp115", sources)

    def test_all_provider_pansou_query_omits_hdhive_request_type(self):
        captured = {}
        pansou_item = {
            "title": "佳偶天成 Lsp115",
            "full_url": "https://115cdn.com/s/swh0vrx3hyl?password=1012",
            "url": "https://115cdn.com/s/swh0vrx3hyl?password=1012",
            "provider": "pansou",
            "source": "Lsp115",
            "storage_type": "115",
            "already_owned": True,
            "is_unlocked": True,
        }

        def fake_pansou_search(**kwargs):
            captured["keyword"] = kwargs.get("keyword")
            return [pansou_item], ""

        payload = {
            "request_id": "req-pansou-query-without-type",
            "query": "佳偶天成 电视剧",
            "pansou_query": "佳偶天成",
            "title": "佳偶天成",
            "type": "电视剧",
            "targets": ["1"],
            "use_open_api": True,
            "resource_provider": "all",
            "hdhive_open_api_key": "api-key",
            "hdhive_open_api_access_token": "access-token",
            "open_api_no_site_fallback": True,
            "advanced_mode": True,
            "storage_mode": "115",
            "pansou_enabled": True,
            "pansou_base_url": "http://pansou:8888",
            "pansou_channels": ["Lsp115"],
        }

        with patch("app.app._pansou_search_resources", side_effect=fake_pansou_search), \
             patch("app.app._self_service_open_api_search_cache_get", return_value=None), \
             patch("app.app._self_service_open_api_search_cache_set"), \
             patch("app.app._set_self_service_result"), \
             patch("app.app._self_service_notify_interactive_ready"), \
             patch("app.app._append_self_service_log"):
            app_module._run_self_service_request(payload)

        self.assertEqual(captured.get("keyword"), "佳偶天成")

    def test_all_provider_advanced_cookie_mode_uses_pansou_candidates_when_hdhive_is_empty(self):
        captured = {}
        pansou_item = {
            "title": "洛神 (2002)",
            "full_url": "https://115cdn.com/s/swfxuyg3wrb?password=wb61#",
            "url": "https://115cdn.com/s/swfxuyg3wrb?password=wb61#",
            "provider": "pansou",
            "source": "Lsp115",
            "storage_type": "115",
            "already_owned": True,
            "is_unlocked": True,
        }
        payload = {
            "request_id": "req-pansou-cookie-all",
            "query": "洛神",
            "title": "洛神",
            "targets": ["1"],
            "use_open_api": False,
            "resource_provider": "all",
            "advanced_mode": True,
            "storage_mode": "115",
            "pansou_enabled": True,
            "pansou_base_url": "http://pansou:8888",
            "pansou_cloud_types": ["115"],
            "pansou_channels": ["Lsp115"],
        }

        def fake_set_result(request_id, status, message, detail, extras=None):
            captured["request_id"] = request_id
            captured["status"] = status
            captured["message"] = message
            captured["detail"] = detail
            captured["extras"] = extras or {}

        with patch("app.app._pansou_search_resources", return_value=([pansou_item], "")), \
             patch("app.app._search_hdhive_resource_urls", return_value=([], [], [], [])) as hdhive_search, \
             patch("app.app._set_self_service_result", side_effect=fake_set_result), \
             patch("app.app._self_service_notify_interactive_ready"), \
             patch("app.app._append_self_service_log"):
            app_module._run_self_service_request(payload)

        self.assertTrue(hdhive_search.called)
        self.assertEqual(captured.get("status"), "interactive")
        resources = captured.get("extras", {}).get("resources") or []
        self.assertEqual(len(resources), 1)
        self.assertEqual(resources[0].get("source_label"), "PanSou / Lsp115")
        self.assertEqual(resources[0].get("full_url"), "https://115cdn.com/s/swfxuyg3wrb?password=wb61#")


if __name__ == "__main__":
    unittest.main()
