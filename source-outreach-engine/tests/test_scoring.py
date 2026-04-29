import unittest

from src.scoring import score_contact


SCORING_RULES = {
    "museum": 90,
    "oil_gas_publication": 90,
    "oil_museum": 92,
    "science_museum": 88,
    "childrens_museum": 88,
    "stem_influencer": 70,
    "education": 65,
    "unknown": 40,
    "boosts": {
        "direct_email": 5,
        "education_page": 4,
        "media_page": 4,
        "outreach_page": 4,
        "texas_or_gulf": 3,
    },
    "penalties": {
        "missing_email": -12,
        "aggregator_source": -8,
        "duplicate_org": -6,
    },
}


class ScoringTests(unittest.TestCase):
    def test_museum_gets_high_priority(self) -> None:
        score, label = score_contact({"category": "museum", "subcategory": "science_museum", "email": "hi@example.org"}, SCORING_RULES)
        self.assertGreaterEqual(score, 85)
        self.assertEqual(label, "high")

    def test_publication_gets_high_priority(self) -> None:
        score, label = score_contact({"category": "magazine", "subcategory": "oil_gas_publication", "email": "editor@example.org"}, SCORING_RULES)
        self.assertGreaterEqual(score, 85)
        self.assertEqual(label, "high")

    def test_missing_email_reduces_score(self) -> None:
        score, label = score_contact({"category": "education", "subcategory": "education", "email": ""}, SCORING_RULES)
        self.assertLess(score, 65)
        self.assertEqual(label, "low")


if __name__ == "__main__":
    unittest.main()
