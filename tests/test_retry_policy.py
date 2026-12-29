import json
import unittest
from pathlib import Path

from forgemind.retry import (
    RetryPolicy,
    classify_http_status,
    failure_reason,
    sanitize_reason,
)

ROOT = Path(__file__).resolve().parents[1]


class RetryPolicyTests(unittest.TestCase):
    def test_transient_categories_retry_permanent_do_not(self):
        policy = RetryPolicy()
        for category in ("timeout", "connection", "rate_limited",
                         "upstream_unavailable", "resource_exhausted",
                         "lock_conflict"):
            self.assertTrue(policy.should_retry(category, 1), category)
        for category in ("invalid_argument", "configuration", "permission",
                         "dependency_failed", "cycle", "cancelled",
                         "non_idempotent", "unknown"):
            self.assertFalse(policy.should_retry(category, 1), category)

    def test_retry_budget_is_bounded(self):
        policy = RetryPolicy(max_retries=3)
        self.assertTrue(policy.should_retry("timeout", 3))
        self.assertFalse(policy.should_retry("timeout", 4))

    def test_backoff_doubles_and_caps(self):
        policy = RetryPolicy()
        self.assertEqual([policy.delay_for(n) for n in (1, 2, 3)], [1.0, 2.0, 4.0])
        self.assertEqual(policy.delay_for(10), 30.0)

    def test_retry_after_honored_and_capped(self):
        policy = RetryPolicy()
        self.assertEqual(policy.delay_for(1, retry_after=7.5), 7.5)
        self.assertEqual(policy.delay_for(1, retry_after=999.0), 30.0)

    def test_jitter_scales_delay(self):
        policy = RetryPolicy()
        self.assertAlmostEqual(policy.delay_for(1, jitter=1.0), 1.2)
        self.assertAlmostEqual(policy.delay_for(1, jitter=-1.0), 0.8)

    def test_invalid_policy_rejected(self):
        with self.assertRaises(ValueError):
            RetryPolicy(max_retries=99)
        with self.assertRaises(ValueError):
            RetryPolicy(base_delay=5.0, max_delay=1.0)

    def test_http_classification(self):
        self.assertEqual(classify_http_status(429), "rate_limited")
        self.assertEqual(classify_http_status(503), "upstream_unavailable")
        self.assertEqual(classify_http_status(403), "permission")
        self.assertEqual(classify_http_status(422), "invalid_argument")

    def test_reason_sanitizes_secrets_and_truncates(self):
        text = sanitize_reason("failed Bearer abc123token api_key=xyz " + "x" * 400)
        self.assertNotIn("abc123token", text)
        self.assertNotIn("xyz", text)
        self.assertLessEqual(len(text), 240)

    def test_failure_reason_fields_and_next_retry(self):
        reason = failure_reason("timeout", "upstream slow", attempt=1,
                                failed_at=1000.0)
        self.assertTrue(reason.retryable)
        self.assertEqual(reason.next_retry_at, 1001.0)
        self.assertEqual(reason.max_attempts, 4)
        self.assertIn("retry", reason.suggestion.lower())
        payload = reason.as_dict()
        self.assertEqual(payload["error_type"], "timeout")

    def test_permanent_failure_has_no_next_retry(self):
        reason = failure_reason("permission", "denied", attempt=1,
                                failed_at=1000.0)
        self.assertFalse(reason.retryable)
        self.assertIsNone(reason.next_retry_at)

    def test_unknown_category_normalized(self):
        reason = failure_reason("weird", "boom", attempt=1)
        self.assertEqual(reason.error_type, "unknown")
        self.assertFalse(reason.retryable)


class SkillPackagingTests(unittest.TestCase):
    def test_skill_bundle_shape(self):
        bundle = ROOT / "skill" / "forgemind"
        skill_md = (bundle / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(skill_md.startswith("---\n"))
        self.assertIn("name: forgemind", skill_md)
        self.assertIn("description:", skill_md)
        for rel in ("scripts/run_forgemind.py", "references/orchestration.md",
                    "references/retry-policy.md",
                    "assets/example-workflow.json"):
            self.assertTrue((bundle / rel).is_file(), rel)
        example = json.loads(
            (bundle / "assets/example-workflow.json").read_text(encoding="utf-8"))
        self.assertEqual(len(example["nodes"]), 3)
        # Single SKILL.md in the bundle, no caches or secrets.
        self.assertEqual(len(list(bundle.rglob("SKILL.md"))), 1)
        for path in bundle.rglob("*"):
            self.assertNotIn("__pycache__", path.parts)


if __name__ == "__main__":
    unittest.main()
