import unittest
from unittest.mock import patch

from src.draft_generator import _followup_draft, _salutation, generate_draft_content
from src.llm import LLMCooldownError, LLMError


class DraftGeneratorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.contact = {
            "organization": "Fort Worth Museum of Science and History",
            "contact_name": "",
            "email": "marketing@fwmsh.org",
            "category": "museum",
            "subcategory": "science_museum",
            "notes": "",
        }

    def test_replaces_generic_llm_pitch_with_deterministic_fallback(self) -> None:
        generic_output = {
            "subject": "STEM project for your museum",
            "body": (
                "Hello,\n\n"
                "I am writing because I am currently developing a STEM project that includes both a book and an interactive browser game. "
                "I noticed the programs at the Fort Worth Museum of Science and History and thought the project might align with your educational mission.\n\n"
                "The materials focus on simplifying technical concepts using a few key methods:\n"
                "* Narrative storytelling that explains logic * Interactive game mechanics for hands-on learning * Clear visuals for complex systems\n\n"
                "I would appreciate the chance to hear how your team typically evaluates new educational tools.\n\n"
                "Best,\nTaylor Bloomquist\nCorpus Christi, TX\nFueling Curiosity\nhttps://fuelingcuriosity.com\nGame demo: https://fuelingcuriosity.com/game"
            ),
        }
        with patch("src.draft_generator.generate_text_with_metadata", return_value=(__import__("json").dumps(generic_output), {"model": "test-model"})):
            draft = generate_draft_content(self.contact, config=None)
        self.assertTrue(draft.deterministic_fallback)
        self.assertIn("possible stem fit", draft.subject.lower())
        self.assertIn("review copy", draft.body.lower())

    def test_accepts_specific_personal_llm_output(self) -> None:
        good_output = {
            "subject": "Possible STEM fit for Fort Worth Museum of Science and History: refining book and browser game",
            "body": (
                "Hello Fort Worth Museum of Science and History team,\n\n"
                "I’m a full-time refinery engineer working in logistics in Corpus Christi. I built Fueling Curiosity because I was trying to explain my job to my kids, and it grew into something I think could help more families understand refining in a practical way.\n\n"
                "The project has two parts: a kids' book about refining and a browser game that walks through the crude-to-consumer path.\n\n"
                "I thought it might be worth sharing with Fort Worth Museum of Science and History as a possible fit for family programming or educator resources. If this looks relevant, I’d be glad to send a review copy or a short overview.\n\n"
                "Best,\nTaylor Bloomquist\nCorpus Christi, TX\nFueling Curiosity\nhttps://fuelingcuriosity.com\nGame demo: https://fuelingcuriosity.com/game"
            ),
        }
        with patch("src.draft_generator.generate_text_with_metadata", return_value=(__import__("json").dumps(good_output), {"model": "test-model"})):
            draft = generate_draft_content(self.contact, config=None)
        self.assertIn("Fort Worth Museum of Science and History", draft.subject)
        self.assertIn("Corpus Christi", draft.body)
        self.assertIn("kids", draft.body.lower())

    def test_uses_deterministic_fallback_when_llm_is_in_cooldown(self) -> None:
        with patch(
            "src.draft_generator.generate_text_with_metadata",
            side_effect=LLMCooldownError("Draft generation is currently in cooldown."),
        ):
            draft = generate_draft_content(self.contact, config=None)
        self.assertTrue(draft.deterministic_fallback)
        self.assertIn("review copy", draft.body.lower())
        self.assertNotIn("short overview", draft.body.lower())

    def test_uses_deterministic_fallback_when_llm_transport_fails(self) -> None:
        with patch(
            "src.draft_generator.generate_text_with_metadata",
            side_effect=LLMError("Draft generation failed unexpectedly. Please try again after a short pause."),
        ):
            draft = generate_draft_content(self.contact, config=None)
        self.assertTrue(draft.deterministic_fallback)
        self.assertIn("possible stem fit", draft.subject.lower())

    def test_suspicious_single_token_contact_name_falls_back_to_team(self) -> None:
        salutation = _salutation("EVENT", "meetings@energyworkforce.org", "Energy Workforce & Technology Council")
        self.assertEqual(salutation, "Hello Energy Workforce & Technology Council team,")

    def test_garbage_scraped_single_token_contact_name_falls_back_to_team(self) -> None:
        salutation = _salutation("Sensitive", "info@stem101.org", "The STEM Academy")
        self.assertEqual(salutation, "Hello The STEM Academy team,")

    def test_role_label_contact_name_falls_back_to_team(self) -> None:
        salutation = _salutation("Group Visits", "groupvisits@childmusephx.org", "Children's Museum of Phoenix")
        self.assertEqual(salutation, "Hello Children's Museum of Phoenix team,")

    def test_outreach_role_contact_name_falls_back_to_team(self) -> None:
        salutation = _salutation("Education Team", "education@museum.org", "Example Science Museum")
        self.assertEqual(salutation, "Hello Example Science Museum team,")

    def test_real_full_name_still_uses_personal_salutation(self) -> None:
        salutation = _salutation("Pete Obermueller", "pete@pawyo.org", "Petroleum Association of Wyoming")
        self.assertEqual(salutation, "Hi Pete,")

    def test_followup_template_avoids_change_language_and_tailored_offer(self) -> None:
        thread = {"last_subject": "Original subject"}
        draft = _followup_draft(self.contact, thread, config=None)
        self.assertNotIn("It now includes", draft.body)
        self.assertNotIn("tailored to", draft.body)
        self.assertIn("I’d be glad to send a review copy.", draft.body)

    def test_deterministic_fallback_uses_education_playbook_for_curriculum_contact(self) -> None:
        contact = {
            "organization": "Northwest ISD Curriculum Coordinators",
            "contact_name": "Kelly Suarez",
            "email": "kelly.suarez@nisdtx.org",
            "category": "education",
            "subcategory": "curriculum",
            "notes": "Science curriculum coordinator",
        }
        with patch(
            "src.draft_generator.generate_text_with_metadata",
            side_effect=LLMError("Draft generation failed unexpectedly. Please try again after a short pause."),
        ):
            draft = generate_draft_content(contact, config=None)
        self.assertTrue(draft.deterministic_fallback)
        self.assertIn("classroom", draft.body.lower())
        self.assertIn("curriculum", draft.body.lower())

    def test_deterministic_fallback_uses_public_sector_playbook_for_gov_contact(self) -> None:
        contact = {
            "organization": "Texas Energy Office",
            "contact_name": "",
            "email": "info@energyoffice.texas.gov",
            "category": "government",
            "subcategory": "energy_office",
            "notes": "state energy office",
            "source_url": "https://energyoffice.texas.gov/contact",
        }
        with patch(
            "src.draft_generator.generate_text_with_metadata",
            side_effect=LLMError("Draft generation failed unexpectedly. Please try again after a short pause."),
        ):
            draft = generate_draft_content(contact, config=None)
        self.assertTrue(draft.deterministic_fallback)
        self.assertIn("public stem", draft.body.lower())
        self.assertIn("energy-awareness", draft.body.lower())


if __name__ == "__main__":
    unittest.main()
