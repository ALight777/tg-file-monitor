import asyncio
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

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


class AccountDefaultCidTestCase(unittest.TestCase):
    def test_primary_default(self):
        config = {"115_target_cid": "111"}
        self.assertEqual(bot_monitor._offline_account_default_cid(config, 'primary'), "111")

    def test_secondary_prefers_own_cid(self):
        config = {"115_target_cid": "111", "115_secondary_target_cid": "U_1_777"}
        self.assertEqual(bot_monitor._offline_account_default_cid(config, 'secondary'), "777")

    def test_secondary_falls_back_to_primary(self):
        config = {"115_target_cid": "111"}
        self.assertEqual(bot_monitor._offline_account_default_cid(config, 'secondary'), "111")

    def test_alt_cid_reverse_direction(self):
        config = {"115_target_cid": "111", "115_secondary_target_cid": "777"}
        # 从副号 failover 回主号 → alt 用主号默认 CID
        self.assertEqual(
            bot_monitor._offline_alt_target_cid(config, 'secondary', '777'), "111")
        # 主号 failover 到副号 → alt 用副号默认 CID
        self.assertEqual(
            bot_monitor._offline_alt_target_cid(config, 'primary', '111'), "777")
        # 显式 cid 永不替换
        self.assertEqual(
            bot_monitor._offline_alt_target_cid(config, 'secondary', '777', '555'), "")

    def test_secondary_bot_token_sources(self):
        self.assertEqual(
            bot_monitor._get_secondary_bot_token({"bot": {"secondary_token": "t1"}}), "t1")
        self.assertEqual(bot_monitor._get_secondary_bot_token({"bot": {}}), "")
        self.assertEqual(bot_monitor._get_secondary_bot_token({}), "")


class SecondaryAccountBatchTestCase(unittest.TestCase):
    def test_secondary_account_uses_secondary_client_and_cid(self):
        secondary_client = object()
        ok = {"success": True, "message": "ok"}
        seen = {}

        async def fake_recv(client, config, link, **kwargs):
            seen["client"] = client
            seen["target_cid"] = kwargs.get("target_cid")
            return ok

        event = SimpleNamespace(
            text="magnet:?xt=urn:btih:abcdef",
            sender_id=42,
            reply=AsyncMock(),
        )
        config = {
            "115_target_cid": "111",
            "115_secondary_target_cid": "777",
            "115_offline_retry_attempts": 1,
        }
        with patch.object(bot_monitor, "get_115_secondary_client",
                          return_value=(secondary_client, "")), \
             patch.object(bot_monitor, "get_115_client") as mock_primary, \
             patch.object(bot_monitor, "_receive_115_offline_link_with_timeout",
                          side_effect=fake_recv):
            handled = _run(bot_monitor._add_115_offline_links_reply(
                event, config, ["magnet:?xt=urn:btih:abcdef"], account='secondary'))
        self.assertTrue(handled)
        self.assertIs(seen["client"], secondary_client)
        self.assertEqual(seen["target_cid"], "777")
        mock_primary.assert_not_called()

    def test_explicit_cid_overrides_secondary_default(self):
        secondary_client = object()
        ok = {"success": True, "message": "ok"}
        seen = {}

        async def fake_recv(client, config, link, **kwargs):
            seen["target_cid"] = kwargs.get("target_cid")
            return ok

        event = SimpleNamespace(
            text="cid=555\nmagnet:?xt=urn:btih:abcdef",
            sender_id=43,
            reply=AsyncMock(),
        )
        config = {"115_secondary_target_cid": "777", "115_offline_retry_attempts": 1}
        with patch.object(bot_monitor, "get_115_secondary_client",
                          return_value=(secondary_client, "")), \
             patch.object(bot_monitor, "_receive_115_offline_link_with_timeout",
                          side_effect=fake_recv):
            handled = _run(bot_monitor._add_115_offline_links_reply(
                event, config, ["magnet:?xt=urn:btih:abcdef"], account='secondary'))
        self.assertTrue(handled)
        self.assertEqual(seen["target_cid"], "555")


class QuotaStateMemoryTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(suffix='.json', delete=True)
        self._patcher = patch.object(
            bot_monitor, '_115_OFFLINE_QUOTA_STATE_FILE', self._tmp.name)
        self._patcher.start()
        bot_monitor._115_OFFLINE_QUOTA_STATE_CACHE = None

    def tearDown(self):
        self._patcher.stop()
        bot_monitor._115_OFFLINE_QUOTA_STATE_CACHE = None
        self._tmp.close()

    def test_mark_and_clear(self):
        self.assertFalse(bot_monitor._offline_quota_exhausted_today('primary'))
        bot_monitor._mark_115_offline_quota_exhausted('primary')
        self.assertTrue(bot_monitor._offline_quota_exhausted_today('primary'))
        self.assertFalse(bot_monitor._offline_quota_exhausted_today('secondary'))
        bot_monitor._clear_115_offline_quota_exhausted('primary')
        self.assertFalse(bot_monitor._offline_quota_exhausted_today('primary'))

    def test_state_persists_across_cache_reset(self):
        bot_monitor._mark_115_offline_quota_exhausted('primary')
        bot_monitor._115_OFFLINE_QUOTA_STATE_CACHE = None
        self.assertTrue(bot_monitor._offline_quota_exhausted_today('primary'))

    def test_stale_mark_from_yesterday_not_exhausted_today(self):
        state = bot_monitor._load_115_offline_quota_state()
        state['primary'] = '2000-01-01'
        bot_monitor._save_115_offline_quota_state(state)
        self.assertFalse(bot_monitor._offline_quota_exhausted_today('primary'))

    def test_pick_skips_exhausted_primary_when_secondary_available(self):
        bot_monitor._mark_115_offline_quota_exhausted('primary')
        secondary = object()
        config = {"115_cookie": "UID=main", "115_secondary_cookie": "UID=sub"}
        with patch.object(bot_monitor, "get_115_secondary_client",
                          return_value=(secondary, "")), \
             patch.object(bot_monitor, "get_115_client") as mock_primary:
            client, account, err = bot_monitor._pick_offline_start_client(config, 'primary')
        self.assertIs(client, secondary)
        self.assertEqual(account, 'secondary')
        self.assertEqual(err, "")
        mock_primary.assert_not_called()

    def test_pick_stays_primary_when_no_secondary_cookie(self):
        bot_monitor._mark_115_offline_quota_exhausted('primary')
        primary = object()
        with patch.object(bot_monitor, "get_115_client",
                          return_value=(primary, "")):
            client, account, _ = bot_monitor._pick_offline_start_client(
                {"115_cookie": "UID=main"}, 'primary')
        self.assertIs(client, primary)
        self.assertEqual(account, 'primary')

    def test_pick_probes_again_next_day(self):
        state = bot_monitor._load_115_offline_quota_state()
        state['primary'] = '2000-01-01'
        bot_monitor._save_115_offline_quota_state(state)
        primary = object()
        with patch.object(bot_monitor, "get_115_client",
                          return_value=(primary, "")):
            client, account, _ = bot_monitor._pick_offline_start_client(
                {"115_cookie": "UID=main", "115_secondary_cookie": "UID=sub"}, 'primary')
        self.assertIs(client, primary)
        self.assertEqual(account, 'primary')

    def test_failover_marks_and_clears_quota_state(self):
        primary = object()
        secondary = object()
        quota_err = {"success": False, "message": "云下载配额不足"}
        ok = {"success": True, "message": "ok"}

        async def fake_recv(client, config, link, **kwargs):
            return quota_err if client is primary else ok

        with patch.object(bot_monitor, "_receive_115_offline_link_with_timeout",
                          side_effect=fake_recv), \
             patch.object(bot_monitor, "get_115_secondary_client",
                          return_value=(secondary, "")):
            result, account, failed_over, _ = _run(
                bot_monitor._receive_115_offline_with_account_failover(
                    primary, 'primary', {}, 'magnet:?xt=urn:btih:abc'))
        self.assertTrue(failed_over)
        self.assertTrue(bot_monitor._offline_quota_exhausted_today('primary'))
        self.assertFalse(bot_monitor._offline_quota_exhausted_today('secondary'))


class CidAliasTestCase(unittest.TestCase):
    def test_extract_token_numeric_and_prefix(self):
        self.assertEqual(bot_monitor._extract_115_cid_token("转存 cid=12345"), "12345")
        self.assertEqual(bot_monitor._extract_115_cid_token("cid=U_1_12345"), "U_1_12345")
        self.assertEqual(bot_monitor._extract_115_cid_token("目录:电影 磁力"), "电影")
        self.assertEqual(bot_monitor._extract_115_cid_token("目标=movie_dir"), "movie_dir")
        self.assertEqual(bot_monitor._extract_115_cid_token("magnet:?xt=urn:btih:abc"), "")

    def test_resolve_numeric_token_directly(self):
        self.assertEqual(bot_monitor._resolve_115_cid_token("12345", {}), "12345")
        self.assertEqual(bot_monitor._resolve_115_cid_token("U_1_12345", {}), "12345")

    def test_resolve_alias_from_dict_config(self):
        config = {"115_cid_aliases": {"电影": "111222", "剧集": "U_1_333444"}}
        self.assertEqual(bot_monitor._resolve_115_cid_token("电影", config), "111222")
        self.assertEqual(bot_monitor._resolve_115_cid_token("剧集", config), "333444")

    def test_resolve_alias_from_lines_config(self):
        config = {"115_cid_aliases": "电影=111222\n剧集: 333444\n# 注释\n\n"}
        self.assertEqual(bot_monitor._resolve_115_cid_token("剧集", config), "333444")

    def test_resolve_alias_casefold(self):
        config = {"115_cid_aliases": {"Movie": "111222"}}
        self.assertEqual(bot_monitor._resolve_115_cid_token("movie", config), "111222")

    def test_resolve_unknown_alias_returns_empty(self):
        config = {"115_cid_aliases": {"电影": "111222"}}
        self.assertEqual(bot_monitor._resolve_115_cid_token("不存在", config), "")
        self.assertEqual(bot_monitor._resolve_115_cid_token("", config), "")

    def test_unknown_alias_reply_lists_aliases(self):
        config = {"115_cid_aliases": {"电影": "111222", "剧集": "333444"}}
        reply = bot_monitor._unknown_115_cid_alias_reply("综艺", config)
        self.assertIn("综艺", reply)
        self.assertIn("电影", reply)
        self.assertIn("剧集", reply)

    def test_extract_target_cid_alias_then_default(self):
        config = {"115_target_cid": "999", "115_cid_aliases": {"电影": "111222"}}
        self.assertEqual(bot_monitor._extract_115_target_cid("下载 cid=电影", config), "111222")
        self.assertEqual(bot_monitor._extract_115_target_cid("下载 cid=777", config), "777")
        self.assertEqual(bot_monitor._extract_115_target_cid("没有目录标记", config), "999")

    def test_explicit_cid_with_alias(self):
        config = {"115_cid_aliases": {"电影": "111222"}}
        self.assertTrue(bot_monitor._has_explicit_115_cid("转存 cid=电影"))
        self.assertEqual(bot_monitor._extract_explicit_115_cid("转存 cid=电影", config), "111222")
        self.assertEqual(bot_monitor._extract_explicit_115_cid("转存 cid=未知", config), "")


class CidAliasFormParseTestCase(unittest.TestCase):
    def test_parse_form_lines(self):
        import app.app as app_module
        raw = "电影=111222\n剧集: U_1_333444\n# comment\n坏行\n名称=\n=123\n"
        aliases = app_module._parse_115_cid_aliases_form(raw)
        self.assertEqual(aliases, {"电影": "111222", "剧集": "333444"})

    def test_parse_form_empty(self):
        import app.app as app_module
        self.assertEqual(app_module._parse_115_cid_aliases_form(""), {})
        self.assertEqual(app_module._parse_115_cid_aliases_form(None), {})

    def test_parse_form_pipe_dual_account(self):
        import app.app as app_module
        raw = "综艺=111222|444555\n抢先=|777888\n主号专属=999000|\n"
        aliases = app_module._parse_115_cid_aliases_form(raw)
        self.assertEqual(aliases, {
            "综艺": "111222|444555",
            "抢先": "|777888",
            "主号专属": "999000|",
        })

    def test_parse_form_fullwidth_separators(self):
        import app.app as app_module
        raw = "电影＝111222\n剧集：333444\n综艺＝111222｜444555\n"
        aliases = app_module._parse_115_cid_aliases_form(raw)
        self.assertEqual(aliases, {
            "电影": "111222",
            "剧集": "333444",
            "综艺": "111222|444555",
        })

    def test_parse_form_rejects_non_digit_parts(self):
        import app.app as app_module
        raw = "坏=abc\n更坏=111|abc\n三段=1|2|3\n好=U_1_555666\n"
        aliases = app_module._parse_115_cid_aliases_form(raw)
        self.assertEqual(aliases, {"好": "555666"})


def _forwarded_msg(channel_id):
    return SimpleNamespace(
        fwd_from=SimpleNamespace(
            from_id=SimpleNamespace(channel_id=channel_id),
            peer=None,
            saved_from_peer=None,
        ),
        forward=None,
    )


class ChannelCidMappingTestCase(unittest.TestCase):
    def test_channel_mapping_numeric(self):
        config = {"restricted_channels": [
            {"channel_id": -1001234567890, "offline_target_cid": "555666"},
        ]}
        msg = _forwarded_msg(1234567890)
        self.assertEqual(bot_monitor._offline_cid_from_forwarded_channel(config, msg), "555666")

    def test_channel_mapping_alias(self):
        config = {
            "restricted_channels": [
                {"channel_id": -1001234567890, "offline_target_cid": "电影"},
            ],
            "115_cid_aliases": {"电影": "111222"},
        }
        msg = _forwarded_msg(1234567890)
        self.assertEqual(bot_monitor._offline_cid_from_forwarded_channel(config, msg), "111222")

    def test_channel_mapping_unmatched_or_unset(self):
        config = {"restricted_channels": [
            {"channel_id": -1001234567890, "offline_target_cid": "555666"},
        ]}
        self.assertEqual(
            bot_monitor._offline_cid_from_forwarded_channel(config, _forwarded_msg(999)), "")
        config2 = {"restricted_channels": [{"channel_id": -1001234567890}]}
        self.assertEqual(
            bot_monitor._offline_cid_from_forwarded_channel(config2, _forwarded_msg(1234567890)), "")
        self.assertEqual(bot_monitor._offline_cid_from_forwarded_channel(config, None), "")
        plain_msg = SimpleNamespace(fwd_from=None, forward=None)
        self.assertEqual(bot_monitor._offline_cid_from_forwarded_channel(config, plain_msg), "")

    def test_channel_mapping_unknown_alias_ignored(self):
        config = {"restricted_channels": [
            {"channel_id": -1001234567890, "offline_target_cid": "不存在"},
        ]}
        with self.assertLogs(bot_monitor.logger, level="WARNING"):
            self.assertEqual(
                bot_monitor._offline_cid_from_forwarded_channel(config, _forwarded_msg(1234567890)), "")

    def test_target_cid_priority_text_over_channel(self):
        config = {
            "115_target_cid": "999",
            "restricted_channels": [
                {"channel_id": -1001234567890, "offline_target_cid": "555666"},
            ],
        }
        msg = _forwarded_msg(1234567890)
        self.assertEqual(bot_monitor._extract_115_target_cid("cid=777", config, msg), "777")

    def test_target_cid_channel_over_default(self):
        config = {
            "115_target_cid": "999",
            "restricted_channels": [
                {"channel_id": -1001234567890, "offline_target_cid": "555666"},
            ],
        }
        msg = _forwarded_msg(1234567890)
        self.assertEqual(bot_monitor._extract_115_target_cid("没标记", config, msg), "555666")
        self.assertEqual(bot_monitor._extract_115_target_cid("没标记", config, None), "999")

    def test_channel_cid_treated_as_explicit_on_failover(self):
        # alt_cid 为空 = failover 不切目录，频道映射 CID 保持生效
        alt = bot_monitor._offline_alt_target_cid({}, 'primary', '555666', '555666')
        self.assertEqual(alt, "")


class OfflineChannelCidFlowTestCase(unittest.TestCase):
    def test_offline_reply_uses_channel_cid(self):
        config = {
            "115_cookie": "UID=main",
            "115_target_cid": "999",
            "restricted_channels": [
                {"channel_id": -1001234567890, "offline_target_cid": "555666"},
            ],
        }
        client = object()
        event = SimpleNamespace(
            text="magnet:?xt=urn:btih:abcdef",
            message=_forwarded_msg(1234567890),
            sender_id=0,
            reply=AsyncMock(),
        )
        captured = {}

        async def fake_failover(client_115, account_label, cfg, link, **kwargs):
            captured.update(kwargs)
            return {"success": True, "message": "ok"}, account_label, False, client_115

        with patch.object(bot_monitor, "_pick_offline_start_client",
                          return_value=(client, 'primary', '')), \
             patch.object(bot_monitor, "_receive_115_offline_with_account_failover",
                          side_effect=fake_failover):
            handled = _run(bot_monitor._add_115_offline_links_reply(
                event, config, ["magnet:?xt=urn:btih:abcdef"]))
        self.assertTrue(handled)
        self.assertEqual(captured.get("target_cid"), "555666")
        self.assertEqual(captured.get("alt_target_cid"), "")

    def test_offline_reply_explicit_cid_beats_channel(self):
        config = {
            "115_cookie": "UID=main",
            "115_target_cid": "999",
            "restricted_channels": [
                {"channel_id": -1001234567890, "offline_target_cid": "555666"},
            ],
        }
        client = object()
        event = SimpleNamespace(
            text="cid=777 magnet:?xt=urn:btih:abcdef",
            message=_forwarded_msg(1234567890),
            sender_id=0,
            reply=AsyncMock(),
        )
        captured = {}

        async def fake_failover(client_115, account_label, cfg, link, **kwargs):
            captured.update(kwargs)
            return {"success": True, "message": "ok"}, account_label, False, client_115

        with patch.object(bot_monitor, "_pick_offline_start_client",
                          return_value=(client, 'primary', '')), \
             patch.object(bot_monitor, "_receive_115_offline_with_account_failover",
                          side_effect=fake_failover):
            handled = _run(bot_monitor._add_115_offline_links_reply(
                event, config, ["magnet:?xt=urn:btih:abcdef"]))
        self.assertTrue(handled)
        self.assertEqual(captured.get("target_cid"), "777")


class MonitorCidMarkerTestCase(unittest.TestCase):
    def test_marker_appended_for_resource_link(self):
        import telegram_monitor
        entry = {"offline_target_cid": "电影"}
        out = telegram_monitor._append_offline_cid_marker(
            "片名\nmagnet:?xt=urn:btih:abc", entry)
        self.assertTrue(out.endswith("\ncid=电影"))

    def test_marker_skipped_without_link_or_config(self):
        import telegram_monitor
        self.assertEqual(
            telegram_monitor._append_offline_cid_marker("普通文本", {"offline_target_cid": "电影"}),
            "普通文本")
        self.assertEqual(
            telegram_monitor._append_offline_cid_marker("magnet:?xt=urn:btih:abc", {}),
            "magnet:?xt=urn:btih:abc")
        self.assertEqual(
            telegram_monitor._append_offline_cid_marker("", {"offline_target_cid": "电影"}), "")

    def test_marker_not_duplicated(self):
        import telegram_monitor
        entry = {"offline_target_cid": "电影"}
        text = "magnet:?xt=urn:btih:abc\ncid=电影"
        self.assertEqual(telegram_monitor._append_offline_cid_marker(text, entry), text)


class PerAccountAliasTestCase(unittest.TestCase):
    def test_pipe_alias_resolves_per_account(self):
        config = {"115_cid_aliases": {"综艺": "111222|444555"}}
        self.assertEqual(bot_monitor._resolve_115_cid_token("综艺", config, 'primary'), "111222")
        self.assertEqual(bot_monitor._resolve_115_cid_token("综艺", config, 'secondary'), "444555")

    def test_single_value_alias_primary_only(self):
        config = {"115_cid_aliases": {"电影": "111222"}}
        self.assertEqual(bot_monitor._resolve_115_cid_token("电影", config, 'primary'), "111222")
        # CID 账号私有：单值别名在副号不生效
        self.assertEqual(bot_monitor._resolve_115_cid_token("电影", config, 'secondary'), "")

    def test_pipe_alias_missing_side(self):
        config = {"115_cid_aliases": {"剧集": "111222|"}}
        self.assertEqual(bot_monitor._resolve_115_cid_token("剧集", config, 'secondary'), "")
        config2 = {"115_cid_aliases": {"剧集": "|444555"}}
        self.assertEqual(bot_monitor._resolve_115_cid_token("剧集", config2, 'primary'), "")
        self.assertEqual(bot_monitor._resolve_115_cid_token("剧集", config2, 'secondary'), "444555")

    def test_route_alt_translates_alias_for_other_account(self):
        config = {
            "115_cid_aliases": {"综艺": "111222|444555"},
            "115_target_cid": "999",
            "115_secondary_target_cid": "888",
        }
        # 从主号 failover 到副号：别名翻译成副号 CID
        self.assertEqual(
            bot_monitor._route_alt_target_cid(config, 'primary', '综艺', '111222'), "444555")
        # 从副号 failover 回主号：反向翻译
        self.assertEqual(
            bot_monitor._route_alt_target_cid(config, 'secondary', '综艺', '444555'), "111222")

    def test_route_alt_alias_without_secondary_falls_back_default(self):
        config = {
            "115_cid_aliases": {"电影": "111222"},
            "115_secondary_target_cid": "888",
        }
        # 别名无副号映射 → 备用账号默认目录兜底（配合秒传回流）
        self.assertEqual(
            bot_monitor._route_alt_target_cid(config, 'primary', '电影', '111222'), "888")

    def test_route_alt_numeric_token_kept(self):
        config = {"115_secondary_target_cid": "888"}
        self.assertEqual(
            bot_monitor._route_alt_target_cid(config, 'primary', '555666', '555666'), "")

    def test_route_alt_no_token_uses_account_default(self):
        config = {"115_target_cid": "999", "115_secondary_target_cid": "888"}
        self.assertEqual(bot_monitor._route_alt_target_cid(config, 'primary', '', '999'), "888")

    def test_channel_alias_resolves_per_account(self):
        config = {
            "restricted_channels": [
                {"channel_id": -1001234567890, "offline_target_cid": "综艺"},
            ],
            "115_cid_aliases": {"综艺": "111222|444555"},
        }
        msg = _forwarded_msg(1234567890)
        self.assertEqual(bot_monitor._offline_cid_from_forwarded_channel(config, msg, 'primary'), "111222")
        self.assertEqual(bot_monitor._offline_cid_from_forwarded_channel(config, msg, 'secondary'), "444555")


class SecondaryOnlyAliasTestCase(unittest.TestCase):
    def test_secondary_only_alias_prefers_secondary(self):
        config = {"115_cid_aliases": {"副号专属": "|444555"}}
        self.assertEqual(
            bot_monitor._route_token_preferred_account("副号专属", config, 'primary'), 'secondary')

    def test_primary_side_alias_keeps_primary(self):
        config = {"115_cid_aliases": {"电影": "111222", "双": "111222|444555"}}
        self.assertEqual(
            bot_monitor._route_token_preferred_account("电影", config, 'primary'), 'primary')
        self.assertEqual(
            bot_monitor._route_token_preferred_account("双", config, 'primary'), 'primary')

    def test_numeric_and_empty_keep_default(self):
        config = {"115_cid_aliases": {"电影": "111222"}}
        self.assertEqual(
            bot_monitor._route_token_preferred_account("555666", config, 'primary'), 'primary')
        self.assertEqual(bot_monitor._route_token_preferred_account("", config, 'primary'), 'primary')

    def test_secondary_bot_routes_to_primary_for_primary_only_alias(self):
        # 别名对称生效：主号专属别名发给副 Bot 也路由回主号（CID 在主号空间）
        config = {"115_cid_aliases": {"电影": "111222"}}
        self.assertEqual(
            bot_monitor._route_token_preferred_account("电影", config, 'secondary'), 'primary')
        # 双侧别名保持各 Bot 默认账号
        config2 = {"115_cid_aliases": {"双": "111222|444555"}}
        self.assertEqual(
            bot_monitor._route_token_preferred_account("双", config2, 'secondary'), 'secondary')


class SecondaryOnlyAliasFlowTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(suffix='.json', delete=True)
        self._patcher = patch.object(
            bot_monitor, '_115_OFFLINE_QUOTA_STATE_FILE', self._tmp.name)
        self._patcher.start()
        bot_monitor._115_OFFLINE_QUOTA_STATE_CACHE = None

    def tearDown(self):
        self._patcher.stop()
        bot_monitor._115_OFFLINE_QUOTA_STATE_CACHE = None
        self._tmp.close()

    def test_secondary_only_alias_starts_on_secondary(self):
        config = {
            "115_cookie": "UID=main",
            "115_secondary_cookie": "UID=sub",
            "115_target_cid": "999",
            "115_secondary_target_cid": "888",
            "115_cid_aliases": {"副号专属": "|444555"},
        }
        primary = object()
        secondary = object()
        seen = []

        async def fake_recv(client, cfg, link, **kwargs):
            seen.append((client, kwargs.get("target_cid")))
            return {"success": True, "message": "ok"}

        event = SimpleNamespace(
            text="cid=副号专属 magnet:?xt=urn:btih:seconly",
            message=SimpleNamespace(fwd_from=None, forward=None),
            sender_id=0,
            reply=AsyncMock(),
        )
        with patch.object(bot_monitor, "get_115_client",
                          return_value=(primary, "")), \
             patch.object(bot_monitor, "get_115_secondary_client",
                          return_value=(secondary, "")), \
             patch.object(bot_monitor, "_receive_115_offline_link_with_timeout",
                          side_effect=fake_recv):
            handled = _run(bot_monitor._add_115_offline_links_reply(
                event, config, ["magnet:?xt=urn:btih:seconly"]))
        self.assertTrue(handled)
        # 直接从副号起步，不碰主号；目录用副号一侧 CID
        self.assertEqual(seen, [(secondary, "444555")])


class OfflineAliasFailoverFlowTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(suffix='.json', delete=True)
        self._patcher = patch.object(
            bot_monitor, '_115_OFFLINE_QUOTA_STATE_FILE', self._tmp.name)
        self._patcher.start()
        bot_monitor._115_OFFLINE_QUOTA_STATE_CACHE = None

    def tearDown(self):
        self._patcher.stop()
        bot_monitor._115_OFFLINE_QUOTA_STATE_CACHE = None
        self._tmp.close()

    def test_failover_translates_channel_alias_to_secondary_cid(self):
        config = {
            "115_cookie": "UID=main",
            "115_secondary_cookie": "UID=sub",
            "115_target_cid": "999",
            "115_secondary_target_cid": "888",
            "115_cid_aliases": {"综艺": "111222|444555"},
            "restricted_channels": [
                {"channel_id": -1001234567890, "offline_target_cid": "综艺"},
            ],
        }
        primary = object()
        secondary = object()
        seen_targets = []
        quota_err = {"success": False, "message": "云下载配额不足"}
        ok = {"success": True, "message": "ok"}

        async def fake_recv(client, cfg, link, **kwargs):
            seen_targets.append(kwargs.get("target_cid"))
            return quota_err if client is primary else ok

        event = SimpleNamespace(
            text="magnet:?xt=urn:btih:aliasfail",
            message=_forwarded_msg(1234567890),
            sender_id=0,
            reply=AsyncMock(),
        )
        with patch.object(bot_monitor, "_pick_offline_start_client",
                          return_value=(primary, 'primary', '')), \
             patch.object(bot_monitor, "_receive_115_offline_link_with_timeout",
                          side_effect=fake_recv), \
             patch.object(bot_monitor, "get_115_secondary_client",
                          return_value=(secondary, "")):
            handled = _run(bot_monitor._add_115_offline_links_reply(
                event, config, ["magnet:?xt=urn:btih:aliasfail"]))
        self.assertTrue(handled)
        # 主号用主号 CID，failover 副号自动翻译成副号 CID
        self.assertEqual(seen_targets, ["111222", "444555"])

    def test_start_on_secondary_uses_secondary_alias_side(self):
        # 主号当日配额已尽 → 直接从副号起步，别名直接用副号一侧
        state = bot_monitor._load_115_offline_quota_state()
        state['primary'] = __import__('datetime').date.today().isoformat()
        bot_monitor._save_115_offline_quota_state(state)
        config = {
            "115_cookie": "UID=main",
            "115_secondary_cookie": "UID=sub",
            "115_target_cid": "999",
            "115_secondary_target_cid": "888",
            "115_cid_aliases": {"综艺": "111222|444555"},
        }
        secondary = object()
        seen_targets = []

        async def fake_recv(client, cfg, link, **kwargs):
            seen_targets.append(kwargs.get("target_cid"))
            return {"success": True, "message": "ok"}

        event = SimpleNamespace(
            text="cid=综艺 magnet:?xt=urn:btih:secstart",
            message=SimpleNamespace(fwd_from=None, forward=None),
            sender_id=0,
            reply=AsyncMock(),
        )
        with patch.object(bot_monitor, "get_115_client",
                          return_value=(object(), "")), \
             patch.object(bot_monitor, "get_115_secondary_client",
                          return_value=(secondary, "")), \
             patch.object(bot_monitor, "_receive_115_offline_link_with_timeout",
                          side_effect=fake_recv):
            handled = _run(bot_monitor._add_115_offline_links_reply(
                event, config, ["magnet:?xt=urn:btih:secstart"]))
        self.assertTrue(handled)
        self.assertEqual(seen_targets, ["444555"])


if __name__ == '__main__':
    unittest.main()


class HdhiveMultiOfflineTestCase(unittest.TestCase):
    """影巢解析出的多行 ed2k 文本必须逐条提交，每集一个云下载任务。"""

    BLOB = "\n".join([
        "ed2k://|file|The.Terminal.List.S02E01.2160p.mkv|7318347776|aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa|/",
        "ed2k://|file|The.Terminal.List.S02E02.2160p.mkv|7318347776|bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb|/",
        "ed2k://|file|The.Terminal.List.S02E03.2160p.mkv|7318347776|cccccccccccccccccccccccccccccccc|/",
    ])

    def _run_hdhive(self, blob, recv_side_effect, **kwargs):
        with patch.object(bot_monitor, "_pick_offline_start_client",
                          return_value=(None, 'primary', '')), \
             patch.object(bot_monitor, "_receive_115_offline_link_with_timeout",
                          side_effect=recv_side_effect) as mock_recv:
            result = _run(bot_monitor._receive_hdhive_resolved_link(
                None, {}, blob, **kwargs))
        return result, mock_recv

    def test_multi_link_blob_added_one_by_one(self):
        async def fake_recv(client, config, link, **kwargs):
            return {"success": True, "message": "ok"}

        result, mock_recv = self._run_hdhive(self.BLOB, fake_recv, target_cid='123456')
        self.assertTrue(result["success"])
        self.assertEqual(mock_recv.call_count, 3)
        for call in mock_recv.call_args_list:
            one_link = call.args[2]
            self.assertTrue(one_link.startswith("ed2k://"))
            self.assertNotIn("\n", one_link)
        self.assertEqual(result["offline_multi"]["added"], 3)
        self.assertEqual(result["offline_multi"]["total"], 3)
        self.assertEqual(result["offline_account"], "primary")

    def test_partial_failure_reported(self):
        async def fake_recv(client, config, link, **kwargs):
            if "S02E02" in link:
                return {"success": False, "message": "链接失效"}
            return {"success": True, "message": "ok"}

        result, mock_recv = self._run_hdhive(self.BLOB, fake_recv, target_cid='123456')
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "OFFLINE_MULTI_PARTIAL")
        self.assertEqual(result["offline_multi"]["added"], 2)
        self.assertEqual(result["offline_multi"]["failed"], 1)
        self.assertIn("失败 1 条", result["message"])

    def test_all_failed_is_hard_failure(self):
        async def fake_recv(client, config, link, **kwargs):
            return {"success": False, "message": "链接失效"}

        result, _ = self._run_hdhive(self.BLOB, fake_recv, target_cid='123456')
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "OFFLINE_ADD_FAILED")
        self.assertEqual(result["offline_multi"]["failed"], 3)

    def test_single_link_path_unchanged(self):
        async def fake_recv(client, config, link, **kwargs):
            return {"success": True, "message": "ok"}

        single = "ed2k://|file|The.Terminal.List.S02E01.2160p.mkv|7318347776|aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa|/"
        result, mock_recv = self._run_hdhive(single, fake_recv, target_cid='123456')
        self.assertTrue(result["success"])
        self.assertEqual(mock_recv.call_count, 1)
        self.assertNotIn("offline_multi", result)
        self.assertEqual(result["offline_account"], "primary")

    def test_duplicate_links_counted(self):
        async def fake_recv(client, config, link, **kwargs):
            if "S02E02" in link:
                return {"success": False, "message": "任务已存在", "error_code": "10008"}
            return {"success": True, "message": "ok"}

        result, _ = self._run_hdhive(self.BLOB, fake_recv, target_cid='123456')
        self.assertTrue(result["success"])
        self.assertEqual(result["offline_multi"]["added"], 2)
        self.assertEqual(result["offline_multi"]["duplicated"], 1)


class HdhiveMultiFeedbackTestCase(unittest.TestCase):
    BLOB = "ed2k://|file|A.S01E01.mkv|100|aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa|/\ned2k://|file|A.S01E02.mkv|100|bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb|/"

    def test_feedback_shows_count_and_secondary_account(self):
        result = {
            "success": True,
            "offline_account": "secondary",
            "offline_multi": {"total": 2, "added": 2, "duplicated": 0,
                              "failed": 0, "failover_count": 0, "failures": []},
        }
        text = bot_monitor._format_hdhive_transfer_result_feedback(result, self.BLOB, 'ed2k')
        self.assertIn("已添加：2 条（副账号）", text)

    def test_feedback_partial_failure(self):
        result = {
            "success": False,
            "offline_account": "primary",
            "offline_multi": {"total": 3, "added": 2, "duplicated": 0, "failed": 1,
                              "failover_count": 1,
                              "failures": [("A.S01E03.mkv", "链接失效")]},
        }
        text = bot_monitor._format_hdhive_transfer_result_feedback(result, self.BLOB, 'ed2k')
        self.assertIn("部分完成", text)
        self.assertIn("新增 2 条", text)
        self.assertIn("失败 1 条", text)
        self.assertIn("已自动切换账号", text)
        self.assertIn("A.S01E03.mkv", text)

    def test_feedback_single_success_shows_account(self):
        result = {"success": True, "offline_account": "secondary"}
        text = bot_monitor._format_hdhive_transfer_result_feedback(result, self.BLOB, 'ed2k')
        self.assertIn("已添加（副账号）", text)
