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
            article.write_text('<html lang="ko"><head><link rel="alternate" hreflang="en" href="/en/archive/sample/"></head><body><nav class="primary-nav">old</nav></body></html>')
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
            page.write_text('<nav class="primary-nav">old</nav>')
            with self.assertRaises(FileNotFoundError):
                n.normalize_document(page, root)
