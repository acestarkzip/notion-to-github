import json
import tempfile
import unittest
from pathlib import Path

import build_seo


class TestReadableArticleSlugMigration(unittest.TestCase):
    def test_generates_readable_technical_slug(self):
        page_id = "422d9e129df780f584bae0693319b79e"
        post = {
            "title": "Isaac Sim #03 | 카메라·LiDAR 센서 구성과 ROS 2 실시간 연동",
            "tags": ["Isaac Sim", "ROS 2"],
        }

        slug = build_seo.generate_article_slug(post, page_id)

        self.assertTrue(build_seo.is_valid_article_slug(slug))
        self.assertIn("isaac-sim", slug)
        self.assertIn("camera", slug)
        self.assertIn("lidar", slug)
        self.assertIn("ros2", slug)
        self.assertNotIn(page_id, slug)

    def test_slug_map_keeps_existing_slug_after_title_change(self):
        page_id = "422d9e129df780f584bae0693319b79e"
        with tempfile.TemporaryDirectory() as temp_dir:
            site_root = Path(temp_dir)
            first_post = {
                "notion_page_id": page_id,
                "title": "Isaac Sim #03 | 카메라 센서 구성",
                "tags": ["Isaac Sim"],
            }
            first_map = build_seo.load_or_create_article_slugs(site_root, [first_post])
            first_slug = first_map[page_id]

            edited_post = {
                "notion_page_id": page_id,
                "title": "Completely changed title after publication",
                "tags": ["OpenUSD"],
            }
            second_map = build_seo.load_or_create_article_slugs(site_root, [edited_post])

            self.assertEqual(second_map[page_id], first_slug)
            self.assertEqual(edited_post["seo_slug"], first_slug)
            payload = json.loads((site_root / "seo-slugs.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["pages"][page_id]["ko"], first_slug)

    def test_duplicate_titles_receive_distinct_slugs(self):
        posts = [
            {
                "notion_page_id": "11111111111111111111111111111111",
                "title": "Robotics Simulation Fundamentals",
                "tags": ["Robotics"],
            },
            {
                "notion_page_id": "22222222222222222222222222222222",
                "title": "Robotics Simulation Fundamentals",
                "tags": ["Robotics"],
            },
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            slug_map = build_seo.load_or_create_article_slugs(Path(temp_dir), posts)

        self.assertNotEqual(
            slug_map["11111111111111111111111111111111"],
            slug_map["22222222222222222222222222222222"],
        )

    def test_existing_generated_id_url_becomes_zero_second_redirect(self):
        page_id = "422d9e129df780f584bae0693319b79e"
        with tempfile.TemporaryDirectory() as temp_dir:
            legacy_path = Path(temp_dir) / "posts" / page_id / "index.html"
            legacy_path.parent.mkdir(parents=True)
            legacy_path.write_text(
                "<!doctype html>\n"
                + build_seo.GENERATED_MARKER
                + f'<html><head><link rel="canonical" href="https://www.sssrobotics.com/posts/{page_id}/"></head></html>',
                encoding="utf-8",
            )

            changed = build_seo.write_legacy_article_redirect(
                temp_dir, page_id, "isaac-sim-03-camera-sensor-ros2", "Isaac Sim sensors"
            )
            redirect_html = legacy_path.read_text(encoding="utf-8")

        self.assertTrue(changed)
        self.assertIn(build_seo.LEGACY_REDIRECT_MARKER, redirect_html)
        self.assertIn('http-equiv="refresh" content="0; url=https://www.sssrobotics.com/posts/isaac-sim-03-camera-sensor-ros2/"', redirect_html)
        self.assertIn('rel="canonical" href="https://www.sssrobotics.com/posts/isaac-sim-03-camera-sensor-ros2/"', redirect_html)
        self.assertNotIn('"@type":"BlogPosting"', redirect_html)

    def test_directory_style_english_url_resolves_to_index_html(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            expected = (
                Path(temp_dir)
                / "en"
                / "articles"
                / "isaac-sim-03-sensors-ros2"
                / "index.html"
            )
            expected.parent.mkdir(parents=True)
            expected.write_text("<html></html>", encoding="utf-8")

            resolved = build_seo.resolve_site_page_file(
                temp_dir, "/en/articles/isaac-sim-03-sensors-ros2/"
            )

            self.assertEqual(resolved, expected)
            self.assertTrue(resolved.is_file())

    def test_explicit_file_path_remains_unchanged(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            expected = Path(temp_dir) / "sitemap.xml"
            expected.write_text("<urlset></urlset>", encoding="utf-8")

            resolved = build_seo.resolve_site_page_file(temp_dir, "/sitemap.xml")

            self.assertEqual(resolved, expected)
            self.assertTrue(resolved.is_file())

    def test_article_jsonld_validation_requires_complete_blogposting(self):
        canonical = "https://www.sssrobotics.com/posts/isaac-sim-03-camera-lidar-ros2/"
        article = {
            "@context": "https://schema.org",
            "@type": "BlogPosting",
            "headline": "Isaac Sim sensors and ROS 2",
            "description": "Configure robot sensors and publish ROS 2 data.",
            "image": ["https://www.sssrobotics.com/images/sss-robotics-logo.png"],
            "author": {"@type": "Organization", "name": "SSS Robotics"},
            "publisher": {"@type": "Organization", "name": "SSS Robotics"},
            "datePublished": "2026-11-25",
            "dateModified": "2026-12-02",
            "inLanguage": "ko-KR",
            "mainEntityOfPage": {"@type": "WebPage", "@id": canonical},
        }
        page = (
            f'<link rel="canonical" href="{canonical}">'
            '<script type="application/ld+json">'
            + json.dumps(article)
            + "</script>"
        )

        validated = build_seo.validate_blogposting_page(page, canonical=canonical)

        self.assertEqual(validated["headline"], article["headline"])


if __name__ == "__main__":
    unittest.main()
