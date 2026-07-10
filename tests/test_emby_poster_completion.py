import os
import base64
import io
import tempfile
import time
import unittest
from unittest.mock import patch

import app.app as app_module


class _FakeResponse:
    def __init__(self, status_code=200, text="", content=b""):
        self.status_code = status_code
        self.text = text
        self.content = content


class _FakeCompletedProcess:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class EmbyPosterCompletionTestCase(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()
        with self.client.session_transaction() as session:
            session["logged_in"] = True

    def test_item_has_primary_image(self):
        self.assertTrue(app_module._emby_item_has_primary_image({"ImageTags": {"Primary": "tag-1"}}))
        self.assertTrue(app_module._emby_item_has_primary_image({"PrimaryImageTag": "tag-2"}))
        self.assertFalse(app_module._emby_item_has_primary_image({"ImageTags": {"Backdrop": "tag-3"}}))

    def test_fetch_poster_candidates_skips_existing_images_and_keeps_cursor(self):
        payload = {
            "TotalRecordCount": 5,
            "Items": [
                {"Id": "1", "Name": "已有", "Type": "Movie", "ImageTags": {"Primary": "tag"}},
                {"Id": "2", "Name": "缺失电影", "Type": "Movie", "ProductionYear": 2024},
                {"Id": "3", "Name": "缺失剧集", "Type": "Series", "ProductionYear": 2025},
                {"Id": "4", "Name": "稍后读取", "Type": "Movie"},
            ],
        }
        with patch.object(app_module, "_emby_request_json", return_value=(True, payload, "")) as request_mock:
            result, err = app_module._emby_fetch_poster_candidates(
                "http://emby:8096",
                "key",
                "user-1",
                result_limit=2,
            )

        self.assertEqual(err, "")
        self.assertEqual([item["id"] for item in result["items"]], ["2", "3"])
        self.assertEqual(result["scanned_count"], 3)
        self.assertEqual(result["next_start_index"], 3)
        self.assertTrue(result["has_more"])
        params = request_mock.call_args.kwargs["params"]
        self.assertEqual(params["IncludeItemTypes"], "Movie,Series,Folder")
        self.assertIn("ImageTags", params["Fields"])

    def test_fetch_poster_candidates_supports_mixed_library_folders(self):
        payload = {
            "TotalRecordCount": 1,
            "Items": [
                {"Id": "folder-1", "Name": "动作电影", "Type": "Folder"},
            ],
        }
        with patch.object(app_module, "_emby_request_json", return_value=(True, payload, "")) as request_mock:
            result, err = app_module._emby_fetch_poster_candidates(
                "http://emby:8096",
                "key",
                "user-1",
                item_type="folder",
            )

        self.assertEqual(err, "")
        self.assertEqual(result["items"][0]["id"], "folder-1")
        self.assertEqual(result["items"][0]["type_label"], "文件夹")
        self.assertEqual(request_mock.call_args.kwargs["params"]["IncludeItemTypes"], "Folder")
        self.assertIn("Path", request_mock.call_args.kwargs["params"]["Fields"])

    def test_mixed_folder_candidates_use_poster_file_instead_of_emby_image_tag(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            parent_dir = os.path.join(temp_dir, "父目录")
            child_missing_dir = os.path.join(parent_dir, "缺封面子目录")
            child_covered_dir = os.path.join(parent_dir, "已有封面子目录")
            os.makedirs(child_missing_dir)
            os.makedirs(child_covered_dir)
            with open(os.path.join(child_covered_dir, "poster.jpg"), "wb") as handle:
                handle.write(b"existing-poster")
            payload = {
                "TotalRecordCount": 3,
                "Items": [
                    {
                        "Id": "folder-parent",
                        "Name": "父目录",
                        "Type": "Folder",
                        "Path": parent_dir,
                        "ImageTags": {"Primary": "emby-generated-parent"},
                    },
                    {
                        "Id": "folder-child-missing",
                        "Name": "缺封面子目录",
                        "Type": "Folder",
                        "Path": child_missing_dir,
                        "ImageTags": {"Primary": "emby-generated-child"},
                    },
                    {
                        "Id": "folder-child-covered",
                        "Name": "已有封面子目录",
                        "Type": "Folder",
                        "Path": child_covered_dir,
                    },
                ],
            }
            with patch.object(app_module, "_emby_request_json", return_value=(True, payload, "")):
                result, err = app_module._emby_fetch_poster_candidates(
                    "http://emby:8096",
                    "key",
                    "user-1",
                    item_type="folder",
                )

        self.assertEqual(err, "")
        self.assertEqual(
            [item["id"] for item in result["items"]],
            ["folder-parent", "folder-child-missing"],
        )

    def test_landscape_candidates_check_thumb_instead_of_primary(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            folder_missing_thumb = os.path.join(temp_dir, "缺横屏")
            folder_with_thumb = os.path.join(temp_dir, "已有横屏")
            os.makedirs(folder_missing_thumb)
            os.makedirs(folder_with_thumb)
            with open(os.path.join(folder_missing_thumb, "poster.jpg"), "wb") as handle:
                handle.write(b"portrait-only")
            with open(os.path.join(folder_with_thumb, "thumb.jpg"), "wb") as handle:
                handle.write(b"landscape")
            payload = {
                "TotalRecordCount": 4,
                "Items": [
                    {
                        "Id": "movie-primary-only",
                        "Name": "只有竖屏",
                        "Type": "Movie",
                        "ImageTags": {"Primary": "primary-tag"},
                    },
                    {
                        "Id": "movie-with-thumb",
                        "Name": "已有横屏",
                        "Type": "Movie",
                        "ImageTags": {"Thumb": "thumb-tag"},
                    },
                    {
                        "Id": "folder-missing-thumb",
                        "Name": "缺横屏文件夹",
                        "Type": "Folder",
                        "Path": folder_missing_thumb,
                        "ImageTags": {"Thumb": "emby-inherited-thumb"},
                    },
                    {
                        "Id": "folder-with-thumb",
                        "Name": "已有横屏文件夹",
                        "Type": "Folder",
                        "Path": folder_with_thumb,
                    },
                ],
            }
            with patch.object(app_module, "_emby_request_json", return_value=(True, payload, "")):
                result, err = app_module._emby_fetch_poster_candidates(
                    "http://emby:8096",
                    "key",
                    "user-1",
                    image_mode="landscape",
                )

        self.assertEqual(err, "")
        self.assertEqual(
            [item["id"] for item in result["items"]],
            ["movie-primary-only", "folder-missing-thumb"],
        )

    def test_both_mode_candidates_report_only_missing_image_modes(self):
        payload = {
            "TotalRecordCount": 3,
            "Items": [
                {
                    "Id": "missing-both",
                    "Name": "两种都缺",
                    "Type": "Movie",
                },
                {
                    "Id": "missing-thumb",
                    "Name": "只缺横屏",
                    "Type": "Movie",
                    "ImageTags": {"Primary": "primary-tag"},
                },
                {
                    "Id": "complete",
                    "Name": "两种都有",
                    "Type": "Movie",
                    "ImageTags": {
                        "Primary": "primary-tag",
                        "Thumb": "thumb-tag",
                    },
                },
            ],
        }
        with patch.object(app_module, "_emby_request_json", return_value=(True, payload, "")):
            result, err = app_module._emby_fetch_poster_candidates(
                "http://emby:8096",
                "key",
                "user-1",
                image_mode="both",
            )

        self.assertEqual(err, "")
        self.assertEqual([item["id"] for item in result["items"]], ["missing-both", "missing-thumb"])
        self.assertEqual(result["items"][0]["missing_image_modes"], ["portrait", "landscape"])
        self.assertEqual(result["items"][1]["missing_image_modes"], ["landscape"])

    def test_select_folder_poster_source_uses_descendant_video(self):
        folder_payload = {
            "TotalRecordCount": 1,
            "Items": [
                {"Id": "video-1", "Name": "目录中的影片", "Type": "Video"},
            ],
        }
        detail = {
            "Id": "video-1",
            "Name": "目录中的影片",
            "Type": "Video",
            "Path": "/media/mixed/动作电影/movie.strm",
        }
        with patch.object(app_module, "_emby_request_json", return_value=(True, folder_payload, "")) as request_mock, \
             patch.object(app_module, "_emby_fetch_poster_item_detail", return_value=(detail, "")):
            result, err = app_module._emby_select_folder_poster_source(
                "http://emby:8096",
                "key",
                "user-1",
                "folder-1",
            )

        self.assertEqual(err, "")
        self.assertEqual(result["Id"], "video-1")
        params = request_mock.call_args.kwargs["params"]
        self.assertEqual(params["ParentId"], "folder-1")
        self.assertEqual(params["Recursive"], "true")
        self.assertEqual(params["IncludeItemTypes"], "Movie,Episode,Video")

    def test_fetch_poster_candidates_scans_next_page_until_missing_item(self):
        responses = [
            (
                True,
                {
                    "TotalRecordCount": 3,
                    "Items": [
                        {"Id": "1", "Type": "Movie", "ImageTags": {"Primary": "a"}},
                        {"Id": "2", "Type": "Series", "ImageTags": {"Primary": "b"}},
                    ],
                },
                "",
            ),
            (
                True,
                {
                    "TotalRecordCount": 3,
                    "Items": [{"Id": "3", "Name": "终于找到", "Type": "Movie"}],
                },
                "",
            ),
        ]
        with patch.object(app_module, "_emby_request_json", side_effect=responses) as request_mock:
            result, err = app_module._emby_fetch_poster_candidates(
                "http://emby:8096",
                "key",
                "user-1",
                result_limit=10,
            )

        self.assertEqual(err, "")
        self.assertEqual([item["id"] for item in result["items"]], ["3"])
        self.assertFalse(result["has_more"])
        self.assertIsNone(result["next_start_index"])
        self.assertEqual(request_mock.call_count, 2)
        self.assertEqual(request_mock.call_args_list[1].kwargs["params"]["StartIndex"], "2")

    def test_random_position_avoids_opening_and_credits(self):
        for _ in range(30):
            position = app_module._emby_random_poster_position(1000)
            self.assertGreaterEqual(position, 120)
            self.assertLessEqual(position, 880)
        self.assertEqual(app_module._format_emby_poster_position(3723), "1:02:03")

    def test_smart_candidate_positions_cover_middle_segments(self):
        positions = app_module._emby_poster_candidate_positions(1000, candidate_count=4)

        self.assertEqual(len(positions), 4)
        self.assertEqual(positions, sorted(positions))
        self.assertTrue(all(120 <= position <= 880 for position in positions))
        self.assertLess(positions[0], 310)
        self.assertGreater(positions[-1], 690)

    def test_create_preview_uses_highest_scored_people_candidate(self):
        target = {
            "Id": "movie-people",
            "Name": "人物优先测试",
            "Type": "Movie",
        }

        def fake_extract(_ffmpeg, _media_input, output_path, position, **_kwargs):
            with open(output_path, "wb") as handle:
                handle.write((f"frame-{position}".encode("utf-8") + b"x" * 2048))
            return True, ""

        def fake_score(path):
            if "candidate-0-1" in path:
                return {
                    "score": 10500,
                    "face_count": 1,
                    "person_count": 0,
                    "quality_score": 72,
                    "selection_label": "检测到 1 张人脸",
                }
            return {
                "score": 80,
                "face_count": 0,
                "person_count": 0,
                "quality_score": 80,
                "selection_label": "未检测到明显人物，已选择画质较优画面",
            }

        with tempfile.TemporaryDirectory() as temp_dir, \
             patch.object(app_module, "EMBY_POSTER_PREVIEW_DIR", temp_dir), \
             patch.object(app_module, "_emby_find_ffmpeg_executable", return_value="/usr/bin/ffmpeg"), \
             patch.object(app_module, "_emby_poster_media_inputs", return_value=["http://emby/video"]), \
             patch.object(app_module, "_emby_poster_runtime_seconds", return_value=1000), \
             patch.object(app_module, "_emby_poster_candidate_positions", return_value=[100.0, 200.0, 300.0]), \
             patch.object(app_module, "_emby_extract_poster_frame", side_effect=fake_extract) as extract_mock, \
             patch.object(app_module, "_emby_score_poster_candidate", side_effect=fake_score):
            preview, err = app_module._create_emby_poster_preview(
                "http://emby:8096",
                "secret",
                "user-1",
                target,
            )

        self.assertEqual(err, "")
        self.assertEqual(preview["position_seconds"], 200.0)
        self.assertEqual(preview["face_count"], 1)
        self.assertEqual(preview["candidate_count"], 3)
        self.assertEqual(preview["selection_label"], "检测到 1 张人脸")
        self.assertEqual(extract_mock.call_args_list[-1].args[3], 200.0)

    def test_stream_url_encodes_token_and_media_source(self):
        urls = app_module._emby_poster_stream_urls(
            "http://emby:8096",
            "a b&c",
            {"Id": "movie-1", "MediaSources": [{"Id": "source 1"}]},
        )
        self.assertEqual(len(urls), 2)
        self.assertIn("api_key=a+b%26c", urls[0])
        self.assertIn("MediaSourceId=source+1", urls[0])
        self.assertNotIn("a b&c", urls[0])

    def test_normalize_poster_path_mappings(self):
        mappings = app_module._normalize_emby_poster_path_mappings(
            "/media/光鸭 => /CloudNAS/guangya\n/media/115|/CloudNAS/115open"
        )
        mapping_by_source = {item["emby_path"]: item["local_path"] for item in mappings}
        self.assertEqual(mapping_by_source["/media/光鸭"], "/CloudNAS/guangya")
        self.assertEqual(mapping_by_source["/media/115"], "/CloudNAS/115open")
        self.assertIn("/media/光鸭 => /CloudNAS/guangya", app_module._emby_poster_path_mappings_text(mappings))

    def test_save_sidecar_uses_explicit_path_mapping(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            movie_dir = os.path.join(temp_dir, "电影", "2046 (2004) {tmdb-844}")
            os.makedirs(movie_dir)
            cfg = {
                "poster_path_mappings": [
                    {"emby_path": "/media/光鸭", "local_path": temp_dir},
                ],
                "duplicate_source_rules": [],
            }
            item = {
                "Id": "movie-1",
                "Type": "Movie",
                "Path": "/media/光鸭/电影/2046 (2004) {tmdb-844}/2046 (2004) - 1080p.strm",
            }

            result, err = app_module._save_emby_poster_sidecar(item, cfg, b"jpeg-content")
            repeated, repeated_err = app_module._save_emby_poster_sidecar(item, cfg, b"jpeg-content")
            _, conflict_err = app_module._save_emby_poster_sidecar(item, cfg, b"different-image")

            poster_path = os.path.join(movie_dir, "poster.jpg")
            self.assertEqual(err, "")
            self.assertEqual(result["path"], poster_path)
            with open(poster_path, "rb") as handle:
                self.assertEqual(handle.read(), b"jpeg-content")
            self.assertEqual(repeated_err, "")
            self.assertTrue(repeated["already_exists"])
            self.assertIn("避免覆盖", conflict_err)

    def test_sidecar_candidates_can_reuse_duplicate_source_rule(self):
        cfg = {
            "poster_path_mappings": [],
            "duplicate_source_rules": [{"label": "光鸭", "path": "/CloudNAS/guangya/"}],
        }
        candidates = app_module._emby_poster_sidecar_candidates(
            "/media/光鸭/电影/2046/2046.strm",
            cfg,
        )
        candidate_paths = [item["path"] for item in candidates]
        self.assertIn("/CloudNAS/guangya/电影/2046/2046.strm", candidate_paths)

    def test_save_sidecar_for_mixed_library_folder_uses_folder_itself(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            mixed_folder = os.path.join(temp_dir, "动作电影")
            os.makedirs(mixed_folder)
            item = {
                "Id": "folder-1",
                "Type": "Folder",
                "Path": mixed_folder,
            }

            result, err = app_module._save_emby_poster_sidecar(item, {}, b"folder-jpeg")

            self.assertEqual(err, "")
            self.assertEqual(result["path"], os.path.join(mixed_folder, "poster.jpg"))
            with open(result["path"], "rb") as handle:
                self.assertEqual(handle.read(), b"folder-jpeg")

    def test_save_landscape_sidecar_uses_thumb_filename(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            item = {
                "Id": "folder-1",
                "Type": "Folder",
                "Path": temp_dir,
            }

            result, err = app_module._save_emby_poster_sidecar(
                item,
                {},
                b"thumb-jpeg",
                image_mode="landscape",
            )

            self.assertEqual(err, "")
            self.assertEqual(result["filename"], "thumb.jpg")
            self.assertEqual(result["path"], os.path.join(temp_dir, "thumb.jpg"))

    def test_folder_poster_detection_uses_path_mapping(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            local_folder = os.path.join(temp_dir, "分类", "动作电影")
            os.makedirs(local_folder)
            with open(os.path.join(local_folder, "poster.jpg"), "wb") as handle:
                handle.write(b"mapped-poster")
            item = {
                "Id": "folder-1",
                "Type": "Folder",
                "Path": "/media/mixed/分类/动作电影",
            }
            cfg = {
                "poster_path_mappings": [
                    {"emby_path": "/media/mixed", "local_path": temp_dir},
                ],
            }

            self.assertTrue(app_module._emby_folder_has_poster_file(item, cfg))

    def test_emby_primary_image_path_in_strm_directory_counts_as_sidecar(self):
        item = {
            "Id": "movie-1",
            "Type": "Movie",
            "Path": "/media/光鸭/电影/2046/2046.strm",
        }
        image_info = {
            "ImageType": "Primary",
            "Path": "/media/光鸭/电影/2046/2046-poster.jpg",
        }
        self.assertTrue(app_module._emby_primary_image_is_media_sidecar(item, image_info))
        self.assertFalse(
            app_module._emby_primary_image_is_media_sidecar(
                item,
                {"ImageType": "Primary", "Path": "/config/metadata/poster.jpg"},
            )
        )

    def test_emby_primary_image_path_in_mixed_folder_counts_as_sidecar(self):
        item = {
            "Id": "folder-1",
            "Type": "Folder",
            "Path": "/media/mixed/动作电影",
        }
        image_info = {
            "ImageType": "Primary",
            "Path": "/media/mixed/动作电影/poster.jpg",
        }
        self.assertTrue(app_module._emby_primary_image_is_media_sidecar(item, image_info))
        self.assertFalse(
            app_module._emby_primary_image_is_media_sidecar(
                item,
                {
                    "ImageType": "Primary",
                    "Path": "/media/mixed/动作电影/folder.jpg",
                },
            )
        )

    def test_extract_frame_uses_two_to_three_center_crop(self):
        with patch.object(
            app_module.subprocess,
            "run",
            return_value=_FakeCompletedProcess(returncode=0),
        ) as run_mock, patch.object(app_module, "_emby_validate_poster_image", return_value=True):
            ok, err = app_module._emby_extract_poster_frame(
                "/usr/bin/ffmpeg",
                "/media/movie.mkv",
                "/tmp/poster.jpg",
                123.5,
            )

        self.assertTrue(ok)
        self.assertEqual(err, "")
        command = run_mock.call_args.args[0]
        video_filter = command[command.index("-vf") + 1]
        self.assertIn("scale=1000:1500", video_filter)
        self.assertIn("crop=1000:1500", video_filter)
        self.assertEqual(command[command.index("-map") + 1], "0:V:0")

    def test_extract_frame_supports_sixteen_to_nine_center_crop(self):
        with patch.object(
            app_module.subprocess,
            "run",
            return_value=_FakeCompletedProcess(returncode=0),
        ) as run_mock, patch.object(app_module, "_emby_validate_poster_image", return_value=True):
            ok, err = app_module._emby_extract_poster_frame(
                "/usr/bin/ffmpeg",
                "/media/movie.mkv",
                "/tmp/thumb.jpg",
                123.5,
                width=1920,
                height=1080,
            )

        self.assertTrue(ok)
        self.assertEqual(err, "")
        command = run_mock.call_args.args[0]
        video_filter = command[command.index("-vf") + 1]
        self.assertIn("scale=1920:1080", video_filter)
        self.assertIn("crop=1920:1080", video_filter)

    def test_upload_primary_image_retries_emby_prefix_and_sends_base64_body(self):
        image_bytes = b"jpeg-content"
        with patch.object(
            app_module,
            "_requests_post",
            side_effect=[_FakeResponse(404), _FakeResponse(204)],
        ) as post_mock:
            ok, err = app_module._emby_upload_primary_image(
                "http://emby:8096",
                "secret",
                "item-1",
                image_bytes,
            )

        self.assertTrue(ok)
        self.assertEqual(err, "")
        self.assertEqual(post_mock.call_count, 2)
        self.assertTrue(post_mock.call_args_list[1].args[0].endswith("/emby/Items/item-1/Images/Primary"))
        self.assertEqual(post_mock.call_args_list[1].kwargs["data"], base64.b64encode(image_bytes))
        self.assertEqual(
            post_mock.call_args_list[1].kwargs["headers"]["Content-Type"],
            "image/jpeg",
        )

    def test_upload_landscape_image_uses_emby_thumb_type(self):
        with patch.object(
            app_module,
            "_requests_post",
            return_value=_FakeResponse(204),
        ) as post_mock:
            ok, err = app_module._emby_upload_primary_image(
                "http://emby:8096",
                "secret",
                "item-1",
                b"thumb-content",
                image_type="Thumb",
            )

        self.assertTrue(ok)
        self.assertEqual(err, "")
        self.assertTrue(post_mock.call_args.args[0].endswith("/Items/item-1/Images/Thumb"))

    def test_verify_primary_image_download_checks_real_image_bytes(self):
        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (1000, 1500), color=(10, 20, 30)).save(buffer, format="JPEG")
        item = {"Id": "movie-1", "ImageTags": {"Primary": "tag-1"}}
        with patch.object(
            app_module,
            "_requests_get",
            return_value=_FakeResponse(200, content=buffer.getvalue()),
        ):
            ok, err = app_module._emby_verify_primary_image_download(
                "http://emby:8096",
                "secret",
                item,
            )

        self.assertTrue(ok)
        self.assertEqual(err, "")

    def test_verify_landscape_image_download_uses_thumb_endpoint(self):
        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (1920, 1080), color=(30, 40, 50)).save(buffer, format="JPEG")
        item = {"Id": "movie-1", "ImageTags": {"Thumb": "thumb-tag"}}
        with patch.object(
            app_module,
            "_requests_get",
            return_value=_FakeResponse(200, content=buffer.getvalue()),
        ) as get_mock:
            ok, err = app_module._emby_verify_primary_image_download(
                "http://emby:8096",
                "secret",
                item,
                image_type="Thumb",
                max_width=1920,
            )

        self.assertTrue(ok)
        self.assertEqual(err, "")
        self.assertTrue(get_mock.call_args.args[0].endswith("/Items/movie-1/Images/Thumb"))

    def test_preview_image_route_serves_file_from_preview_directory(self):
        token = "b" * 32
        with tempfile.TemporaryDirectory() as temp_dir, \
             patch.object(app_module, "EMBY_POSTER_PREVIEW_DIR", temp_dir):
            image_path = os.path.join(temp_dir, f"{token}.jpg")
            metadata_path = os.path.join(temp_dir, f"{token}.json")
            with open(image_path, "wb") as handle:
                handle.write(b"preview-jpeg")
            with open(metadata_path, "w", encoding="utf-8") as handle:
                handle.write('{"created_at": %s}' % time.time())

            response = self.client.get(f"/api/emby/poster/preview/{token}.jpg")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content_type, "image/jpeg")
        self.assertEqual(response.data, b"preview-jpeg")

    def test_poster_items_api_returns_missing_items(self):
        result = {
            "items": [{"id": "movie-1", "name": "测试电影", "type": "Movie"}],
            "scanned_count": 5,
            "total_count": 5,
            "next_start_index": None,
            "has_more": False,
        }
        runtime = {
            "base_url": "http://emby:8096",
            "api_key": "secret",
            "user_id": "user-1",
        }
        with patch.object(app_module, "load_config", return_value={}), \
             patch.object(app_module, "_resolve_emby_poster_api_runtime", return_value=(runtime, "")), \
             patch.object(app_module, "_emby_fetch_poster_candidates", return_value=(result, "")) as fetch_mock:
            response = self.client.get(
                "/api/emby/poster/items?item_type=movie&image_mode=landscape"
            )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["items"][0]["id"], "movie-1")
        self.assertEqual(fetch_mock.call_args.kwargs["image_mode"], "landscape")

    def test_preview_api_allows_folder_with_emby_primary_but_without_poster_file(self):
        runtime = {
            "base_url": "http://emby:8096",
            "api_key": "secret",
            "user_id": "user-1",
            "emby_cfg": {},
        }
        preview = {
            "token": "d" * 32,
            "item_name": "动作分类",
            "source_item_id": "video-1",
            "source_title": "示例影片",
            "position_seconds": 120,
            "position_label": "00:02:00",
            "selection_label": "检测到 2 张人脸",
            "face_count": 2,
            "candidate_count": 4,
        }
        with tempfile.TemporaryDirectory() as temp_dir, \
             patch.object(app_module, "load_config", return_value={}), \
             patch.object(app_module, "_resolve_emby_poster_api_runtime", return_value=(runtime, "")), \
             patch.object(
                 app_module,
                 "_emby_fetch_poster_item_detail",
                 return_value=({
                     "Id": "folder-1",
                     "Name": "动作分类",
                     "Type": "Folder",
                     "Path": temp_dir,
                     "ImageTags": {"Primary": "emby-inherited"},
                 }, ""),
             ), \
             patch.object(app_module, "_create_emby_poster_preview", return_value=(preview, "")) as create_mock:
            response = self.client.post(
                "/api/emby/poster/preview",
                json={"item_id": "folder-1", "image_mode": "landscape"},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["image_mode"], "landscape")
        self.assertEqual(payload["image_type"], "Thumb")
        self.assertEqual(payload["sidecar_filename"], "thumb.jpg")
        self.assertEqual(payload["selection_label"], "检测到 2 张人脸")
        self.assertEqual(payload["face_count"], 2)
        self.assertEqual(payload["candidate_count"], 4)
        create_mock.assert_called_once()
        self.assertEqual(create_mock.call_args.kwargs["image_mode"], "landscape")

    def test_apply_api_writes_preview_then_removes_cache(self):
        runtime = {
            "base_url": "http://emby:8096",
            "api_key": "secret",
            "user_id": "user-1",
        }
        metadata = {
            "item_id": "movie-1",
            "item_name": "测试电影",
            "server_signature": app_module._emby_poster_server_signature(
                runtime["base_url"], runtime["api_key"]
            ),
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            image_path = os.path.join(temp_dir, "preview.jpg")
            with open(image_path, "wb") as handle:
                handle.write(b"jpeg-content")
            with patch.object(app_module, "load_config", return_value={}), \
                 patch.object(app_module, "_load_emby_poster_preview", return_value=(metadata, image_path, "")), \
                 patch.object(app_module, "_resolve_emby_poster_api_runtime", return_value=(runtime, "")), \
                 patch.object(
                     app_module,
                     "_emby_fetch_poster_item_detail",
                     side_effect=[
                         ({"Id": "movie-1", "Name": "测试电影", "Type": "Movie", "Path": "/media/movie.strm"}, ""),
                         ({"Id": "movie-1", "Name": "测试电影", "Type": "Movie", "ImageTags": {"Primary": "tag"}}, ""),
                     ],
                 ), \
                 patch.object(
                     app_module,
                     "_save_emby_poster_sidecar",
                     return_value=({"path": "/media/movie/poster.jpg"}, ""),
                 ) as sidecar_mock, \
                 patch.object(app_module, "_emby_upload_primary_image", return_value=(True, "")) as upload_mock, \
                 patch.object(app_module, "_emby_verify_primary_image_download", return_value=(True, "")), \
                 patch.object(
                     app_module,
                     "_emby_fetch_primary_image_info",
                     return_value=({"ImageType": "Primary", "Path": "/config/metadata/poster.jpg"}, ""),
                 ), \
                 patch.object(app_module, "_update_emby_poster_preview_metadata", return_value=(metadata, "")), \
                 patch.object(app_module, "_delete_emby_poster_preview") as delete_mock:
                response = self.client.post(
                    "/api/emby/poster/apply",
                    json={"token": "a" * 32, "item_id": "movie-1"},
                )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["success"])
        sidecar_mock.assert_called_once()
        self.assertEqual(upload_mock.call_args.args[3], b"jpeg-content")
        delete_mock.assert_called_once_with("a" * 32)

    def test_apply_api_replaces_folder_emby_primary_when_poster_file_is_missing(self):
        runtime = {
            "base_url": "http://emby:8096",
            "api_key": "secret",
            "user_id": "user-1",
            "emby_cfg": {},
        }
        metadata = {
            "item_id": "folder-1",
            "item_name": "动作分类",
            "item_type": "Folder",
            "server_signature": app_module._emby_poster_server_signature(
                runtime["base_url"], runtime["api_key"]
            ),
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            folder_path = os.path.join(temp_dir, "动作分类")
            os.makedirs(folder_path)
            image_path = os.path.join(temp_dir, "preview.jpg")
            with open(image_path, "wb") as handle:
                handle.write(b"folder-jpeg-content")
            target = {
                "Id": "folder-1",
                "Name": "动作分类",
                "Type": "Folder",
                "Path": folder_path,
                "ImageTags": {"Primary": "old-emby-primary"},
            }
            verified_target = {
                **target,
                "ImageTags": {"Primary": "new-generated-primary"},
            }
            with patch.object(app_module, "load_config", return_value={}), \
                 patch.object(app_module, "_load_emby_poster_preview", return_value=(metadata, image_path, "")), \
                 patch.object(app_module, "_resolve_emby_poster_api_runtime", return_value=(runtime, "")), \
                 patch.object(
                     app_module,
                     "_emby_fetch_poster_item_detail",
                     side_effect=[(target, ""), (verified_target, "")],
                 ), \
                 patch.object(
                     app_module,
                     "_save_emby_poster_sidecar",
                     return_value=({"path": os.path.join(folder_path, "poster.jpg")}, ""),
                 ) as sidecar_mock, \
                 patch.object(app_module, "_emby_upload_primary_image", return_value=(True, "")) as upload_mock, \
                 patch.object(app_module, "_emby_verify_primary_image_download", return_value=(True, "")), \
                 patch.object(
                     app_module,
                     "_emby_fetch_primary_image_info",
                     return_value=({"ImageType": "Primary", "Path": "/config/metadata/folder.jpg"}, ""),
                 ), \
                 patch.object(app_module, "_update_emby_poster_preview_metadata", return_value=(metadata, "")), \
                 patch.object(app_module, "_delete_emby_poster_preview") as delete_mock:
                response = self.client.post(
                    "/api/emby/poster/apply",
                    json={"token": "f" * 32, "item_id": "folder-1"},
                )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["success"])
        self.assertEqual(upload_mock.call_args.args[3], b"folder-jpeg-content")
        sidecar_mock.assert_called_once()
        delete_mock.assert_called_once_with("f" * 32)

    def test_apply_api_landscape_uses_thumb_and_thumb_sidecar(self):
        runtime = {
            "base_url": "http://emby:8096",
            "api_key": "secret",
            "user_id": "user-1",
            "emby_cfg": {},
        }
        metadata = {
            "item_id": "movie-1",
            "item_name": "横屏测试",
            "item_type": "Movie",
            "image_mode": "landscape",
            "image_type": "Thumb",
            "sidecar_filename": "thumb.jpg",
            "server_signature": app_module._emby_poster_server_signature(
                runtime["base_url"], runtime["api_key"]
            ),
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            image_path = os.path.join(temp_dir, "preview.jpg")
            with open(image_path, "wb") as handle:
                handle.write(b"landscape-jpeg")
            target = {
                "Id": "movie-1",
                "Name": "横屏测试",
                "Type": "Movie",
                "Path": "/media/movie.strm",
                "ImageTags": {"Primary": "portrait-existing"},
            }
            verified_target = {
                **target,
                "ImageTags": {
                    "Primary": "portrait-existing",
                    "Thumb": "new-thumb",
                },
            }
            with patch.object(app_module, "load_config", return_value={}), \
                 patch.object(app_module, "_load_emby_poster_preview", return_value=(metadata, image_path, "")), \
                 patch.object(app_module, "_resolve_emby_poster_api_runtime", return_value=(runtime, "")), \
                 patch.object(
                     app_module,
                     "_emby_fetch_poster_item_detail",
                     side_effect=[(target, ""), (verified_target, "")],
                 ), \
                 patch.object(
                     app_module,
                     "_save_emby_poster_sidecar",
                     return_value=({"path": "/media/thumb.jpg", "filename": "thumb.jpg"}, ""),
                 ) as sidecar_mock, \
                 patch.object(app_module, "_emby_upload_primary_image", return_value=(True, "")) as upload_mock, \
                 patch.object(app_module, "_emby_verify_primary_image_download", return_value=(True, "")) as verify_mock, \
                 patch.object(
                     app_module,
                     "_emby_fetch_primary_image_info",
                     return_value=({"ImageType": "Thumb", "Path": "/config/metadata/thumb.jpg"}, ""),
                 ), \
                 patch.object(app_module, "_update_emby_poster_preview_metadata", return_value=(metadata, "")), \
                 patch.object(app_module, "_delete_emby_poster_preview"):
                response = self.client.post(
                    "/api/emby/poster/apply",
                    json={"token": "e" * 32, "item_id": "movie-1"},
                )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["success"])
        self.assertEqual(upload_mock.call_args.kwargs["image_type"], "Thumb")
        self.assertEqual(verify_mock.call_args.kwargs["image_type"], "Thumb")
        self.assertEqual(sidecar_mock.call_args.kwargs["image_mode"], "landscape")

    def test_apply_api_keeps_emby_image_when_sidecar_directory_is_unavailable(self):
        runtime = {
            "base_url": "http://emby:8096",
            "api_key": "secret",
            "user_id": "user-1",
            "emby_cfg": {},
        }
        metadata = {
            "item_id": "movie-1",
            "item_name": "测试电影",
            "server_signature": app_module._emby_poster_server_signature(
                runtime["base_url"], runtime["api_key"]
            ),
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            image_path = os.path.join(temp_dir, "preview.jpg")
            with open(image_path, "wb") as handle:
                handle.write(b"jpeg-content")
            with patch.object(app_module, "load_config", return_value={}), \
                 patch.object(app_module, "_load_emby_poster_preview", return_value=(metadata, image_path, "")), \
                 patch.object(app_module, "_resolve_emby_poster_api_runtime", return_value=(runtime, "")), \
                 patch.object(
                     app_module,
                     "_emby_fetch_poster_item_detail",
                     side_effect=[
                         ({"Id": "movie-1", "Name": "测试电影", "Type": "Movie", "Path": "/media/movie.strm"}, ""),
                         ({"Id": "movie-1", "Name": "测试电影", "Type": "Movie", "ImageTags": {"Primary": "tag"}}, ""),
                     ],
                 ), \
                 patch.object(app_module, "_emby_upload_primary_image", return_value=(True, "")), \
                 patch.object(app_module, "_emby_verify_primary_image_download", return_value=(True, "")), \
                 patch.object(
                     app_module,
                     "_emby_fetch_primary_image_info",
                     return_value=({"ImageType": "Primary", "Path": "/config/metadata/poster.jpg"}, ""),
                 ), \
                 patch.object(app_module, "_update_emby_poster_preview_metadata", return_value=({**metadata, "emby_applied_at": time.time()}, "")), \
                 patch.object(
                     app_module,
                     "_save_emby_poster_sidecar",
                     return_value=({"media_path": "/media/movie.strm"}, "目录不可写"),
                 ), \
                 patch.object(app_module, "_delete_emby_poster_preview") as delete_mock:
                response = self.client.post(
                    "/api/emby/poster/apply",
                    json={"token": "c" * 32, "item_id": "movie-1"},
                )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["success"])
        self.assertTrue(payload["partial"])
        self.assertTrue(payload["emby_updated"])
        delete_mock.assert_not_called()

    def test_poster_tab_renders_manual_completion_ui(self):
        context = {
            "base_url": "http://emby:8096",
            "has_api_key": True,
            "user_id": "user-1",
            "connection_error": "",
            "scan_duplicates": False,
            "emby_libraries": [{"id": "lib-1", "name": "电影", "type": "movies"}],
            "duplicate_scan_state": {},
            "duplicate_scan_status_url": "",
        }
        with patch.object(app_module, "load_config", return_value={}), \
             patch.object(app_module, "_build_emby_manage_context", return_value=context):
            response = self.client.get("/emby_manage?tab=poster")

        body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn('id="embyPosterPanel"', body)
        self.assertIn('id="embyPosterSearchForm"', body)
        self.assertIn("海报补全", body)
        self.assertIn("1000 × 1500", body)
        self.assertIn("保存 poster.jpg 或 thumb.jpg", body)
        self.assertIn('id="embyPosterImageMode"', body)
        self.assertIn("竖屏 + 横屏同时生成（推荐）", body)
        self.assertIn("横屏封面 · 1920 × 1080", body)
        self.assertIn("保存两种封面", body)
        self.assertIn("emby-poster-preview-switch", body)
        self.assertIn("智能优先人脸和人物", body)
        self.assertIn("仅混合库文件夹", body)
        self.assertIn("页面不会自动扫描", body)
        self.assertIn('id="embyPosterSelectAll"', body)
        self.assertIn('id="embyPosterBatchPreview"', body)
        self.assertIn('id="embyPosterBatchApply"', body)
        self.assertEqual(body.count("loadPosterItems(true, true);"), 1)


if __name__ == "__main__":
    unittest.main()
