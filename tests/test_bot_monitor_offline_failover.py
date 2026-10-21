import asyncio
import unittest
from unittest.mock import patch

from app import bot_monitor


def _run(coro):
    return asyncio.run(coro)


class OfflineQuotaDetectionTestCase(unittest.TestCase):
    def test_quota_message_detected(self):
        result = {"success": False, "message": "离线任务添加失败: 云下载配额不足"}
        self.assertTrue(bot_monitor._is_115_offline_quota_exceeded(result))

    def test_quota_in_response_data_detected(self):
        result = {
            "success": False,
            "message": "离线任务添加失败: {...}",
            "response": {"data": {"error_msg": "当月云下载额度已用完"}},
        }
        self.assertTrue(bot_monitor._is_115_offline_quota_exceeded(result))

    def test_english_quota_detected(self):
        result = {"success": False, "message": "offline quota exceeded"}
        self.assertTrue(bot_monitor._is_115_offline_quota_exceeded(result))

    def test_success_and_other_errors_not_detected(self):
        self.assertFalse(bot_monitor._is_115_offline_quota_exceeded({"success": True}))
        self.assertFalse(bot_monitor._is_115_offline_quota_exceeded(
            {"success": False, "message": "任务已存在"}))
        self.assertFalse(bot_monitor._is_115_offline_quota_exceeded(
            {"success": False, "message": "网络超时，请稍后重试"}))
        self.assertFalse(bot_monitor._is_115_offline_quota_exceeded(None))


class OfflineAccountFailoverTestCase(unittest.TestCase):
    def setUp(self):
        bot_monitor.CLIENT_115 = None
        bot_monitor.CLIENT_115_COOKIE = None
        bot_monitor.CLIENT_115_SECONDARY = None
        bot_monitor.CLIENT_115_SECONDARY_COOKIE = None

    def tearDown(self):
        bot_monitor.CLIENT_115 = None
        bot_monitor.CLIENT_115_COOKIE = None
        bot_monitor.CLIENT_115_SECONDARY = None
        bot_monitor.CLIENT_115_SECONDARY_COOKIE = None

    def test_no_failover_when_primary_succeeds(self):
        primary = object()
        ok = {"success": True, "message": "ok"}

        async def fake_recv(client, config, link, **kwargs):
            return ok

        with patch.object(bot_monitor, "_receive_115_offline_link_with_timeout",
                          side_effect=fake_recv) as mock_recv:
            result, account, failed_over, client = _run(
                bot_monitor._receive_115_offline_with_account_failover(
                    primary, 'primary', {}, 'magnet:?xt=urn:btih:abc'))
        self.assertTrue(result["success"])
        self.assertEqual(account, 'primary')
        self.assertFalse(failed_over)
        self.assertIs(client, primary)
        self.assertEqual(mock_recv.call_count, 1)

    def test_failover_to_secondary_on_quota_exceeded(self):
        primary = object()
        secondary = object()
        quota_err = {"success": False, "message": "云下载配额不足"}
        ok = {"success": True, "message": "ok"}

        async def fake_recv(client, config, link, **kwargs):
            return quota_err if client is primary else ok

        with patch.object(bot_monitor, "_receive_115_offline_link_with_timeout",
                          side_effect=fake_recv), \
             patch.object(bot_monitor, "get_115_secondary_client",
                          return_value=(secondary, "")) as mock_sec:
            result, account, failed_over, client = _run(
                bot_monitor._receive_115_offline_with_account_failover(
                    primary, 'primary', {}, 'magnet:?xt=urn:btih:abc'))
        self.assertTrue(result["success"])
        self.assertEqual(account, 'secondary')
        self.assertTrue(failed_over)
        self.assertIs(client, secondary)
        mock_sec.assert_called_once()

    def test_failover_to_primary_when_secondary_exhausted(self):
        secondary = object()
        primary = object()
        quota_err = {"success": False, "message": "云下载配额不足"}
        ok = {"success": True, "message": "ok"}

        async def fake_recv(client, config, link, **kwargs):
            return quota_err if client is secondary else ok

        with patch.object(bot_monitor, "_receive_115_offline_link_with_timeout",
                          side_effect=fake_recv), \
             patch.object(bot_monitor, "get_115_client",
                          return_value=(primary, "")) as mock_pri:
            result, account, failed_over, client = _run(
                bot_monitor._receive_115_offline_with_account_failover(
                    secondary, 'secondary', {}, 'ed2k://|file|a.mkv|1|HASH|/'))
        self.assertTrue(result["success"])
        self.assertEqual(account, 'primary')
        self.assertTrue(failed_over)
        self.assertIs(client, primary)
        mock_pri.assert_called_once()

    def test_no_alternate_account_keeps_original_error(self):
        primary = object()
        quota_err = {"success": False, "message": "云下载配额不足"}

        async def fake_recv(client, config, link, **kwargs):
            return quota_err

        with patch.object(bot_monitor, "_receive_115_offline_link_with_timeout",
                          side_effect=fake_recv), \
             patch.object(bot_monitor, "get_115_secondary_client",
                          return_value=(None, "未配置 115 副账号 Cookie")):
            result, account, failed_over, client = _run(
                bot_monitor._receive_115_offline_with_account_failover(
                    primary, 'primary', {}, 'magnet:?xt=urn:btih:abc'))
        self.assertFalse(result["success"])
        self.assertEqual(account, 'primary')
        self.assertFalse(failed_over)
        self.assertIs(client, primary)

    def test_non_quota_error_does_not_failover(self):
        primary = object()
        net_err = {"success": False, "message": "网络超时，请稍后重试", "error": "OFFLINE_TIMEOUT"}

        async def fake_recv(client, config, link, **kwargs):
            return net_err

        with patch.object(bot_monitor, "_receive_115_offline_link_with_timeout",
                          side_effect=fake_recv), \
             patch.object(bot_monitor, "get_115_secondary_client") as mock_sec:
            result, account, failed_over, client = _run(
                bot_monitor._receive_115_offline_with_account_failover(
                    primary, 'primary', {}, 'magnet:?xt=urn:btih:abc'))
        self.assertFalse(result["success"])
        self.assertFalse(failed_over)
        mock_sec.assert_not_called()


class SecondaryClientCacheTestCase(unittest.TestCase):
    def tearDown(self):
        bot_monitor.CLIENT_115_SECONDARY = None
        bot_monitor.CLIENT_115_SECONDARY_COOKIE = None

    def test_missing_secondary_cookie(self):
        client, err = bot_monitor.get_115_secondary_client({})
        self.assertIsNone(client)
        self.assertIn("副账号", err)

    def test_secondary_client_cached_per_cookie(self):
        if not bot_monitor.Client115:
            self.skipTest("p115client unavailable")
        created = []

        class _FakeClient:
            def __init__(self, cookie=None):
                self.cookie = cookie
                created.append(self)

        config = {"115_secondary_cookie": "UID=sub;CID=x;SEID=y"}
        with patch.object(bot_monitor, "Client115", _FakeClient):
            c1, e1 = bot_monitor.get_115_secondary_client(config)
            c2, e2 = bot_monitor.get_115_secondary_client(config)
            self.assertIs(c1, c2)
            self.assertEqual(e1, "")
            self.assertEqual(len(created), 1)
            config["115_secondary_cookie"] = "UID=sub2;CID=x;SEID=y"
            c3, _ = bot_monitor.get_115_secondary_client(config)
            self.assertIsNot(c3, c1)
            self.assertEqual(len(created), 2)


class FailoverTargetCidTestCase(unittest.TestCase):
    def test_secondary_cid_used_when_not_explicit(self):
        config = {"115_secondary_target_cid": "999888"}
        self.assertEqual(
            bot_monitor._offline_failover_target_cid(config, "12345", explicit=False),
            "999888",
        )

    def test_explicit_cid_keeps_original(self):
        config = {"115_secondary_target_cid": "999888"}
        self.assertEqual(
            bot_monitor._offline_failover_target_cid(config, "12345", explicit=True),
            "",
        )

    def test_no_secondary_cid_falls_back_to_primary(self):
        self.assertEqual(bot_monitor._offline_failover_target_cid({}, "12345", explicit=False), "")

    def test_same_cid_returns_empty(self):
        config = {"115_secondary_target_cid": "12345"}
        self.assertEqual(
            bot_monitor._offline_failover_target_cid(config, "12345", explicit=False),
            "",
        )

    def test_u_prefixed_secondary_cid_normalized(self):
        config = {"115_secondary_target_cid": "U_1_999888"}
        self.assertEqual(
            bot_monitor._offline_failover_target_cid(config, "12345", explicit=False),
            "999888",
        )

    def test_failover_passes_alt_cid_to_alternate_account(self):
        primary = object()
        secondary = object()
        quota_err = {"success": False, "message": "云下载配额不足"}
        ok = {"success": True, "message": "ok"}
        seen_kwargs = {}

        async def fake_recv(client, config, link, **kwargs):
            if client is primary:
                return quota_err
            seen_kwargs.update(kwargs)
            return ok

        with patch.object(bot_monitor, "_receive_115_offline_link_with_timeout",
                          side_effect=fake_recv), \
             patch.object(bot_monitor, "get_115_secondary_client",
                          return_value=(secondary, "")):
            result, account, failed_over, _client = _run(
                bot_monitor._receive_115_offline_with_account_failover(
                    primary, 'primary', {}, 'magnet:?xt=urn:btih:abc',
                    alt_target_cid="999888", target_cid="12345"))
        self.assertTrue(result["success"])
        self.assertTrue(failed_over)
        self.assertEqual(seen_kwargs.get("target_cid"), "999888")

    def test_explicit_message_cid_detected(self):
        self.assertTrue(bot_monitor._has_explicit_115_cid("转存 cid=12345"))
        self.assertFalse(bot_monitor._has_explicit_115_cid("magnet:?xt=urn:btih:abc"))
        self.assertFalse(bot_monitor._has_explicit_115_cid(""))


if __name__ == '__main__':
    unittest.main()
