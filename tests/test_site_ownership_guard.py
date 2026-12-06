import unittest
import subprocess
import tempfile
from pathlib import Path
from site_ownership_guard import allowed, shell, validate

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

    def test_manual_article_is_protected_in_real_git_diff(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            def git(*args):
                subprocess.run(["git", "-C", temp, *args], check=True, capture_output=True)
            git("init")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            page = root / "en/archive/manual/index.html"
            page.parent.mkdir(parents=True)
            page.write_text("<html>Manual article</html>")
            git("add", ".")
            git("commit", "-m", "baseline")
            page.write_text("<!-- SSS_ROBOTICS_AI_TRANSLATED_ENGLISH_PAGE -->\n<html>Generated</html>")
            git("add", ".")
            with self.assertRaisesRegex(ValueError, "Protected manually maintained article"):
                validate(root, "HEAD")
            git("reset", "--hard", "HEAD")
            new = root / "en/archive/generated/index.html"
            new.parent.mkdir(parents=True)
            new.write_text("<!-- SSS_ROBOTICS_AI_TRANSLATED_ENGLISH_PAGE -->\n<html>Generated</html>")
            git("add", ".")
            validate(root, "HEAD")
            new.write_text("<html>Missing marker</html>")
            git("add", ".")
            with self.assertRaisesRegex(ValueError, "Missing generated article ownership marker"):
                validate(root, "HEAD")
