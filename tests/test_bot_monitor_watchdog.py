"""Tests for the bot monitor watchdog credential guard."""
import importlib
import os
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class BotCredentialsConfiguredTest(unittest.TestCase):
    def setUp(self):
        # app.app pulls in heavy deps; stubbing is unnecessary since the real
        # module imports fine in the test venv (other tests already do this).
        self.app = importlib.import_module("app.app")

    def _cfg(self, telegram=None, bot=None):
        return {"telegram": telegram or {}, "bot": bot or {}}

    def test_missing_everything_returns_false(self):
        with mock.patch.object(self.app, "load_config", return_value=self._cfg()), \
             mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(self.app._bot_credentials_configured())

    def test_missing_token_returns_false(self):
        cfg = self._cfg(telegram={"api_id": 123, "api_hash": "abc"})
        with mock.patch.object(self.app, "load_config", return_value=cfg), \
             mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(self.app._bot_credentials_configured())

    def test_blank_token_returns_false(self):
        cfg = self._cfg(telegram={"api_id": 123, "api_hash": "abc"}, bot={"token": "   "})
        with mock.patch.object(self.app, "load_config", return_value=cfg), \
             mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(self.app._bot_credentials_configured())

    def test_full_config_returns_true(self):
        cfg = self._cfg(telegram={"api_id": 123, "api_hash": "abc"}, bot={"token": "tok"})
        with mock.patch.object(self.app, "load_config", return_value=cfg), \
             mock.patch.dict(os.environ, {}, clear=True):
            self.assertTrue(self.app._bot_credentials_configured())

    def test_env_fallback_returns_true(self):
        env = {"TELEGRAM_API_ID": "123", "TELEGRAM_API_HASH": "abc", "TELEGRAM_BOT_TOKEN": "tok"}
        with mock.patch.object(self.app, "load_config", return_value=self._cfg()), \
             mock.patch.dict(os.environ, env, clear=True):
            self.assertTrue(self.app._bot_credentials_configured())

    def test_config_read_failure_returns_true(self):
        with mock.patch.object(self.app, "load_config", side_effect=RuntimeError("boom")):
            self.assertTrue(self.app._bot_credentials_configured())


if __name__ == "__main__":
    unittest.main()
