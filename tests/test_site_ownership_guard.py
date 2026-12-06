import unittest
from site_ownership_guard import allowed, shell

class TestOwnershipGuard(unittest.TestCase):
    def test_protected_paths(self):
        for path in ("cloudflare/member-auth/worker.js", "js/sss-assistant.js", "css/style.css", "post.html", "community/index.html", ".github/workflows/ci.yml"):
            self.assertFalse(allowed(path), path)
        for path in ("TIL/blog-index.json", "en/archive/test/index.html", "index.html", "sitemap.xml", ".translations/en/test.json"):
            self.assertTrue(allowed(path), path)

    def test_only_content_can_change(self):
        marker = "SSS_ROBOTICS_LATEST_POSTS"
        a = '<nav>current</nav><!-- '+marker+'_START -->old<!-- '+marker+'_END -->'
        self.assertEqual(shell(a, marker), shell(a.replace("old", "new"), marker))
        self.assertNotEqual(shell(a, marker), shell(a.replace("current", "obsolete"), marker))
        with self.assertRaises(ValueError):
            shell("no markers", marker)
