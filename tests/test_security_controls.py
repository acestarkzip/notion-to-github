import socket
import unittest
from unittest.mock import patch

from build_seo import sanitize_article_html
from update_readme import (
    ALLOWED_ATTACHMENT_EXTENSIONS,
    download_notion_file,
    is_public_https_url,
    render_file_block,
    render_media_block_html,
)
from privacy_assets import (
    SUPPRESSED_PUBLIC_ASSET,
    SUPPRESSED_PUBLIC_IMAGE_BLOB_SHA1S,
    git_blob_sha1_from_file,
    remove_suppressed_public_assets,
    remove_suppressed_public_assets_recursively,
)
from indexnow_submit import sitemap_seed_urls, urls_for_changed_paths
from pathlib import Path
from tempfile import TemporaryDirectory


class SecurityControlTests(unittest.TestCase):
    def test_git_blob_sha1_uses_the_git_object_header(self):
        with TemporaryDirectory() as temp_dir:
            sample = Path(temp_dir) / "sample.bin"
            sample.write_bytes(b"test")
            self.assertEqual(
                git_blob_sha1_from_file(sample, 4),
                "30d74d258442c7c65512eafab474568dd706c430",
            )

    def test_reviewed_public_image_blobs_are_denied(self):
        self.assertEqual(
            SUPPRESSED_PUBLIC_IMAGE_BLOB_SHA1S,
            {
                "59b6159076f0cdbeb07356cc30836bc06de6ad1c",
                "6fdb44a264e5b2dfcf713e3200874126d7898cf6",
                "b8c1398c547a60af6a53d791f15b08a62a4b02e3",
            },
        )

    def test_merge_cleanup_removes_only_exact_reviewed_images(self):
        with TemporaryDirectory() as temp_dir:
            asset_dir = Path(temp_dir)
            private_image = asset_dir / "01_private.png"
            ordinary_image = asset_dir / "02_ordinary.png"
            private_image.write_bytes(b"private")
            ordinary_image.write_bytes(b"ordinary")

            with patch(
                "privacy_assets.git_blob_sha1_from_file",
                side_effect=[
                    "59b6159076f0cdbeb07356cc30836bc06de6ad1c",
                    "0000000000000000000000000000000000000000",
                ],
            ):
                removed = remove_suppressed_public_assets(asset_dir)

            self.assertEqual(removed, [private_image])
            self.assertFalse(private_image.exists())
            self.assertTrue(ordinary_image.exists())

    def test_recursive_privacy_sweep_removes_duplicate_images_and_markdown_references(self):
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "TIL"
            old_page_dir = root / "2026" / "11" / "old-title_assets"
            duplicate_page_dir = root / "2026" / "11" / "duplicate-title_assets"
            old_page_dir.mkdir(parents=True)
            duplicate_page_dir.mkdir(parents=True)

            private_a = old_page_dir / "01_private.png"
            private_b = duplicate_page_dir / "01_private.png"
            ordinary = old_page_dir / "02_ordinary.png"
            for path in (private_a, private_b):
                path.write_bytes(b"same-reviewed-private-image")
            ordinary.write_bytes(b"ordinary-image")

            private_digest = git_blob_sha1_from_file(private_a)
            old_markdown = root / "2026" / "11" / "old-title.md"
            duplicate_markdown = root / "2026" / "11" / "duplicate-title.md"
            ordinary_ref = '<p class="notion-image"><img src="./old-title_assets/02_ordinary.png"></p>\n'
            old_markdown.write_text(
                '# Old post\n\n'
                '<p class="notion-image"><img src="./old-title_assets/01_private.png"></p>\n'
                + ordinary_ref,
                encoding="utf-8",
            )
            gallery = old_page_dir / "README.md"
            gallery.write_text(
                '# Image gallery\n\n'
                'Intro text\n\n'
                '## Private screenshot\n\n'
                '[![private](./01_private.png)](source.png)\n\n'
                '`01_private.png`\n\n'
                '## Ordinary screenshot\n\n'
                '[![ordinary](./02_ordinary.png)](source.png)\n\n'
                '`02_ordinary.png`\n',
                encoding="utf-8",
            )
            duplicate_markdown.write_text(
                '# Duplicate post\n\n'
                '[![private](./duplicate-title_assets/01_private.png)](source.png)\n',
                encoding="utf-8",
            )

            with patch("privacy_assets.SUPPRESSED_PUBLIC_IMAGE_BLOB_SHA1S", {private_digest}):
                removed = remove_suppressed_public_assets_recursively(root)

            self.assertEqual(removed, [private_b, private_a])
            self.assertFalse(private_a.exists())
            self.assertFalse(private_b.exists())
            self.assertTrue(ordinary.is_file())
            self.assertNotIn("01_private.png", old_markdown.read_text(encoding="utf-8"))
            self.assertIn("02_ordinary.png", old_markdown.read_text(encoding="utf-8"))
            self.assertNotIn("01_private.png", duplicate_markdown.read_text(encoding="utf-8"))
            gallery_text = gallery.read_text(encoding="utf-8")
            self.assertNotIn("Private screenshot", gallery_text)
            self.assertNotIn("01_private.png", gallery_text)
            self.assertIn("Ordinary screenshot", gallery_text)
            self.assertIn("02_ordinary.png", gallery_text)
            self.assertIn("Intro text", gallery_text)

    def test_suppressed_image_blocks_are_not_replaced_with_notion_urls(self):
        block = {
            "id": "reviewed-image-block",
            "image": {
                "file": {"url": "https://files.example.com/sensitive.png"},
                "caption": [],
                "name": "sensitive.png",
            },
        }
        with TemporaryDirectory() as temp_dir:
            with patch("update_readme.download_notion_file", return_value=SUPPRESSED_PUBLIC_ASSET):
                markdown_output = render_file_block(
                    block, "image", Path(temp_dir), asset_index=1, context_label="Reviewed image"
                )
                html_output = render_media_block_html(
                    block, "image", Path(temp_dir), asset_counter=[0]
                )
        self.assertEqual(markdown_output, "")
        self.assertEqual(html_output, "")

    def test_failed_image_download_is_omitted_instead_of_falling_back_to_source_url(self):
        with TemporaryDirectory() as temp_dir:
            with (
                patch("update_readme.DOWNLOAD_NOTION_FILES", True),
                patch("update_readme.is_public_https_url", return_value=True),
                patch("update_readme.SESSION.get", side_effect=OSError("network unavailable")),
            ):
                result = download_notion_file(
                    "https://files.example.com/sensitive.png",
                    "unverified-image-block",
                    Path(temp_dir),
                    "sensitive.png",
                    asset_index=1,
                    asset_kind="image",
                )

        self.assertEqual(result, SUPPRESSED_PUBLIC_ASSET)
        self.assertEqual(list(Path(temp_dir).glob("*.png")), [])

    def test_non_image_download_failure_keeps_existing_fallback_behavior(self):
        with TemporaryDirectory() as temp_dir:
            with (
                patch("update_readme.DOWNLOAD_NOTION_FILES", True),
                patch("update_readme.is_public_https_url", return_value=True),
                patch("update_readme.SESSION.get", side_effect=OSError("network unavailable")),
            ):
                result = download_notion_file(
                    "https://files.example.com/document.pdf",
                    "ordinary-file-block",
                    Path(temp_dir),
                    "document.pdf",
                    asset_index=1,
                    asset_kind="file",
                )

        self.assertIsNone(result)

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
