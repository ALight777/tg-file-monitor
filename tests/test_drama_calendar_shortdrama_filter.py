import unittest

from scripts.update_drama_calendar_env import (
    _remove_titles_by_normalized_match,
    extract_calendar_title_states,
)


class DramaCalendarShortDramaFilterTestCase(unittest.TestCase):
    def test_extract_calendar_title_states_skips_short_drama_sections(self):
        text = """
网络短剧追更日历
《短剧甲》上线
《短剧乙》开播
网络剧追更日历
《长剧甲》上线
网络电影追更日历
《电影甲》开播
        """.strip()

        titles, target_lines, title_states = extract_calendar_title_states(
            text=text,
            include_keywords=["上线", "开播"],
            post_date=None,
            finish_keywords=["完结", "收官", "大结局"],
            finish_exclude_keywords=["未完结"],
        )

        self.assertIn("长剧甲", titles)
        self.assertIn("电影甲", titles)
        self.assertNotIn("短剧甲", titles)
        self.assertNotIn("短剧乙", titles)
        self.assertIn("长剧甲", title_states)
        self.assertIn("电影甲", title_states)
        self.assertNotIn("短剧甲", title_states)
        self.assertNotIn("短剧乙", title_states)
        joined_lines = "\n".join(target_lines)
        self.assertNotIn("短剧甲", joined_lines)
        self.assertNotIn("短剧乙", joined_lines)

    def test_extract_calendar_title_states_skips_inline_short_drama_line(self):
        text = "网络短剧追更日历：《短剧丙》上线\n《长剧乙》上线"

        titles, _target_lines, _title_states = extract_calendar_title_states(
            text=text,
            include_keywords=["上线", "开播"],
            post_date=None,
            finish_keywords=["完结", "收官", "大结局"],
            finish_exclude_keywords=["未完结"],
        )

        self.assertIn("长剧乙", titles)
        self.assertNotIn("短剧丙", titles)

    def test_extract_calendar_title_states_includes_long_drama_update_lines(self):
        text = """
追剧日历
【电视剧更新概述】5部长剧更新
《长剧丙》更新至11-12集
【网络短剧追更日历】6部短剧更新
《短剧丁》更新至9-10集
        """.strip()

        titles, target_lines, title_states = extract_calendar_title_states(
            text=text,
            include_keywords=["上线", "开播"],
            post_date=None,
            finish_keywords=["完结", "收官", "大结局"],
            finish_exclude_keywords=["未完结"],
        )

        self.assertIn("长剧丙", titles)
        self.assertIn("长剧丙", title_states)
        self.assertNotIn("短剧丁", titles)
        self.assertNotIn("短剧丁", title_states)
        joined_lines = "\n".join(target_lines)
        self.assertIn("长剧丙", joined_lines)
        self.assertNotIn("短剧丁", joined_lines)

    def test_extract_calendar_title_states_skips_hot_short_drama_update_section(self):
        text = """
【今日追剧简述】长剧更新
《长剧丁》更新至7-8集
热播短剧更新情况：三大视频平台共有5部更新
鹅厂&桃厂&裤厂：
《贵人多旺事》 鹅厂更新至7-8集/共26集 卢洋洋、潘毅鸿
《浣纱录》 鹅厂更新至13-14集/共24集 蒙恩、胡丹丹
《谜案拼图》 鹅厂更新至19-20集/共34集 金贤正、袁梓铭、曹子涵
【待播&待定档的新剧整理】8部新剧待播和待定档
宋威龙、张婧仪主演的都市剧《野狗骨头》7月5日湖南卫视开播
        """.strip()

        titles, target_lines, title_states = extract_calendar_title_states(
            text=text,
            include_keywords=["上线", "开播"],
            post_date=None,
            finish_keywords=["完结", "收官", "大结局"],
            finish_exclude_keywords=["未完结"],
        )

        self.assertIn("长剧丁", titles)
        self.assertIn("野狗骨头", titles)
        self.assertNotIn("贵人多旺事", titles)
        self.assertNotIn("浣纱录", titles)
        self.assertNotIn("谜案拼图", titles)
        self.assertNotIn("贵人多旺事", title_states)
        joined_lines = "\n".join(target_lines)
        self.assertIn("长剧丁", joined_lines)
        self.assertIn("野狗骨头", joined_lines)
        self.assertNotIn("贵人多旺事", joined_lines)
        self.assertNotIn("浣纱录", joined_lines)

    def test_remove_titles_by_normalized_match_cleans_short_drama_residue(self):
        kept, removed = _remove_titles_by_normalized_match(
            ["蜜语记", "贵人多旺事", "浣纱录", "长剧甲"],
            ["贵人多旺事", "浣纱录"],
        )

        self.assertEqual(kept, ["蜜语记", "长剧甲"])
        self.assertEqual(removed, ["贵人多旺事", "浣纱录"])

    def test_extract_calendar_title_states_resets_after_short_drama_section(self):
        text = """
【网络短剧追更日历】短剧更新
《短剧甲》上线
【近期待播或待定档的新剧】
《长剧甲》有望近期开播
        """.strip()

        titles, target_lines, title_states = extract_calendar_title_states(
            text=text,
            include_keywords=["上线", "开播"],
            post_date=None,
            finish_keywords=["完结", "收官", "大结局"],
            finish_exclude_keywords=["未完结"],
        )

        self.assertNotIn("短剧甲", titles)
        self.assertNotIn("短剧甲", title_states)
        self.assertIn("长剧甲", titles)
        self.assertIn("长剧甲", title_states)
        joined_lines = "\n".join(target_lines)
        self.assertNotIn("短剧甲", joined_lines)
        self.assertIn("长剧甲", joined_lines)

    def test_extract_calendar_title_states_skips_short_drama_single_line_hint(self):
        text = """
【近期待播或待定档的新剧】
景研竣、崔宝月主演的短剧《侦宋》4月14日桃厂上线
白宇帆、于文文主演的电视剧《高兴》有望近期桃厂上线
        """.strip()

        titles, target_lines, title_states = extract_calendar_title_states(
            text=text,
            include_keywords=["上线", "开播"],
            post_date=None,
            finish_keywords=["完结", "收官", "大结局"],
            finish_exclude_keywords=["未完结"],
        )

        self.assertNotIn("侦宋", titles)
        self.assertNotIn("侦宋", title_states)
        self.assertIn("高兴", titles)
        self.assertIn("高兴", title_states)
        joined_lines = "\n".join(target_lines)
        self.assertNotIn("侦宋", joined_lines)
        self.assertIn("高兴", joined_lines)

    def test_extract_calendar_title_states_skips_short_drama_in_upcoming_section(self):
        text = """
【即将播出的新剧】
周历杰、包晨希主演的短剧《冰淇淋的夏天》7月6日桃厂上线
宋威龙、张婧仪主演的都市剧《野狗骨头》7月5日湖南卫视开播
        """.strip()

        titles, target_lines, title_states = extract_calendar_title_states(
            text=text,
            include_keywords=["上线", "开播"],
            post_date=None,
            finish_keywords=["完结", "收官", "大结局"],
            finish_exclude_keywords=["未完结"],
        )

        self.assertNotIn("冰淇淋的夏天", titles)
        self.assertNotIn("冰淇淋的夏天", title_states)
        self.assertIn("野狗骨头", titles)
        self.assertIn("野狗骨头", title_states)
        joined_lines = "\n".join(target_lines)
        self.assertNotIn("冰淇淋的夏天", joined_lines)
        self.assertIn("野狗骨头", joined_lines)


if __name__ == "__main__":
    unittest.main()
