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


if __name__ == "__main__":
    unittest.main()
