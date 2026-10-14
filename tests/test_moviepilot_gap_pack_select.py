"""整季包拆包（只下缺集文件）测试。

链路：补缺提交整季包成功 → 后台线程从 MP 下载器设置取 qBittorrent 连接 →
登录 qb → 轮询等任务出现 → filePrio=0 关闭非缺集视频文件。
"""
import unittest
from unittest.mock import Mock, patch

import app.app as app_module
from app.app import (
    _moviepilot_maybe_start_pack_file_selection,
    _moviepilot_pack_file_episode,
    _moviepilot_pack_file_selection_worker,
    _moviepilot_pack_names_match,
    _moviepilot_qb_downloader_config,
)


DOWNLOADERS_PAYLOAD = {
    "success": True,
    "data": {
        "value": [
            {
                "name": "qb订阅专用下载器",
                "type": "qbittorrent",
                "default": False,
                "enabled": True,
                "config": {"username": "u1", "password": "p1", "host": "https://ncqb.example"},
            },
            {
                "name": "PT订阅-本地",
                "type": "qbittorrent",
                "default": True,
                "enabled": True,
                "config": {"username": "admin", "password": "pw", "host": "https://qb.example"},
            },
        ]
    },
}


def _resp(payload, status=200, text=""):
    resp = Mock()
    resp.status_code = status
    resp.text = text
    resp.raise_for_status.return_value = None
    resp.json.return_value = payload
    return resp


class EpisodeParseTestCase(unittest.TestCase):
    def test_parse_common_patterns(self):
        self.assertEqual(_moviepilot_pack_file_episode("Heroes.S04E02.1080p.mkv"), (4, 2))
        self.assertEqual(
            _moviepilot_pack_file_episode("Heroes.S04/Heroes.S04E12.1080p.NF.WEB-DL.mkv"),
            (4, 12),
        )
        self.assertEqual(_moviepilot_pack_file_episode("show.s01e03.mkv"), (1, 3))

    def test_unparseable_returns_none(self):
        self.assertIsNone(_moviepilot_pack_file_episode("Heroes.S04.Complete.nfo"))
        self.assertIsNone(_moviepilot_pack_file_episode("making of.mkv"))


class DownloaderPickTestCase(unittest.TestCase):
    def test_default_downloader_picked_when_no_name(self):
        get = Mock(return_value=_resp(DOWNLOADERS_PAYLOAD))
        with patch("app.app.requests.get", get):
            cfg, err = _moviepilot_qb_downloader_config("http://mp", "tk", "")
        self.assertIsNone(err)
        self.assertEqual(cfg["name"], "PT订阅-本地")
        self.assertEqual(cfg["host"], "https://qb.example")

    def test_explicit_name_picked(self):
        get = Mock(return_value=_resp(DOWNLOADERS_PAYLOAD))
        with patch("app.app.requests.get", get):
            cfg, err = _moviepilot_qb_downloader_config("http://mp", "tk", "qb订阅专用下载器")
        self.assertIsNone(err)
        self.assertEqual(cfg["host"], "https://ncqb.example")

    def test_non_qb_downloader_rejected(self):
        payload = {
            "success": True,
            "data": {"value": [
                {"name": "tr", "type": "transmission", "default": True, "enabled": True,
                 "config": {"host": "http://tr"}},
            ]},
        }
        with patch("app.app.requests.get", Mock(return_value=_resp(payload))):
            cfg, err = _moviepilot_qb_downloader_config("http://mp", "tk", "")
        self.assertIsNone(cfg)
        self.assertIn("不是 qBittorrent", err)


class NameMatchTestCase(unittest.TestCase):
    def test_mp_renamed_torrent_still_matches(self):
        """生产实测：MP 加进 qb 后任务名变成「[英雄  第四季].Heroes.2009.S04...」，
        与种子原标题精确相等永远匹配不上，归一化包含必须命中。"""
        self.assertTrue(_moviepilot_pack_names_match(
            "[英雄  第四季].Heroes.2009.S04.Complete.1080p.NF.WEB-DL.H264.DDP5.1-UBWEB",
            "Heroes 2009 S04 Complete 1080p NF WEB-DL H264 DDP5.1-UBWEB",
        ))

    def test_unrelated_torrent_does_not_match(self):
        self.assertFalse(_moviepilot_pack_names_match(
            "Thunder.Chaser.2026.S01.Complete.2160p.WEB-DL",
            "Heroes 2009 S04 Complete 1080p NF WEB-DL H264 DDP5.1-UBWEB",
        ))


class WorkerTestCase(unittest.TestCase):
    def _run_worker(self, files, torrent_name="Heroes 2009 S04 Complete", qb_name=None):
        """驱动 worker：mock MP 设置 + qb 会话，返回 (filePrio 调用 form, 日志行)。"""
        logs = []
        session = Mock()
        session.post.side_effect = [
            _resp({}, text="Ok."),            # login
            _resp({}),                          # filePrio
        ]
        session.get.side_effect = [
            _resp({}, text="5.0.0"),                               # app/version 认证探针
            _resp([{"name": qb_name or torrent_name, "hash": "abc123"}]),  # torrents/info
            _resp(files),                                        # torrents/files
        ]
        with patch("app.app.requests.get", Mock(return_value=_resp(DOWNLOADERS_PAYLOAD))), \
             patch("app.app.requests.Session", return_value=session), \
             patch.object(app_module, "_append_emby_gap_fill_log", side_effect=logs.extend):
            _moviepilot_pack_file_selection_worker(
                "http://mp", "tk",
                downloader_name="", torrent_title=torrent_name,
                wanted=[2], season_num=4, wait_minutes=1,
            )
        return session, logs

    def test_deselects_non_wanted_episode_files(self):
        files = [
            {"id": 0, "name": "Heroes.S04/Heroes.S04E01.1080p.mkv"},
            {"id": 1, "name": "Heroes.S04/Heroes.S04E02.1080p.mkv"},
            {"id": 2, "name": "Heroes.S04/Heroes.S04E03.1080p.mkv"},
            {"id": 3, "name": "Heroes.S04/Heroes.S04E02.eng.srt"},
            {"id": 4, "name": "Heroes.S04/poster.jpg"},
            {"id": 5, "name": "Heroes.S04/readme.nfo"},
        ]
        session, logs = self._run_worker(files)
        prio_call = session.post.call_args_list[-1]
        self.assertTrue(prio_call.args[0].endswith("/api/v2/torrents/filePrio"))
        form = prio_call.kwargs["data"]
        form_dict = dict(form)
        self.assertEqual(form_dict["hash"], "abc123")
        self.assertEqual(form_dict["priority"], "0")
        # E01/E03 被关闭；E02 视频、字幕、海报、nfo 全部保留（id 用 | 分隔单字段传输）
        self.assertEqual(form_dict["id"].split("|"), ["0", "2"])
        self.assertTrue(any("拆包完成" in line for line in logs))

    def test_multi_season_pack_deselects_other_seasons(self):
        files = [
            {"id": 0, "name": "Heroes.S01E02.1080p.mkv"},
            {"id": 1, "name": "Heroes.S03E05.1080p.mkv"},
            {"id": 2, "name": "Heroes.S04E02.1080p.mkv"},
        ]
        session, logs = self._run_worker(files)
        form = session.post.call_args_list[-1].kwargs["data"]
        ids = dict(form)["id"].split("|")
        self.assertEqual(sorted(ids), ["0", "1"])

    def test_nothing_to_deselect_skips_fileprio(self):
        files = [
            {"id": 0, "name": "Heroes.S04E02.1080p.mkv"},
            {"id": 1, "name": "Heroes.S04E02.chs.srt"},
        ]
        session, logs = self._run_worker(files)
        # 只有 login 一次 POST，不应有 filePrio
        self.assertEqual(session.post.call_count, 1)
        self.assertTrue(any("无需处理" in line for line in logs))


    def test_worker_matches_mp_renamed_qb_torrent(self):
        """qb 里任务被 MP 改名（媒体名前缀）时，拆包线程仍要能找到并处理。"""
        files = [
            {"id": 0, "name": "Heroes.S04/Heroes.S04E01.1080p.mkv"},
            {"id": 1, "name": "Heroes.S04/Heroes.S04E02.1080p.mkv"},
        ]
        session, logs = self._run_worker(
            files,
            torrent_name="Heroes 2009 S04 Complete 1080p NF WEB-DL",
            qb_name="[英雄  第四季].Heroes.2009.S04.Complete.1080p.NF.WEB-DL",
        )
        form = session.post.call_args_list[-1].kwargs["data"]
        ids = dict(form)["id"].split("|")
        self.assertEqual(ids, ["0"])
        self.assertTrue(any("拆包完成" in line for line in logs))


class OversizeEstimateTestCase(unittest.TestCase):
    """体积闸 + 拆包联动：整季包超上限时按「缺集/全季集数」预估拆包后体积，
    预估达标则放行（生产案例：双峰 S03 缺 7/18 集，候选全部 >50GB 被一刀切）。"""

    def _run(self, wanted, episode_count, size_gb):
        cfg = {
            "emby_gap_fill": {},
            "moviepilot_sync": {
                "enabled": True,
                "base_url": "http://moviepilot:3000",
                "api_token": "mp-token",
            },
        }
        torrent = {
            "torrent_info": {
                "title": "Twin.Peaks.2017.S03.Complete.1080p.BluRay.x264",
                "enclosure": "https://site/dl/tp.torrent",
                "seeders": 10,
                "size": int(size_gb * 1024 ** 3),
            },
            "meta_info": {"name": "Twin Peaks", "year": "2017"},
        }
        get = Mock(return_value=_resp({"success": True, "data": [torrent]}))
        post = Mock(return_value=_resp({"success": True, "data": {"download_id": "dl-1"}}))
        with patch.object(app_module, "_moviepilot_tmdb_accepted_years",
                          return_value={"2016", "2017", "2018"}), \
             patch.object(app_module, "_moviepilot_tmdb_enriched_titles",
                          side_effect=lambda cfg_, tid, titles: titles), \
             patch.object(app_module, "_moviepilot_tmdb_season_episode_count",
                          return_value=episode_count), \
             patch.object(app_module, "_moviepilot_maybe_start_pack_file_selection"), \
             patch("app.app.requests.get", get), \
             patch("app.app.requests.post", post):
            return app_module._moviepilot_search_and_download_missing_episodes(
                cfg, title="双峰", year="2017", season=3,
                missing_episode_numbers=wanted, tmdb_id="1923",
                original_title="Twin Peaks",
            )

    def test_oversize_pack_allowed_when_partial_estimate_fits(self):
        # 100GB 整包缺 7/18 集 → 拆包后约 39GB < 50GB 上限，放行
        result = self._run(wanted=[2, 3, 8, 9, 10, 12, 13], episode_count=18, size_gb=100)
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result.get("downloaded"), 1)

    def test_oversize_pack_blocked_when_estimate_still_exceeds(self):
        # 130GB 整包缺 16/18 集 → 拆包后约 115GB 仍超 50GB，维持拦截
        result = self._run(wanted=list(range(1, 17)), episode_count=18, size_gb=130)
        self.assertFalse(result.get("ok"))
        self.assertIn("超过 50GB", result.get("message", ""))

    def test_oversize_pack_blocked_when_episode_count_unknown(self):
        # TMDB 季集数未知时不做预估，维持原拦截（安全兜底）
        result = self._run(wanted=[2], episode_count=0, size_gb=100)
        self.assertFalse(result.get("ok"))
        self.assertIn("超过 50GB", result.get("message", ""))


class GateTestCase(unittest.TestCase):
    def _selected(self, season_pack=True):
        return [({"title": "Heroes 2009 S04 Complete", "enclosure": "e", "seeders": 16},
                 set(), season_pack, 1, 16, False, 36000000000, 0)]

    def test_pack_triggers_thread_and_non_pack_does_not(self):
        threads = []
        with patch.object(app_module.threading, "Thread",
                          side_effect=lambda **kw: threads.append(kw) or Mock()):
            _moviepilot_maybe_start_pack_file_selection(
                {}, "http://mp", "tk",
                downloader="__default__", selected=self._selected(True),
                wanted={2}, season_num=4,
            )
            _moviepilot_maybe_start_pack_file_selection(
                {}, "http://mp", "tk",
                downloader="", selected=self._selected(False),
                wanted={2}, season_num=4,
            )
        self.assertEqual(len(threads), 1)
        self.assertEqual(threads[0]["kwargs"]["downloader_name"], "")
        self.assertEqual(threads[0]["kwargs"]["wanted"], [2])

    def test_flag_off_disables(self):
        threads = []
        with patch.object(app_module.threading, "Thread",
                          side_effect=lambda **kw: threads.append(kw) or Mock()):
            _moviepilot_maybe_start_pack_file_selection(
                {"moviepilot_pack_file_selection": False}, "http://mp", "tk",
                downloader="", selected=self._selected(True),
                wanted={2}, season_num=4,
            )
        self.assertEqual(threads, [])


if __name__ == "__main__":
    unittest.main()
