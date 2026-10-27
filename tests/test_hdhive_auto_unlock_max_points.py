# -*- coding: utf-8 -*-
"""影巢监控自动解锁积分上限（hdhive_auto_unlock_max_points）测试。

约定：
- 上限 0 = 不限制，不在解锁请求里携带 max_score；
- 上限 >0 时，监控自动解锁的三个通道（Open API 直连 / Open API 中转 /
  Symedia 桥接）都要在请求体里带上 max_score，由服务端封顶；
- 自助解析（app.py）不受影响。
"""
import unittest
from unittest.mock import Mock, patch

import telegram_monitor as tm


def _config_with(points):
    return {"hdhive_auto_unlock_max_points": points}


class TestHdhiveAutoUnlockMaxPoints(unittest.TestCase):
    def test_normalize_points(self):
        self.assertEqual(tm._normalize_hdhive_auto_unlock_max_points(None), 0)
        self.assertEqual(tm._normalize_hdhive_auto_unlock_max_points(""), 0)
        self.assertEqual(tm._normalize_hdhive_auto_unlock_max_points("6"), 6)
        self.assertEqual(tm._normalize_hdhive_auto_unlock_max_points(3), 3)
        self.assertEqual(tm._normalize_hdhive_auto_unlock_max_points(-5), 0)
        self.assertEqual(tm._normalize_hdhive_auto_unlock_max_points("abc"), 0)

    def test_getter_reads_runtime_config(self):
        with patch.object(tm, "_get_hdhive_runtime_config", return_value=_config_with(8)):
            self.assertEqual(tm._get_hdhive_auto_unlock_max_points(), 8)
        with patch.object(tm, "_get_hdhive_runtime_config", return_value=_config_with(0)):
            self.assertEqual(tm._get_hdhive_auto_unlock_max_points(), 0)

    def test_open_api_unlock_omits_max_score_when_unlimited(self):
        with patch.object(tm, "_hdhive_open_api_request", return_value={"success": True}) as req:
            tm._hdhive_open_api_unlock("https://re0.me", "key", "slug123", max_score=0)
        body = req.call_args.kwargs.get("json_body")
        self.assertIsNotNone(body)
        self.assertNotIn("max_score", body)

    def test_open_api_unlock_carries_max_score_when_capped(self):
        with patch.object(tm, "_hdhive_open_api_request", return_value={"success": True}) as req:
            tm._hdhive_open_api_unlock("https://re0.me", "key", "slug123", max_score=6)
        body = req.call_args.kwargs.get("json_body")
        self.assertEqual(body.get("max_score"), 6)

    def test_relay_unlock_carries_max_score_when_capped(self):
        with patch.object(tm, "_hdhive_open_api_relay_request", return_value={"success": True}) as req:
            tm._hdhive_open_api_relay_unlock(
                "https://relay.example", "token", "ABCDEFGHIJKLMNOP", max_score=4
            )
        body = req.call_args.kwargs.get("json_body")
        self.assertEqual(body.get("max_score"), 4)

    def test_relay_unlock_omits_max_score_when_unlimited(self):
        with patch.object(tm, "_hdhive_open_api_relay_request", return_value={"success": True}) as req:
            tm._hdhive_open_api_relay_unlock("https://relay.example", "token", "ABCDEFGHIJKLMNOP")
        body = req.call_args.kwargs.get("json_body")
        self.assertIsNotNone(body)
        self.assertNotIn("max_score", body)

    def test_symedia_bridge_resolve_carries_max_score_when_capped(self):
        bridge = {
            "enabled": True,
            "direct_enabled": True,
            "base_url": "https://symedia.example",
            "api_base": "https://symedia.example/api/v1",
            "username": "u",
            "password": "p",
            "direct_auth_ready": True,
            "relay_ready": False,
            "auth_ready": True,
            "ready": True,
            "cloud_type": "channel_115",
            "storage": "115",
            "share_resolve_path": "",
        }
        captured = []

        def fake_request(_bridge, method, path, *, json_body=None, timeout=20):
            captured.append(json_body)
            return {"success": True, "data": {"full_url": "https://115.com/s/xyz?password=abcd"}}

        cfg = {"hdhive_auto_unlock_max_points": 9, "hdhive_base_url": "https://re0.me"}
        with patch.object(tm, "_get_hdhive_symedia_bridge_config", return_value=bridge), \
             patch.object(tm, "_hdhive_symedia_bridge_request", side_effect=fake_request):
            resp = tm._hdhive_symedia_bridge_resolve_115_share_url(
                "https://re0.me/resource/115/ABCDEFGHIJKLMNOP",
                config_obj=cfg,
                max_score=9,
            )
        self.assertTrue(resp.get("success"))
        self.assertEqual(captured[0].get("max_score"), 9)


if __name__ == "__main__":
    unittest.main()
