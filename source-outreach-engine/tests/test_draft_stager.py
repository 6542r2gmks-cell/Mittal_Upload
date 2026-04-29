import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.config import AppConfig
from src.db import init_db, sync_outreach_threads
from src.draft_stager import cleanup_ineligible_active_drafts, draft_stage_preflight, stage_drafts


class FakeIMAPClient:
    def __init__(self, *args, **kwargs):
        self.cleared = 0
        self.appended = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return None

    def clear_folder(self, folder: str) -> int:
        self.cleared += 3
        return 3

    def append_draft(self, folder: str, message_bytes: bytes) -> None:
        self.appended.append((folder, message_bytes))


class DraftStagerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        (self.root / "data").mkdir()
        (self.root / "logs").mkdir()
        (self.root / "data" / "draft_eml").mkdir()
        self.conn = sqlite3.connect(self.root / "data" / "outreach_engine.db")
        self.conn.row_factory = sqlite3.Row
        init_db(self.conn)
        campaign_id = self.conn.execute("SELECT id FROM campaigns LIMIT 1").fetchone()[0]
        self.conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "person@example.com",
                "person@example.com",
                "example.com",
                "Alex Example",
                "Example Org",
                "museum",
                "science_museum",
                "csv_import",
                "https://example.com",
                "Texas",
                "",
                90,
                "high",
                0,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        for draft_id, status in ((1, "approved"), (2, "queued"), (3, "edited")):
            self.conn.execute(
                "INSERT INTO drafts (id, contact_id, campaign_id, created_at, updated_at, campaign_type, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    draft_id,
                    1,
                    campaign_id,
                    "2026-03-24T00:00:00+00:00",
                    "2026-03-24T00:00:00+00:00",
                    "museum",
                    f"Subject {draft_id}",
                    f"Body {draft_id}",
                    "SEND",
                    "ok",
                    status,
                    0,
                    None,
                ),
            )
        self.conn.commit()
        self.config = AppConfig(
            project_root=self.root,
            imap_host="mail.example.com",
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
        os.environ["IMAP_USERNAME"] = "user@example.com"
        os.environ["IMAP_PASSWORD"] = "secret"
        os.environ["FROM_EMAIL"] = "user@example.com"

    def tearDown(self) -> None:
        self.conn.close()
        self.temp_dir.cleanup()

    @patch("src.draft_stager.IMAPClient", FakeIMAPClient)
    def test_stage_all_approved_only_stages_approved(self) -> None:
        result = stage_drafts(self.conn, self.config, scope="approved_all")
        self.assertEqual(result["success"], 1)
        self.assertEqual(result["scope"], "approved_all")
        rows = self.conn.execute("SELECT id, status, imap_draft_saved FROM drafts ORDER BY id").fetchall()
        by_id = {row["id"]: dict(row) for row in rows}
        self.assertEqual(by_id[1]["status"], "staged")
        self.assertEqual(by_id[1]["imap_draft_saved"], 1)
        self.assertEqual(by_id[2]["status"], "queued")
        self.assertEqual(by_id[2]["imap_draft_saved"], 0)
        self.assertEqual(by_id[3]["status"], "edited")
        self.assertEqual(by_id[3]["imap_draft_saved"], 0)

    @patch("src.draft_stager.IMAPClient", FakeIMAPClient)
    def test_stage_all_approved_can_clear_folder_first(self) -> None:
        result = stage_drafts(self.conn, self.config, scope="approved_all", clear_imap_folder=True)
        self.assertEqual(result["cleared"], 3)
        self.assertEqual(result["success"], 1)

    def test_cleanup_ineligible_active_drafts_archives_reviewed_contact(self) -> None:
        self.conn.execute(
            "INSERT INTO decision_overrides (contact_id, decision, reason, updated_at) VALUES (?, ?, ?, ?)",
            (1, "REVIEW", "Need another pass", "2026-03-24T01:00:00+00:00"),
        )
        self.conn.commit()
        cleanup = cleanup_ineligible_active_drafts(self.conn)
        self.assertEqual(cleanup["archived_count"], 3)
        statuses = self.conn.execute("SELECT status FROM drafts ORDER BY id").fetchall()
        self.assertTrue(all(row["status"] == "archived" for row in statuses))

    def test_draft_stage_preflight_reports_counts(self) -> None:
        self.conn.execute("UPDATE drafts SET status = 'staged', imap_draft_saved = 1 WHERE id = 1")
        self.conn.execute("UPDATE drafts SET status = 'sent_external' WHERE id = 2")
        self.conn.commit()
        preflight = draft_stage_preflight(self.conn)
        self.assertEqual(preflight["active_local_drafts"], 2)
        self.assertEqual(preflight["staged_local_drafts"], 1)
        self.assertEqual(preflight["sent_external_drafts"], 1)
        self.assertEqual(preflight["archived_drafts"], 0)
        self.assertEqual(preflight["restage_candidate_count"], 1)
        self.assertEqual(preflight["draft_ids"], [1])

    @patch("src.draft_stager.IMAPClient", FakeIMAPClient)
    def test_contact_form_drafts_are_not_staged_or_cleaned_up_as_missing_email(self) -> None:
        self.conn.execute(
            "INSERT INTO contacts (id, email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                2,
                None,
                None,
                "contact.example",
                "Programs Team",
                "Contact Form Org",
                "museum",
                "science_museum",
                "csv_import",
                "https://contact.example/form",
                "Texas",
                "",
                88,
                "high",
                1,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO review_results (contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (2, "SEND", "contact form workflow", "", "", "", "2026-03-23T00:00:00+00:00"),
        )
        self.conn.execute(
            "INSERT INTO drafts (id, contact_id, campaign_id, created_at, updated_at, campaign_type, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                4,
                2,
                1,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
                "museum",
                "Form subject",
                "Form body",
                "SEND",
                "ok",
                "approved",
                0,
                None,
            ),
        )
        self.conn.commit()
        sync_outreach_threads(self.conn)
        preflight = draft_stage_preflight(self.conn)
        self.assertEqual(preflight["draft_ids"], [1])
        cleanup = cleanup_ineligible_active_drafts(self.conn)
        self.assertEqual(cleanup["archived_count"], 0)
        result = stage_drafts(self.conn, self.config, scope="approved_all")
        self.assertEqual(result["success"], 1)
        statuses = {row["id"]: row["status"] for row in self.conn.execute("SELECT id, status FROM drafts").fetchall()}
        self.assertEqual(statuses[1], "staged")
        self.assertEqual(statuses[4], "approved")

    @patch("src.draft_stager.IMAPClient", FakeIMAPClient)
    def test_followup_draft_is_skipped_when_same_domain_already_replied(self) -> None:
        self.conn.execute(
            """
            INSERT INTO outreach_threads (
                id, contact_id, primary_email, primary_domain, source_contact_method, thread_status, success_state,
                first_touch_at, last_outbound_at, last_inbound_at, last_touch_type, next_followup_due_at, followup_count,
                last_message_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                1,
                "person@example.com",
                "example.com",
                "email",
                "followup_due",
                "no_reply",
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
                None,
                "first_touch",
                "2026-03-30T00:00:00+00:00",
                0,
                "<msg-1@example.com>",
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        self.conn.execute("UPDATE drafts SET thread_id = 1, touch_type = 'followup_1' WHERE id = 1")
        self.conn.execute(
            "INSERT INTO contacts (id, email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                2,
                "other@outside.com",
                "other@outside.com",
                "outside.com",
                "Outside Contact",
                "Outside Org",
                "museum",
                "science_museum",
                "csv_import",
                "https://outside.com",
                "",
                "",
                50,
                "medium",
                0,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO inbox_messages (id, message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                1,
                "<reply-1@example.com>",
                "2026-03-25T00:00:00+00:00",
                "Re: Hello",
                "Thanks for sharing",
                "reply@example.com",
                "Reply Person",
                "example.com",
                "<msg-1@example.com>",
                "<msg-1@example.com>",
                "INBOX",
                "hash-1",
                "2026-03-25T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO response_matches (contact_id, canonical_contact_id, thread_id, inbox_message_id, matched_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (2, 2, None, 1, "domain_reply", "2026-03-25T00:00:00+00:00"),
        )
        self.conn.commit()

        result = stage_drafts(self.conn, self.config, scope="approved_all")
        self.assertEqual(result["success"], 0)
        self.assertEqual(result["skipped_count"], 1)
        self.assertEqual(result["skipped_draft_ids"], [1])
        draft = self.conn.execute("SELECT status FROM drafts WHERE id = 1").fetchone()
        self.assertEqual(draft["status"], "approved")


if __name__ == "__main__":
    unittest.main()
