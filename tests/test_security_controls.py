import socket
import unittest
from unittest.mock import patch

from build_seo import sanitize_article_html
from update_readme import ALLOWED_ATTACHMENT_EXTENSIONS, is_public_https_url
from indexnow_submit import sitemap_seed_urls, urls_for_changed_paths
from pathlib import Path
from tempfile import TemporaryDirectory


class SecurityControlTests(unittest.TestCase):
    def test_only_public_https_urls_are_accepted(self):
        self.assertFalse(is_public_https_url("http://example.com/file.png"))
        self.assertFalse(is_public_https_url("https://user:pass@prod-files-secure.s3.us-west-2.amazonaws.com/file.png"))
        self.assertFalse(is_public_https_url("https://cdn.example.com/file.png"))
        self.assertFalse(is_public_https_url("https://example.com:8443/file.png"))
        self.assertFalse(is_public_https_url("https://127.0.0.1/file.png"))
        self.assertFalse(is_public_https_url("https://10.0.0.8/file.png"))

    def test_dns_resolution_must_be_public_for_every_record(self):
        public_record = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        private_record = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.20", 443))

        trusted_notion_host = "https://prod-files-secure.s3.us-west-2.amazonaws.com/file.png"
        with patch("update_readme.socket.getaddrinfo", return_value=[public_record]):
            self.assertTrue(is_public_https_url(trusted_notion_host))

        with patch("update_readme.socket.getaddrinfo", return_value=[public_record, private_record]):
            self.assertFalse(is_public_https_url(trusted_notion_host))

    def test_active_content_extensions_are_not_publishable(self):
        for extension in (".html", ".htm", ".xhtml", ".js", ".mjs", ".svg", ".xml", ".css", ".md"):
            self.assertNotIn(extension, ALLOWED_ATTACHMENT_EXTENSIONS)

    def test_article_html_sanitizer_removes_active_markup(self):
        dirty = (
            '<p class="note" style="color:#ffffff;position:fixed" onclick="alert(1)">'
            'Safe <a href="javascript:alert(1)">link</a>'
            '<script>alert(1)</script><img src="https://example.com/x.png" '
            'onerror="alert(1)"></p>'
        )
        cleaned = sanitize_article_html(dirty).lower()

        self.assertIn("<p", cleaned)
        self.assertIn("style=", cleaned)
        self.assertIn("color:#ffffff", cleaned)
        self.assertNotIn("position", cleaned)
        self.assertNotIn("onclick", cleaned)
        self.assertNotIn("javascript:", cleaned)
        self.assertNotIn("<script", cleaned)
        self.assertNotIn("onerror", cleaned)
        self.assertNotIn("alert(1)", cleaned)


class IndexNowCoverageTests(unittest.TestCase):
    def test_changed_korean_and_english_pages_map_to_canonical_urls(self):
        urls = urls_for_changed_paths(
            Path("."),
            [
                "index.html",
                "blog.html",
                "en/index.html",
                "en/articles/index.html",
                "en/articles/isaac-sim-05-openusd-robot-assets-ik/index.html",
            ],
        )
        self.assertEqual(
            urls,
            [
                "https://www.sssrobotics.com/",
                "https://www.sssrobotics.com/blog.html",
                "https://www.sssrobotics.com/en/",
                "https://www.sssrobotics.com/en/articles/",
                "https://www.sssrobotics.com/en/articles/isaac-sim-05-openusd-robot-assets-ik/",
            ],
        )

    def test_sitemap_seed_includes_all_same_host_korean_and_english_urls(self):
        sitemap = """<?xml version="1.0"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>https://www.sssrobotics.com/</loc></url>
          <url><loc>https://www.sssrobotics.com/blog.html</loc></url>
          <url><loc>https://www.sssrobotics.com/en/</loc></url>
          <url><loc>https://www.sssrobotics.com/en/articles/</loc></url>
          <url><loc>https://www.sssrobotics.com/en/articles/example/</loc></url>
          <url><loc>https://www.sssrobotics.com/posts/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/</loc></url>
          <url><loc>https://other.example.com/ignore/</loc></url>
        </urlset>"""
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "sitemap.xml").write_text(sitemap, encoding="utf-8")
            urls = sitemap_seed_urls(root)

        self.assertEqual(len(urls), 6)
        self.assertIn("https://www.sssrobotics.com/en/", urls)
        self.assertIn("https://www.sssrobotics.com/en/articles/", urls)
        self.assertIn("https://www.sssrobotics.com/en/articles/example/", urls)
        self.assertNotIn("https://other.example.com/ignore/", urls)


if __name__ == "__main__":
    unittest.main()
