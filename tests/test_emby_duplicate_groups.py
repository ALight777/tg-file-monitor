import unittest

import app.app as app_module


def _episode_item(item_id: str, episode_num: int) -> dict:
    return {
        "Id": item_id,
        "Type": "Episode",
        "SeriesId": "series-1",
        "SeriesName": "三十而已",
        "ParentIndexNumber": 1,
        "IndexNumber": episode_num,
        "Name": f"S01E{episode_num:02d}",
        "ProductionYear": 2020,
        "MediaSources": [
            {"Id": f"{item_id}-a", "Name": "本地盘", "Path": f"/media/local/{item_id}.mkv"},
            {"Id": f"{item_id}-b", "Name": "网盘版", "Path": f"/media/cloud/{item_id}.mkv"},
        ],
    }


class EmbyDuplicateGroupsTestCase(unittest.TestCase):
    def test_inline_media_version_fast_filter(self):
        self.assertTrue(app_module._emby_item_has_inline_media_versions(_episode_item("ep-1", 1)))
        self.assertFalse(app_module._emby_item_has_inline_media_versions({
            "Id": "ep-single",
            "Type": "Episode",
            "Path": "/media/show/ep-single.mkv",
            "MediaSources": [
                {"Id": "ep-single-a", "Path": "/media/show/ep-single.mkv"},
            ],
        }))

    def test_inline_media_version_fast_filter_does_not_drop_unknown_items(self):
        items = [
            {"Id": f"ep-{idx}", "Type": "Episode", "Path": f"/media/show/ep-{idx}.mkv"}
            for idx in range(301)
        ]
        inline_version_candidates = [
            item for item in items
            if app_module._emby_item_has_inline_media_versions(item)
        ]
        enrich_candidates = inline_version_candidates or items
        self.assertEqual(len(inline_version_candidates), 0)
        self.assertEqual(len(enrich_candidates), 301)

    def test_duplicate_groups_merge_episodes_by_season(self):
        groups = app_module._build_emby_duplicate_groups([
            _episode_item("ep-1", 1),
            _episode_item("ep-2", 2),
        ])

        self.assertEqual(len(groups), 1)
        season_group = groups[0]
        self.assertEqual(season_group.get("type"), "Season")
        self.assertEqual(season_group.get("item_count"), 2)
        self.assertEqual(season_group.get("count"), 4)
        self.assertIn("S01", season_group.get("title", ""))
        self.assertEqual(len(season_group.get("items") or []), 2)

    def test_duplicate_groups_report_single_version_episode_numbers(self):
        single = _episode_item("ep-single", 11)
        single["MediaSources"] = [
            {"Id": "ep-single-a", "Name": "单版本", "Path": "/media/local/ep-single.mkv"},
        ]
        groups = app_module._build_emby_duplicate_groups([
            _episode_item("ep-1", 1),
            single,
        ])

        self.assertEqual(groups[0].get("single_version_episode_numbers"), [11])

    def test_year_filter_keeps_whole_episode_season_when_one_episode_matches(self):
        ep_early = _episode_item("ep-early", 1)
        ep_early["ProductionYear"] = 2025
        ep_late = _episode_item("ep-late", 9)
        ep_late["ProductionYear"] = 2026

        filtered = app_module._filter_emby_items_by_year(
            [ep_early, ep_late],
            {"mode": "exact", "year": "2026"},
        )

        self.assertEqual([item.get("Id") for item in filtered], ["ep-early", "ep-late"])

    def test_year_filter_keeps_whole_episode_season_by_path_when_series_meta_missing(self):
        base_path = "/CloudNAS/115open/电视剧/国产剧/反人类暴行 (2025) {tmdb-308085}/Season 1"
        ep_early = {
            "Id": "ep-early",
            "Type": "Episode",
            "IndexNumber": 1,
            "ProductionYear": 2025,
            "Path": f"{base_path}/反人类暴行.2025.S01E01.第1集.mp4",
        }
        ep_late = {
            "Id": "ep-late",
            "Type": "Episode",
            "IndexNumber": 10,
            "Path": f"{base_path}/反人类暴行.2025.S01E10.第10集.mp4",
        }

        filtered = app_module._filter_emby_items_by_year(
            [ep_early, ep_late],
            {"mode": "exact", "year": "2025"},
        )

        self.assertEqual([item.get("Id") for item in filtered], ["ep-early", "ep-late"])

    def test_episode_group_display_year_prefers_series_folder_year(self):
        item = _episode_item("ep-1", 1)
        item["ProductionYear"] = 2026
        for source in item["MediaSources"]:
            source["Path"] = source["Path"].replace("/media/", "/media/剥茧 (2025) {tmdb-273112}/Season 1/")

        groups = app_module._build_emby_duplicate_groups([item])

        self.assertEqual(groups[0].get("year"), "2025")

    def test_duplicate_groups_keep_movies_as_individual_items(self):
        movie = {
            "Id": "movie-1",
            "Type": "Movie",
            "Name": "流浪地球",
            "ProductionYear": 2019,
            "MediaSources": [
                {"Id": "movie-1-a", "Name": "1080p", "Path": "/media/movie-1-1080.mkv"},
                {"Id": "movie-1-b", "Name": "4K", "Path": "/media/movie-1-4k.mkv"},
            ],
        }
        groups = app_module._build_emby_duplicate_groups([
            _episode_item("ep-1", 1),
            movie,
        ])

        movie_group = next((g for g in groups if g.get("key") == "movie-1"), None)
        self.assertIsNotNone(movie_group)
        self.assertEqual(movie_group.get("item_count"), 1)
        self.assertEqual(movie_group.get("count"), 2)

    def test_organize_filter_matches_media_source_rules(self):
        items = [
            {
                "Id": "movie-4k-dv",
                "Type": "Movie",
                "Name": "4K Dolby",
                "MediaSources": [{
                    "Id": "src-1",
                    "Path": "/CloudNAS/115open/movie-4k-dv.mkv",
                    "Container": "mkv",
                    "Size": 9 * 1024 * 1024 * 1024,
                    "Bitrate": 28_000_000,
                    "MediaStreams": [
                        {"Type": "Video", "Width": 3840, "Height": 2160, "Codec": "hevc", "VideoRange": "Dolby Vision"},
                        {"Type": "Audio", "Codec": "eac3", "DisplayTitle": "EAC3 Atmos"},
                    ],
                }],
            },
            {
                "Id": "movie-1080",
                "Type": "Movie",
                "Name": "1080 SDR",
                "MediaSources": [{
                    "Id": "src-2",
                    "Path": "/CloudNAS/guangya/movie-1080.mp4",
                    "Container": "mp4",
                    "Size": 2 * 1024 * 1024 * 1024,
                    "Bitrate": 8_000_000,
                    "MediaStreams": [
                        {"Type": "Video", "Width": 1920, "Height": 1080, "Codec": "h264"},
                        {"Type": "Audio", "Codec": "aac"},
                    ],
                }],
            },
        ]

        filtered = app_module._filter_emby_items_by_organize_rules(items, {
            "sources": ["/CloudNAS/115open"],
            "features": ["dolby"],
            "min_height": 2160,
            "min_size_gb": 5,
            "video_codec": "hevc",
            "audio_codec": "eac3",
            "container": "mkv",
        })

        self.assertEqual([item.get("Id") for item in filtered], ["movie-4k-dv"])

    def test_organize_scan_key_includes_rule_filter(self):
        first = app_module._emby_duplicate_scan_key("organize", ["lib"], {}, {"min_height": 1080})
        second = app_module._emby_duplicate_scan_key("organize", ["lib"], {}, {"min_height": 2160})

        self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()
