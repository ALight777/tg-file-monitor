import unittest

from scripts.update_version_history import _changes_are_duplicates, _deduplicate_history


class VersionHistoryGenerationTestCase(unittest.TestCase):
    def test_near_duplicate_fix_keeps_only_newest_description(self):
        history = [
            {
                "version": "0.7.89",
                "changes": ["修复 Emby 扫描在大型媒体库中提前停止的问题，并补充分页保护。"],
            },
            {
                "version": "0.7.88",
                "changes": ["修复 Emby 扫描在大型媒体库中提前停止的问题。"],
            },
        ]

        result = _deduplicate_history(history)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["version"], "0.7.89")

    def test_distinct_changes_for_same_feature_are_preserved(self):
        left = "Emby 海报扫描新增暂停和断点继续。"
        right = "Emby 海报管理支持筛选横向海报并转换方向。"

        self.assertFalse(_changes_are_duplicates(left, right))

    def test_release_metadata_is_removed(self):
        history = [{
            "version": "0.7.89",
            "changes": [
                "Docker 镜像发布至 y1nf0x/tg-file-monitor:0.7.89，并同步更新 latest。",
                "首页更新日志支持过滤重复修复记录。",
            ],
        }]

        result = _deduplicate_history(history)

        self.assertEqual(result[0]["changes"], ["首页更新日志支持过滤重复修复记录。"])


if __name__ == "__main__":
    unittest.main()
