import unittest

from src.normalize import extract_domain, normalize_email, normalize_organization


class NormalizeTests(unittest.TestCase):
    def test_normalize_email_lowercases_and_trims(self) -> None:
        self.assertEqual(normalize_email("  Alice+news@Gmail.com ", {"gmail.com"}), "alice@gmail.com")

    def test_extract_domain(self) -> None:
        self.assertEqual(extract_domain("person@example.org"), "example.org")

    def test_normalize_organization(self) -> None:
        self.assertEqual(normalize_organization("The Gulf Coast Museum, Inc."), "gulf coast museum")

    def test_normalize_organization_expands_common_abbreviations(self) -> None:
        self.assertEqual(normalize_organization("Hancock Historical M"), "hancock historical museum")


if __name__ == "__main__":
    unittest.main()
