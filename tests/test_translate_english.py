import unittest

from translate_english import (
    deferred_rate_limit_wait,
    is_openai_quota_error,
    parse_retry_after_message,
    read_rate_limit_backoff,
    write_rate_limit_backoff,
    protect_markdown,
    restore_markdown,
    source_digest,
)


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


class OpenAIQuotaDiagnosticsTests(unittest.TestCase):
    def test_insufficient_quota_is_not_treated_as_a_temporary_rate_limit(self):
        self.assertTrue(
            is_openai_quota_error(
                "insufficient_quota",
                "insufficient_quota",
                "You exceeded your current quota.",
            )
        )

    def test_rate_limit_exceeded_remains_retryable(self):
        self.assertFalse(
            is_openai_quota_error(
                "rate_limit_exceeded",
                "requests",
                "Too many requests. Please retry after a short delay.",
            )
        )

    def test_billing_hard_limit_is_detected_from_message(self):
        self.assertTrue(
            is_openai_quota_error(
                "",
                "invalid_request_error",
                "The billing hard limit for this project has been reached.",
            )
        )


class OpenAIRateLimitDeferralTests(unittest.TestCase):
    def test_parses_long_retry_after_duration(self):
        self.assertAlmostEqual(
            parse_retry_after_message("Please try again in 13h57m38.88s."),
            13 * 3600 + 57 * 60 + 38.88,
        )

    def test_parses_requests_per_day_reset_duration(self):
        self.assertEqual(
            parse_retry_after_message("Please try again in 28m48s."),
            28 * 60 + 48,
        )

    def test_defers_daily_request_limit_without_retrying_same_batch(self):
        wait = deferred_rate_limit_wait(
            "rate_limit_exceeded",
            "Rate limit reached on requests per day (RPD): Limit 50, Used 50. "
            "Please try again in 28m48s.",
        )
        self.assertEqual(wait, 28 * 60 + 48)

    def test_defers_tokens_per_minute_bucket(self):
        wait = deferred_rate_limit_wait(
            "rate_limit_exceeded",
            "Rate limit reached on tokens per min (TPM). "
            "Please try again in 13h57m38.88s.",
        )
        self.assertAlmostEqual(wait, 13 * 3600 + 57 * 60 + 38.88)

    def test_short_rate_limit_without_long_bucket_can_retry(self):
        self.assertIsNone(
            deferred_rate_limit_wait(
                "rate_limit_exceeded",
                "Too many requests. Please retry shortly.",
                retry_after_header="5",
            )
        )

    def test_other_error_codes_are_not_misclassified_as_rate_limits(self):
        self.assertIsNone(
            deferred_rate_limit_wait(
                "insufficient_quota",
                "You exceeded your current quota.",
            )
        )


class OpenAIRateLimitBackoffPersistenceTests(unittest.TestCase):
    def test_rate_limit_backoff_is_persisted_and_reused(self):
        from datetime import datetime, timedelta, timezone
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_rate_limit_backoff(
                root,
                28 * 60 + 48,
                "requests per day limit reached; retry in 28m48s",
            )
            marker = root / ".openai-rate-limit-backoff.json"
            self.assertTrue(marker.is_file())
            payload = read_rate_limit_backoff(root)
            self.assertIsNotNone(payload)
            reset_at = datetime.fromisoformat(payload["not_before_utc"])
            self.assertGreater(reset_at, datetime.now(timezone.utc))

    def test_expired_backoff_marker_is_removed(self):
        import json
        import tempfile
        from datetime import datetime, timedelta, timezone
        from pathlib import Path

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            marker = root / ".openai-rate-limit-backoff.json"
            marker.write_text(
                json.dumps({
                    "not_before_utc": (
                        datetime.now(timezone.utc) - timedelta(minutes=1)
                    ).isoformat()
                }),
                encoding="utf-8",
            )
            self.assertIsNone(read_rate_limit_backoff(root))
            self.assertFalse(marker.exists())



if __name__ == "__main__":
    unittest.main()
