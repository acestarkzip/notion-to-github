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


class EnglishHomepageListingTests(unittest.TestCase):
    def test_homepage_shows_five_latest_translations_and_keeps_recent_manual_card(self):
        manual_path = next(iter(build_seo.MANUAL_ENGLISH_ARTICLE_PATHS.values()))
        page_ids = [f"{index:032x}" for index in range(101, 107)]
        paths = [f"/en/archive/generated-article-{index}/" for index in range(6)]
        previous = {
            page_id: build_seo.ENGLISH_ARTICLE_PATHS.get(page_id)
            for page_id in page_ids
        }
        for page_id, path in zip(page_ids, paths):
            build_seo.ENGLISH_ARTICLE_PATHS[page_id] = path

        try:
            html = f'''<!doctype html>
<html><body>
<div class="en-library-grid">
<!-- SSS_ENGLISH_HOME_LIBRARY_START -->
<a class="en-article-card" href="{manual_path}">
  <span class="en-card-meta">OPENUSD / SCENE COMPOSITION · 2026-11-30</span>
  <h3>Existing Manual English Article</h3>
  <p>Manually edited article summary.</p>
  <span class="en-card-link">READ ARTICLE ↗</span>
</a>
<!-- SSS_ENGLISH_HOME_LIBRARY_END -->
</div>
</body></html>'''
            with tempfile.TemporaryDirectory() as temporary:
                homepage = Path(temporary) / "en" / "index.html"
                homepage.parent.mkdir(parents=True)
                homepage.write_text(html, encoding="utf-8")

                dates = [
                    "2026-12-02",
                    "2026-12-01",
                    "2026-11-29",
                    "2026-11-28",
                    "2026-11-27",
                    "2026-11-26",
                ]
                posts = []
                translations = {}
                for index, (page_id, date_value, path) in enumerate(zip(page_ids, dates, paths)):
                    posts.append({
                        "notion_page_id": page_id,
                        "title": f"원문 기술 문서 {index + 1}",
                        "date": date_value,
                        "number": 60 - index,
                        "tags": ["Isaac Sim", "ROS 2"],
                    })
                    translations[page_id] = {
                        "title": f"Translated Robotics Article {index + 1}",
                        "description": f"Technical article summary number {index + 1}.",
                        "content_markdown": "Translated article content.",
                    }

                count = build_seo.update_english_homepage_cards(
                    temporary, posts, translations
                )
                result = homepage.read_text(encoding="utf-8")

            self.assertEqual(count, 5)
            self.assertEqual(result.count('class="en-article-card"'), 5)
            self.assertIn("Translated Robotics Article 1", result)
            self.assertIn("Translated Robotics Article 4", result)
            self.assertIn("Existing Manual English Article", result)
            self.assertNotIn("Translated Robotics Article 6", result)
            self.assertLess(
                result.index("Translated Robotics Article 1"),
                result.index("Existing Manual English Article"),
            )
        finally:
            for page_id, original in previous.items():
                if original is None:
                    build_seo.ENGLISH_ARTICLE_PATHS.pop(page_id, None)
                else:
                    build_seo.ENGLISH_ARTICLE_PATHS[page_id] = original



if __name__ == "__main__":
    unittest.main()
