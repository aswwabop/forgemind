"""Boundary tests for forgemind.retry pure functions."""

import unittest

from forgemind.retry import (
    RetryPolicy,
    classify_http_status,
    failure_reason,
    sanitize_reason,
)


class RetryBoundaryTests(unittest.TestCase):
    def test_jitter_bounds(self):
        policy = RetryPolicy(jitter_ratio=0.5)
        self.assertEqual(policy.delay_for(1, jitter=1.0), 1.5)
        self.assertEqual(policy.delay_for(1, jitter=-1.0), 0.5)
        with self.assertRaises(ValueError):
            policy.delay_for(1, jitter=2.0)

    def test_retry_after_negative_rejected(self):
        with self.assertRaises(ValueError):
            RetryPolicy().delay_for(1, retry_after=-1.0)

    def test_sanitize_redacts_secrets(self):
        text = sanitize_reason("failed token=abc123 Bearer xyz sk-abcdefgh1234")
        self.assertNotIn("abc123", text)
        self.assertNotIn("sk-abcdefgh1234", text)
        self.assertIn("[redacted]", text)

    def test_failure_reason_next_retry(self):
        reason = failure_reason("timeout", "slow", attempt=1, failed_at=100.0)
        self.assertTrue(reason.retryable)
        self.assertEqual(reason.next_retry_at, 101.0)
        permanent = failure_reason("permission", "no", attempt=1, failed_at=100.0)
        self.assertFalse(permanent.retryable)
        self.assertIsNone(permanent.next_retry_at)

    def test_classify_http_status_coverage(self):
        for status in (408, 425, 500, 502, 503, 504):
            self.assertEqual(classify_http_status(status), "upstream_unavailable")
        self.assertEqual(classify_http_status(429), "rate_limited")
        for status in (401, 403):
            self.assertEqual(classify_http_status(status), "permission")
        for status in (400, 404, 409, 422):
            self.assertEqual(classify_http_status(status), "invalid_argument")
        self.assertEqual(classify_http_status(418), "unknown")


if __name__ == "__main__":
    unittest.main()
