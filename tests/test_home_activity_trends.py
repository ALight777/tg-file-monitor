import datetime
import pathlib
import unittest
from unittest.mock import patch

import app.app as app_module
from app.app import (
    _build_activity_series,
    _build_dashboard_activity_trends,
    app,
)


class HomeActivityTrendTestCase(unittest.TestCase):
    @staticmethod
    def _log_line(timestamp, message="activity", *, ansi=False):
        formatted = datetime.datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{formatted}] [INFO] {message}"
        return f"\x1b[96m{line}\x1b[0m" if ansi else line

    def test_real_log_timestamps_are_bucketed_and_combined(self):
        now_ts = datetime.datetime(2026, 7, 17, 12, 0, 0).timestamp()
        start_ts = now_ts - 600
        sources = {
            "telegram": [
                self._log_line(start_ts + 1, "telegram one"),
                self._log_line(start_ts + 121, "telegram two"),
            ],
            "file": [self._log_line(start_ts + 241, "file sync", ansi=True)],
            "bot": [
                self._log_line(start_ts - 1, "too old"),
                self._log_line(now_ts + 1, "future"),
            ],
            "drama": [self._log_line(now_ts, "drama complete")],
        }

        trends = _build_dashboard_activity_trends(
            sources,
            window_seconds=600,
            now_ts=now_ts,
            bucket_count=5,
        )

        self.assertEqual(trends["telegram"]["values"], [1, 1, 0, 0, 0])
        self.assertEqual(trends["file"]["values"], [0, 0, 1, 0, 0])
        self.assertEqual(trends["bot"]["values"], [0, 0, 0, 0, 0])
        self.assertEqual(trends["drama"]["values"], [0, 0, 0, 0, 1])
        self.assertEqual(trends["combined"]["values"], [1, 1, 1, 0, 1])
        self.assertEqual(trends["combined"]["total"], 4)
        self.assertEqual(trends["window_label"], "近 10 分钟")

    def test_empty_input_is_an_explicit_flat_no_data_series(self):
        trends = _build_dashboard_activity_trends(
            {"telegram": [], "file": [], "bot": [], "drama": []},
            window_seconds=300,
            now_ts=1_800_000_000,
        )

        self.assertFalse(trends["combined"]["has_data"])
        self.assertEqual(trends["combined"]["total"], 0)
        self.assertEqual(trends["combined"]["values"], [0] * 12)
        y_values = {point.split(",")[1] for point in trends["combined"]["points"].split()}
        self.assertEqual(len(y_values), 1)

    def test_bucket_count_is_bounded_and_invalid_values_fall_back(self):
        defaulted = _build_dashboard_activity_trends(
            {"telegram": []},
            window_seconds=300,
            now_ts=1_800_000_000,
            bucket_count="invalid",
        )
        bounded = _build_activity_series(
            [],
            start_ts=0,
            end_ts=60,
            bucket_count=1000,
        )

        self.assertEqual(len(defaulted["combined"]["values"]), 12)
        self.assertEqual(len(bounded["values"]), 48)

    def test_homepage_renders_dynamic_real_activity_polylines(self):
        series = {
            "values": [1, 2],
            "total": 3,
            "peak": 2,
            "has_data": True,
            "points": "0,40 280,4",
            "area_points": "0,44 0,40 280,4 280,44",
        }
        combined = {
            **series,
            "points": "0,82 330,8",
            "area_points": "0,90 0,82 330,8 330,90",
        }
        trends = {
            "telegram": series,
            "file": series,
            "bot": series,
            "drama": series,
            "combined": combined,
            "window_label": "近 5 分钟",
        }
        client = app.test_client()
        with client.session_transaction() as session:
            session["logged_in"] = True

        with patch("app.app._build_dashboard_activity_trends", return_value=trends), \
             patch("app.app._ensure_emby_gap_fill_scheduler_started"):
            response = client.get("/", follow_redirects=False)

        body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("服务活动趋势", body)
        self.assertIn("近 5 分钟 · 3 条", body)
        self.assertIn('<polyline points="0,82 330,8"', body)
        self.assertIn('<polyline points="0,40 280,4"', body)
        self.assertNotIn("服务负载趋势", body)
        self.assertNotIn(">实时<", body)

    def test_template_contains_no_legacy_fixed_curve_paths(self):
        template = pathlib.Path(app_module.__file__).parent / "templates" / "index.html"
        source = template.read_text(encoding="utf-8")

        self.assertIn("<polyline", source)
        self.assertNotIn("M0 72 C27 67 39 55", source)
        self.assertNotIn("M0 38 C28 37 39 20", source)


if __name__ == "__main__":
    unittest.main()
