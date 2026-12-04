import tempfile
import unittest
from pathlib import Path

from PIL import Image

from build_seo import (
    build_rss_feed,
    cleanup_unreferenced_article_images,
    optimize_article_image,
    optimize_site_brand_assets,
    normalize_site_favicon_links,
    rewrite_local_links,
    strip_static_article_markdown_runtime,
    defer_static_article_main_script,
    defer_web_font_stylesheets,
    update_archive_static_post_count_html,
)


class ResponsiveArticleImageTests(unittest.TestCase):
    def test_rss_contains_summaries_and_links_without_full_article_html(self):
        dated_posts = [
            (
                __import__("datetime").date(2026, 12, 3),
                {},
                "https://www.sssrobotics.com/archive/rss-test/",
                {
                    "title": "RSS summary test",
                    "description": "A short article summary.",
                    "tags": ["Isaac Sim"],
                },
            )
        ]
        feed = build_rss_feed(dated_posts)
        item = feed.find("./channel/item")
        self.assertIsNotNone(item)
        self.assertEqual(item.findtext("description"), "A short article summary.")
        self.assertEqual(item.findtext("link"), "https://www.sssrobotics.com/archive/rss-test/")
        self.assertEqual(item.findtext("category"), "Isaac Sim")
        self.assertIsNone(item.find("{http://purl.org/rss/1.0/modules/content/}encoded"))


    def test_archive_post_count_is_written_to_static_html(self):
        source = '<strong id="post-count">—</strong>'
        updated = update_archive_static_post_count_html(source, 46)
        self.assertEqual(updated, '<strong id="post-count">46</strong>')

    def test_generated_static_article_defers_shared_main_script(self):
        source = """<html><body>
<script src="/js/main.js" defer></script>
<h1>Static article</h1>
</body></html>"""

        optimized = defer_static_article_main_script(source)

        self.assertNotIn('<script src="/js/main.js" defer></script>', optimized)
        self.assertIn('script.src = "/js/main.js"', optimized)
        self.assertIn("requestAnimationFrame", optimized)
        self.assertIn("<h1>Static article</h1>", optimized)


    def test_web_fonts_are_loaded_after_first_paint_and_noscript_fallback_is_kept(self):
        source = """<!doctype html>
<html><head>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="preconnect" href="https://cdn.jsdelivr.net" crossorigin>
<link rel="preload" as="style" href="https://fonts.googleapis.com/css2?family=DM+Mono:wght@400;500&display=swap" onload="this.onload=null;this.rel='stylesheet'">
<noscript><link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=DM+Mono:wght@400;500&display=swap"></noscript>
<link rel="preload" as="style" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css" onload="this.onload=null;this.rel='stylesheet'">
<noscript><link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css"></noscript>
<link rel="stylesheet" href="/css/style.css">
</head><body><h1>Static content</h1></body></html>"""

        optimized = defer_web_font_stylesheets(source)
        head = optimized.split("</head>", 1)[0]

        self.assertNotIn('rel="preconnect"', head)
        self.assertNotIn('rel="preload" as="style" href="https://fonts.googleapis.com', head)
        self.assertNotIn('rel="preload" as="style" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard', head)
        self.assertIn('<noscript><link rel="stylesheet" href="https://fonts.googleapis.com', optimized)
        self.assertIn('<noscript><link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard', optimized)
        self.assertIn('<link rel="stylesheet" href="/css/style.css">', optimized)
        self.assertIn("scheduleAfterPaint", optimized)
        self.assertIn("scheduleIdle", optimized)
        self.assertEqual(optimized.count("SSS_ROBOTICS_DEFER_WEB_FONTS"), 1)
        self.assertEqual(defer_web_font_stylesheets(optimized), optimized)

    def test_static_article_pages_drop_unused_markdown_libraries(self):
        source = """<html><head>
<script src="https://cdn.jsdelivr.net/npm/marked@18.4.0/lib/marked.umd.js" defer></script>
<script src="https://cdn.jsdelivr.net/npm/dompurify@3.5.0/dist/purify.min.js" defer></script>
<script src="/js/main.js" defer></script>
</head></html>"""

        optimized = strip_static_article_markdown_runtime(source)

        self.assertNotIn("marked.umd.js", optimized)
        self.assertNotIn("purify.min.js", optimized)
        self.assertIn('src="/js/main.js"', optimized)

    def test_favicon_normalizer_accepts_optimized_icon_set(self):
        source = """<html><head>
<link rel="icon" type="image/png" href="/favicon.png">
<link rel="apple-touch-icon" href="/favicon.png">
</head><body></body></html>"""

        normalized = normalize_site_favicon_links(source, "favicon-test")
        self.assertIn('href="/favicon.ico" sizes="any"', normalized)
        self.assertIn('href="/favicon-64.png"', normalized)
        self.assertIn('href="/apple-touch-icon.png"', normalized)
        self.assertEqual(normalized.count('rel="icon"'), 2)
        self.assertEqual(normalized.count('rel="apple-touch-icon"'), 1)

    def test_article_images_get_responsive_srcset_and_sizes(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            asset_dir = root / "TIL" / "sample_assets"
            asset_dir.mkdir(parents=True)
            source = asset_dir / "sample.jpg"
            Image.effect_noise((1600, 900), 95).convert("RGB").save(
                source,
                format="JPEG",
                quality=96,
            )

            optimized = optimize_article_image(
                root,
                "TIL/sample_assets/sample.jpg",
                "responsive-test",
                1,
                article_title="Responsive image test",
            )

            self.assertIsNotNone(optimized)
            self.assertIn("srcset", optimized)
            self.assertIn("sizes", optimized)
            self.assertIn("480w", optimized["srcset"])
            self.assertIn("768w", optimized["srcset"])
            self.assertIn("960w", optimized["srcset"])
            self.assertIn("1440w", optimized["srcset"])

            markdown_path = root / "TIL" / "responsive-test.md"
            rewritten = rewrite_local_links(
                '<p><img src="sample_assets/sample.jpg" alt="Test image"></p>',
                markdown_path,
                root,
                {},
                post_slug="responsive-test",
                article_title="Responsive image test",
            )
            self.assertIn('srcset="https://www.sssrobotics.com/images/articles/', rewritten)
            self.assertIn('sizes="(max-width: 800px) calc(100vw - 40px), 760px"', rewritten)
            self.assertIn('fetchpriority="high"', rewritten)

            variant_widths = []
            for item in optimized["srcset"].split(","):
                url = item.strip().split()[0]
                relative = url.replace("https://www.sssrobotics.com/", "")
                with Image.open(root / relative) as image:
                    variant_widths.append(image.width)
            self.assertEqual(variant_widths, sorted(variant_widths))

    def test_stale_generated_article_image_variants_are_removed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            current_dir = root / "images" / "articles" / "current-post"
            stale_dir = root / "images" / "articles" / "old-post"
            current_dir.mkdir(parents=True)
            stale_dir.mkdir(parents=True)

            keep = current_dir / "image-01-keep.webp"
            keep_variant = current_dir / "image-01-keep-480.webp"
            orphan = current_dir / "image-02-orphan.webp"
            inactive = stale_dir / "image-01-inactive.webp"
            for item in (keep, keep_variant, orphan, inactive):
                item.write_bytes(b"test-image")

            article = root / "posts" / "current-post" / "index.html"
            article.parent.mkdir(parents=True)
            article.write_text(
                '<img src="https://www.sssrobotics.com/images/articles/current-post/image-01-keep.webp?width=900" '
                'srcset="/images/articles/current-post/image-01-keep-480.webp 480w">',
                encoding="utf-8",
            )

            removed = cleanup_unreferenced_article_images(root)

            self.assertEqual(removed, 2)
            self.assertTrue(keep.is_file())
            self.assertTrue(keep_variant.is_file())
            self.assertFalse(orphan.exists())
            self.assertFalse(inactive.exists())
            self.assertTrue(current_dir.is_dir())
            self.assertFalse(stale_dir.exists())

    def test_brand_assets_are_generated_without_overwriting_sources(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            images = root / "images"
            images.mkdir(parents=True)

            banner = Image.effect_noise((1600, 330), 70).convert("RGB")
            banner.save(images / "sssrobotics_youtube_banner_trimmed.png", optimize=True)
            banner.save(images / "sssrobotics_github_banner_trimmed.png", optimize=True)

            og_source = Image.new("RGB", (1736, 906), (8, 11, 9))
            og_source.save(images / "og-image.png", optimize=True)

            logo = Image.new("RGBA", (512, 512), (118, 185, 0, 255))
            logo.save(images / "sss-robotics-logo.png", optimize=True)

            favicon = Image.new("RGBA", (512, 512), (8, 11, 9, 255))
            favicon.save(root / "favicon.png", optimize=True)

            results = optimize_site_brand_assets(root)

            self.assertIn("images/optimized/sssrobotics_youtube_banner-640.webp", results)
            self.assertIn("images/optimized/sssrobotics_youtube_banner-768.webp", results)
            self.assertIn("images/optimized/sssrobotics_youtube_banner-1280.webp", results)
            self.assertIn("images/optimized/og-image-1200.jpg", results)
            self.assertIn("images/optimized/og-image-1200.webp", results)
            with Image.open(images / "optimized" / "og-image-1200.jpg") as og_jpg:
                self.assertEqual(og_jpg.size, (1200, 627))
            with Image.open(images / "optimized" / "og-image-1200.webp") as og_webp:
                self.assertEqual(og_webp.size, (1200, 627))
            self.assertTrue((images / "og-image.png").is_file())
            self.assertTrue((images / "optimized" / "sss-robotics-logo-96.webp").is_file())
            self.assertTrue((images / "optimized" / "sss-robotics-logo-192.webp").is_file())
            self.assertTrue((images / "optimized" / "sss-robotics-logo.webp").is_file())
            with Image.open(images / "optimized" / "sss-robotics-logo-96.webp") as logo_96:
                self.assertEqual(logo_96.size, (96, 96))
            with Image.open(images / "optimized" / "sss-robotics-logo-192.webp") as logo_192:
                self.assertEqual(logo_192.size, (192, 192))
            self.assertTrue((root / "favicon-64.png").is_file())
            self.assertTrue((root / "apple-touch-icon.png").is_file())
            self.assertTrue((root / "favicon.ico").is_file())

            self.assertTrue((images / "sss-robotics-logo.png").is_file())
            self.assertTrue((root / "favicon.png").is_file())
            with Image.open(root / "favicon-64.png") as icon:
                self.assertEqual(icon.size, (64, 64))
            with Image.open(root / "apple-touch-icon.png") as icon:
                self.assertEqual(icon.size, (180, 180))


if __name__ == "__main__":
    unittest.main()
