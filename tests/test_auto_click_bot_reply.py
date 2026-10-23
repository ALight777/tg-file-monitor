# -*- coding: utf-8 -*-
"""按钮自动点击 + 机器人回链转发（受限频道按钮交互机制）。"""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import telegram_monitor as tm


class _FakeButton:
    def __init__(self, text):
        self.text = text


class _FakeMsg:
    def __init__(self, msg_id=1, buttons=None, message="", sender_id=None, sender=None):
        self.id = msg_id
        self.buttons = buttons
        self.message = message
        self.sender_id = sender_id
        self.sender = sender
        self.clicked = []

    async def click(self, i=None, j=None):
        self.clicked.append((i, j))


class AutoClickButtonsTest(unittest.TestCase):
    def setUp(self):
        tm._AUTO_CLICK_DONE.clear()

    def test_clicks_matching_button(self):
        msg = _FakeMsg(buttons=[[_FakeButton("广告")], [_FakeButton("获取资源链接")]])
        hit = asyncio.run(tm._auto_click_message_buttons(msg, ["获取资源"], -1001))
        self.assertTrue(hit)
        self.assertEqual(msg.clicked, [(1, 0)])

    def test_no_match_no_click(self):
        msg = _FakeMsg(buttons=[[_FakeButton("广告")]])
        hit = asyncio.run(tm._auto_click_message_buttons(msg, ["获取资源"], -1001))
        self.assertFalse(hit)
        self.assertEqual(msg.clicked, [])

    def test_dedupes_same_message(self):
        msg = _FakeMsg(msg_id=9, buttons=[[_FakeButton("获取资源链接")]])
        asyncio.run(tm._auto_click_message_buttons(msg, ["获取资源"], -1001))
        hit = asyncio.run(tm._auto_click_message_buttons(msg, ["获取资源"], -1001))
        self.assertFalse(hit)
        self.assertEqual(len(msg.clicked), 1)

    def test_delayed_click_within_range(self):
        msg = _FakeMsg(buttons=[[_FakeButton("获取资源链接")]])
        slept = []

        async def _fake_sleep(seconds):
            slept.append(seconds)

        with patch.object(tm.asyncio, "sleep", side_effect=_fake_sleep), \
             patch.object(tm, "_auto_click_pending_add"), \
             patch.object(tm, "_auto_click_pending_remove"):
            asyncio.run(tm._delayed_auto_click(msg, ["获取资源"], -1001, 2, 8))
        self.assertEqual(msg.clicked, [(0, 0)])
        self.assertEqual(len(slept), 1)
        self.assertGreaterEqual(slept[0], 2)
        self.assertLessEqual(slept[0], 8)

    def test_delayed_click_swaps_inverted_range(self):
        msg = _FakeMsg(buttons=[[_FakeButton("获取资源链接")]])
        slept = []

        async def _fake_sleep(seconds):
            slept.append(seconds)

        with patch.object(tm.asyncio, "sleep", side_effect=_fake_sleep), \
             patch.object(tm, "_auto_click_pending_add"), \
             patch.object(tm, "_auto_click_pending_remove"):
            asyncio.run(tm._delayed_auto_click(msg, ["获取资源"], -1001, 10, 3))
        self.assertEqual(slept, [10.0])


class AutoClickQuietHoursTest(unittest.TestCase):
    def _now_at(self, hour, minute=0):
        return tm.time.struct_time((2026, 10, 23, hour, minute, 0, 4, 296, -1))

    def test_outside_quiet_hours_no_defer(self):
        entry = {"auto_click_quiet_start": "01:00", "auto_click_quiet_end": "08:00"}
        with patch.object(tm.time, "localtime", return_value=self._now_at(21, 30)):
            self.assertEqual(tm._auto_click_quiet_defer_seconds(entry), 0.0)

    def test_overnight_quiet_defers_to_morning(self):
        entry = {"auto_click_quiet_start": "01:00", "auto_click_quiet_end": "08:00"}
        with patch.object(tm.time, "localtime", return_value=self._now_at(3, 0)):
            defer = tm._auto_click_quiet_defer_seconds(entry)
        # 03:00 → 08:00 = 5h，加 1~30 分钟磨蹭
        self.assertGreaterEqual(defer, 5 * 3600 + 60)
        self.assertLessEqual(defer, 5 * 3600 + 1800)

    def test_late_night_wraps_to_next_morning(self):
        entry = {"auto_click_quiet_start": "23:00", "auto_click_quiet_end": "07:30"}
        with patch.object(tm.time, "localtime", return_value=self._now_at(23, 30)):
            defer = tm._auto_click_quiet_defer_seconds(entry)
        # 23:30 → 次日 07:30 = 8h
        self.assertGreaterEqual(defer, 8 * 3600 + 60)
        self.assertLessEqual(defer, 8 * 3600 + 1800)

    def test_invalid_or_unset_config_disabled(self):
        self.assertEqual(tm._auto_click_quiet_defer_seconds({}), 0.0)
        self.assertEqual(tm._auto_click_quiet_defer_seconds(
            {"auto_click_quiet_start": "x", "auto_click_quiet_end": "08:00"}), 0.0)
        self.assertEqual(tm._auto_click_quiet_defer_seconds(
            {"auto_click_quiet_start": "08:00", "auto_click_quiet_end": "08:00"}), 0.0)

    def test_pick_delay_uses_quiet_defer(self):
        entry = {
            "auto_click_quiet_start": "01:00", "auto_click_quiet_end": "08:00",
            "auto_click_delay_min": 5, "auto_click_delay_max": 30,
        }
        with patch.object(tm.time, "localtime", return_value=self._now_at(2, 0)):
            delay = tm._auto_click_pick_delay(entry)
        self.assertGreater(delay, 3600)  # 远大于普通区间上限 30s


class AutoClickSpreadDayTest(unittest.TestCase):
    def _now_at(self, hour, minute=0):
        return tm.time.struct_time((2026, 10, 23, hour, minute, 0, 4, 296, -1))

    def test_spread_within_today_without_quiet(self):
        entry = {"auto_click_spread_day": True}
        with patch.object(tm.time, "localtime", return_value=self._now_at(10, 0)):
            for _ in range(20):
                delay = tm._auto_click_spread_day_delay(entry)
                # 10:00 → 午夜 = 14h 内
                self.assertGreaterEqual(delay, 0)
                self.assertLessEqual(delay, 14 * 3600 + 300)

    def test_spread_stops_at_quiet_start(self):
        entry = {
            "auto_click_spread_day": True,
            "auto_click_quiet_start": "01:00", "auto_click_quiet_end": "08:00",
        }
        with patch.object(tm.time, "localtime", return_value=self._now_at(20, 0)):
            for _ in range(20):
                delay = tm._auto_click_spread_day_delay(entry)
                # 20:00 → 01:00 = 5h 内（+5 分钟 base 余量）
                self.assertLessEqual(delay, 5 * 3600 + 300)

    def test_spread_during_quiet_defers_and_spreads_next_day(self):
        entry = {
            "auto_click_spread_day": True,
            "auto_click_quiet_start": "01:00", "auto_click_quiet_end": "08:00",
        }
        with patch.object(tm.time, "localtime", return_value=self._now_at(3, 0)):
            for _ in range(20):
                delay = tm._auto_click_spread_day_delay(entry)
                # 至少睡到 08:00（5h+1min 磨蹭），最晚撒到次日 01:00
                self.assertGreaterEqual(delay, 5 * 3600 + 60)
                self.assertLessEqual(delay, 22 * 3600 + 1800)

    def test_pick_delay_spread_overrides_range(self):
        entry = {
            "auto_click_spread_day": True,
            "auto_click_delay_min": 5, "auto_click_delay_max": 10,
        }
        with patch.object(tm.time, "localtime", return_value=self._now_at(8, 0)):
            delays = [tm._auto_click_pick_delay(entry) for _ in range(50)]
        # 撒全天应出现远超 10s 上限的延迟
        self.assertGreater(max(delays), 3600)


class AutoClickPendingPersistenceTest(unittest.TestCase):
    def test_add_remove_roundtrip(self):
        writes = []
        state = {"items": []}

        def _load():
            return [dict(i) for i in state["items"]]

        def _save(items):
            state["items"] = [dict(i) for i in items]
            writes.append(len(items))

        with patch.object(tm, "_load_auto_click_pending", side_effect=_load), \
             patch.object(tm, "_save_auto_click_pending", side_effect=_save):
            tm._auto_click_pending_add(-1001, 5, ["获取资源链接"], 123.0)
            tm._auto_click_pending_add(-1001, 6, ["获取资源链接"], 124.0)
            tm._auto_click_pending_add(-1001, 5, ["获取资源链接"], 200.0)  # 覆盖同 key
            self.assertEqual(len(state["items"]), 2)
            keyed = {(i["channel_id"], i["msg_id"]): i for i in state["items"]}
            self.assertEqual(keyed[(-1001, 5)]["planned_at"], 200.0)
            tm._auto_click_pending_remove(-1001, 5)
            self.assertEqual(len(state["items"]), 1)
            tm._auto_click_pending_remove(-1001, 999)  # 不存在不影响
            self.assertEqual(len(state["items"]), 1)

    def test_resume_schedules_remaining_delay(self):
        tm._AUTO_CLICK_DONE.clear()
        msg = _FakeMsg(msg_id=7, buttons=[[_FakeButton("获取资源链接")]])
        pending = [{
            "channel_id": -1001,
            "msg_id": 7,
            "button_texts": ["获取资源链接"],
            "planned_at": tm.time.time() - 60,  # 已过期 → 1~5s 内补点
        }]
        fake_client = SimpleNamespace(get_messages=AsyncMock(return_value=msg))
        slept = []

        async def _fake_sleep(seconds):
            slept.append(seconds)

        async def _run():
            with patch.object(tm, "_load_auto_click_pending", return_value=pending), \
                 patch.object(tm, "client", fake_client), \
                 patch.object(tm.asyncio, "sleep", side_effect=_fake_sleep), \
                 patch.object(tm, "_auto_click_pending_add"), \
                 patch.object(tm, "_auto_click_pending_remove"):
                await tm._resume_pending_auto_clicks()
                tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
                if tasks:
                    await asyncio.gather(*tasks)

        asyncio.run(_run())
        self.assertEqual(msg.clicked, [(0, 0)])
        self.assertEqual(len(slept), 1)
        self.assertGreaterEqual(slept[0], 1.0)
        self.assertLessEqual(slept[0], 5.0)


class AutoClickBotReplyTest(unittest.TestCase):
    def setUp(self):
        tm._AUTO_CLICK_DONE.clear()
        self.config = {
            "restricted_channels": [
                {
                    "channel_id": -1003676180817,
                    "auto_click_bot": "jasna_bot",
                    "offline_target_cid": "无码破解",
                    "target_user_ids": ["@vertex_y1nfox_bot"],
                    "enabled": True,
                }
            ]
        }

    def _run(self, msg, event_private=True):
        event = SimpleNamespace(is_private=event_private, message=msg)
        fake_client = SimpleNamespace(
            get_entity=AsyncMock(side_effect=lambda x: x),
            send_message=AsyncMock(),
        )
        with patch.object(tm, "current_config", self.config), \
             patch.object(tm, "client", fake_client):
            handled = asyncio.run(tm._handle_auto_click_bot_reply(event, msg))
        return handled, fake_client

    def test_relays_link_with_cid_marker(self):
        sender = SimpleNamespace(username="jasna_bot")
        msg = _FakeMsg(message="ed2k://|file|IPZZ-090.mp4|123|/", sender_id=555, sender=sender)
        handled, fake_client = self._run(msg)
        self.assertTrue(handled)
        fake_client.send_message.assert_awaited_once()
        args = fake_client.send_message.await_args.args
        self.assertEqual(args[0], "@vertex_y1nfox_bot")
        self.assertIn("ed2k://", args[1])
        self.assertTrue(args[1].rstrip().endswith("cid=无码破解"))

    def test_ignores_message_without_link(self):
        sender = SimpleNamespace(username="jasna_bot")
        msg = _FakeMsg(message="欢迎关注", sender_id=555, sender=sender)
        handled, fake_client = self._run(msg)
        self.assertTrue(handled)
        fake_client.send_message.assert_not_awaited()

    def test_ignores_other_senders(self):
        sender = SimpleNamespace(username="someone_else")
        msg = _FakeMsg(message="ed2k://|file|a.mp4|1|/", sender_id=556, sender=sender)
        handled, fake_client = self._run(msg)
        self.assertFalse(handled)
        fake_client.send_message.assert_not_awaited()

    def test_matches_numeric_bot_id(self):
        self.config["restricted_channels"][0]["auto_click_bot"] = "777000"
        msg = _FakeMsg(message="magnet:?xt=urn:btih:abc", sender_id=777000, sender=None)
        handled, fake_client = self._run(msg)
        self.assertTrue(handled)
        fake_client.send_message.assert_awaited_once()

    def test_ignores_non_private(self):
        sender = SimpleNamespace(username="jasna_bot")
        msg = _FakeMsg(message="ed2k://|file|a.mp4|1|/", sender_id=555, sender=sender)
        handled, fake_client = self._run(msg, event_private=False)
        self.assertFalse(handled)


if __name__ == "__main__":
    unittest.main()
