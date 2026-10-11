import os
import unittest
from unittest.mock import Mock, patch

import app.app as app_module


class DramaCalendarCustomMoviePilotSyncTestCase(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()
        with self.client.session_transaction() as session:
            session["logged_in"] = True
        self.config = {
            "drama_calendar": {
                "moviepilot_sync": {
                    "enabled": True,
                    "base_url": "http://moviepilot:3000",
                    "api_token": "mp-token",
                },
            },
        }




    def test_manual_sync_uses_shared_all_seasons_and_emby_check(self):
        drama = self.config["drama_calendar"]
        drama["emby_gap_fill"] = {"base_url": "http://emby", "api_key": "key", "user_id": "user", "library_ids": "55,153"}
        with (
            patch("scripts.update_drama_calendar_env._sync_moviepilot_subscriptions", return_value={"added": 0}) as sync_mp,
            patch("scripts.update_drama_calendar_env._guard_moviepilot_tv_subscription_states", return_value={"skipped": True}),
            patch("app.app._append_drama_calendar_log"),
        ):
            app_module._sync_added_titles_to_moviepilot(["示例剧"], drama, "test")
        self.assertTrue(sync_mp.call_args.kwargs["all_seasons"])
        self.assertEqual(sync_mp.call_args.kwargs["emby_library_ids"], "55,153")
        self.assertEqual(sync_mp.call_args.args[0], ["示例剧"])

    def test_add_custom_category_syncs_new_titles_to_moviepilot(self):
        filters = {
            "global": {"whitelist": [], "blacklist": []},
            "drama": {"whitelist": []},
            "channels": {},
        }
        with patch("app.app.load_config", return_value=self.config), \
             patch("app.app._load_tv_channel_filters", return_value=filters), \
             patch("app.app._save_tv_channel_filters", return_value=True), \
             patch("app.app._load_drama_calendar_state", return_value={}), \
             patch("app.app._save_drama_calendar_state"), \
             patch("app.app._sync_added_titles_to_moviepilot") as sync_mp:
            response = self.client.post("/drama_calendar", data={
                "action": "add_custom_tv_category",
                "custom_category_name": "补充",
                "custom_category_keywords": "凡人修仙传, 仙逆",
            })

        self.assertEqual(response.status_code, 302)
        sync_mp.assert_called_once()
        self.assertEqual(sync_mp.call_args.args[0], ["凡人修仙传", "仙逆"])
        self.assertEqual(sync_mp.call_args.kwargs.get("trigger"), "tv-custom-add")

    def test_unchanged_custom_group_is_confirmed_to_moviepilot_on_save(self):
        title = "历史漏同步剧"
        filters = {
            "global": {"whitelist": [], "blacklist": []},
            "drama": {"whitelist": [app_module._build_regex_from_titles([title])]},
            "channels": {},
        }
        tv_abs = os.path.abspath(app_module.TV_CHANNEL_FILTERS_FILE)
        state = {
            "source_titles": {
                tv_abs: {
                    app_module.TV_FILTERS_STATE_KEY: {"custom:补充": [title]},
                },
            },
        }
        with patch("app.app.load_config", return_value=self.config), \
             patch("app.app._load_tv_channel_filters", return_value=filters), \
             patch("app.app._save_tv_channel_filters", return_value=True), \
             patch("app.app._load_drama_calendar_state", return_value=state), \
             patch("app.app._save_drama_calendar_state"), \
             patch("app.app._sync_added_titles_to_moviepilot") as sync_mp, \
             patch("app.app._sync_removed_titles_to_moviepilot"):
            response = self.client.post("/drama_calendar", data={
                "action": "update_drama_env_titles",
                "env_group_id": "custom-group",
                "group_tag_custom-group": "custom:补充",
                "group_env_custom-group": tv_abs,
                "orig_custom-group[]": title,
                "title_custom-group[]": title,
            })

        self.assertEqual(response.status_code, 302)
        sync_mp.assert_called_once()
        self.assertEqual(sync_mp.call_args.args[0], [title])
        self.assertEqual(sync_mp.call_args.kwargs.get("trigger"), "tv-edit")


if __name__ == "__main__":
    unittest.main()
