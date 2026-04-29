import sqlite3
import tempfile
import unittest
from pathlib import Path

from src.db import init_db, sync_outreach_threads
from src.ui_queries import discovery_candidate_rows, pipeline_rows


class ThreadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "outreach_engine.db"
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        init_db(self.conn)

    def tearDown(self) -> None:
        self.conn.close()
        self.temp_dir.cleanup()

    def test_sync_threads_marks_old_first_touch_as_followup_due(self) -> None:
        self.conn.execute(
            """
            INSERT INTO contacts (
                email, normalized_email, domain, contact_name, organization, category, subcategory, source,
                source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "editor@example.com",
                "editor@example.com",
                "example.com",
                "Editor",
                "Example Magazine",
                "magazine",
                "oil_gas_publication",
                "csv_import",
                "https://example.com",
                "Texas",
                "",
                90,
                "high",
                0,
                "2026-03-01T00:00:00+00:00",
                "2026-03-01T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO review_results (contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at) VALUES (1, 'SEND', 'ok', '', '', '', '2026-03-01T00:00:00+00:00')"
        )
        self.conn.execute(
            """
            INSERT INTO sent_messages (
                message_id, base_message_id, sent_at, subject, body_snippet, to_email, to_name, domain, organization_guess, mailbox_folder, raw_hash, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "<msg-1@example.com>|editor@example.com",
                "<msg-1@example.com>",
                "2026-03-01T00:00:00+00:00",
                "Hello",
                "Body",
                "editor@example.com",
                "Editor",
                "example.com",
                "Example Magazine",
                "Sent",
                "hash-1",
                "2026-03-01T00:00:00+00:00",
            ),
        )
        self.conn.commit()

        sync_outreach_threads(self.conn)
        rows = pipeline_rows(self.conn)
        self.assertEqual(rows[0]["thread_status"], "followup_due")
        self.assertEqual(rows[0]["followup_count"], 0)

    def test_sync_threads_treats_second_send_one_day_later_as_followup_met(self) -> None:
        self.conn.execute(
            """
            INSERT INTO contacts (
                email, normalized_email, domain, contact_name, organization, category, subcategory, source,
                source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "editor@example.com",
                "editor@example.com",
                "example.com",
                "Editor",
                "Example Magazine",
                "magazine",
                "oil_gas_publication",
                "csv_import",
                "https://example.com",
                "Texas",
                "",
                90,
                "high",
                0,
                "2026-03-01T00:00:00+00:00",
                "2026-03-01T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO review_results (contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at) VALUES (1, 'SEND', 'ok', '', '', '', '2026-03-01T00:00:00+00:00')"
        )
        self.conn.executemany(
            """
            INSERT INTO sent_messages (
                message_id, base_message_id, sent_at, subject, body_snippet, to_email, to_name, domain, organization_guess, mailbox_folder, raw_hash, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    "<msg-1@example.com>|editor@example.com",
                    "<msg-1@example.com>",
                    "2026-03-20T00:00:00+00:00",
                    "Hello",
                    "Body",
                    "editor@example.com",
                    "Editor",
                    "example.com",
                    "Example Magazine",
                    "Sent",
                    "hash-1",
                    "2026-03-20T00:00:00+00:00",
                ),
                (
                    "<msg-2@example.com>|editor@example.com",
                    "<msg-2@example.com>",
                    "2026-03-21T01:00:00+00:00",
                    "Follow up",
                    "Body",
                    "editor@example.com",
                    "Editor",
                    "example.com",
                    "Example Magazine",
                    "Sent",
                    "hash-2",
                    "2026-03-21T01:00:00+00:00",
                ),
            ],
        )
        self.conn.commit()

        sync_outreach_threads(self.conn)
        row = self.conn.execute(
            "SELECT thread_status, followup_count, next_followup_due_at, success_state FROM outreach_threads WHERE contact_id = 1"
        ).fetchone()
        self.assertEqual(row["thread_status"], "closed")
        self.assertEqual(row["success_state"], "no_reply")
        self.assertEqual(row["followup_count"], 1)
        self.assertIsNone(row["next_followup_due_at"])

    def test_sync_threads_same_day_second_send_does_not_satisfy_followup(self) -> None:
        self.conn.execute(
            """
            INSERT INTO contacts (
                email, normalized_email, domain, contact_name, organization, category, subcategory, source,
                source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "editor@example.com",
                "editor@example.com",
                "example.com",
                "Editor",
                "Example Magazine",
                "magazine",
                "oil_gas_publication",
                "csv_import",
                "https://example.com",
                "Texas",
                "",
                90,
                "high",
                0,
                "2026-03-01T00:00:00+00:00",
                "2026-03-01T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO review_results (contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at) VALUES (1, 'SEND', 'ok', '', '', '', '2026-03-01T00:00:00+00:00')"
        )
        self.conn.executemany(
            """
            INSERT INTO sent_messages (
                message_id, base_message_id, sent_at, subject, body_snippet, to_email, to_name, domain, organization_guess, mailbox_folder, raw_hash, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    "<msg-1@example.com>|editor@example.com",
                    "<msg-1@example.com>",
                    "2026-03-01T00:00:00+00:00",
                    "Hello",
                    "Body",
                    "editor@example.com",
                    "Editor",
                    "example.com",
                    "Example Magazine",
                    "Sent",
                    "hash-1",
                    "2026-03-01T00:00:00+00:00",
                ),
                (
                    "<msg-2@example.com>|editor@example.com",
                    "<msg-2@example.com>",
                    "2026-03-01T08:00:00+00:00",
                    "Quick resend",
                    "Body",
                    "editor@example.com",
                    "Editor",
                    "example.com",
                    "Example Magazine",
                    "Sent",
                    "hash-2",
                    "2026-03-01T08:00:00+00:00",
                ),
            ],
        )
        self.conn.commit()

        sync_outreach_threads(self.conn)
        row = pipeline_rows(self.conn)[0]
        self.assertEqual(row["thread_status"], "followup_due")
        self.assertEqual(row["followup_count"], 0)

    def test_sync_threads_treats_legacy_contact_form_placeholder_as_contact_form(self) -> None:
        self.conn.execute(
            """
            INSERT INTO contacts (
                email, normalized_email, domain, contact_name, organization, category, subcategory, source,
                source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "contact form",
                "contact form",
                "example.org",
                "Programs Team",
                "Example Contact Form Org",
                "education",
                "stem_program",
                "discovery_candidate",
                "https://example.org/contact",
                "",
                "Legacy placeholder contact form lead",
                70,
                "medium",
                0,
                "2026-04-01T00:00:00+00:00",
                "2026-04-01T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO review_results (contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at) VALUES (1, 'SEND', 'ok', '', '', '', '2026-04-01T00:00:00+00:00')"
        )
        self.conn.commit()

        sync_outreach_threads(self.conn)

        row = pipeline_rows(self.conn)[0]
        thread = self.conn.execute("SELECT primary_email, source_contact_method FROM outreach_threads WHERE contact_id = 1").fetchone()
        self.assertEqual(row["source_contact_method"], "contact_form")
        self.assertEqual(thread["source_contact_method"], "contact_form")
        self.assertFalse(thread["primary_email"])

    def test_sync_threads_switches_contact_form_thread_to_email_when_contact_is_fixed(self) -> None:
        self.conn.execute(
            """
            INSERT INTO contacts (
                email, normalized_email, domain, contact_name, organization, category, subcategory, source,
                source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                None,
                None,
                "example.org",
                "Programs Team",
                "Example Contact Form Org",
                "education",
                "stem_program",
                "discovery_candidate",
                "https://example.org/contact",
                "",
                "Started as a contact form lead",
                70,
                "medium",
                1,
                "2026-04-01T00:00:00+00:00",
                "2026-04-01T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO review_results (contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at) VALUES (1, 'SEND', 'ok', '', '', '', '2026-04-01T00:00:00+00:00')"
        )
        self.conn.commit()

        sync_outreach_threads(self.conn)
        self.conn.execute(
            """
            UPDATE contacts
            SET email = ?, normalized_email = ?, domain = ?, missing_email = 0, updated_at = ?
            WHERE id = 1
            """,
            ("team@example.org", "team@example.org", "example.org", "2026-04-02T00:00:00+00:00"),
        )
        self.conn.commit()

        sync_outreach_threads(self.conn)

        row = pipeline_rows(self.conn)[0]
        thread = self.conn.execute("SELECT primary_email, source_contact_method FROM outreach_threads WHERE contact_id = 1").fetchone()
        self.assertEqual(row["source_contact_method"], "email")
        self.assertEqual(thread["source_contact_method"], "email")
        self.assertEqual(thread["primary_email"], "team@example.org")

    def test_sync_threads_marks_reply_thread_as_replied(self) -> None:
        self.conn.execute(
            """
            INSERT INTO contacts (
                email, normalized_email, domain, contact_name, organization, category, subcategory, source,
                source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "hello@example.com",
                "hello@example.com",
                "example.com",
                "Alex",
                "Example Museum",
                "museum",
                "science_museum",
                "csv_import",
                "https://example.com",
                "Texas",
                "",
                90,
                "high",
                0,
                "2026-03-01T00:00:00+00:00",
                "2026-03-01T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO review_results (contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at) VALUES (1, 'SEND', 'ok', '', '', '', '2026-03-01T00:00:00+00:00')"
        )
        self.conn.execute(
            """
            INSERT INTO sent_messages (
                message_id, base_message_id, sent_at, subject, body_snippet, to_email, to_name, domain, organization_guess, mailbox_folder, raw_hash, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "<msg-2@example.com>|hello@example.com",
                "<msg-2@example.com>",
                "2026-03-20T00:00:00+00:00",
                "Hello",
                "Body",
                "hello@example.com",
                "Alex",
                "example.com",
                "Example Museum",
                "Sent",
                "hash-2",
                "2026-03-20T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            """
            INSERT INTO inbox_messages (
                message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "<reply-1@example.com>",
                "2026-03-21T00:00:00+00:00",
                "Re: Hello",
                "Thanks",
                "hello@example.com",
                "Alex",
                "example.com",
                "<msg-2@example.com>",
                "<msg-2@example.com>",
                "INBOX",
                "hash-3",
                "2026-03-21T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO response_matches (contact_id, inbox_message_id, matched_by, outcome, notes, created_at) VALUES (1, 1, 'thread_header', 'positive', '', '2026-03-21T00:00:00+00:00')"
        )
        self.conn.commit()

        sync_outreach_threads(self.conn)
        rows = pipeline_rows(self.conn)
        self.assertEqual(rows[0]["thread_status"], "replied")
        self.assertEqual(rows[0]["success_state"], "positive")
        match = self.conn.execute("SELECT canonical_contact_id, thread_id FROM response_matches WHERE inbox_message_id = 1").fetchone()
        self.assertEqual(match["canonical_contact_id"], 1)
        self.assertIsNotNone(match["thread_id"])

    def test_sync_threads_can_rebuild_when_ai_calls_reference_existing_thread(self) -> None:
        self.conn.execute(
            """
            INSERT INTO contacts (
                email, normalized_email, domain, contact_name, organization, category, subcategory, source,
                source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "hello@example.com",
                "hello@example.com",
                "example.com",
                "Alex",
                "Example Museum",
                "museum",
                "science_museum",
                "csv_import",
                "https://example.com",
                "Texas",
                "",
                90,
                "high",
                0,
                "2026-03-01T00:00:00+00:00",
                "2026-03-01T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO review_results (contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at) VALUES (1, 'SEND', 'ok', '', '', '', '2026-03-01T00:00:00+00:00')"
        )
        self.conn.execute(
            """
            INSERT INTO sent_messages (
                message_id, base_message_id, sent_at, subject, body_snippet, to_email, to_name, domain, organization_guess, mailbox_folder, raw_hash, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "<msg-10@example.com>|hello@example.com",
                "<msg-10@example.com>",
                "2026-03-25T00:00:00+00:00",
                "Hello",
                "Body",
                "hello@example.com",
                "Alex",
                "example.com",
                "Example Museum",
                "Sent",
                "hash-10",
                "2026-03-25T00:00:00+00:00",
            ),
        )
        self.conn.commit()

        sync_outreach_threads(self.conn)
        original_thread_id = self.conn.execute("SELECT id FROM outreach_threads WHERE contact_id = 1").fetchone()[0]
        self.conn.execute(
            """
            INSERT INTO ai_calls (
                task_type, model, prompt_version, contact_id, thread_id, latency_ms, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("draft_generation", "gemini-2.5-flash-lite", "test", 1, original_thread_id, 120, "success", "2026-03-25T00:00:10+00:00"),
        )
        self.conn.commit()

        sync_outreach_threads(self.conn)
        rebuilt_thread_id = self.conn.execute("SELECT id FROM outreach_threads WHERE contact_id = 1").fetchone()[0]
        ai_thread_id = self.conn.execute("SELECT thread_id FROM ai_calls WHERE contact_id = 1").fetchone()[0]
        self.assertEqual(ai_thread_id, rebuilt_thread_id)

    def test_sync_threads_marks_manual_reply_outcome_as_replied_without_inbound_mail(self) -> None:
        self.conn.execute(
            """
            INSERT INTO contacts (
                email, normalized_email, domain, contact_name, organization, category, subcategory, source,
                source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "hello@example.com",
                "hello@example.com",
                "example.com",
                "Alex",
                "Example Museum",
                "museum",
                "science_museum",
                "csv_import",
                "https://example.com",
                "Texas",
                "",
                90,
                "high",
                0,
                "2026-03-01T00:00:00+00:00",
                "2026-03-01T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO review_results (contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at) VALUES (1, 'SEND', 'ok', '', '', '', '2026-03-01T00:00:00+00:00')"
        )
        self.conn.execute(
            """
            INSERT INTO sent_messages (
                message_id, base_message_id, sent_at, subject, body_snippet, to_email, to_name, domain, organization_guess, mailbox_folder, raw_hash, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "<msg-3@example.com>|hello@example.com",
                "<msg-3@example.com>",
                "2026-03-20T00:00:00+00:00",
                "Hello",
                "Body",
                "hello@example.com",
                "Alex",
                "example.com",
                "Example Museum",
                "Sent",
                "hash-3",
                "2026-03-20T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            """
            INSERT INTO outreach_status (
                contact_id, last_contacted_at, times_contacted, last_subject, status, cooldown_until,
                duplicate_risk, reply_outcome, followup_due_at, next_action, last_reviewed_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                "2026-03-20T00:00:00+00:00",
                1,
                "Hello",
                "responded",
                None,
                "none",
                "positive",
                None,
                "Prepare follow-up packet",
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        self.conn.commit()

        sync_outreach_threads(self.conn)
        rows = pipeline_rows(self.conn)
        self.assertEqual(rows[0]["thread_status"], "replied")
        self.assertEqual(rows[0]["success_state"], "positive")

    def test_discovery_candidates_require_source_url(self) -> None:
        self.conn.execute(
            "INSERT INTO discovery_runs (keyword, started_at, completed_at, status, result_count, notes) VALUES ('museum', '2026-03-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00', 'completed', 0, '{}')"
        )
        self.conn.execute(
            """
            INSERT INTO discovery_candidates (
                run_id, candidate_key, keyword, organization, contact_name, email, domain, category, subcategory, source_url,
                website_url, website_label, evidence_snippet, confidence_score, auto_outcome, decision, decision_reason, state,
                promoted_contact_id, created_at, updated_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (1, "one", "museum", "Visible Candidate", "", "hello@example.com", "example.com", "museum", "science_museum", "https://example.com/contact", "https://example.com/", "example.com", "", 50, "review_candidate", "pending", "", "pending", None, "2026-03-01T00:00:00+00:00", "2026-03-01T00:00:00+00:00", "2026-03-01T00:00:00+00:00"),
        )
        self.conn.execute(
            """
            INSERT INTO discovery_candidates (
                run_id, candidate_key, keyword, organization, contact_name, email, domain, category, subcategory, source_url,
                website_url, website_label, evidence_snippet, confidence_score, auto_outcome, decision, decision_reason, state,
                promoted_contact_id, created_at, updated_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (1, "two", "museum", "Hidden Candidate", "", "hello@example.net", "example.net", "museum", "science_museum", "", "", "", "", 40, "review_candidate", "pending", "", "pending", None, "2026-03-01T00:00:00+00:00", "2026-03-01T00:00:00+00:00", "2026-03-01T00:00:00+00:00"),
        )
        self.conn.commit()

        rows = discovery_candidate_rows(self.conn)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["organization"], "Visible Candidate")


if __name__ == "__main__":
    unittest.main()
