import tempfile
import unittest
from pathlib import Path

import normalize_navigation


class TestSharedNavigation(unittest.TestCase):
    def test_korean_article_gets_five_items_and_matching_english_target(self):
        html = '''<!doctype html>
<html lang="ko"><head>
<link rel="canonical" href="https://www.sssrobotics.com/archive/sample-post/">
<link rel="alternate" hreflang="ko" href="https://www.sssrobotics.com/archive/sample-post/">
<link rel="alternate" hreflang="en" href="https://www.sssrobotics.com/en/archive/sample-post/">
</head><body><header><nav class="primary-nav"><a href="/#about">ABOUT</a><a href="/#blog">BLOG</a></nav></header></body></html>'''
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            page = root / "archive" / "sample-post" / "index.html"
            page.parent.mkdir(parents=True)
            page.write_text(html, encoding="utf-8")

            self.assertTrue(normalize_navigation.normalize_document(page, root))
            output = page.read_text(encoding="utf-8")
            self.assertEqual(output.count('class="primary-nav"'), 1)
            for label in ("소개", "연구분야", "프로젝트", "아카이브", "문의", "ENGLISH"):
                self.assertIn(label, output)
            self.assertIn('href="https://www.sssrobotics.com/en/archive/sample-post/"', output)
            self.assertIn('class="active" aria-current="page"', output)
            self.assertEqual(output.count('class="nav-dot"'), 1)

    def test_english_article_gets_korean_counterpart_and_full_menu(self):
        html = '''<html lang="en"><head>
<link rel="canonical" href="https://www.sssrobotics.com/en/archive/sample-post/">
<link rel="alternate" hreflang="ko" href="https://www.sssrobotics.com/archive/sample-post/">
<link rel="alternate" hreflang="en" href="https://www.sssrobotics.com/en/archive/sample-post/">
</head><body><header><nav class="primary-nav" id="primary-nav"><a>DOMAINS</a></nav></header></body></html>'''
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            page = root / "en" / "archive" / "sample-post" / "index.html"
            page.parent.mkdir(parents=True)
            page.write_text(html, encoding="utf-8")

            normalize_navigation.normalize_document(page, root)
            output = page.read_text(encoding="utf-8")
            for label in ("ABOUT", "DOMAINS", "PROJECTS", "ARCHIVE", "CONTACT", "KOREAN"):
                self.assertIn(label, output)
            self.assertIn('href="https://www.sssrobotics.com/archive/sample-post/"', output)

    def test_homepage_navigation_is_preserved(self):
        html = '''<html lang="ko"><head><link rel="canonical" href="https://www.sssrobotics.com/"></head>
<body><nav class="primary-nav"><a>BLOG</a></nav></body></html>'''
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            page = root / "index.html"
            page.write_text(html, encoding="utf-8")
            normalize_navigation.normalize_document(page, root)
            output = page.read_text(encoding="utf-8")
            self.assertIn('<nav class="primary-nav"><a>BLOG</a></nav>', output)
            self.assertNotIn('class="active"', output)

    def test_hand_maintained_navigation_and_css_are_preserved(self):
        html = '<html><head><link rel="stylesheet" href="/css/style.css?v=latest"></head><body><nav class="primary-nav"><a href="/community/">Community</a><a href="/members/" data-member-auth-link>Login</a></nav></body></html>'
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for relative in ("index.html", "en/index.html", "archive/index.html", "en/archive/index.html", "post.html", "contact.html"):
                page = root / relative
                page.parent.mkdir(parents=True, exist_ok=True)
                page.write_text(html, encoding="utf-8")
                normalize_navigation.normalize_document(page, root)
                output = page.read_text(encoding="utf-8")
                self.assertIn('<nav class="primary-nav"><a href="/community/">Community</a><a href="/members/" data-member-auth-link>Login</a></nav>', output)
                self.assertIn('/css/style.css?v=latest', output)
                self.assertFalse(normalize_navigation.normalize_document(page, root))

    def test_site_scan_includes_korean_and_english_article_pages(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for relative in (
                "index.html", "en/index.html", "archive/index.html",
                "archive/post-one/index.html", "en/archive/post-one/index.html",
                "post.html",
            ):
                page = root / relative
                page.parent.mkdir(parents=True, exist_ok=True)
                page.write_text(
                    '<html lang="ko"><head></head><body><nav class="primary-nav">old</nav></body></html>',
                    encoding="utf-8",
                )
            pages = normalize_navigation.candidate_pages(root)
            relative = {page.relative_to(root).as_posix() for page in pages}
            self.assertIn("archive/post-one/index.html", relative)
            self.assertIn("en/archive/post-one/index.html", relative)
            self.assertIn("post.html", relative)


class TestVisitorCounterInjection(unittest.TestCase):
    def test_stylesheet_cache_version_is_preserved(self):
        html = (
            '<html lang="ko"><head>'
            '<link rel="stylesheet" href="/css/style.css?v=20261204-bilingual-parity-v6">'
            '</head><body></body></html>'
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            page = root / "index.html"
            page.write_text(html, encoding="utf-8")

            normalize_navigation.normalize_document(page, root)
            output = page.read_text(encoding="utf-8")

        self.assertIn(
            '/css/style.css?v=20261204-bilingual-parity-v6',
            output,
        )
        self.assertNotIn("visitor-counter-v1", output)

    def test_counter_script_is_injected_once_on_korean_homepage(self):
        html = '<!doctype html><html lang="ko"><body><footer class="site-footer"></footer></body></html>'
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            page = root / "index.html"
            page.write_text(html, encoding="utf-8")

            self.assertTrue(normalize_navigation.normalize_document(page, root))
            output = page.read_text(encoding="utf-8")
            self.assertIn('src="/js/visitor-counter.js?v=20261204-v1"', output)
            self.assertEqual(output.count(normalize_navigation.VISITOR_COUNTER_MARKER), 1)
            self.assertLess(output.index("visitor-counter.js"), output.index("</body>"))

            self.assertFalse(normalize_navigation.normalize_document(page, root))
            output_again = page.read_text(encoding="utf-8")
            self.assertEqual(output_again.count(normalize_navigation.VISITOR_COUNTER_MARKER), 1)

    def test_counter_script_is_injected_even_when_page_has_no_primary_navigation(self):
        html = '<!doctype html><html lang="en"><body><main>Verification page</main></body></html>'
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            page = root / "verification.html"
            page.write_text(html, encoding="utf-8")

            self.assertTrue(normalize_navigation.normalize_document(page, root))
            output = page.read_text(encoding="utf-8")
            self.assertEqual(output.count(normalize_navigation.VISITOR_COUNTER_MARKER), 1)
            self.assertIn('lang="en"', output)



if __name__ == "__main__":
    unittest.main()
