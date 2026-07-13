import unittest
from unittest.mock import patch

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

    def test_split_movie_versions_are_fast_filter_candidates(self):
        items = [
            {
                "Id": f"movie-{idx}",
                "Type": "Movie",
                "Name": "志愿军：浴血和平",
                "ProductionYear": 2025,
                "ProviderIds": {"Tmdb": "12345"},
                "MediaSources": [{"Id": f"src-{idx}", "Path": f"/media/version-{idx}.mkv"}],
            }
            for idx in range(2)
        ]

        candidates = app_module._emby_duplicate_candidate_items(items)

        self.assertEqual([item.get("Id") for item in candidates], ["movie-0", "movie-1"])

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

    def test_duplicate_groups_merge_split_movie_items_by_provider_id(self):
        items = [
            {
                "Id": f"movie-{idx}",
                "Type": "Movie",
                "Name": "志愿军：浴血和平",
                "ProductionYear": 2025,
                "ProviderIds": {"Tmdb": "12345"},
                "MediaSources": [{
                    "Id": f"src-{idx}",
                    "Name": "4K" if idx else "1080p",
                    "Path": f"/media/version-{idx}.mkv",
                }],
            }
            for idx in range(2)
        ]

        groups = app_module._build_emby_duplicate_groups(items)

        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].get("item_count"), 1)
        self.assertEqual(groups[0].get("count"), 2)
        sources = groups[0]["items"][0]["sources"]
        self.assertEqual({source.get("item_id") for source in sources}, {"movie-0", "movie-1"})

    def test_duplicate_groups_merge_split_movie_items_by_title_and_year(self):
        items = [
            {
                "Id": f"movie-{idx}",
                "Type": "Movie",
                "Name": "Same Movie",
                "ProductionYear": 2025,
                "Path": f"/media/same-movie-{idx}.mkv",
            }
            for idx in range(2)
        ]

        groups = app_module._build_emby_duplicate_groups(items)

        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].get("count"), 2)

    def test_duplicate_groups_do_not_merge_same_title_from_different_years(self):
        items = [
            {
                "Id": f"movie-{year}",
                "Type": "Movie",
                "Name": "Same Movie",
                "ProductionYear": year,
                "Path": f"/media/same-movie-{year}.mkv",
            }
            for year in (2024, 2025)
        ]

        self.assertEqual(app_module._build_emby_duplicate_groups(items), [])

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

    def test_organize_filter_finds_media_without_details_and_size(self):
        invalid = {
            "Id": "invalid-1",
            "Type": "Movie",
            "Name": "失效媒体",
            "Path": "/CloudNAS/123/invalid.mp4",
            "MediaSources": [{
                "Id": "invalid-source",
                "Path": "/CloudNAS/123/invalid.mp4",
                "Size": 0,
                "MediaStreams": [],
            }],
        }
        valid_by_stream = {
            "Id": "valid-stream",
            "Type": "Movie",
            "Name": "有媒体流",
            "MediaSources": [{
                "Id": "valid-stream-source",
                "Path": "/media/valid-stream.mp4",
                "Size": 0,
                "MediaStreams": [{"Type": "Video", "Codec": "h264", "Width": 1920, "Height": 1080}],
            }],
        }
        valid_by_size = {
            "Id": "valid-size",
            "Type": "Movie",
            "Name": "有文件大小",
            "Path": "/media/valid-size.mp4",
            "Size": 1024 * 1024,
        }

        filtered = app_module._filter_emby_items_by_organize_rules(
            [invalid, valid_by_stream, valid_by_size],
            {"features": ["missing-media-data"]},
        )

        self.assertEqual([item.get("Id") for item in filtered], ["invalid-1"])

    def test_organize_filter_finds_exact_duplicate_file_sizes(self):
        shared_size = 7_654_321_987
        items = [
            {
                "Id": "same-a",
                "Type": "Movie",
                "Name": "相同大小 A",
                "MediaSources": [{"Id": "source-a", "Path": "/media/a.mkv", "Size": shared_size}],
            },
            {
                "Id": "same-b",
                "Type": "Movie",
                "Name": "相同大小 B",
                "MediaSources": [{"Id": "source-b", "Path": "/media/b.mkv", "Size": shared_size}],
            },
            {
                "Id": "unique",
                "Type": "Movie",
                "Name": "唯一大小",
                "MediaSources": [{"Id": "source-c", "Path": "/media/c.mkv", "Size": shared_size + 1}],
            },
            {
                "Id": "unknown-size",
                "Type": "Movie",
                "Name": "无大小",
                "MediaSources": [{"Id": "source-d", "Path": "/media/d.mkv", "Size": 0}],
            },
        ]

        filtered = app_module._filter_emby_items_by_organize_rules(
            items,
            {"features": ["duplicate-size"]},
        )

        self.assertEqual([item.get("Id") for item in filtered], ["same-a", "same-b"])

    def test_direct_path_media_keeps_root_details_and_can_be_deleted(self):
        details = app_module._emby_media_source_details({
            "Id": "movie-direct",
            "Type": "Movie",
            "Path": "/media/direct.mp4",
            "Size": 2 * 1024 * 1024,
            "Bitrate": 5_000_000,
            "Container": "mp4",
            "MediaStreams": [{"Type": "Video", "Codec": "h264", "Width": 1280, "Height": 720}],
        })

        self.assertEqual(details[0].get("resolution"), "1280x720")
        self.assertEqual(details[0].get("video_codec"), "H264")
        self.assertTrue(details[0].get("size"))
        self.assertEqual(details[0].get("action"), "item")

    def test_organize_groups_are_not_truncated_at_one_thousand(self):
        items = [
            {
                "Id": f"movie-{idx}",
                "Type": "Movie",
                "Name": f"Movie {idx}",
                "Path": f"/media/movie-{idx}.mp4",
            }
            for idx in range(1005)
        ]

        groups = app_module._build_emby_organize_groups(items)

        self.assertEqual(len(groups), 1005)

    def test_invalid_media_enrichment_marks_confirmed_without_additional_parts(self):
        item = {
            "Id": "invalid-1",
            "Type": "Movie",
            "Name": "失效媒体",
            "Path": "/media/invalid.mp4",
        }
        detail = dict(item)

        with patch.object(app_module, "_emby_fetch_item_detail_for_versions", return_value=(detail, "")), \
             patch.object(app_module, "_emby_fetch_additional_parts_for_versions") as fetch_parts:
            enriched, error = app_module._emby_enrich_items_with_version_details(
                "http://emby",
                "key",
                "user",
                [item],
                include_additional_parts=False,
            )

        self.assertEqual(error, "")
        self.assertTrue(enriched[0].get("__version_detail_fetched"))
        fetch_parts.assert_not_called()

    def test_organize_scan_key_includes_rule_filter(self):
        first = app_module._emby_duplicate_scan_key("organize", ["lib"], {}, {"min_height": 1080})
        second = app_module._emby_duplicate_scan_key("organize", ["lib"], {}, {"min_height": 2160})

        self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()
