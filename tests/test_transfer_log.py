import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app.app as app_module


class TransferLogTestCase(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()
        with self.client.session_transaction() as sess:
            sess["logged_in"] = True

    def test_transfer_log_table_supports_search_and_filters(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "transfer_records.jsonl"
            with patch.object(app_module, "TRANSFER_LOG_FILE", str(log_path)):
                app_module._append_transfer_log_record(
                    status="success",
                    content="星际穿越 2160p",
                    link="https://115.com/s/demo?password=abcd",
                    source="self_service_manual",
                    source_label="自助观影手动转存",
                    target_cid="cid-1",
                    message="transfer_ok",
                )
                app_module._append_transfer_log_record(
                    status="failed",
                    content="无关影片",
                    link="https://115.com/s/other?password=abcd",
                    source="telegram_bot_115",
                    source_label="Telegram Bot 115 转存",
                    target_cid="cid-2",
                    message="transfer_failed",
                )

                response = self.client.get(
                    "/transfer_log?query=星际&source=self_service_manual&status=success"
                )

            body = response.get_data(as_text=True)
            self.assertEqual(response.status_code, 200)
            self.assertIn("转存日志", body)
            self.assertIn("星际穿越 2160p", body)
            self.assertIn("https://115.com/s/demo?password=abcd", body)
            self.assertIn("自助观影手动转存", body)
            self.assertNotIn("无关影片", body)

    def test_try_115_share_transfer_writes_structured_record(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "transfer_records.jsonl"
            payload = {"115_cookie": "UID=1;", "115_target_cid": "cid-log", "request_id": "rid-1"}
            with patch.object(app_module, "TRANSFER_LOG_FILE", str(log_path)), \
                 patch.object(app_module, "_try_local_115_share_transfer", return_value=(True, "transfer_ok")):
                ok, note = app_module._try_115_share_transfer(
                    "https://115.com/s/demo?password=abcd",
                    payload,
                    log_context={
                        "content": "测试转存内容",
                        "source": "unit_test",
                        "source_label": "单元测试",
                    },
                )
                records = app_module._read_transfer_log_records()

            self.assertTrue(ok)
            self.assertEqual(note, "transfer_ok")
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["title"], "测试转存内容")
            self.assertEqual(records[0]["content"], "测试转存内容")
            self.assertEqual(records[0]["link"], "https://115.com/s/demo?password=abcd")
            self.assertEqual(records[0]["source_label"], "单元测试")
            self.assertEqual(records[0]["target_cid"], "cid-log")

    def test_transfer_log_does_not_use_link_as_movie_title(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "transfer_records.jsonl"
            with patch.object(app_module, "TRANSFER_LOG_FILE", str(log_path)):
                app_module._append_transfer_log_record(
                    status="success",
                    content="https://115.com/s/demo?password=abcd",
                    link="https://115.com/s/demo?password=abcd",
                    source_label="自助观影",
                )
                records = app_module._read_transfer_log_records()

            self.assertEqual(records[0]["title"], "未记录影片名")
            self.assertEqual(records[0]["content"], "未记录影片名")
            self.assertEqual(records[0]["link"], "https://115.com/s/demo?password=abcd")

    def test_transfer_log_compacts_release_file_name_as_title(self):
        raw_name = "The.Heart.2023.S02.2160p.WEB-DL.50fps.AAC.HDR.H.265-HiveWeb"
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "transfer_records.jsonl"
            log_path.write_text(
                json.dumps({
                    "status": "success",
                    "title": raw_name,
                    "content": raw_name,
                    "link": "https://115.com/s/demo?password=abcd",
                    "source_label": "Telegram Bot 115 转存",
                }, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            with patch.object(app_module, "TRANSFER_LOG_FILE", str(log_path)):
                records = app_module._read_transfer_log_records()

        self.assertEqual(records[0]["title"], "The Heart 2023 S02")
        self.assertEqual(records[0]["content"], raw_name)

    def test_transfer_log_normalization_replaces_html_fallback_title_with_file_name(self):
        noisy_title = (
            '<!--[if gt IE 8]><!--><html class="no-js" lang="en-US"> '
            'HTTP 502; OpenAPI fallback: 未配置 HDHive OpenAPI 中转或 OAuth Token；'
            '资源正在被115审核；已尝试: /discover/hdhive/share/resolve'
        )
        release_name = "Agent.Kim.Reactivated.S01E07.2026.1080p.NF.WEB-DL.H.264-HiveWeb.mkv"
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "transfer_records.jsonl"
            log_path.write_text(
                json.dumps({
                    "status": "success",
                    "title": noisy_title,
                    "content": release_name,
                    "link": "https://115cdn.com/s/example?password=abcd",
                    "source_label": "Telegram Bot 影巢转存",
                    "source_detail": "Symedia 桥接：解析成功",
                }, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            with patch.object(app_module, "TRANSFER_LOG_FILE", str(log_path)):
                records = app_module._read_transfer_log_records()

        self.assertIn("Agent Kim Reactivated", records[0]["title"])
        self.assertNotIn("HTTP 502", records[0]["title"])
        self.assertNotIn("审核", records[0]["title"])
        self.assertEqual(records[0]["content"], release_name)

    def test_transfer_log_extracts_and_renders_unlock_points(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "transfer_records.jsonl"
            with patch.object(app_module, "TRANSFER_LOG_FILE", str(log_path)):
                record = app_module._append_transfer_log_record(
                    status="success",
                    title="积分影片",
                    link="https://115.com/s/points?password=abcd",
                    source="telegram_bot_hdhive",
                    source_label="Telegram Bot 影巢转存",
                    source_detail="Symedia 桥接：解析成功；解锁积分: 8",
                )
                response = self.client.get("/transfer_log?query=积分影片")

        self.assertEqual(record.get("unlock_points"), 8)
        self.assertEqual((record.get("extra") or {}).get("unlock_points"), 8)
        body = response.get_data(as_text=True)
        self.assertIn("解锁积分：8", body)
