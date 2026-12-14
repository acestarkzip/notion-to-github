import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from archive_publish_guard import validate


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        self.old = {"notion_page_id": "a"*32, "path": "TIL/old.md", "title": "Old"}
        self.new = {"notion_page_id": "b"*32, "path": "TIL/new.md", "title": "New"}
        self.write("TIL/old.md", "original")
        self.write("archive/old/index.html", "manually improved")
        self.write("TIL/old_assets/a.png", "original image")
        self.write("index.html", "homepage")
        self.index([self.old])
        self.write("seo-slugs.json", json.dumps({"pages": {"a"*32: {"ko": "old"}}}))
        self.write("sitemap.xml", "<urlset><url><loc>https://example.invalid/old/</loc></url></urlset>")
        self.commit()
        self.base = self.git("rev-parse", "HEAD").strip()

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True)

    def write(self, path, text):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")

    def index(self, rows):
        self.write("TIL/blog-index.json", json.dumps({"posts": rows, "total_count": len(rows)}))

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture")

    def errors(self):
        self.commit()
        return validate(self.repo, self.base, "HEAD")

    def assert_blocked(self, phrase):
        self.assertTrue(any(phrase in item for item in self.errors()))

    def test_append(self):
        self.write("TIL/new.md", "new")
        self.write("archive/new/index.html", "new")
        self.index([self.old, self.new])
        self.assertEqual(self.errors(), [])

    def test_overwrite(self):
        self.write("TIL/old.md", "overwritten")
        self.assert_blocked("Existing tracked file")

    def test_delete_asset(self):
        (self.repo / "TIL/old_assets/a.png").unlink()
        self.assert_blocked("Existing tracked file")

    def test_edited_html(self):
        self.write("archive/old/index.html", "generated again")
        self.assert_blocked("Existing tracked file")

    def test_homepage(self):
        self.write("index.html", "changed")
        self.assert_blocked("Existing tracked file")

    def test_missing_post(self):
        self.write("TIL/new.md", "new")
        self.index([self.new])
        self.assert_blocked("Public article would disappear")

    def test_changed_path(self):
        self.write("TIL/new.md", "new")
        self.index([{**self.old, "path": "TIL/new.md"}])
        self.assert_blocked("Public article metadata/path would change")

    def test_sitemap_removal(self):
        self.write("sitemap.xml", "<urlset><url><loc>https://example.invalid/new/</loc></url></urlset>")
        self.assert_blocked("Public sitemap URL would disappear")

    def test_slug_change(self):
        self.write("seo-slugs.json", json.dumps({"pages": {"a"*32: {"ko": "different"}}}))
        self.assert_blocked("Existing SEO slug mapping would change")

    def test_new_unrelated_file(self):
        self.write("js/unsafe.js", "not allowed")
        self.assert_blocked("Unexpected new path")

    def test_new_symlink(self):
        (self.repo / "TIL/new.md").symlink_to("old.md")
        self.assert_blocked("Unexpected new file type")

    def test_new_duplicate_id(self):
        self.index([self.old, {**self.old, "path": "TIL/new.md"}])
        self.commit()
        with self.assertRaises(ValueError):
            validate(self.repo, self.base, "HEAD")

    def test_empty_index(self):
        self.index([])
        self.commit()
        with self.assertRaises(ValueError):
            validate(self.repo, self.base, "HEAD")
