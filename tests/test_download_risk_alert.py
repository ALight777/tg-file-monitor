import datetime
import unittest

from app.app import _download_risk_block_is_recent


class DownloadRiskAlertTestCase(unittest.TestCase):
    @staticmethod
    def _formatted_at(timestamp):
        return datetime.datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")

    def test_block_inside_configured_window_is_recent(self):
        now_ts = 1_800_000_000
        stats = {"last_blocked_at": self._formatted_at(now_ts - 4 * 60)}

        self.assertTrue(_download_risk_block_is_recent(stats, 5, now_ts=now_ts))

    def test_block_outside_configured_window_expires(self):
        now_ts = 1_800_000_000
        stats = {"last_blocked_at": self._formatted_at(now_ts - 6 * 60)}

        self.assertFalse(_download_risk_block_is_recent(stats, 5, now_ts=now_ts))

    def test_all_logs_window_falls_back_to_five_minutes(self):
        now_ts = 1_800_000_000
        recent_stats = {"last_blocked_at": self._formatted_at(now_ts - 4 * 60)}
        expired_stats = {"last_blocked_at": self._formatted_at(now_ts - 6 * 60)}

        self.assertTrue(_download_risk_block_is_recent(recent_stats, 0, now_ts=now_ts))
        self.assertFalse(_download_risk_block_is_recent(expired_stats, 0, now_ts=now_ts))

    def test_numeric_and_iso_timestamps_are_supported(self):
        now_ts = 1_800_000_000
        iso_at = datetime.datetime.fromtimestamp(
            now_ts - 60,
            tz=datetime.timezone.utc,
        ).isoformat()

        self.assertTrue(
            _download_risk_block_is_recent({"last_blocked_at": now_ts - 60}, 5, now_ts=now_ts)
        )
        self.assertTrue(
            _download_risk_block_is_recent({"last_blocked_at": iso_at}, 5, now_ts=now_ts)
        )

    def test_missing_invalid_or_future_timestamp_is_not_an_alert(self):
        now_ts = 1_800_000_000

        self.assertFalse(_download_risk_block_is_recent({}, 5, now_ts=now_ts))
        self.assertFalse(
            _download_risk_block_is_recent({"last_blocked_at": "not-a-time"}, 5, now_ts=now_ts)
        )
        self.assertFalse(
            _download_risk_block_is_recent({"last_blocked_at": now_ts + 60}, 5, now_ts=now_ts)
        )


if __name__ == "__main__":
    unittest.main()
