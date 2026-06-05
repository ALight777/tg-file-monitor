import asyncio
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch


def _install_telegram_monitor_import_stubs():
    try:
        import telethon  # noqa: F401
    except ModuleNotFoundError:
        telethon = types.ModuleType("telethon")
        telethon.sync = types.ModuleType("telethon.sync")
        telethon.sync.TelegramClient = object
        telethon.events = types.ModuleType("telethon.events")
        telethon.events.NewMessage = lambda *args, **kwargs: None
        telethon.errors = types.ModuleType("telethon.errors")

        class FloodWaitError(Exception):
            def __init__(self, seconds=0):
                super().__init__(f"Flood wait: {seconds}")
                self.seconds = seconds

        telethon.errors.FloodWaitError = FloodWaitError
        telethon.tl = types.ModuleType("telethon.tl")
        telethon.tl.types = types.ModuleType("telethon.tl.types")

        class MessageMediaPhoto:
            pass

        class MessageMediaDocument:
            pass

        class MessageMediaWebPage:
            pass

        telethon.tl.types.MessageMediaPhoto = MessageMediaPhoto
        telethon.tl.types.MessageMediaDocument = MessageMediaDocument
        telethon.tl.types.MessageMediaWebPage = MessageMediaWebPage
        sys.modules["telethon"] = telethon
        sys.modules["telethon.sync"] = telethon.sync
        sys.modules["telethon.events"] = telethon.events
        sys.modules["telethon.errors"] = telethon.errors
        sys.modules["telethon.tl"] = telethon.tl
        sys.modules["telethon.tl.types"] = telethon.tl.types

    try:
        import dotenv  # noqa: F401
    except ModuleNotFoundError:
        dotenv = types.ModuleType("dotenv")
        dotenv.load_dotenv = lambda *args, **kwargs: False
        sys.modules["dotenv"] = dotenv


_install_telegram_monitor_import_stubs()

import telegram_monitor


class _FakeClient:
    def __init__(self, *, connected=False, authorized=True, run_error=None):
        self.connected = connected
        self.authorized = authorized
        self.run_error = run_error
        self.connect_calls = 0
        self.disconnect_calls = 0
        self.run_calls = 0

    def is_connected(self):
        return self.connected

    async def connect(self):
        self.connect_calls += 1
        self.connected = True

    async def is_user_authorized(self):
        return self.authorized

    async def disconnect(self):
        self.disconnect_calls += 1
        self.connected = False

    async def run_until_disconnected(self):
        self.run_calls += 1
        if self.run_error is not None:
            self.connected = False
            raise self.run_error


class _DummySqliteConn:
    def execute(self, *_args, **_kwargs):
        return None

    def commit(self):
        return None

    def close(self):
        return None


class TelegramMonitorReconnectTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.original_client = telegram_monitor.client
        self.original_config = telegram_monitor.current_config
        self.original_lock = telegram_monitor._CLIENT_CONNECT_LOCK

    def tearDown(self):
        telegram_monitor.client = self.original_client
        telegram_monitor.current_config = self.original_config
        telegram_monitor._CLIENT_CONNECT_LOCK = self.original_lock

    async def test_ensure_client_connected_reuses_existing_disconnected_client(self):
        fake_client = _FakeClient(connected=False, authorized=True)
        telegram_monitor.client = fake_client
        telegram_monitor.current_config = {
            "telegram": {"session_name": "telegram_monitor"},
            "proxy": {},
        }
        telegram_monitor._CLIENT_CONNECT_LOCK = None

        with patch.dict(
            "os.environ",
            {"TELEGRAM_API_ID": "12345", "TELEGRAM_API_HASH": "hash-value"},
            clear=False,
        ), patch.object(
            telegram_monitor,
            "TelegramClient",
            side_effect=AssertionError("should reuse existing client"),
        ):
            ok = await telegram_monitor.ensure_client_connected()

        self.assertTrue(ok)
        self.assertIs(telegram_monitor.client, fake_client)
        self.assertEqual(fake_client.connect_calls, 1)
        self.assertEqual(fake_client.disconnect_calls, 0)

    async def test_keep_client_connected_handles_run_until_disconnected_error_and_retries(self):
        fake_client = _FakeClient(
            connected=True,
            authorized=True,
            run_error=RuntimeError("socket closed"),
        )
        telegram_monitor.client = fake_client

        async def fake_sleep(_seconds):
            raise asyncio.CancelledError()

        with patch.object(
            telegram_monitor,
            "ensure_client_connected",
            AsyncMock(return_value=True),
        ), patch.object(
            telegram_monitor,
            "_register_event_handlers",
            lambda: None,
        ), patch.object(
            telegram_monitor.asyncio,
            "sleep",
            fake_sleep,
        ), patch.object(
            telegram_monitor.traceback,
            "print_exc",
            lambda: None,
        ):
            with self.assertRaises(asyncio.CancelledError):
                await telegram_monitor.keep_client_connected()

        self.assertEqual(fake_client.run_calls, 1)

    async def test_ensure_client_connected_creates_client_with_controlled_reconnect_policy(self):
        telegram_monitor.client = None
        telegram_monitor.current_config = {
            "telegram": {"session_name": "telegram_monitor"},
            "proxy": {},
        }
        telegram_monitor._CLIENT_CONNECT_LOCK = None
        captured_kwargs = {}

        def fake_client_factory(**kwargs):
            captured_kwargs.update(kwargs)
            return _FakeClient(connected=False, authorized=True)

        with patch.dict(
            "os.environ",
            {"TELEGRAM_API_ID": "12345", "TELEGRAM_API_HASH": "hash-value"},
            clear=False,
        ), patch.object(
            telegram_monitor,
            "TelegramClient",
            side_effect=fake_client_factory,
        ), patch.object(
            telegram_monitor.sqlite3,
            "connect",
            return_value=_DummySqliteConn(),
        ):
            ok = await telegram_monitor.ensure_client_connected()

        self.assertTrue(ok)
        self.assertIn("auto_reconnect", captured_kwargs)
        self.assertFalse(captured_kwargs["auto_reconnect"])
        self.assertEqual(captured_kwargs.get("connection_retries"), 1)
        self.assertEqual(captured_kwargs.get("retry_delay"), 1)

    def test_compute_reconnect_backoff_seconds_uses_exponential_growth_with_cap(self):
        self.assertEqual(
            telegram_monitor._compute_reconnect_backoff_seconds(1, base_delay=5, max_delay=300),
            5,
        )
        self.assertEqual(
            telegram_monitor._compute_reconnect_backoff_seconds(2, base_delay=5, max_delay=300),
            10,
        )
        self.assertEqual(
            telegram_monitor._compute_reconnect_backoff_seconds(3, base_delay=5, max_delay=300),
            20,
        )
        self.assertEqual(
            telegram_monitor._compute_reconnect_backoff_seconds(10, base_delay=5, max_delay=300),
            300,
        )

    def test_transient_disconnect_error_marker_detection(self):
        err = RuntimeError("Server closed the connection: 0 bytes read on a total of 8 expected bytes")
        self.assertTrue(telegram_monitor._is_likely_transient_disconnect_error(err))
        self.assertFalse(telegram_monitor._is_likely_transient_disconnect_error(RuntimeError("invalid phone code")))

    def test_log_message_prints_without_raising(self):
        with patch("builtins.print") as print_mock:
            telegram_monitor.log_message("启动日志探针")

        print_mock.assert_called_once()
        self.assertIn("启动日志探针", print_mock.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
