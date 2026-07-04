import os
import unittest
from unittest.mock import Mock, patch

import app.app as app_module
import app.gunicorn_conf as gunicorn_conf


class GunicornBackgroundStartupTestCase(unittest.TestCase):
    def _worker(self):
        worker = Mock()
        worker.pid = 12345
        worker.log = Mock()
        return worker

    def test_post_worker_init_starts_emby_schedulers(self):
        worker = self._worker()

        with patch.dict(os.environ, {"TG_DISABLE_MONITORS": "0"}), \
             patch.object(app_module, "start_monitor_process") as telegram_monitor, \
             patch.object(app_module, "start_file_monitor_process") as file_monitor, \
             patch.object(app_module, "start_bot_monitor_process") as bot_monitor, \
             patch.object(app_module, "start_drama_scheduler") as drama_scheduler, \
             patch.object(app_module, "start_emby_gap_fill_scheduler") as emby_gap_scheduler, \
             patch.object(app_module, "start_emby_role_localization_auto_scheduler") as role_scheduler, \
             patch.object(app_module, "start_emby_library_notify_scheduler") as library_notify_scheduler, \
             patch.object(app_module, "start_hdhive_cookie_monitor") as cookie_monitor, \
             patch.object(app_module, "start_hdhive_checkin_scheduler") as checkin_scheduler:
            gunicorn_conf.post_worker_init(worker)

        telegram_monitor.assert_called_once_with()
        file_monitor.assert_called_once_with()
        bot_monitor.assert_called_once_with()
        drama_scheduler.assert_called_once_with()
        emby_gap_scheduler.assert_called_once_with()
        role_scheduler.assert_called_once_with()
        library_notify_scheduler.assert_called_once_with()
        cookie_monitor.assert_called_once_with()
        checkin_scheduler.assert_called_once_with()

    def test_worker_exit_stops_emby_scheduler_events(self):
        worker = self._worker()
        events = {
            "_DRAMA_SCHEDULER_STOP_EVENT": Mock(),
            "_EMBY_GAP_FILL_SCHEDULER_STOP_EVENT": Mock(),
            "_EMBY_ROLE_LOCALIZATION_AUTO_STOP_EVENT": Mock(),
            "_EMBY_LIBRARY_NOTIFY_STOP_EVENT": Mock(),
            "_HDHIVE_COOKIE_MONITOR_STOP_EVENT": Mock(),
            "_HDHIVE_CHECKIN_STOP_EVENT": Mock(),
        }

        with patch.object(app_module, "tg_monitor_mgr") as telegram_mgr, \
             patch.object(app_module, "file_monitor_mgr") as file_mgr, \
             patch.object(app_module, "bot_monitor_mgr") as bot_mgr, \
             patch.object(app_module, "_DRAMA_SCHEDULER_STOP_EVENT", events["_DRAMA_SCHEDULER_STOP_EVENT"]), \
             patch.object(app_module, "_EMBY_GAP_FILL_SCHEDULER_STOP_EVENT", events["_EMBY_GAP_FILL_SCHEDULER_STOP_EVENT"]), \
             patch.object(app_module, "_EMBY_ROLE_LOCALIZATION_AUTO_STOP_EVENT", events["_EMBY_ROLE_LOCALIZATION_AUTO_STOP_EVENT"]), \
             patch.object(app_module, "_EMBY_LIBRARY_NOTIFY_STOP_EVENT", events["_EMBY_LIBRARY_NOTIFY_STOP_EVENT"]), \
             patch.object(app_module, "_HDHIVE_COOKIE_MONITOR_STOP_EVENT", events["_HDHIVE_COOKIE_MONITOR_STOP_EVENT"]), \
             patch.object(app_module, "_HDHIVE_CHECKIN_STOP_EVENT", events["_HDHIVE_CHECKIN_STOP_EVENT"]):
            gunicorn_conf.worker_exit(None, worker)

        telegram_mgr.stop.assert_called_once_with()
        file_mgr.stop.assert_called_once_with()
        bot_mgr.stop.assert_called_once_with()
        for event in events.values():
            event.set.assert_called_once_with()
