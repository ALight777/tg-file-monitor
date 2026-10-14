"""低速死种自动换种看门狗。

主人反馈：补缺抓到没人做种的死种下不动，要求低于阈值自动删种、换做种更多的
候选。看门狗只处理 _track_moviepilot_gap_download 记录的补缺下载：
速度持续低于 moviepilot_min_speed_kbps 满 moviepilot_stall_grace_minutes
后删除当前任务并带排除清单重搜，最多换 moviepilot_max_swaps 次。
"""
import time
import unittest
from unittest.mock import Mock, patch

from app.app import (
    _moviepilot_parse_speed_kbps,
    _moviepilot_search_and_download_missing_episodes,
    _moviepilot_stall_watchdog,
    _track_moviepilot_gap_download,
    _normalize_emby_gap_fill_config,
)


def make_cfg(**gap_overrides):
    gap = {
        "moviepilot_min_speed_kbps": 100,
        "moviepilot_stall_grace_minutes": 30,
        "moviepilot_max_swaps": 2,
    }
    gap.update(gap_overrides)
    return {
        "emby_gap_fill": gap,
        "moviepilot_sync": {
            "enabled": True,
            "base_url": "http://moviepilot:3000",
            "api_token": "mp-token",
        },
    }


def list_response(items):
    response = Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = {"success": True, "data": items}
    return response


def download_item(title, dlspeed="0.0B", progress=10.0, hash_value="hash-1"):
    return {"title": title, "dlspeed": dlspeed, "progress": progress, "hash": hash_value}


def tracked_entry(**overrides):
    entry = {
        "series_id": "sid-1",
        "title": "英雄",
        "season": 4,
        "year": "2006",
        "missing_episode_numbers": [2],
        "tmdb_id": "",
        "original_title": "Heroes",
        "torrent_title": "Heroes.S04E02.dead",
        "enclosure": "https://site/dead.torrent",
        "excluded": [],
        "added_at": time.time() - 3600,
        "below_since": None,
        "swap_count": 0,
    }
    entry.update(overrides)
    return entry


def run_watchdog(cfg, entry, active_items, swap_result=None):
    state = {"requested": {}, "last_run": {}, "downloads": {"sid-1:4": entry}}
    saved_states = []
    swap_result = swap_result or {
        "ok": True,
        "downloaded": 1,
        "message": "ok",
        "picked": [{"title": "Heroes.S04E02.alive", "enclosure": "https://site/alive.torrent", "seeders": 30}],
    }
    with patch("app.app._load_emby_gap_fill_state_data", return_value=state), \
         patch("app.app._save_emby_gap_fill_state_data", side_effect=lambda s: saved_states.append(dict(s))), \
         patch("app.app._append_emby_gap_fill_log"), \
         patch("app.app.requests.get", return_value=list_response(active_items)), \
         patch("app.app.requests.delete", return_value=Mock(status_code=200)) as delete_mock, \
         patch("app.app._moviepilot_search_and_download_missing_episodes", return_value=swap_result) as search_mock:
        _moviepilot_stall_watchdog(cfg)
    return state, saved_states, delete_mock, search_mock


class SpeedParserTestCase(unittest.TestCase):
    def test_common_formats(self):
        self.assertAlmostEqual(_moviepilot_parse_speed_kbps("1.15M"), 1.15 * 1024)
        self.assertAlmostEqual(_moviepilot_parse_speed_kbps("0.0B"), 0.0)
        self.assertAlmostEqual(_moviepilot_parse_speed_kbps("500K"), 500.0)
        self.assertAlmostEqual(_moviepilot_parse_speed_kbps("2G"), 2 * 1024 * 1024)

    def test_invalid_returns_negative(self):
        self.assertLess(_moviepilot_parse_speed_kbps(""), 0)
        self.assertLess(_moviepilot_parse_speed_kbps("abc"), 0)
        self.assertLess(_moviepilot_parse_speed_kbps(None), 0)


class TrackingHelperTestCase(unittest.TestCase):
    def test_records_picked_download(self):
        state = {"requested": {}, "last_run": {}}
        saved = []
        with patch("app.app._load_emby_gap_fill_state_data", return_value=state), \
             patch("app.app._save_emby_gap_fill_state_data", side_effect=lambda s: saved.append(dict(s))):
            _track_moviepilot_gap_download(
                "sid-1", 4, title="英雄", year="2006",
                missing_episode_numbers=[2], tmdb_id="", original_title="Heroes",
                picked=[{"title": "Heroes.S04E02.alive", "enclosure": "u", "seeders": 9}],
            )
        downloads = saved[-1]["downloads"]
        key = next(iter(downloads))
        self.assertEqual(downloads[key]["torrent_title"], "Heroes.S04E02.alive")
        self.assertEqual(downloads[key]["swap_count"], 0)

    def test_empty_picked_is_noop(self):
        with patch("app.app._load_emby_gap_fill_state_data") as load_mock, \
             patch("app.app._save_emby_gap_fill_state_data") as save_mock:
            _track_moviepilot_gap_download(
                "sid-1", 4, title="英雄", year="2006",
                missing_episode_numbers=[2], tmdb_id="", original_title="Heroes",
                picked=[],
            )
        load_mock.assert_not_called()
        save_mock.assert_not_called()


class StallWatchdogTestCase(unittest.TestCase):
    def test_first_slow_check_only_marks_below_since(self):
        cfg = make_cfg()
        entry = tracked_entry()
        state, saved, delete_mock, search_mock = run_watchdog(
            cfg, entry, [download_item("Heroes.S04E02.dead", dlspeed="10K")],
        )
        self.assertTrue(entry.get("below_since"))
        delete_mock.assert_not_called()
        search_mock.assert_not_called()

    def test_fast_download_clears_below_since(self):
        cfg = make_cfg()
        entry = tracked_entry(below_since=time.time() - 100)
        run_watchdog(cfg, entry, [download_item("Heroes.S04E02.dead", dlspeed="5M")])
        self.assertIsNone(entry.get("below_since"))

    def test_swap_after_grace_period(self):
        cfg = make_cfg()
        entry = tracked_entry(below_since=time.time() - 31 * 60)
        state, saved, delete_mock, search_mock = run_watchdog(
            cfg, entry, [download_item("Heroes.S04E02.dead", dlspeed="0.0B", hash_value="dead-hash")],
        )
        # 删了旧任务
        self.assertEqual(delete_mock.call_count, 1)
        self.assertIn("dead-hash", delete_mock.call_args.args[0])
        # 重搜时带上了旧种排除清单
        excluded = search_mock.call_args.kwargs.get("exclude_torrents") or []
        self.assertIn("Heroes.S04E02.dead", excluded)
        # 跟踪条目已指向新种
        self.assertEqual(entry["torrent_title"], "Heroes.S04E02.alive")
        self.assertEqual(entry["swap_count"], 1)
        self.assertIsNone(entry["below_since"])
        self.assertTrue(saved)

    def test_gives_up_after_max_swaps(self):
        cfg = make_cfg(moviepilot_max_swaps=1)
        entry = tracked_entry(below_since=time.time() - 31 * 60, swap_count=1)
        state, saved, delete_mock, search_mock = run_watchdog(
            cfg, entry, [download_item("Heroes.S04E02.dead", dlspeed="0.0B")],
        )
        delete_mock.assert_not_called()
        search_mock.assert_not_called()
        self.assertNotIn("sid-1:4", state["downloads"])

    def test_drops_tracking_when_task_gone(self):
        cfg = make_cfg()
        entry = tracked_entry()
        state, _, _, search_mock = run_watchdog(cfg, entry, [])
        self.assertNotIn("sid-1:4", state["downloads"])
        search_mock.assert_not_called()

    def test_mp_renamed_task_still_matched(self):
        """MP 把任务名加「[英雄  第四季].」前缀，归一化匹配后不得误判失踪而弹掉。"""
        cfg = make_cfg()
        entry = tracked_entry(
            torrent_title="Heroes 2009 S04 Complete 1080p NF WEB-DL H264 DDP5.1-UBWEB",
        )
        renamed = "[英雄  第四季].Heroes.2009.S04.Complete.1080p.NF.WEB-DL.H264.DDP5.1-UBWEB"
        state, _, _, search_mock = run_watchdog(
            cfg, entry, [download_item(renamed, dlspeed="0.0B")],
        )
        self.assertIn("sid-1:4", state["downloads"], '改名任务必须仍能匹配，不得停止跟踪')
        self.assertTrue(entry.get("below_since"), '0 速应被标记低速起始时间')
        search_mock.assert_not_called()

    def test_mp_renamed_task_swap_after_grace(self):
        """改名任务低速满宽限后照样删种换种。"""
        cfg = make_cfg()
        entry = tracked_entry(
            torrent_title="Heroes 2009 S04 Complete 1080p NF WEB-DL H264 DDP5.1-UBWEB",
            below_since=time.time() - 31 * 60,
        )
        renamed = "[英雄  第四季].Heroes.2009.S04.Complete.1080p.NF.WEB-DL.H264.DDP5.1-UBWEB"
        state, saved, delete_mock, search_mock = run_watchdog(
            cfg, entry, [download_item(renamed, dlspeed="0.0B", hash_value="dead-hash")],
        )
        self.assertEqual(delete_mock.call_count, 1)
        self.assertIn("dead-hash", delete_mock.call_args.args[0])
        self.assertEqual(entry["swap_count"], 1)
        search_mock.assert_called_once()

    def test_drops_tracking_when_completed(self):
        cfg = make_cfg()
        entry = tracked_entry()
        state, _, _, search_mock = run_watchdog(
            cfg, entry, [download_item("Heroes.S04E02.dead", dlspeed="0.0B", progress=100.0)],
        )
        self.assertNotIn("sid-1:4", state["downloads"])
        search_mock.assert_not_called()

    def test_disabled_when_threshold_zero(self):
        cfg = make_cfg(moviepilot_min_speed_kbps=0)
        entry = tracked_entry(below_since=time.time() - 31 * 60)
        with patch("app.app._load_emby_gap_fill_state_data") as load_mock:
            _moviepilot_stall_watchdog(cfg)
        load_mock.assert_not_called()

    def test_swap_failure_drops_tracking(self):
        cfg = make_cfg()
        entry = tracked_entry(below_since=time.time() - 31 * 60)
        state, _, _, _ = run_watchdog(
            cfg, entry, [download_item("Heroes.S04E02.dead", dlspeed="0.0B")],
            swap_result={"ok": False, "downloaded": 0, "message": "没有可再选的资源"},
        )
        self.assertNotIn("sid-1:4", state["downloads"])


class ExcludeTorrentsTestCase(unittest.TestCase):
    def test_excluded_torrents_are_not_picked_again(self):
        cfg = make_cfg()

        def heroes_item(title, enclosure, seeders):
            torrent = {"title": title, "enclosure": enclosure, "seeders": seeders,
                       "size": 2 * 1024 * 1024 * 1024}
            return {"torrent_info": torrent, "meta_info": {"name": "Heroes", "year": "2006"}}

        items = [
            heroes_item("Heroes.S04E02.dead", "https://site/dead.torrent", 0),
            heroes_item("Heroes.S04E02.alive", "https://site/alive.torrent", 9),
        ]
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"success": True, "data": items}
        download_resp = Mock()
        download_resp.status_code = 200
        download_resp.raise_for_status.return_value = None
        download_resp.json.return_value = {"success": True, "data": {"download_id": "dl-1"}}
        with patch("app.app.requests.get", return_value=response), \
             patch("app.app.requests.post", return_value=download_resp) as post_mock:
            result = _moviepilot_search_and_download_missing_episodes(
                cfg, title="英雄", year="2006", season=4,
                missing_episode_numbers=[2], tmdb_id="", original_title="Heroes",
                exclude_torrents=["https://site/dead.torrent"],
            )
        self.assertTrue(result.get("ok"))
        picked_title = post_mock.call_args.kwargs["json"]["torrent_in"]["title"]
        self.assertEqual(picked_title, "Heroes.S04E02.alive")

    def test_all_excluded_returns_message(self):
        cfg = make_cfg()
        torrent = {"title": "Heroes.S04E02.dead", "enclosure": "https://site/dead.torrent",
                   "seeders": 0, "size": 1024}
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"success": True,
                                      "data": [{"torrent_info": torrent,
                                                "meta_info": {"name": "Heroes", "year": "2006"}}]}
        with patch("app.app.requests.get", return_value=response):
            result = _moviepilot_search_and_download_missing_episodes(
                cfg, title="英雄", year="2006", season=4,
                missing_episode_numbers=[2], tmdb_id="", original_title="Heroes",
                exclude_torrents=["Heroes.S04E02.dead"],
            )
        self.assertFalse(result.get("ok"))
        self.assertIn("没有可再选的资源", result.get("message") or "")


class WatchdogConfigTestCase(unittest.TestCase):
    def test_defaults(self):
        cfg = _normalize_emby_gap_fill_config({})
        self.assertEqual(cfg["moviepilot_min_speed_kbps"], 0)
        self.assertEqual(cfg["moviepilot_stall_grace_minutes"], 30)
        self.assertEqual(cfg["moviepilot_max_swaps"], 2)

    def test_values_normalized(self):
        cfg = _normalize_emby_gap_fill_config({
            "moviepilot_min_speed_kbps": "128",
            "moviepilot_stall_grace_minutes": "15",
            "moviepilot_max_swaps": "3",
        })
        self.assertEqual(cfg["moviepilot_min_speed_kbps"], 128)
        self.assertEqual(cfg["moviepilot_stall_grace_minutes"], 15)
        self.assertEqual(cfg["moviepilot_max_swaps"], 3)


if __name__ == "__main__":
    unittest.main()
