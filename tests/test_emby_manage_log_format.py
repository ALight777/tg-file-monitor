import unittest

import app.app as app_module


class EmbyManageLogFormatTestCase(unittest.TestCase):
    def test_format_emby_manage_log_line_for_view_splits_fields(self):
        line = (
            "[2026-05-10 10:14:24] [INFO] [EMBY-MANAGE] role_localization 调用 AI 翻译角色 "
            "title=我的1919 progress=1/200 mode=增量"
        )

        formatted = app_module._format_emby_manage_log_line_for_view(line)

        self.assertIn("[10:14:24] [INFO] ➜ 调用 AI 翻译角色", formatted)
        self.assertIn("↳ 模块: 角色中文化 (role_localization)", formatted)
        self.assertIn("↳ 标题: 我的1919", formatted)
        self.assertIn("↳ 进度: 1/200", formatted)
        self.assertIn("↳ 执行模式: 增量", formatted)

    def test_format_emby_manage_log_line_for_view_splits_long_field_items(self):
        line = (
            "[2026-05-10 10:14:24] [INFO] [EMBY-MANAGE] scan 扫描完成 "
            "libraries=电影库,剧集库 samples=A|B|C errors=foo；bar"
        )
        formatted = app_module._format_emby_manage_log_line_for_view(line)

        self.assertIn("↳ 媒体库:", formatted)
        self.assertIn("· 电影库", formatted)
        self.assertIn("· 剧集库", formatted)
        self.assertIn("↳ 样例:", formatted)
        self.assertIn("· A", formatted)
        self.assertIn("· B", formatted)
        self.assertIn("· C", formatted)
        self.assertIn("↳ 错误:", formatted)
        self.assertIn("· foo", formatted)
        self.assertIn("· bar", formatted)

    def test_format_emby_manage_log_line_for_view_shows_retry_fields(self):
        line = (
            "[2026-05-10 10:14:24] [WARN] [EMBY-MANAGE] role_localization AI 请求失败准备重试 "
            "title=007 attempt=2/6 timeout_seconds=60 wait_seconds=4 err=ReadTimeout"
        )
        formatted = app_module._format_emby_manage_log_line_for_view(line)

        self.assertIn("↳ 尝试: 2/6", formatted)
        self.assertIn("↳ 超时秒: 60", formatted)
        self.assertIn("↳ 等待秒: 4", formatted)

    def test_format_emby_manage_log_line_for_view_keeps_non_emby_line(self):
        line = "[2026-05-10 10:14:24] [INFO] plain line"
        self.assertEqual(app_module._format_emby_manage_log_line_for_view(line), line)


if __name__ == "__main__":
    unittest.main()
