import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


def _load_patch_module():
    fake_fastapi = types.ModuleType("fastapi")

    class FakeFastAPI:
        def __init__(self, *args, **kwargs):
            self.state = types.SimpleNamespace()
            self.routes = []

        def add_api_route(self, *args, **kwargs):
            return None

    fake_fastapi.FastAPI = FakeFastAPI
    fake_fastapi.Request = object
    original_fastapi = sys.modules.get("fastapi")
    sys.modules["fastapi"] = fake_fastapi
    try:
        path = Path(__file__).resolve().parents[1] / "docs" / "patches" / "symedia_hdhive_sitecustomize.py"
        spec = importlib.util.spec_from_file_location("symedia_hdhive_sitecustomize_test", path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        return module
    finally:
        if original_fastapi is None:
            sys.modules.pop("fastapi", None)
        else:
            sys.modules["fastapi"] = original_fastapi


class SymediaHDHiveSitecustomizeTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.patch_module = _load_patch_module()

    def test_nested_unlock_cost_is_promoted_to_stable_points_field(self):
        result = self.patch_module._build_hdhive_resolve_success(
            "https://hdhive.com/resource/115/example",
            "ed2k://|file|example.iso|123|ABCDEF|/",
            {
                "unlock": {
                    "success": True,
                    "data": {
                        "billing": {
                            "deducted_points": -4,
                        },
                    },
                },
                "share": {
                    "success": True,
                    "data": {
                        "url": "ed2k://|file|example.iso|123|ABCDEF|/",
                    },
                },
            },
        )

        self.assertEqual(result.get("unlock_points"), 4)
        self.assertEqual(result.get("data", {}).get("unlock_points"), 4)
        self.assertEqual(
            result.get("data", {}).get("raw", {}).get("unlock", {}).get("data", {}).get("billing", {}).get("deducted_points"),
            -4,
        )

    def test_free_or_already_owned_unlock_keeps_zero_points(self):
        free_result = self.patch_module._build_hdhive_resolve_success(
            "https://hdhive.com/resource/115/free",
            "https://115.com/s/free?password=abcd",
            {"success": True, "message": "免费资源"},
        )
        owned_result = self.patch_module._build_hdhive_resolve_success(
            "https://hdhive.com/resource/115/owned",
            "https://115.com/s/owned?password=abcd",
            {"success": True, "data": {"already_owned": True}},
        )

        self.assertEqual(free_result.get("data", {}).get("unlock_points"), 0)
        self.assertEqual(owned_result.get("data", {}).get("unlock_points"), 0)

    def test_signed_proxy_unlock_retries_owned_unlock_after_ack_only_response(self):
        share_metadata = {
            "success": True,
            "data": {
                "is_unlocked": True,
            },
        }
        retry_response = {
            "success": True,
            "data": {
                "full_url": "https://115cdn.com/s/example?password=abcd",
                "already_owned": True,
            },
        }
        client = types.SimpleNamespace(
            proxy_user_key="proxy-user-key",
            proxy_secret="proxy-secret",
            _request=Mock(return_value={"success": True}),
            get_share=Mock(return_value=share_metadata),
            unlock_resource=Mock(return_value=retry_response),
            unlock_by_resource_url=Mock(side_effect=AssertionError("must not query share first")),
        )

        result = self.patch_module._unlock_hdhive_with_client(
            client,
            resource_url="https://hdhive.com/resource/115/da722fc76653ef15a5fccced66cb453d",
            highest_score=10,
            force_unlock_official=True,
        )

        self.assertEqual(
            result,
            {
                "unlock": {"success": True},
                "share": share_metadata,
                "unlock_retry": retry_response,
            },
        )
        client._request.assert_called_once_with(
            "POST",
            "/resources/unlock",
            json={
                "slug": "da722fc76653ef15a5fccced66cb453d",
                "max_score": 10,
                "force_unlock_official": True,
            },
        )
        client.get_share.assert_called_once_with("da722fc76653ef15a5fccced66cb453d")
        client.unlock_resource.assert_called_once_with("da722fc76653ef15a5fccced66cb453d")
        client.unlock_by_resource_url.assert_not_called()

    def test_signed_proxy_unlock_uses_post_unlock_share_url_without_retry(self):
        share_response = {
            "success": True,
            "data": {
                "full_url": "https://115cdn.com/s/share-check?password=abcd",
            },
        }
        client = types.SimpleNamespace(
            proxy_user_key="proxy-user-key",
            proxy_secret="proxy-secret",
            _request=Mock(return_value={"success": True}),
            get_share=Mock(return_value=share_response),
            unlock_resource=Mock(side_effect=AssertionError("owned unlock retry should not be needed")),
            unlock_by_resource_url=Mock(side_effect=AssertionError("must not query share first")),
        )

        result = self.patch_module._unlock_hdhive_with_client(
            client,
            resource_url="https://hdhive.com/resource/115/example",
            highest_score=None,
            force_unlock_official=False,
        )

        self.assertEqual(result, {"unlock": {"success": True}, "share": share_response})
        client.unlock_resource.assert_not_called()

    def test_signed_proxy_unlock_uses_url_from_unlock_response_without_second_lookup(self):
        unlock_response = {
            "success": True,
            "data": {
                "full_url": "https://115cdn.com/s/direct?password=abcd",
            },
        }
        client = types.SimpleNamespace(
            proxy_user_key="proxy-user-key",
            proxy_secret="proxy-secret",
            _request=Mock(return_value=unlock_response),
            get_share=Mock(side_effect=AssertionError("share lookup should not be needed")),
            unlock_resource=Mock(side_effect=AssertionError("owned unlock retry should not be needed")),
            unlock_by_resource_url=Mock(side_effect=AssertionError("must not query share first")),
        )

        result = self.patch_module._unlock_hdhive_with_client(
            client,
            resource_url="https://hdhive.com/resource/115/example",
            highest_score=None,
            force_unlock_official=False,
        )

        self.assertEqual(result, unlock_response)
        client.get_share.assert_not_called()

    def test_signed_proxy_unlock_recovers_ed2k_points_from_owned_share(self):
        ed2k_url = "ed2k://|file|example.iso|123|ABCDEF|/"
        unlock_response = {
            "success": True,
            "data": {
                "url": ed2k_url,
                "full_url": ed2k_url,
            },
        }
        share_response = {
            "success": True,
            "data": {
                "url": ed2k_url,
                "score": 8,
            },
        }
        client = types.SimpleNamespace(
            proxy_user_key="proxy-user-key",
            proxy_secret="proxy-secret",
            _request=Mock(return_value=unlock_response),
            get_share=Mock(return_value=share_response),
            unlock_resource=Mock(side_effect=AssertionError("ed2k must not trigger another unlock")),
            unlock_by_resource_url=Mock(side_effect=AssertionError("must not query share first")),
        )

        result = self.patch_module._unlock_hdhive_with_client(
            client,
            resource_url="https://hdhive.com/resource/115/example",
            highest_score=None,
            force_unlock_official=False,
        )

        self.assertEqual(result, {"unlock": unlock_response, "share": share_response})
        self.assertEqual(self.patch_module._extract_unlock_points(result), 8)
        client.get_share.assert_called_once_with("example")
        client.unlock_resource.assert_not_called()

    def test_signed_proxy_unlock_does_not_lookup_ed2k_when_points_are_present(self):
        ed2k_url = "ed2k://|file|example.iso|123|ABCDEF|/"
        unlock_response = {
            "success": True,
            "data": {
                "url": ed2k_url,
                "unlock_points": 6,
            },
        }
        client = types.SimpleNamespace(
            proxy_user_key="proxy-user-key",
            proxy_secret="proxy-secret",
            _request=Mock(return_value=unlock_response),
            get_share=Mock(side_effect=AssertionError("points are already present")),
            unlock_resource=Mock(side_effect=AssertionError("ed2k must not trigger another unlock")),
            unlock_by_resource_url=Mock(side_effect=AssertionError("must not query share first")),
        )

        result = self.patch_module._unlock_hdhive_with_client(
            client,
            resource_url="https://hdhive.com/resource/115/example",
            highest_score=None,
            force_unlock_official=False,
        )

        self.assertEqual(result, unlock_response)
        client.get_share.assert_not_called()

    def test_proxy_unlock_reads_share_after_ack_only_response(self):
        proxy_request = Mock(
            side_effect=[
                {"success": False, "message": "share not found"},
                {"success": True},
                {
                    "success": True,
                    "data": {
                        "share_url": "https://115.com/s/example?password=abcd",
                    },
                },
            ]
        )

        with patch.object(self.patch_module, "_proxy_json_request", proxy_request):
            result = self.patch_module._resolve_hdhive_share_via_proxy(
                resource_url="https://hdhive.com/resource/115/example",
                highest_score=10,
                force_unlock_official=True,
                proxy_functions={},
                userid="user-1",
            )

        self.assertEqual(
            result["post_unlock_check"]["data"]["share_url"],
            "https://115.com/s/example?password=abcd",
        )
        self.assertEqual(proxy_request.call_count, 3)

    def test_regular_client_keeps_resource_url_helper(self):
        client = types.SimpleNamespace(
            proxy_user_key="",
            proxy_secret="",
            unlock_by_resource_url=Mock(return_value={"success": True, "mode": "regular"}),
        )

        result = self.patch_module._unlock_hdhive_with_client(
            client,
            resource_url="https://hdhive.com/resource/115/example",
            highest_score=5,
            force_unlock_official=False,
        )

        self.assertEqual(result, {"success": True, "mode": "regular"})
        client.unlock_by_resource_url.assert_called_once_with(
            "https://hdhive.com/resource/115/example",
            max_score=5,
            force_unlock_official=False,
        )


if __name__ == "__main__":
    unittest.main()
