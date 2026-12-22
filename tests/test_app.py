import os
import unittest
from unittest.mock import MagicMock, patch

import app as app_module


class TestTikTokMp3App(unittest.TestCase):
    def setUp(self):
        app_module.app.config["TESTING"] = True
        self.client = app_module.app.test_client()
        with app_module._rate_lock:
            app_module._rate_buckets.clear()

    def test_home_page_and_security_headers(self):
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        body = res.get_data(as_text=True)
        self.assertIn('dir="rtl"', body)
        self.assertIn("حوّل فيديو TikTok إلى MP3", body)
        self.assertEqual(res.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(res.headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(res.headers.get("Referrer-Policy"), "no-referrer")

    def test_health_endpoint(self):
        res = self.client.get("/health")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data["status"], "ok")
        self.assertIsInstance(data["ffmpeg"], bool)

    def test_robots_txt(self):
        with patch.dict(os.environ, {"SITE_URL": "https://tiktok-mp3.onrender.com"}):
            res = self.client.get("/robots.txt")
        self.assertEqual(res.status_code, 200)
        body = res.get_data(as_text=True)
        self.assertIn("User-agent: *", body)
        self.assertIn("Sitemap: https://tiktok-mp3.onrender.com/sitemap.xml", body)

    def test_sitemap_and_seo_tags(self):
        with patch.dict(
            os.environ,
            {
                "SITE_URL": "https://tiktok-mp3.onrender.com/",
                "GOOGLE_SITE_VERIFICATION": "abc123verify",
            },
        ):
            sm = self.client.get("/sitemap.xml")
            home = self.client.get("/")

        self.assertEqual(sm.status_code, 200)
        self.assertEqual(sm.mimetype, "application/xml")
        xml_body = sm.get_data(as_text=True)
        self.assertIn("<urlset", xml_body)
        self.assertIn("<loc>https://tiktok-mp3.onrender.com/</loc>", xml_body)

        html_body = home.get_data(as_text=True)
        self.assertIn('<link rel="canonical" href="https://tiktok-mp3.onrender.com/">', html_body)
        self.assertEqual(html_body.count('name="google-site-verification"'), 1)
        self.assertIn('name="google-site-verification" content="abc123verify"', html_body)
        self.assertIn(
            'property="og:image" content="https://tiktok-mp3.onrender.com/static/og-image.jpg"',
            html_body,
        )
        self.assertIn('name="twitter:card" content="summary_large_image"', html_body)
        self.assertIn(
            'name="twitter:image" content="https://tiktok-mp3.onrender.com/static/og-image.jpg"',
            html_body,
        )
        self.assertIn('"@type": "WebApplication"', html_body)
        self.assertIn('"@type": "FAQPage"', html_body)

        with patch.dict(os.environ, {"SITE_URL": "https://tiktok-mp3.onrender.com"}, clear=False):
            os.environ.pop("GOOGLE_SITE_VERIFICATION", None)
            default_home = self.client.get("/")
        default_body = default_home.get_data(as_text=True)
        self.assertEqual(default_body.count('name="google-site-verification"'), 1)
        self.assertIn(
            f'content="{app_module.DEFAULT_GOOGLE_SITE_VERIFICATION}"',
            default_body,
        )

        og_res = self.client.get("/static/og-image.jpg")
        try:
            self.assertEqual(og_res.status_code, 200)
            self.assertEqual(og_res.mimetype, "image/jpeg")
        finally:
            og_res.close()

    def test_url_validation(self):
        valid_cases = [
            "https://www.tiktok.com/@creator/video/7123456789",
            "https://vt.tiktok.com/ZS12345/",
            "https://vm.tiktok.com/ZM12345/",
            "شاهد هذا المقطع https://vt.tiktok.com/ZS98765/ رائع!",
            "m.tiktok.com/v/7123456789.html",
        ]
        for raw in valid_cases:
            url, err = app_module.extract_and_validate_tiktok_url(raw)
            self.assertIsNone(err, f"Expected valid for {raw!r}, got {err!r}")
            self.assertTrue(url.startswith(("http://", "https://")))

        invalid_cases = [
            "",
            None,
            "   ",
            "https://example.com/video/123",
            "https://eviltiktok.com/@user/video/123",
            "https://user:pass@www.tiktok.com/@user/video/123",
            "https://www.tiktok.com/",
            "file:///etc/passwd",
            "javascript:alert(1)",
        ]
        for raw in invalid_cases:
            url, err = app_module.extract_and_validate_tiktok_url(raw)
            self.assertIsNone(url, f"Expected invalid for {raw!r}, got {url!r}")
            self.assertIsNotNone(err)

    def test_sanitize_filename_and_duration(self):
        self.assertEqual(app_module.sanitize_filename('أغنية / رائعة:*?"<>|'), "أغنية رائعة.mp3")
        self.assertEqual(app_module.sanitize_filename(""), "tiktok-audio.mp3")
        self.assertEqual(app_module.format_duration(45), "0:45")
        self.assertEqual(app_module.format_duration(125), "2:05")
        self.assertEqual(app_module.format_duration(3665), "1:01:05")
        self.assertEqual(app_module.format_duration(None), "غير محدد")

    def test_api_info_rejects_invalid_url(self):
        res = self.client.post("/api/info", json={"url": "https://example.com/foo"})
        self.assertEqual(res.status_code, 400)
        self.assertIn("error", res.get_json())

    def test_api_info_success_mocked(self):
        fake_info = {
            "id": "123456",
            "title": "مقطع تجريبي جميل",
            "uploader": "creator_ar",
            "duration": 38,
            "thumbnail": "https://p16-sign.tiktokcdn.com/thumb.jpg",
        }
        mock_ydl = MagicMock()
        mock_ydl.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.return_value = fake_info

        with patch("app.yt_dlp.YoutubeDL", return_value=mock_ydl):
            res = self.client.post(
                "/api/info", json={"url": "https://www.tiktok.com/@creator_ar/video/123456"}
            )
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data["title"], "مقطع تجريبي جميل")
        self.assertEqual(data["duration_formatted"], "0:38")
        self.assertEqual(data["uploader"], "creator_ar")

    def test_api_info_rejects_long_video(self):
        fake_info = {"id": "9", "title": "long", "duration": 9999}
        mock_ydl = MagicMock()
        mock_ydl.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.return_value = fake_info

        with patch("app.yt_dlp.YoutubeDL", return_value=mock_ydl):
            res = self.client.post(
                "/api/info", json={"url": "https://www.tiktok.com/@a/video/9"}
            )
        self.assertEqual(res.status_code, 422)
        self.assertIn("دقيقة", res.get_json()["error"])

    def test_convert_without_ffmpeg_returns_503(self):
        with patch("app.shutil.which", return_value=None):
            res = self.client.post(
                "/convert",
                json={"url": "https://www.tiktok.com/@a/video/1", "quality": "192"},
            )
        self.assertEqual(res.status_code, 503)
        self.assertIn("FFmpeg", res.get_json()["error"])

    def test_convert_success_mocked_and_cleans_temp_dir(self):
        captured_dirs = []

        def fake_ydl_factory(opts):
            outtmpl = opts["outtmpl"]
            job_dir = os.path.dirname(outtmpl)
            captured_dirs.append(job_dir)
            mock_ydl = MagicMock()
            mock_ydl.__enter__.return_value = mock_ydl

            def fake_extract(url, download=True):
                with open(os.path.join(job_dir, "audio.mp3"), "wb") as f:
                    f.write(b"ID3FAKE_MP3_DATA")
                return {"title": "صوت تجريبي", "duration": 15}

            mock_ydl.extract_info.side_effect = fake_extract
            return mock_ydl

        with patch("app.shutil.which", return_value="/usr/bin/ffmpeg"), patch(
            "app.yt_dlp.YoutubeDL", side_effect=fake_ydl_factory
        ):
            res = self.client.post(
                "/convert",
                json={"url": "https://www.tiktok.com/@a/video/1", "quality": "320"},
            )
        try:
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.mimetype, "audio/mpeg")
            self.assertEqual(res.data, b"ID3FAKE_MP3_DATA")
        finally:
            res.close()
        self.assertEqual(len(captured_dirs), 1)
        self.assertFalse(os.path.exists(captured_dirs[0]), "Temp job directory should be deleted after sending")

    def test_rate_limit(self):
        with patch.object(app_module, "INFO_RATE_LIMIT", 2):
            r1 = self.client.post("/api/info", json={"url": "bad"})
            r2 = self.client.post("/api/info", json={"url": "bad"})
            r3 = self.client.post("/api/info", json={"url": "bad"})
        self.assertEqual(r1.status_code, 400)
        self.assertEqual(r2.status_code, 400)
        self.assertEqual(r3.status_code, 429)


if __name__ == "__main__":
    unittest.main()
