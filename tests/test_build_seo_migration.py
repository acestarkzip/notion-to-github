import json
import re
import tempfile
import unittest
from pathlib import Path
from urllib.parse import unquote, urlsplit

from PIL import Image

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
        self.assertIn('http-equiv="refresh" content="0; url=https://www.sssrobotics.com/archive/isaac-sim-03-camera-sensor-ros2/"', redirect_html)
        self.assertIn('rel="canonical" href="https://www.sssrobotics.com/archive/isaac-sim-03-camera-sensor-ros2/"', redirect_html)
        self.assertNotIn('"@type":"BlogPosting"', redirect_html)

    def test_directory_style_english_url_resolves_to_index_html(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            expected = (
                Path(temp_dir)
                / "en"
                / "archive"
                / "isaac-sim-03-sensors-ros2"
                / "index.html"
            )
            expected.parent.mkdir(parents=True)
            expected.write_text("<html></html>", encoding="utf-8")

            resolved = build_seo.resolve_site_page_file(
                temp_dir, "/en/archive/isaac-sim-03-sensors-ros2/"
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
        canonical = "https://www.sssrobotics.com/archive/isaac-sim-03-camera-lidar-ros2/"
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




class TestOptimizedImagesAndHomepageStaticPosts(unittest.TestCase):
    def test_article_images_use_same_origin_webp_dimensions_and_descriptive_alt(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            markdown_path = root / "TIL" / "2026" / "11" / "sample-post.md"
            asset_dir = root / "TIL" / "2026" / "11" / "sample-post_assets"
            asset_dir.mkdir(parents=True)
            markdown_path.write_text("# Test article title\n", encoding="utf-8")

            first_image = asset_dir / "01_sensor-mount.png"
            second_image = asset_dir / "02_front-sensor.png"
            Image.new("RGB", (640, 480), (220, 40, 30)).save(first_image, format="PNG")
            Image.new("RGB", (800, 600), (30, 80, 220)).save(second_image, format="PNG")
            first_source_bytes = first_image.read_bytes()

            first_relative = "TIL/2026/11/sample-post_assets/01_sensor-mount.png"
            second_relative = "TIL/2026/11/sample-post_assets/02_front-sensor.png"
            fragment = (
                f'<p><a href="{build_seo.RAW_ASSET_BASE}/{first_relative}">'
                '<img src="./sample-post_assets/01_sensor-mount.png" alt="Test article title">'
                "</a></p>"
                "<h2>Robot sensors</h2>"
                f'<p><a href="{build_seo.RAW_ASSET_BASE}/{second_relative}">'
                '<img src="./sample-post_assets/02_front-sensor.png" alt="Test article title">'
                "</a></p>"
            )

            rewritten = build_seo.rewrite_local_links(
                fragment,
                markdown_path,
                root,
                post_slug="test-article",
                article_title="Test article title",
            )

            image_tags = re.findall(r"<img\b[^>]*>", rewritten)
            self.assertEqual(len(image_tags), 2)
            self.assertNotIn("raw.githubusercontent.com", rewritten)
            self.assertIn("width=\"640\"", image_tags[0])
            self.assertIn("height=\"480\"", image_tags[0])
            self.assertIn("loading=\"eager\"", image_tags[0])
            self.assertIn("fetchpriority=\"high\"", image_tags[0])
            self.assertIn("decoding=\"async\"", image_tags[0])
            self.assertIn("alt=\"로봇 센서 마운트 구성 화면\"", image_tags[0])
            self.assertIn("loading=\"lazy\"", image_tags[1])
            self.assertNotIn("fetchpriority=", image_tags[1])
            self.assertIn("alt=\"Robot sensors\"", image_tags[1])
            self.assertIn("images/articles/test-article/", image_tags[0])
            self.assertIn(".webp", image_tags[0])

            first_src = re.search(r'\bsrc="([^"]+)"', image_tags[0]).group(1)
            output_relative = Path(unquote(urlsplit(first_src).path.lstrip("/")))
            output_file = root / output_relative
            self.assertTrue(output_file.is_file())
            self.assertEqual(output_file.suffix, ".webp")
            self.assertEqual(first_image.read_bytes(), first_source_bytes)
            with Image.open(output_file) as optimized:
                self.assertEqual(optimized.size, (640, 480))

            first_anchor = re.search(r"<a\b[^>]*>", rewritten).group(0)
            self.assertIn(first_src, first_anchor)

    def test_homepage_gets_five_latest_static_links_and_total_count(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            home = root / "index.html"
            home.write_text(
                '<html><body><strong id="post-count">—</strong>'
                '<div class="post-list" id="post-list" aria-busy="true">'
                + build_seo.HOME_LATEST_START_MARKER
                + '<div class="loading-state">Loading</div>'
                + build_seo.HOME_LATEST_END_MARKER
                + "</div></body></html>",
                encoding="utf-8",
            )
            posts = [
                {
                    "title": f"Isaac Sim #{index:02d} | Robot Engineering",
                    "date": f"2026-11-{index:02d}",
                    "memo": f"Technical record {index}",
                    "notion_page_id": f"{index:032x}",
                    "seo_slug": f"isaac-sim-{index:02d}-robot-engineering",
                    "tags": [],
                }
                for index in range(1, 8)
            ]

            build_seo.update_home_latest_posts_html(root, posts)
            output = home.read_text(encoding="utf-8")

        self.assertIn('<strong id="post-count">7</strong>', output)
        self.assertIn('id="post-list" aria-busy="false"', output)
        self.assertEqual(output.count('class="post-item"'), 5)
        self.assertIn('href="/archive/isaac-sim-07-robot-engineering/"', output)
        self.assertIn('href="/archive/isaac-sim-03-robot-engineering/"', output)
        self.assertNotIn('href="/archive/isaac-sim-02-robot-engineering/"', output)
        self.assertLess(
            output.index('href="/archive/isaac-sim-07-robot-engineering/"'),
            output.index('href="/archive/isaac-sim-06-robot-engineering/"'),
        )



class TestBilingualKoreanArticleParity(unittest.TestCase):
    def test_korean_generated_articles_load_shared_bilingual_assistant(self):
        source = "<!doctype html><html lang='ko'><body><main>Article</main></body></html>"

        output = build_seo.defer_static_article_assistant(source)

        config_src = "/js/sss-assistant-config.js?v=20261204-bilingual-v1"
        assistant_src = "/js/sss-assistant.js?v=20261213-archive-top-v2"
        self.assertIn("SSS_ROBOTICS_DEFER_ASSISTANT", output)
        self.assertIn(config_src, output)
        self.assertIn(assistant_src, output)
        self.assertLess(output.index(config_src), output.index(assistant_src))
        self.assertIn("document.body.appendChild(script)", output)
        self.assertEqual(build_seo.defer_static_article_assistant(output), output)

    def test_korean_article_category_uses_document_topic_instead_of_blog(self):
        post = {
            "title": "DLI 2 #06 | SIL · HIL 개념과 ROS 2 기반 로봇 구동",
        }

        category = build_seo.archive_category(post)

        self.assertEqual(category, "ROBOTICS")
        self.assertNotEqual(category, "BLOG")


if __name__ == "__main__":
    unittest.main()
