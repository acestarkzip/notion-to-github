import tempfile
import unittest
from pathlib import Path

import build_seo


class EnglishArchiveListingTests(unittest.TestCase):
    def test_generated_translation_is_added_and_manual_card_is_preserved(self):
        page_id = "11111111111111111111111111111111"
        english_path = "/en/archive/isaac-sim-new-article/"
        original = build_seo.ENGLISH_ARTICLE_PATHS.get(page_id)
        build_seo.ENGLISH_ARTICLE_PATHS[page_id] = english_path
        try:
            manual_path = next(iter(build_seo.MANUAL_ENGLISH_ARTICLE_PATHS.values()))
            html = f'''<!doctype html>
<html><body>
<strong id="post-count">05</strong>
<div class="post-list" id="post-list">
<!-- SSS_ENGLISH_STATIC_ARCHIVE_START -->
<a class="post-item" href="{manual_path}" data-date="2026-11-27">
  <span class="post-title">Existing Manual English Article</span>
</a>
<!-- SSS_ENGLISH_STATIC_ARCHIVE_END -->
</div>
</body></html>'''
            with tempfile.TemporaryDirectory() as temporary:
                archive = Path(temporary) / "en" / "archive" / "index.html"
                archive.parent.mkdir(parents=True)
                archive.write_text(html, encoding="utf-8")

                posts = [{
                    "notion_page_id": page_id,
                    "title": "신규 Isaac Sim 실습",
                    "date": "2026-12-02",
                    "number": 51,
                    "tags": ["Isaac Sim", "가이드"],
                }]
                translations = {
                    page_id: {
                        "title": "A New Isaac Sim Exercise",
                        "description": "A practical guide to robot simulation in Isaac Sim.",
                        "content_markdown": "Technical article body",
                    }
                }

                count = build_seo.update_english_archive_page_html(
                    temporary, posts, translations
                )
                result = archive.read_text(encoding="utf-8")

            self.assertEqual(count, 2)
            self.assertIn(manual_path, result)
            self.assertIn(english_path, result)
            self.assertIn("A New Isaac Sim Exercise", result)
            self.assertIn('data-topics="Isaac Sim"', result)
            self.assertNotIn("가이드", result)
            self.assertIn('<strong id="post-count">02</strong>', result)
            self.assertLess(
                result.index('href="' + english_path + '"'),
                result.index('href="' + manual_path + '"'),
            )
        finally:
            if original is None:
                build_seo.ENGLISH_ARTICLE_PATHS.pop(page_id, None)
            else:
                build_seo.ENGLISH_ARTICLE_PATHS[page_id] = original


if __name__ == "__main__":
    unittest.main()
