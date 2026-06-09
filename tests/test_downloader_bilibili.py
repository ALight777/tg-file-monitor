import os
import tempfile
import unittest
from unittest.mock import patch

from app.downloader_module import Downloader


class DownloaderBilibiliTestCase(unittest.TestCase):
    def test_bilibili_url_detection_includes_short_links(self):
        downloader = Downloader()

        self.assertTrue(downloader._is_bilibili_url("https://www.bilibili.com/video/BV1xx411c7mD"))
        self.assertTrue(downloader._is_bilibili_url("https://b23.tv/abc123"))
        self.assertTrue(downloader._is_bilibili_url("https://m.bilibili.com/video/BV1xx411c7mD"))
        self.assertFalse(downloader._is_bilibili_url("https://example.com/video/BV1xx411c7mD"))

    def test_bilibili_url_candidates_include_mobile_fallback(self):
        downloader = Downloader()

        candidates = downloader._build_bilibili_url_candidates(
            "https://www.bilibili.com/video/BV1xx411c7mD?p=1"
        )

        self.assertEqual(candidates[0], "https://www.bilibili.com/video/BV1xx411c7mD")
        self.assertEqual(candidates[1], "https://m.bilibili.com/video/BV1xx411c7mD")
        self.assertEqual(candidates[2], "https://www.bilibili.com/video/BV1xx411c7mD?p=1")

    def test_bilibili_url_normalization_strips_tracking_query(self):
        downloader = Downloader()

        normalized = downloader._normalize_bilibili_url(
            "https://www.bilibili.com/video/BV16woRBfEsH/?spm_id_from=333.1007.tianma.1-1-1.click"
        )

        self.assertEqual(normalized, "https://www.bilibili.com/video/BV16woRBfEsH")

    def test_bilibili_ie_key_for_canonical_video_url(self):
        downloader = Downloader()

        ie_key = downloader._bilibili_ie_key_for_url(
            "https://www.bilibili.com/video/BV16woRBfEsH"
        )

        self.assertEqual(ie_key, "BiliBili")

    def test_bilibili_ie_key_is_not_forced_for_mobile_fallback(self):
        downloader = Downloader()

        ie_key = downloader._bilibili_ie_key_for_url("https://m.bilibili.com/video/BV16woRBfEsH")

        self.assertEqual(ie_key, "")

    def test_bilibili_download_uses_platform_headers_and_format(self):
        downloader = Downloader()
        seen_opts = []
        seen_urls = []
        seen_ie_keys = []

        class FakeYDL:
            def __init__(self, opts):
                seen_opts.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def extract_info(self, url, download=True, ie_key=None):
                seen_urls.append(url)
                seen_ie_keys.append(ie_key)
                return {"title": "Bili Video", "id": "BV1xx411c7mD", "webpage_url": url}

        with tempfile.TemporaryDirectory() as tmpdir, \
             patch.object(downloader, "_ensure_ffmpeg_tools", return_value=("/usr/bin/ffmpeg", "/usr/bin/ffprobe")), \
             patch("app.downloader_module.yt_dlp.YoutubeDL", FakeYDL), \
             patch.object(downloader, "_process_info", return_value=os.path.join(tmpdir, "bili.mp4")):
            result = downloader.download_video(
                "https://www.bilibili.com/video/BV1xx411c7mD/?spm_id_from=333.1007.tianma.1-1-1.click",
                tmpdir,
                quality_mode_override="fast_compatible",
            )

        self.assertTrue(result.endswith("bili.mp4"))
        self.assertEqual(seen_urls[0], "https://www.bilibili.com/video/BV1xx411c7mD")
        self.assertEqual(seen_ie_keys[0], "BiliBili")
        self.assertEqual(seen_opts[0]["format"], "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best")
        self.assertEqual(seen_opts[0]["http_headers"]["Referer"], "https://www.bilibili.com/")
        self.assertEqual(
            seen_opts[0]["http_headers"]["Accept"],
            "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
        )
        self.assertNotIn("Origin", seen_opts[0]["http_headers"])

    def test_instagram_login_required_error_keeps_instagram_context(self):
        downloader = Downloader()

        class FakeYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def extract_info(self, url, download=True, ie_key=None):
                raise Exception("ERROR: [Instagram] Login required. Use --cookies-from-browser or --cookies")

        with tempfile.TemporaryDirectory() as tmpdir, \
             patch.object(downloader, "_ensure_ffmpeg_tools", return_value=("/usr/bin/ffmpeg", "/usr/bin/ffprobe")), \
             patch("app.downloader_module.yt_dlp.YoutubeDL", FakeYDL):
            result = downloader.download_video(
                "https://www.instagram.com/reel/DYu3_Z_sl9C/",
                tmpdir,
            )

        self.assertIsNone(result)
        self.assertEqual(downloader.get_last_source_platform(), "instagram")
        self.assertTrue(downloader.is_cookies_required_error())
        self.assertIn("Instagram 需要登录态 Cookies", downloader.get_last_error())
        self.assertNotIn("YouTube 需要登录态", downloader.get_last_error())

    def test_instagram_sensitive_content_error_is_classified(self):
        downloader = Downloader()
        downloader.last_source_platform = "instagram"
        downloader.last_error_message = "ERROR: [Instagram] DY_UfWKSiuF: 此内容可能为不当内容：不适用于部分受众。"

        self.assertTrue(downloader.is_platform_content_restricted_error())
        self.assertFalse(downloader.is_cookies_required_error())

    def test_cookie_header_includes_httponly_netscape_rows(self):
        downloader = Downloader()
        with tempfile.TemporaryDirectory() as tmpdir:
            cookies_path = os.path.join(tmpdir, "cookies.txt")
            with open(cookies_path, "w", encoding="utf-8") as f:
                f.write("# Netscape HTTP Cookie File\n")
                f.write("#HttpOnly_.threads.net\tTRUE\t/\tTRUE\t1815487215\tsessionid\tthreads-session\n")
                f.write(".threads.net\tTRUE\t/\tTRUE\t1815487215\tcsrftoken\tthreads-csrf\n")
                f.write(".youtube.com\tTRUE\t/\tTRUE\t1815479847\tSID\tyoutube-value\n")

            header = downloader._build_cookie_header_for_domains(cookies_path, ["threads.net"])

        self.assertIn("sessionid=threads-session", header)
        self.assertIn("csrftoken=threads-csrf", header)
        self.assertNotIn("youtube-value", header)

    def test_full_range_video_transcode_sets_telegram_safe_color_metadata(self):
        downloader = Downloader()
        downloader.ffmpeg_path = "/usr/bin/ffmpeg"
        commands = []

        source_probe = {
            "video_stream": {"duration": "1.0"},
            "audio_stream": None,
            "vcodec": "h264",
            "pix_fmt": "yuvj420p",
            "color_range": "pc",
            "sar": "1:1",
            "dar": "9:16",
            "width": 720,
            "height": 1280,
            "rotation": 0,
        }
        fixed_probe = {
            "video_stream": {"duration": "1.0"},
            "audio_stream": None,
            "vcodec": "h264",
            "pix_fmt": "yuv420p",
            "color_range": "tv",
            "sar": "1:1",
            "dar": "9:16",
            "width": 720,
            "height": 1280,
            "rotation": 0,
        }

        def fake_run(cmd, check=True, capture_output=True, text=True):
            commands.append(cmd)
            with open(cmd[-1], "wb") as f:
                f.write(b"fixed-video")
            return object()

        with tempfile.TemporaryDirectory() as tmpdir:
            source_path = os.path.join(tmpdir, "source.mp4")
            with open(source_path, "wb") as f:
                f.write(b"source-video")
            with patch.object(downloader, "_probe_media_streams", side_effect=[source_probe, fixed_probe]), \
                 patch("app.downloader_module.subprocess.run", side_effect=fake_run):
                fixed_path = downloader._maybe_make_telegram_compatible(source_path)

        self.assertTrue(fixed_path.endswith(".tgfix.mp4"))
        self.assertEqual(len(commands), 1)
        cmd_text = " ".join(str(part) for part in commands[0])
        self.assertIn("scale=720:1280:in_range=pc:out_range=tv", cmd_text)
        self.assertIn("-colorspace bt709", cmd_text)
        self.assertIn("-color_primaries bt709", cmd_text)
        self.assertIn("-color_trc bt709", cmd_text)
        self.assertIn("-color_range tv", cmd_text)
        self.assertIn("colorprim=bt709:transfer=bt709:colormatrix=bt709:range=tv", cmd_text)


if __name__ == "__main__":
    unittest.main()
