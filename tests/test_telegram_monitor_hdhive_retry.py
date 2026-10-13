"""HDHive 解析瞬时故障自动重试（telegram_monitor）。

真实背景（2026-10-13，生产）：Symedia 桥接机器失联 / 服务端 502 时，
监控转发的 HDHive 链接直接被判「未解析」，用户只能过几分钟手动重发。
现在瞬时故障会进持久化重试队列，后台协程按延迟自动重试，成功后把
真实链接发回原转发目标（含 Bot，自动接续转存）。
"""
import asyncio
import json
import os
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from test_telegram_monitor_reconnect import _install_telegram_monitor_import_stubs

_install_telegram_monitor_import_stubs()

import telegram_monitor as tm  # noqa: E402


class TransientDetectTestCase(unittest.TestCase):
    def test_502_html_page_is_transient(self):
        note = ('Symedia 桥接：解析失败（<!DOCTYPE html><html lang="zh"><head>'
                '<meta charset="utf-8"><title>Lucky Warning</title></head><body>'
                '<center><h1>502 Bad Gateway</h1></center>；已尝试: /discover/hdhive/share/resolve）')
        self.assertTrue(tm._hdhive_resolve_is_transient(note))

    def test_network_and_timeout_are_transient(self):
        for note in ("Open API 中转：网络错误（Connection refused）",
                     "Symedia 桥接：解锁失败（Read timed out）",
                     "连接被远程服务器重置", "HTTP 503"):
            self.assertTrue(tm._hdhive_resolve_is_transient(note), note)

    def test_business_failures_are_not_transient(self):
        for note in ("Open API：积分不足（余额 0）", "Open API：资源不存在（404）",
                     "Symedia 桥接：授权已失效，需要重新授权", "", None,
                     "未解析到公开直链；未配置 HDHive Open API 应用 Secret"):
            self.assertFalse(tm._hdhive_resolve_is_transient(note), note)


class ShortReasonTestCase(unittest.TestCase):
    def test_strips_html_and_collapses(self):
        reason = tm._hdhive_retry_short_reason("<h1>502 Bad Gateway</h1>\n\n 试试；")
        self.assertNotIn("<", reason)
        self.assertIn("502 Bad Gateway", reason)

    def test_truncates_long_text(self):
        reason = tm._hdhive_retry_short_reason("x" * 300, limit=90)
        self.assertLessEqual(len(reason), 90)

    def test_empty_returns_placeholder(self):
        self.assertEqual(tm._hdhive_retry_short_reason(""), "未知错误")


class RetrySettingsTestCase(unittest.TestCase):
    def test_defaults(self):
        with patch.object(tm, "_get_hdhive_runtime_config", return_value={}):
            settings = tm._get_hdhive_resolve_retry_settings()
        self.assertTrue(settings["enabled"])
        self.assertEqual(settings["delay_minutes"], 5)
        self.assertEqual(settings["max_attempts"], 5)

    def test_custom_values_and_clamping(self):
        cfg = {"hdhive_resolve_retry_enabled": False,
               "hdhive_resolve_retry_delay_minutes": 999,
               "hdhive_resolve_retry_max_attempts": "3"}
        with patch.object(tm, "_get_hdhive_runtime_config", return_value=cfg):
            settings = tm._get_hdhive_resolve_retry_settings()
        self.assertFalse(settings["enabled"])
        self.assertEqual(settings["delay_minutes"], 120)  # 上限
        self.assertEqual(settings["max_attempts"], 3)


class RetryQueueTestCase(unittest.TestCase):
    def setUp(self):
        self.queue_file = os.path.join(ROOT, "config", "hdhive_resolve_retry_queue.json")
        self._backup = None
        if os.path.exists(self.queue_file):
            with open(self.queue_file, "r", encoding="utf-8") as f:
                self._backup = f.read()
        if os.path.exists(self.queue_file):
            os.remove(self.queue_file)

    def tearDown(self):
        if os.path.exists(self.queue_file):
            os.remove(self.queue_file)
        if self._backup is not None:
            with open(self.queue_file, "w", encoding="utf-8") as f:
                f.write(self._backup)

    def test_enqueue_persists_and_dedupes_by_slug(self):
        url = "https://re0.me/resource/115/a8d72b3a4b5145fff5dd3eb62adb25"
        with patch.object(tm, "_get_hdhive_resolve_retry_settings",
                          return_value={"enabled": True, "delay_minutes": 5, "max_attempts": 5}):
            e1 = tm._enqueue_hdhive_resolve_retry(url, target_user_ids=["123"], note="502 Bad Gateway")
            e2 = tm._enqueue_hdhive_resolve_retry(url, target_user_ids=["456"], note="503")
        self.assertIsNotNone(e1)
        self.assertEqual(e2["slug"], e1["slug"])
        self.assertEqual(e2["target_user_ids"], ["123", "456"])  # 去重合并
        entries = tm._load_hdhive_resolve_retry_queue()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["attempts"], 0)
        self.assertGreater(entries[0]["next_attempt_at"], entries[0]["created_at"])

    def test_enqueue_disabled_returns_none(self):
        with patch.object(tm, "_get_hdhive_resolve_retry_settings",
                          return_value={"enabled": False, "delay_minutes": 5, "max_attempts": 5}):
            entry = tm._enqueue_hdhive_resolve_retry("https://re0.me/resource/115/abc", note="502")
        self.assertIsNone(entry)
        self.assertEqual(tm._load_hdhive_resolve_retry_queue(), [])


class ProcessRetriesTestCase(unittest.TestCase):
    def setUp(self):
        self.queue_file = tm.HDHIVE_RESOLVE_RETRY_QUEUE_FILE
        self._backup = None
        if os.path.exists(self.queue_file):
            with open(self.queue_file, "r", encoding="utf-8") as f:
                self._backup = f.read()
        if os.path.exists(self.queue_file):
            os.remove(self.queue_file)

    def tearDown(self):
        if os.path.exists(self.queue_file):
            os.remove(self.queue_file)
        if self._backup is not None:
            with open(self.queue_file, "w", encoding="utf-8") as f:
                f.write(self._backup)

    def _seed(self, **overrides):
        entry = {
            "slug": "abc",
            "hdhive_url": "https://re0.me/resource/115/abc",
            "episode_hint_text": "测试剧 S01E01",
            "target_user_ids": ["123"],
            "attempts": 0,
            "max_attempts": 3,
            "delay_minutes": 5,
            "next_attempt_at": 0,  # 立即到期
            "created_at": 0,
            "last_note": "502",
        }
        entry.update(overrides)
        tm._save_hdhive_resolve_retry_queue([entry])
        return entry

    def _run(self, resolve_result):
        send = AsyncMock()
        fake_client = types.SimpleNamespace(
            get_entity=AsyncMock(side_effect=lambda uid: f"entity-{uid}"),
            send_message=send,
        )
        with patch.object(tm, "client", fake_client), \
             patch.object(tm, "resolve_hdhive_115_url_with_note",
                          new=AsyncMock(return_value=resolve_result)):
            asyncio.run(tm._process_hdhive_resolve_retries())
        return send

    def test_success_notifies_and_dequeues(self):
        self._seed()
        send = self._run(("https://115.com/s/xyz", "Symedia 桥接：解锁成功"))
        self.assertEqual(tm._load_hdhive_resolve_retry_queue(), [])
        send.assert_awaited_once()
        text = send.await_args.args[1]
        self.assertIn("【HDHive重试】", text)
        self.assertIn("真实链接：https://115.com/s/xyz", text)
        self.assertNotIn("【HDHive解析】", text)  # 不能进 Bot 忽略名单
        self.assertNotIn("re0.me", text)  # 防 Bot 重复转存原始链接

    def test_transient_failure_reschedules(self):
        self._seed()
        send = self._run((None, "Symedia 桥接：解析失败（502 Bad Gateway）"))
        entries = tm._load_hdhive_resolve_retry_queue()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["attempts"], 1)
        self.assertGreater(entries[0]["next_attempt_at"], 1)
        send.assert_not_awaited()  # 未到放弃次数不打扰用户

    def test_max_attempts_gives_up_with_notice(self):
        self._seed(attempts=2, max_attempts=3)
        send = self._run((None, "503 Service Unavailable"))
        self.assertEqual(tm._load_hdhive_resolve_retry_queue(), [])
        send.assert_awaited_once()
        self.assertIn("已放弃", send.await_args.args[1])

    def test_non_transient_failure_drops_immediately(self):
        self._seed()
        send = self._run((None, "Open API：积分不足"))
        self.assertEqual(tm._load_hdhive_resolve_retry_queue(), [])
        send.assert_awaited_once()
        self.assertIn("非瞬时故障", send.await_args.args[1])

    def test_not_due_entry_untouched(self):
        self._seed(next_attempt_at=9_999_999_999)
        send = self._run(("https://115.com/s/xyz", "ok"))
        self.assertEqual(len(tm._load_hdhive_resolve_retry_queue()), 1)
        send.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
