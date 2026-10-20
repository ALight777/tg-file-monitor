import unittest

from scripts.prune_drama_sources import prune


class PruneDramaSourcesTestCase(unittest.TestCase):
    def test_prune_removes_pure_maoyan_douban_items(self):
        data = {"items": [
            {"title": "猫眼电影甲", "sources": ["maoyan"]},
            {"title": "豆瓣剧乙", "sources": ["douban", "douban_domestic"]},
            {"title": "博客剧丙", "sources": ["calendar"]},
            {"title": "混合丁", "sources": ["calendar", "douban_asia"]},
            {"title": "手动戊", "sources": ["manual"]},
            {"title": "MP榜己", "sources": ["mp_ranking_tv"]},
            {"title": "无来源旧", "sources": []},
        ]}
        removed, untagged = prune(data)
        titles = {i["title"] for i in data["items"]}
        # 纯猫眼/豆瓣整条删除
        self.assertIn("猫眼电影甲", removed)
        self.assertIn("豆瓣剧乙", removed)
        self.assertNotIn("猫眼电影甲", titles)
        self.assertNotIn("豆瓣剧乙", titles)
        # 保留源条目保留
        self.assertIn("博客剧丙", titles)
        self.assertIn("手动戊", titles)
        self.assertIn("MP榜己", titles)
        # 混合条目保留但摘掉豆瓣标签
        self.assertIn("混合丁", titles)
        mixed = next(i for i in data["items"] if i["title"] == "混合丁")
        self.assertEqual(mixed["sources"], ["calendar"])
        # 无来源旧条目保留
        self.assertIn("无来源旧", titles)
        self.assertEqual(untagged, 1)


if __name__ == "__main__":
    unittest.main()
