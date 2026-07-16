import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock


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

    def test_signed_proxy_unlock_skips_missing_share_lookup(self):
        client = types.SimpleNamespace(
            proxy_user_key="proxy-user-key",
            proxy_secret="proxy-secret",
            _request=Mock(return_value={"success": True}),
            unlock_by_resource_url=Mock(side_effect=AssertionError("must not query share first")),
        )

        result = self.patch_module._unlock_hdhive_with_client(
            client,
            resource_url="https://hdhive.com/resource/115/da722fc76653ef15a5fccced66cb453d",
            highest_score=10,
            force_unlock_official=True,
        )

        self.assertEqual(result, {"success": True})
        client._request.assert_called_once_with(
            "POST",
            "/resources/unlock",
            json={
                "slug": "da722fc76653ef15a5fccced66cb453d",
                "max_score": 10,
                "force_unlock_official": True,
            },
        )
        client.unlock_by_resource_url.assert_not_called()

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
