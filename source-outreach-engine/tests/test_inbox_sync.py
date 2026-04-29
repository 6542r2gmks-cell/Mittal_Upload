import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.config import AppConfig
from src.db import init_db
from src.inbox_sync import match_inbox_responses


class InboxSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        (self.root / "data").mkdir()
        (self.root / "logs").mkdir()
        self.conn = sqlite3.connect(self.root / "data" / "outreach_engine.db")
        self.conn.row_factory = sqlite3.Row
        init_db(self.conn)
        self.config = AppConfig(
            project_root=self.root,
            imap_host="",
            imap_port=993,
            imap_username_env_var="IMAP_USERNAME",
            imap_password_env_var="IMAP_PASSWORD",
            sent_folder="Sent",
            drafts_folder="Drafts",
            inbox_folder="INBOX",
            cooldown_days_exact_email=45,
            cooldown_days_same_domain=21,
            cooldown_days_same_org=30,
            default_from_name="Taylor Bloomquist",
            default_from_email_env_var="FROM_EMAIL",
            llm_models=["gemini-2.5-flash-lite", "gemini-2.5-flash", "gemini-flash-latest"],
            draft_output_dir=self.root / "data" / "draft_eml",
            log_file=self.root / "logs" / "app.log",
            discovery_user_agent="agent",
            discovery_timeout_seconds=10,
            discovery_max_pages_per_keyword=5,
            discovery_search_result_pages=2,
            discovery_follow_link_limit=3,
            discovery_allowed_domains=[],
            discovery_blocked_domains=[],
            discovery_keywords_default=[],
            discovery_allowed_subcategories={"science_museum", "oil_gas_publication", "stem_influencer"},
            discovery_require_email=True,
            discovery_require_recent_influencers=True,
            discovery_influencer_recent_days=183,
            plus_address_domains=set(),
            same_domain_review_excluded_domains=set(),
            scoring_rules={},
        )

    def tearDown(self) -> None:
        self.conn.close()
        self.temp_dir.cleanup()

    def test_match_prefers_non_sent_sync_contact_for_unique_domain(self) -> None:
        self.conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "hello@example.com",
                "hello@example.com",
                "example.com",
                "Alex",
                "Example Org",
                "magazine",
                "oil_gas_publication",
                "csv_import",
                "https://example.com",
                "",
                "",
                80,
                "high",
                0,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO review_results (contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (1, "SEND", "ok", "", "", "", "2026-03-24T00:00:00+00:00"),
        )
        self.conn.execute(
            "INSERT INTO sent_messages (message_id, base_message_id, sent_at, subject, body_snippet, to_email, to_name, domain, organization_guess, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<sent-unique-1>|hello@example.com",
                "<sent-unique-1>",
                "2026-03-20T00:30:00+00:00",
                "Hello",
                "Body",
                "hello@example.com",
                "Alex",
                "example.com",
                "Example Org",
                "Sent",
                "hash-unique-1",
                "2026-03-20T00:30:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "team@example.com",
                "team@example.com",
                "example.com",
                "Team",
                "Example Org",
                "",
                "",
                "sent_sync",
                "",
                "",
                "",
                0,
                "",
                0,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<reply-1>",
                "2026-03-24T01:00:00+00:00",
                "Re: Hello",
                "Thanks",
                "person@example.com",
                "Taylor",
                "example.com",
                "",
                "",
                "INBOX",
                "hash-1",
                "2026-03-24T01:00:00+00:00",
            ),
        )
        self.conn.commit()

        result = match_inbox_responses(self.conn, self.config)
        self.assertEqual(result["matched"], 1)
        row = self.conn.execute("SELECT contact_id, matched_by FROM response_matches").fetchone()
        self.assertEqual(row["contact_id"], 1)
        self.assertEqual(row["matched_by"], "unique_domain")

    def test_match_uses_thread_header_against_sent_message(self) -> None:
        self.conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "team@example.com",
                "team@example.com",
                "example.com",
                "Team",
                "Example Org",
                "magazine",
                "oil_gas_publication",
                "csv_import",
                "https://example.com",
                "",
                "",
                80,
                "high",
                0,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO review_results (contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (1, "SEND", "ok", "", "", "", "2026-03-24T00:00:00+00:00"),
        )
        self.conn.execute(
            "INSERT INTO sent_messages (message_id, sent_at, subject, body_snippet, to_email, to_name, domain, organization_guess, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<sent-1>|team@example.com",
                "2026-03-24T00:30:00+00:00",
                "Hello",
                "Body",
                "team@example.com",
                "Team",
                "example.com",
                "Example Org",
                "Sent",
                "hash-sent",
                "2026-03-24T00:30:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<reply-2>",
                "2026-03-24T01:00:00+00:00",
                "Re: Hello",
                "Thanks",
                "person@example.com",
                "Taylor",
                "example.com",
                "<sent-1>",
                "",
                "INBOX",
                "hash-2",
                "2026-03-24T01:00:00+00:00",
            ),
        )
        self.conn.commit()

        result = match_inbox_responses(self.conn, self.config)
        self.assertEqual(result["matched"], 1)
        row = self.conn.execute("SELECT contact_id, matched_by FROM response_matches").fetchone()
        self.assertEqual(row["contact_id"], 1)
        self.assertEqual(row["matched_by"], "thread_header")

    @patch("src.inbox_sync.generate_text_with_metadata")
    def test_explicit_opt_out_declines_contact_without_llm(self, mocked_generate_text) -> None:
        self.conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "hello@example.com",
                "hello@example.com",
                "example.com",
                "Alex",
                "Example Org",
                "magazine",
                "oil_gas_publication",
                "csv_import",
                "https://example.com",
                "",
                "",
                80,
                "high",
                0,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO review_results (contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (1, "SEND", "ok", "", "", "", "2026-03-24T00:00:00+00:00"),
        )
        self.conn.execute(
            "INSERT INTO outreach_status (contact_id, last_contacted_at, times_contacted, last_subject, status, cooldown_until, duplicate_risk, reply_outcome, followup_due_at, next_action, last_reviewed_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (1, "2026-03-24T00:00:00+00:00", 1, "Hello", "contacted", None, "none", "", "2026-04-01", "Follow up", "", "2026-03-24T00:00:00+00:00"),
        )
        self.conn.execute(
            "INSERT INTO drafts (contact_id, created_at, updated_at, campaign_type, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (1, "2026-03-24T00:00:00+00:00", "2026-03-24T00:00:00+00:00", "magazine", "Hello", "Body", "SEND", "ok", "queued", 0, None),
        )
        self.conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<reply-optout>",
                "2026-03-24T01:00:00+00:00",
                "Please unsubscribe me",
                "Please remove me and do not contact me again.",
                "hello@example.com",
                "Alex",
                "example.com",
                "",
                "",
                "INBOX",
                "hash-optout",
                "2026-03-24T01:00:00+00:00",
            ),
        )
        self.conn.commit()

        result = match_inbox_responses(self.conn, self.config)
        self.assertEqual(result["matched"], 1)
        mocked_generate_text.assert_not_called()
        response = self.conn.execute("SELECT outcome, notes FROM response_matches").fetchone()
        self.assertEqual(response["outcome"], "declined")
        self.assertIn("explicit_opt_out", response["notes"])
        status = self.conn.execute("SELECT reply_outcome, followup_due_at, status FROM outreach_status WHERE contact_id = 1").fetchone()
        self.assertEqual(status["reply_outcome"], "declined")
        self.assertIsNone(status["followup_due_at"])
        self.assertEqual(status["status"], "declined")
        draft = self.conn.execute("SELECT status FROM drafts WHERE contact_id = 1").fetchone()
        self.assertEqual(draft["status"], "archived")

    @patch("src.inbox_sync.generate_text_with_metadata")
    def test_not_interested_declines_contact_without_llm(self, mocked_generate_text) -> None:
        self.conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "hello@example.com",
                "hello@example.com",
                "example.com",
                "Alex",
                "Example Org",
                "magazine",
                "oil_gas_publication",
                "csv_import",
                "https://example.com",
                "",
                "",
                80,
                "high",
                0,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO review_results (contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (1, "SEND", "ok", "", "", "", "2026-03-24T00:00:00+00:00"),
        )
        self.conn.execute(
            "INSERT INTO outreach_status (contact_id, last_contacted_at, times_contacted, last_subject, status, cooldown_until, duplicate_risk, reply_outcome, followup_due_at, next_action, last_reviewed_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (1, "2026-03-24T00:00:00+00:00", 1, "Hello", "contacted", None, "none", "", "2026-04-01", "Follow up", "", "2026-03-24T00:00:00+00:00"),
        )
        self.conn.execute(
            "INSERT INTO drafts (contact_id, created_at, updated_at, campaign_type, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (1, "2026-03-24T00:00:00+00:00", "2026-03-24T00:00:00+00:00", "magazine", "Hello", "Body", "SEND", "ok", "queued", 0, None),
        )
        self.conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<reply-decline>",
                "2026-03-24T01:00:00+00:00",
                "Re: Hello",
                "Thanks, but we are not interested right now.",
                "hello@example.com",
                "Alex",
                "example.com",
                "",
                "",
                "INBOX",
                "hash-decline",
                "2026-03-24T01:00:00+00:00",
            ),
        )
        self.conn.commit()

        result = match_inbox_responses(self.conn, self.config)
        self.assertEqual(result["matched"], 1)
        mocked_generate_text.assert_not_called()
        response = self.conn.execute("SELECT outcome, notes FROM response_matches").fetchone()
        self.assertEqual(response["outcome"], "declined")
        self.assertIn("keyword_decline", response["notes"])
        status = self.conn.execute("SELECT reply_outcome, followup_due_at, status FROM outreach_status WHERE contact_id = 1").fetchone()
        self.assertEqual(status["reply_outcome"], "declined")
        self.assertIsNone(status["followup_due_at"])
        self.assertEqual(status["status"], "declined")
        draft = self.conn.execute("SELECT status FROM drafts WHERE contact_id = 1").fetchone()
        self.assertEqual(draft["status"], "archived")

    def test_transactional_noise_is_rejected_instead_of_queued_for_review(self) -> None:
        self.conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "oilandgasinfo@nd.gov",
                "oilandgasinfo@nd.gov",
                "nd.gov",
                "ND Oil and Gas",
                "North Dakota Oil and Gas",
                "government",
                "government_energy",
                "manual_entry",
                "https://www.nd.gov",
                "",
                "",
                60,
                "medium",
                0,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO sent_messages (message_id, sent_at, subject, body_snippet, to_email, to_name, domain, organization_guess, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<sent-noise>",
                "2026-03-24T00:30:00+00:00",
                "Hello",
                "Body",
                "oilandgasinfo@nd.gov",
                "ND Oil and Gas",
                "nd.gov",
                "North Dakota Oil and Gas",
                "Sent",
                "hash-noise",
                "2026-03-24T00:30:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<github-noise>",
                "2026-03-24T01:00:00+00:00",
                "You now have access to GitHub Copilot",
                "You now have access to GitHub Copilot Free. Please keep this information safe.",
                "noreply@github.com",
                "GitHub",
                "github.com",
                "",
                "",
                "INBOX",
                "hash-noise-inbox",
                "2026-03-24T01:00:00+00:00",
            ),
        )
        self.conn.commit()

        result = match_inbox_responses(self.conn, self.config)
        self.assertEqual(result["matched"], 0)
        self.assertEqual(result["review_queued"], 0)
        self.assertEqual(result["ignored_noise"], 1)
        review = self.conn.execute(
            "SELECT review_state, matched_by, match_reason, review_notes FROM inbound_reply_reviews WHERE inbox_message_id = 1"
        ).fetchone()
        self.assertEqual(review["review_state"], "rejected")
        self.assertEqual(review["matched_by"], "noise_filter")
        self.assertIn("non-outreach", review["review_notes"])

    def test_failed_delivery_notice_marks_exact_contact_bounced_from_body_email(self) -> None:
        self.conn.execute(
            "INSERT INTO contacts (id, email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                1,
                "hello@igniteconsulting.com",
                "hello@igniteconsulting.com",
                "igniteconsulting.com",
                "",
                "Ignite Consulting",
                "education",
                "education",
                "manual_entry",
                "https://www.consultignite.com/",
                "",
                "",
                70,
                "medium",
                0,
                "2026-04-15T17:00:00+00:00",
                "2026-04-15T17:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO drafts (contact_id, created_at, updated_at, campaign_type, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (1, "2026-04-15T17:00:00+00:00", "2026-04-15T17:00:00+00:00", "education", "Hello", "Body", "SEND", "ok", "queued", 0, None),
        )
        self.conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<bounce-exact>",
                "2026-04-15T17:18:06+00:00",
                "Undeliverable: Following up on Fueling Curiosity",
                "Your message to hello@igniteconsulting.com couldn't be delivered. hello wasn't found at igniteconsulting.com.",
                "postmaster@igniteconsulting.com",
                "Postmaster",
                "igniteconsulting.com",
                "",
                "",
                "INBOX",
                "hash-bounce-exact",
                "2026-04-15T17:18:06+00:00",
            ),
        )
        self.conn.commit()

        result = match_inbox_responses(self.conn, self.config)
        self.assertEqual(result["matched"], 0)
        self.assertEqual(result["bounces_processed"], 1)
        self.assertIsNone(self.conn.execute("SELECT id FROM response_matches").fetchone())
        review = self.conn.execute(
            "SELECT matched_by, review_state, candidate_contact_id FROM inbound_reply_reviews WHERE inbox_message_id = 1"
        ).fetchone()
        self.assertEqual(review["matched_by"], "bounce_dsn")
        self.assertEqual(review["review_state"], "confirmed")
        self.assertEqual(review["candidate_contact_id"], 1)
        event = self.conn.execute(
            "SELECT event_type, payload_json FROM contact_events WHERE contact_id = 1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(event["event_type"], "bounced")
        draft = self.conn.execute("SELECT status FROM drafts WHERE contact_id = 1").fetchone()
        self.assertEqual(draft["status"], "archived")

    def test_failed_delivery_notice_can_match_unique_local_part_alias(self) -> None:
        self.conn.execute(
            "INSERT INTO contacts (id, email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                1,
                "teachengineering@colorado.edu",
                "teachengineering@colorado.edu",
                "colorado.edu",
                "",
                "TeachEngineering",
                "education",
                "education",
                "manual_entry",
                "https://www.colorado.edu/",
                "",
                "",
                70,
                "medium",
                0,
                "2026-04-16T11:00:00+00:00",
                "2026-04-16T11:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO drafts (contact_id, created_at, updated_at, campaign_type, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (1, "2026-04-16T11:00:00+00:00", "2026-04-16T11:00:00+00:00", "education", "Hello", "Body", "SEND", "ok", "queued", 0, None),
        )
        self.conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<bounce-alias>",
                "2026-04-16T11:11:04+00:00",
                "Delivery Status Notification (Failure)",
                "Hello hello@fuelingcuriosity.com, We're writing to let you know that the group you tried to contact (teachengineering) may not exist, or you may not have permission to post messages to the group.",
                "mailer-daemon@googlemail.com",
                "Mail Delivery Subsystem",
                "googlemail.com",
                "",
                "",
                "INBOX",
                "hash-bounce-alias",
                "2026-04-16T11:11:04+00:00",
            ),
        )
        self.conn.commit()

        result = match_inbox_responses(self.conn, self.config)
        self.assertEqual(result["matched"], 0)
        self.assertEqual(result["bounces_processed"], 1)
        review = self.conn.execute(
            "SELECT matched_by, review_state, match_confidence, candidate_contact_id FROM inbound_reply_reviews WHERE inbox_message_id = 1"
        ).fetchone()
        self.assertEqual(review["matched_by"], "bounce_dsn")
        self.assertEqual(review["review_state"], "confirmed")
        self.assertEqual(review["match_confidence"], "medium")
        self.assertEqual(review["candidate_contact_id"], 1)
        event = self.conn.execute(
            "SELECT event_type FROM contact_events WHERE contact_id = 1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(event["event_type"], "bounced")
        draft = self.conn.execute("SELECT status FROM drafts WHERE contact_id = 1").fetchone()
        self.assertEqual(draft["status"], "archived")

    def test_failed_delivery_alias_does_not_mark_internal_sender_address_bounced(self) -> None:
        contacts = [
            (
                1,
                "teachengineering@colorado.edu",
                "teachengineering@colorado.edu",
                "colorado.edu",
                "TeachEngineering",
            ),
            (
                2,
                "hello@fuelingcuriosity.com",
                "hello@fuelingcuriosity.com",
                "fuelingcuriosity.com",
                "Fueling Curiosity",
            ),
        ]
        for contact_id, email, normalized_email, domain, organization in contacts:
            self.conn.execute(
                "INSERT INTO contacts (id, email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    contact_id,
                    email,
                    normalized_email,
                    domain,
                    "",
                    organization,
                    "education",
                    "education",
                    "manual_entry",
                    "",
                    "",
                    "",
                    70,
                    "medium",
                    0,
                    "2026-04-16T11:00:00+00:00",
                    "2026-04-16T11:00:00+00:00",
                ),
            )
        self.conn.execute(
            "INSERT INTO drafts (contact_id, created_at, updated_at, campaign_type, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (1, "2026-04-16T11:00:00+00:00", "2026-04-16T11:00:00+00:00", "education", "Hello", "Body", "SEND", "ok", "queued", 0, None),
        )
        self.conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<bounce-alias-self>",
                "2026-04-16T11:11:04+00:00",
                "Delivery Status Notification (Failure)",
                "Hello hello@fuelingcuriosity.com, We're writing to let you know that the group you tried to contact (teachengineering) may not exist, or you may not have permission to post messages to the group.",
                "mailer-daemon@googlemail.com",
                "Mail Delivery Subsystem",
                "googlemail.com",
                "",
                "",
                "INBOX",
                "hash-bounce-alias-self",
                "2026-04-16T11:11:04+00:00",
            ),
        )
        self.conn.commit()

        result = match_inbox_responses(self.conn, self.config)
        self.assertEqual(result["bounces_processed"], 1)
        internal = self.conn.execute(
            "SELECT COUNT(*) AS c FROM contact_events WHERE contact_id = 2 AND event_type = 'bounced'"
        ).fetchone()
        self.assertEqual(internal["c"], 0)
        bounced = self.conn.execute(
            "SELECT COUNT(*) AS c FROM contact_events WHERE contact_id = 1 AND event_type = 'bounced'"
        ).fetchone()
        self.assertEqual(bounced["c"], 1)

    @patch("src.inbox_sync.generate_text_with_metadata", return_value=("neutral", {"model": "test-model"}))
    def test_ambiguous_reply_still_uses_llm(self, mocked_generate_text) -> None:
        self.conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "hello@example.com",
                "hello@example.com",
                "example.com",
                "Alex",
                "Example Org",
                "magazine",
                "oil_gas_publication",
                "csv_import",
                "https://example.com",
                "",
                "",
                80,
                "high",
                0,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<reply-neutral>",
                "2026-03-24T01:00:00+00:00",
                "Re: Hello",
                "Thanks for sending this over.",
                "hello@example.com",
                "Alex",
                "example.com",
                "",
                "",
                "INBOX",
                "hash-neutral",
                "2026-03-24T01:00:00+00:00",
            ),
        )
        self.conn.commit()

        result = match_inbox_responses(self.conn, self.config)
        self.assertEqual(result["matched"], 1)
        mocked_generate_text.assert_called_once()
        response = self.conn.execute("SELECT outcome, notes FROM response_matches").fetchone()
        self.assertEqual(response["outcome"], "neutral")
        self.assertIn("llm:neutral", response["notes"])

    def test_organization_mention_routes_to_review_queue(self) -> None:
        self.conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "jenny@science.mom",
                "jenny@science.mom",
                "science.mom",
                "Jenny",
                "Science Mom",
                "education",
                "stem_influencer",
                "csv_import",
                "https://science.mom",
                "",
                "",
                80,
                "high",
                0,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO sent_messages (message_id, base_message_id, sent_at, subject, body_snippet, to_email, to_name, domain, organization_guess, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<sent-smom>|jenny@science.mom",
                "<sent-smom>",
                "2026-03-25T00:30:00+00:00",
                "Hello Science Mom",
                "Body",
                "jenny@science.mom",
                "Jenny",
                "science.mom",
                "Science Mom",
                "Sent",
                "hash-smom",
                "2026-03-25T00:30:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<mention-review>",
                "2026-03-26T01:00:00+00:00",
                "Science Mom review copy",
                "We would be happy to receive a copy for Science Center of Iowa.",
                "dan.raedeker@sciowa.org",
                "Dan Raedeker",
                "sciowa.org",
                "",
                "",
                "INBOX",
                "hash-mention-review",
                "2026-03-26T01:00:00+00:00",
            ),
        )
        self.conn.commit()

        result = match_inbox_responses(self.conn, self.config)
        self.assertEqual(result["matched"], 0)
        self.assertEqual(result["review_queued"], 1)
        self.assertIsNone(self.conn.execute("SELECT id FROM response_matches").fetchone())
        review = self.conn.execute("SELECT matched_by, review_state FROM inbound_reply_reviews").fetchone()
        self.assertEqual(review["matched_by"], "organization_mention")
        self.assertEqual(review["review_state"], "pending")

    def test_low_confidence_organization_mention_is_ignored(self) -> None:
        self.conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "hello@rbnenergy.com",
                "hello@rbnenergy.com",
                "rbnenergy.com",
                "RBN",
                "RBN Energy",
                "advocacy",
                "energy_media",
                "csv_import",
                "https://rbnenergy.com",
                "",
                "",
                70,
                "medium",
                0,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO sent_messages (message_id, base_message_id, sent_at, subject, body_snippet, to_email, to_name, domain, organization_guess, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<sent-rbn>|hello@rbnenergy.com",
                "<sent-rbn>",
                "2026-03-25T00:30:00+00:00",
                "Hello RBN",
                "Body",
                "hello@rbnenergy.com",
                "RBN",
                "rbnenergy.com",
                "RBN Energy",
                "Sent",
                "hash-rbn",
                "2026-03-25T00:30:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<mention-ignore>",
                "2026-03-26T01:00:00+00:00",
                "Save Room - More Natural Gas Storage Capacity Planned",
                "Newsletter update from RBN Energy on storage capacity trends.",
                "drbraziel@rbnenergy.com",
                "RBN Energy",
                "rbnenergy.com",
                "",
                "",
                "INBOX",
                "hash-mention-ignore",
                "2026-03-26T01:00:00+00:00",
            ),
        )
        self.conn.commit()

        result = match_inbox_responses(self.conn, self.config)
        self.assertEqual(result["matched"], 0)
        self.assertEqual(result["review_queued"], 0)
        self.assertEqual(result["ignored_noise"], 1)
        review = self.conn.execute("SELECT matched_by, review_state, match_reason FROM inbound_reply_reviews").fetchone()
        self.assertEqual(review["matched_by"], "low_confidence_nonreply")
        self.assertEqual(review["review_state"], "rejected")
        self.assertIn("lacked reply-like signals", review["match_reason"])

    def test_conflicting_thread_header_routes_to_review(self) -> None:
        self.conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "jenny@science.mom",
                "jenny@science.mom",
                "science.mom",
                "Jenny",
                "Science Mom",
                "education",
                "stem_influencer",
                "csv_import",
                "https://science.mom",
                "",
                "",
                80,
                "high",
                0,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO sent_messages (message_id, base_message_id, sent_at, subject, body_snippet, to_email, to_name, domain, organization_guess, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<sent-conflict>|jenny@science.mom",
                "<sent-conflict>",
                "2026-03-25T00:30:00+00:00",
                "Hello",
                "Body",
                "jenny@science.mom",
                "Jenny",
                "science.mom",
                "Science Mom",
                "Sent",
                "hash-conflict",
                "2026-03-25T00:30:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<reply-conflict>",
                "2026-03-26T01:00:00+00:00",
                "Re: Hello",
                "Thanks",
                "dan.raedeker@sciowa.org",
                "Dan Raedeker",
                "sciowa.org",
                "<sent-conflict>",
                "",
                "INBOX",
                "hash-reply-conflict",
                "2026-03-26T01:00:00+00:00",
            ),
        )
        self.conn.commit()

        result = match_inbox_responses(self.conn, self.config)
        self.assertEqual(result["matched"], 0)
        review = self.conn.execute("SELECT matched_by FROM inbound_reply_reviews").fetchone()
        self.assertEqual(review["matched_by"], "thread_header_conflict")

    def test_sciowa_reply_does_not_map_to_science_mom(self) -> None:
        contacts = [
            (
                "jenny@science.mom",
                "jenny@science.mom",
                "science.mom",
                "Jenny",
                "Science Mom",
                "education",
                "stem_influencer",
                "csv_import",
                "https://science.mom",
            ),
            (
                "dan.raedeker@sciowa.org",
                "dan.raedeker@sciowa.org",
                "sciowa.org",
                "Dan Raedeker",
                "Science Center of Iowa",
                "museum",
                "science_museum",
                "sent_sync",
                "https://www.sciowa.org/",
            ),
        ]
        for index, (email, normalized, domain, name, org, category, subcategory, source, source_url) in enumerate(contacts, start=1):
            self.conn.execute(
                "INSERT INTO contacts (id, email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (index, email, normalized, domain, name, org, category, subcategory, source, source_url, "", "", 80 if index == 1 else 0, "high" if index == 1 else "", 0, "2026-03-24T00:00:00+00:00", "2026-03-24T00:00:00+00:00"),
            )
        self.conn.execute(
            "INSERT INTO sent_messages (message_id, base_message_id, sent_at, subject, body_snippet, to_email, to_name, domain, organization_guess, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<sent-sciowa>|dan.raedeker@sciowa.org",
                "<sent-sciowa>",
                "2026-03-25T00:30:00+00:00",
                "STEM resource for Science Center of Iowa",
                "Body",
                "dan.raedeker@sciowa.org",
                "Dan Raedeker",
                "sciowa.org",
                "Science Center of Iowa",
                "Sent",
                "hash-sciowa",
                "2026-03-25T00:30:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<reply-sciowa>",
                "2026-03-26T01:00:00+00:00",
                "STEM resource for Science Center of Iowa",
                "We would be happy to receive a review copy.",
                "dan.raedeker@sciowa.org",
                "Dan Raedeker",
                "sciowa.org",
                "",
                "",
                "INBOX",
                "hash-reply-sciowa",
                "2026-03-26T01:00:00+00:00",
            ),
        )
        self.conn.commit()

        result = match_inbox_responses(self.conn, self.config)
        self.assertEqual(result["matched"], 1)
        row = self.conn.execute("SELECT contact_id, matched_by FROM response_matches").fetchone()
        self.assertEqual(row["contact_id"], 2)
        self.assertNotEqual(row["contact_id"], 1)
        self.assertEqual(row["matched_by"], "exact_email")


if __name__ == "__main__":
    unittest.main()
