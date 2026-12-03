import json
import tempfile
import unittest
from pathlib import Path

import indexnow_submit


class TestIndexNowCanonicalSlugURLs(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp_dir.name)
        self.til = self.repo / "TIL"
        self.til.mkdir(parents=True)
        self.page_id = "422d9e129df780f584bae0693319b79e"
        self.slug = "isaac-sim-03-camera-lidar-sensor-ros2"
        payload = {
            "source_of_truth": "notion_database",
            "posts": [
                {
                    "notion_page_id": self.page_id,
                    "seo_slug": self.slug,
                    "path": "TIL/Robotics/isaac-sim-03.md",
                    "title": "Isaac Sim sensors and ROS 2",
                }
            ],
        }
        (self.til / "blog-index.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_markdown_map_uses_readable_canonical_slug(self):
        mapping = indexnow_submit.load_markdown_to_url_map(self.repo)
        self.assertEqual(
            mapping["til/robotics/isaac-sim-03.md"],
            f"{indexnow_submit.SITE_URL}/archive/{self.slug}/",
        )

    def test_legacy_and_new_article_paths_deduplicate_to_canonical_slug(self):
        urls = indexnow_submit.urls_for_changed_paths(
            self.repo,
            [
                f"posts/{self.page_id}/index.html",
                f"posts/{self.slug}/index.html",
                "TIL/Robotics/isaac-sim-03.md",
            ],
        )
        self.assertEqual(
            urls,
            [f"{indexnow_submit.SITE_URL}/archive/{self.slug}/"],
        )
        self.assertNotIn(
            f"{indexnow_submit.SITE_URL}/archive/{self.page_id}/", urls
        )

    def test_unmapped_removed_legacy_url_is_still_notified(self):
        deleted_page_id = "11111111111111111111111111111111"
        urls = indexnow_submit.urls_for_changed_paths(
            self.repo, [f"posts/{deleted_page_id}/index.html"]
        )
        self.assertEqual(
            urls, [f"{indexnow_submit.SITE_URL}/archive/{deleted_page_id}/"]
        )

    def test_slug_is_used_only_when_it_is_a_valid_url_segment(self):
        payload_path = self.til / "blog-index.json"
        payload = json.loads(payload_path.read_text(encoding="utf-8"))
        payload["posts"][0]["seo_slug"] = "../unsafe"
        payload_path.write_text(json.dumps(payload), encoding="utf-8")

        mapping = indexnow_submit.load_markdown_to_url_map(self.repo)

        self.assertEqual(
            mapping["til/robotics/isaac-sim-03.md"],
            f"{indexnow_submit.SITE_URL}/archive/{self.page_id}/",
        )


if __name__ == "__main__":
    unittest.main()
