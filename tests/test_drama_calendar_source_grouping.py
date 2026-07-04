import importlib.util
import os
import unittest
from unittest.mock import patch

app_module = None
if importlib.util.find_spec("flask") is not None:
    import app.app as app_module


@unittest.skipIf(app_module is None, "Flask is not installed in this environment")
class DramaCalendarSourceGroupingTestCase(unittest.TestCase):
    def test_online_backfill_preserves_existing_sources_and_uses_history_bucket(self):
        tv_path = "/tmp/tvchannel_filters_source_grouping.json"
        tv_abs = os.path.abspath(tv_path)
        state = {
            "records": [],
            "source_titles": {
                tv_abs: {
                    app_module.TV_FILTERS_STATE_KEY: {
                        "douban_domestic": ["旧剧"],
                        "manual": ["旧剧", "手填剧"],
                    }
                }
            },
        }

        with patch.object(app_module, "TV_CHANNEL_FILTERS_FILE", tv_path), \
             patch.object(app_module, "_save_drama_calendar_state") as save_mock:
            per_source = app_module._backfill_tv_filters_source_titles_from_map(
                state,
                ["新剧", "旧剧", "手填剧"],
                [],
                {"calendar": ["新剧"]},
            )

        self.assertEqual(per_source.get("calendar"), ["新剧"])
        self.assertEqual(per_source.get("douban_domestic"), ["旧剧"])
        self.assertEqual(per_source.get(app_module.TV_FILTERS_HISTORY_SOURCE_TAG), ["手填剧"])
        self.assertNotIn("manual", per_source)
        save_mock.assert_called_once()

        saved_map = state["source_titles"][tv_abs][app_module.TV_FILTERS_STATE_KEY]
        self.assertEqual(saved_map, per_source)


if __name__ == "__main__":
    unittest.main()
