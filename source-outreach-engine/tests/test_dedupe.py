import unittest
from datetime import UTC, datetime, timedelta

from src.dedupe import DedupeContext, decide_outreach


class DedupeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = {
            "cooldown_days_exact_email": 45,
            "cooldown_days_same_domain": 21,
            "cooldown_days_same_org": 30,
        }
        self.now = datetime.now(UTC)

    def test_exact_email_recent_contact_hold(self) -> None:
        context = DedupeContext(exact_contacted_at=(self.now - timedelta(days=5)).isoformat())
        result = decide_outreach(context, self.rules, now=self.now)
        self.assertEqual(result["decision"], "HOLD")

    def test_same_domain_recent_contact_review(self) -> None:
        context = DedupeContext(domain_contacted_at=(self.now - timedelta(days=7)).isoformat())
        result = decide_outreach(context, self.rules, now=self.now)
        self.assertEqual(result["decision"], "REVIEW")

    def test_exact_email_old_contact_hold(self) -> None:
        context = DedupeContext(exact_contacted_at=(self.now - timedelta(days=120)).isoformat())
        result = decide_outreach(context, self.rules, now=self.now)
        self.assertEqual(result["decision"], "HOLD")

    def test_suppression_list_hit_hold(self) -> None:
        context = DedupeContext(suppressed_domain="blockedmuseum.org")
        result = decide_outreach(context, self.rules, now=self.now)
        self.assertEqual(result["decision"], "HOLD")


if __name__ == "__main__":
    unittest.main()
