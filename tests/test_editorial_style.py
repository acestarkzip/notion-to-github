import re
import unittest

from editorial_style import apply_public_editorial_style, apply_public_post_overrides


class PublicEditorialStyleTests(unittest.TestCase):
    def test_removes_export_metadata_and_promotional_greeting_without_breaking_content(self):
        source = '''<blockquote><ul>
<li><strong>날짜 :</strong> 2026-11-27</li>
<li><strong>내용 :</strong> 내부 요약 문구</li>
</ul></blockquote><hr>
<p><strong>• Youtube :</strong><br>
<a href="https://www.youtube.com/@sssrobotics"><u>https://www.youtube.com/@sssrobotics</u></a></p>
<div class="notion-callout">
<span class="notion-callout-icon" aria-hidden="true">📌</span>
<strong>안녕하세요!<br>S급 로봇 연구소(SSS Robotics)입니다. 🤖</strong>
<p>오늘은 URDF와 OpenUSD 구조를 살펴봅니다.</p>
<p>이번 시간에는 로봇 에셋의 계층 구조를 알아보겠습니다.</p>
</div>
<h2 id="notion-heading-1234567890abcdef1234567890abcdef">📚 오늘의 진행 내용 (Today's Topics)</h2>
<ul><li><a href="#notion-heading-1234567890abcdef1234567890abcdef">📕 1. 목차 (Contents)</a></li></ul>
<img src="/images/articles/sample.webp" alt="📷 로봇 에셋 구성">
<pre><code>print("📚 오늘은 코드 예시입니다.")</code></pre>'''

        result = apply_public_editorial_style(source)

        self.assertNotIn("날짜 :", result)
        self.assertNotIn("내부 요약 문구", result)
        self.assertNotIn("Youtube", result)
        self.assertNotIn("youtube.com/@sssrobotics", result)
        self.assertNotIn("안녕하세요!", result)
        self.assertNotIn("S급 로봇 연구소(SSS Robotics)입니다.", result)
        self.assertNotIn("notion-callout-icon", result)
        visible_text = re.sub(
            r"<(?:pre|code)\b[^>]*>.*?</(?:pre|code)>",
            "",
            result,
            flags=re.IGNORECASE | re.DOTALL,
        )
        visible_text = re.sub(r"""\balt\s*=\s*["'][^"']*["']""", "", visible_text)
        self.assertNotIn("📚", visible_text)
        self.assertNotIn("📕", visible_text)
        self.assertIn("주요 내용", result)
        self.assertNotIn("<strong><br>", result)
        self.assertIn("이 문서에서는 URDF와 OpenUSD 구조를 살펴봅니다.", result)
        self.assertIn("이 문서에서는 로봇 에셋의 계층 구조를 살펴봅니다.", result)
        self.assertIn('id="notion-heading-1234567890abcdef1234567890abcdef"', result)
        self.assertIn('href="#notion-heading-1234567890abcdef1234567890abcdef"', result)
        self.assertIn('src="/images/articles/sample.webp"', result)
        self.assertIn('alt="📷 로봇 에셋 구성"', result)
        self.assertIn('print("📚 오늘은 코드 예시입니다.")', result)

    def test_removes_greeting_variants_and_unwrapped_channel_promotions(self):
        source = '''<p>• Youtube : <br>
<a href="https://www.youtube.com/@sssrobotics"><u>https://www.youtube.com/@sssrobotics</u></a></p>
<strong>안녕하세요, ‘S급 로봇 연구소’ 입니다.<br>오늘의 기술 주제는 OpenUSD입니다.</strong>
<ul>
<li><strong>Youtube : </strong><br>
<a href="https://www.youtube.com/@sssrobotics">https://www.youtube.com/@sssrobotics</a></li>
<li>Blog : <a href="https://www.sssrobotics.com/">https://www.sssrobotics.com</a></li>
</ul>
<p>참고 영상: <a href="https://www.youtube.com/watch?v=Cbx4EkjPe2A">OpenUSD 교육 영상</a></p>
<pre><code>print("안녕하세요, ‘S급 로봇 연구소’ 입니다.")</code></pre>'''

        result = apply_public_editorial_style(source)

        visible_result = re.sub(
            r"<pre\b[^>]*>.*?</pre>",
            "",
            result,
            flags=re.IGNORECASE | re.DOTALL,
        )
        self.assertNotIn("안녕하세요, ‘S급 로봇 연구소’ 입니다.", visible_result)
        self.assertNotIn("youtube.com/@sssrobotics", result)
        self.assertIn("Blog :", result)
        self.assertIn("https://www.sssrobotics.com/", result)
        self.assertIn("https://www.youtube.com/watch?v=Cbx4EkjPe2A", result)
        self.assertIn('print("안녕하세요, ‘S급 로봇 연구소’ 입니다.")', result)

    def test_preserves_real_technical_blockquotes_and_code(self):
        source = '''<blockquote><p><strong>한 줄 요약:</strong> ROS 2는 분산형 로봇 애플리케이션 프레임워크입니다.</p></blockquote>
<p>Topic은 Publish–Subscribe 기반의 연속 데이터 전송에 적합합니다.</p>
<pre><code>ros2 topic echo /scan</code></pre>'''

        result = apply_public_editorial_style(source)

        self.assertIn("한 줄 요약:", result)
        self.assertIn("ROS 2는 분산형 로봇 애플리케이션 프레임워크입니다.", result)
        self.assertIn("Topic은 Publish–Subscribe 기반의 연속 데이터 전송에 적합합니다.", result)
        self.assertIn("ros2 topic echo /scan", result)

    def test_style_normalization_is_idempotent(self):
        source = '''<h2>📚 목차 (Contents)</h2>
<h3>📖 오늘의 진행 내용 (Today's Topics)</h3>
<p>이번 글에서는 RAG를 알아보겠습니다.</p>'''

        once = apply_public_editorial_style(source)
        twice = apply_public_editorial_style(once)

        self.assertEqual(once, twice)

    def test_public_copy_override_changes_only_display_copy(self):
        source = [{
            "notion_page_id": "40bd9e129df78021b9c3fc931c30a161",
            "title": "[DevLog] Notion-to-GitHub 자동 퍼블리싱 파이프라인 구축",
            "memo": "Notion에 작성한 기술 문서를 GitHub Pages 블로그로 자동 동기화·배포합니다.",
            "seo_slug": "devlog-notion-github",
        }, {
            "notion_page_id": "425d9e129df780aa8acae3b613c184fa",
            "title": "Isaac Sim #05 | OpenUSD 기반 로봇 에셋 최적화와 IK 통합",
            "memo": "URDF와 OpenUSD 기반 로봇 에셋 구조를 다룹니다.",
            "seo_slug": "isaac-sim-05-openusd-assets-optimization-ik-guide",
        }]

        updated = apply_public_post_overrides(source)

        self.assertEqual(updated[0]["title"], "[DevLog] 기술 문서 자동 퍼블리싱 파이프라인 구축: Notion–GitHub 연동")
        self.assertIn("안전한 동기화 절차", updated[0]["memo"])
        self.assertEqual(updated[0]["seo_slug"], "devlog-notion-github")
        self.assertEqual(source[0]["title"], "[DevLog] Notion-to-GitHub 자동 퍼블리싱 파이프라인 구축")
        self.assertEqual(updated[1]["title"], source[1]["title"])
        self.assertEqual(updated[1]["memo"], source[1]["memo"])


if __name__ == "__main__":
    unittest.main()
