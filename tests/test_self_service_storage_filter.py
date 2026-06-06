import unittest

import app.app as app_module


class SelfServiceStorageFilterTestCase(unittest.TestCase):
    def test_interactive_filters_unknown_storage_when_mode_is_115(self):
        resources = [
            {
                "slug": "UNKNOWNSTORAGE0001",
                "title": "诊疗中",
                "unlock_points": 0,
            }
        ]

        built, filtered_out, unknown_count = app_module._build_self_service_interactive_resources(
            resources,
            base_url="https://hdhive.com",
            open_api_key="",
            requested_seasons=[],
            resolution_preference="",
            dolby_preference="any",
            storage_mode="115",
        )

        self.assertEqual(built, [])
        self.assertEqual(filtered_out, 1)
        self.assertEqual(unknown_count, 1)

    def test_interactive_filters_non_target_storage_by_url(self):
        resources = [
            {
                "slug": "NON115RESOURCE0002",
                "title": "诊疗中",
                "url": "https://www.123pan.com/s/demo",
                "unlock_points": 0,
            }
        ]

        built, filtered_out, unknown_count = app_module._build_self_service_interactive_resources(
            resources,
            base_url="https://hdhive.com",
            open_api_key="",
            requested_seasons=[],
            resolution_preference="",
            dolby_preference="any",
            storage_mode="115",
        )

        self.assertEqual(built, [])
        self.assertEqual(filtered_out, 1)
        self.assertEqual(unknown_count, 0)

    def test_interactive_keeps_target_storage_by_url(self):
        resources = [
            {
                "slug": "ONLY115RESOURCE003",
                "title": "诊疗中",
                "url": "https://115.com/s/demo?password=abcd",
                "unlock_points": 0,
            }
        ]

        built, filtered_out, unknown_count = app_module._build_self_service_interactive_resources(
            resources,
            base_url="https://hdhive.com",
            open_api_key="",
            requested_seasons=[],
            resolution_preference="",
            dolby_preference="any",
            storage_mode="115",
        )

        self.assertEqual(len(built), 1)
        self.assertEqual(filtered_out, 0)
        self.assertEqual(unknown_count, 0)
        self.assertEqual(built[0].get("storage_guess"), "115")

    def test_interactive_resource_includes_size_from_explicit_bytes(self):
        resources = [
            {
                "slug": "SIZE115RESOURCE004",
                "title": "测试影片",
                "url": "https://115.com/s/size-demo?password=abcd",
                "unlock_points": 0,
                "video_resolution": ["4K"],
                "size": 52226802380,
            }
        ]

        built, filtered_out, unknown_count = app_module._build_self_service_interactive_resources(
            resources,
            base_url="https://hdhive.com",
            open_api_key="",
            requested_seasons=[],
            resolution_preference="",
            dolby_preference="any",
            storage_mode="115",
        )

        self.assertEqual(len(built), 1)
        self.assertEqual(filtered_out, 0)
        self.assertEqual(unknown_count, 0)
        self.assertEqual(built[0].get("size_text"), "48.6 GB")
        self.assertIn("体积: 48.6 GB", built[0].get("detail"))
        self.assertIn("48.6 GB", built[0].get("summary"))

    def test_interactive_resource_extracts_size_from_title(self):
        resources = [
            {
                "slug": "TITLE115RESOURCE05",
                "title": "测试影片 2026 4K 48.66GB",
                "url": "https://115.com/s/title-size-demo?password=abcd",
                "unlock_points": 0,
            }
        ]

        built, filtered_out, unknown_count = app_module._build_self_service_interactive_resources(
            resources,
            base_url="https://hdhive.com",
            open_api_key="",
            requested_seasons=[],
            resolution_preference="",
            dolby_preference="any",
            storage_mode="115",
        )

        self.assertEqual(len(built), 1)
        self.assertEqual(filtered_out, 0)
        self.assertEqual(unknown_count, 0)
        self.assertEqual(built[0].get("size_text"), "48.66 GB")
        self.assertIn("体积: 48.66 GB", built[0].get("detail"))


if __name__ == "__main__":
    unittest.main()
