import unittest

from translate_english import protect_markdown, restore_markdown, source_digest


class TranslationProtectionTests(unittest.TestCase):
    def test_code_blocks_inline_code_urls_and_html_are_restored_exactly(self):
        source = (
            "# Isaac Sim 실습\n\n"
            "```python\n"
            "from isaacsim import SimulationApp\n"
            "app = SimulationApp({\"headless\": True})\n"
            "```\n\n"
            "`/World/Robot` 경로를 확인합니다.\n"
            "[NVIDIA 문서](https://docs.nvidia.com/isaacsim/latest/)\n"
            "<img src=\"https://example.com/robot.png\" alt=\"로봇\">"
        )
        protected, fragments = protect_markdown(source)
        self.assertNotIn("SimulationApp", protected)
        self.assertNotIn("https://docs.nvidia.com", protected)
        self.assertEqual(restore_markdown(protected, fragments), source)

    def test_restore_rejects_missing_placeholder(self):
        protected, fragments = protect_markdown("`print('safe')`")
        with self.assertRaises(ValueError):
            restore_markdown("placeholder removed", fragments)

    def test_source_digest_changes_when_source_changes(self):
        first = source_digest("제목", "메모", "본문 A")
        second = source_digest("제목", "메모", "본문 B")
        self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()
