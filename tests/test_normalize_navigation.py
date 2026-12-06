import tempfile
import unittest
from pathlib import Path
import normalize_navigation as n

class TestSiteOwnedNavigation(unittest.TestCase):
    def test_article_inherits_current_ui_and_home_is_untouched(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            home = root / "index.html"
            source = '<html lang="ko"><body><nav class="primary-nav"><a href="/#blog">아카이브</a><a href="/#community">커뮤니티</a><a class="language-switch" href="/en/">ENGLISH</a></nav>' + ''.join('<script src="/js/'+name+'?v=current"></script>' for name in ("sss-assistant-config.js","sss-assistant.js","member-auth-ui.js","visitor-counter.js")) + '</body></html>'
            home.write_text(source)
            article = root / "archive/sample/index.html"
            article.parent.mkdir(parents=True)
            article.write_text('<!-- SSS_ROBOTICS_GENERATED_SEO_PAGE -->\n<html lang="ko"><head><link rel="alternate" hreflang="en" href="/en/archive/sample/"></head><body><nav class="primary-nav">old</nav></body></html>')
            self.assertTrue(n.normalize_document(article, root))
            output = article.read_text()
            self.assertIn("커뮤니티", output)
            self.assertIn('href="/en/archive/sample/"', output)
            self.assertIn("nav-dot", output)
            self.assertIn("member-auth-ui.js?v=current", output)
            self.assertFalse(n.normalize_document(article, root))
            self.assertFalse(n.normalize_document(home, root))
            self.assertEqual(home.read_text(), source)

    def test_missing_donor_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            page = root / "archive/sample/index.html"
            page.parent.mkdir(parents=True)
            page.write_text('<!-- SSS_ROBOTICS_GENERATED_SEO_PAGE -->\n<nav class="primary-nav">old</nav>')
            with self.assertRaises(FileNotFoundError):
                n.normalize_document(page, root)

    def test_english_article_and_hand_maintained_pages(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            home = root / "en/index.html"
            home.parent.mkdir()
            source = '<html lang="en"><body><nav class="primary-nav"><a href="/en/#library">ARCHIVE</a><a href="/en/#community">COMMUNITY</a><a class="language-switch" href="/">KOREAN</a></nav>' + ''.join('<script src="/js/'+name+'?v=current"></script>' for name in ("sss-assistant-config.js","sss-assistant.js","member-auth-ui.js","visitor-counter.js")) + '</body></html>'
            home.write_text(source)
            article = root / "en/archive/sample/index.html"
            article.parent.mkdir(parents=True)
            article.write_text('<!-- SSS_ROBOTICS_GENERATED_SEO_PAGE -->\n<html lang="en"><head><link rel="alternate" hreflang="ko" href="/archive/sample/"></head><body><nav class="primary-nav">old</nav></body></html>')
            self.assertTrue(n.normalize_document(article, root))
            output = article.read_text()
            self.assertIn("COMMUNITY", output)
            self.assertIn('href="/archive/sample/"', output)
            self.assertIn("nav-dot", output)
            self.assertFalse(n.normalize_document(article, root))
            for path in ("index.html", "en/index.html", "archive/index.html", "en/archive/index.html", "post.html", "contact.html"):
                page = root / path
                page.parent.mkdir(parents=True, exist_ok=True)
                page.write_text(source)
                self.assertFalse(n.normalize_document(page, root))
                self.assertEqual(page.read_text(), source)

    def test_unmarked_archive_article_is_untouched(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for relative in ("archive/manual/index.html", "en/archive/manual/index.html"):
                page = root / relative
                page.parent.mkdir(parents=True)
                original = b'<html><nav class="primary-nav">Manual menu</nav></html>\r\n'
                page.write_bytes(original)
                self.assertFalse(n.normalize_document(page, root))
                self.assertEqual(page.read_bytes(), original)
