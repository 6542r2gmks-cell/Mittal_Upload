import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.config import AppConfig
from src.db import init_db
from src.draft_generator import generate_drafts
from src.models import DraftContent
from src.review import review_prospects


class ReviewDraftTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        (self.root / "data").mkdir()
        (self.root / "logs").mkdir()
        (self.root / "data" / "draft_eml").mkdir()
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

    def test_review_marks_exact_email_contacted_and_archives_existing_draft(self) -> None:
        self.conn.execute(
            """
            INSERT INTO contacts (
                email, normalized_email, domain, contact_name, organization, category, subcategory, source,
                source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "team@example.com",
                "team@example.com",
                "example.com",
                "Editorial Team",
                "Example Magazine",
                "magazine",
                "oil_gas_publication",
                "csv_import",
                "https://example.com",
                "Texas",
                "",
                80,
                "high",
                0,
                "2026-03-20T00:00:00+00:00",
                "2026-03-20T00:00:00+00:00",
            ),
        )
        campaign_id = self.conn.execute("SELECT id FROM campaigns LIMIT 1").fetchone()[0]
        self.conn.execute(
            """
            INSERT INTO sent_messages (
                message_id, sent_at, subject, body_snippet, to_email, to_name, domain, organization_guess, mailbox_folder, raw_hash, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "msg-1",
                "2026-01-01T00:00:00+00:00",
                "Old note",
                "Body",
                "team@example.com",
                "Editorial Team",
                "example.com",
                "Example Magazine",
                "Sent",
                "hash-1",
                "2026-01-01T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            """
            INSERT INTO drafts (
                contact_id, campaign_id, created_at, updated_at, campaign_type, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                campaign_id,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
                "magazine",
                "Story idea",
                "Body",
                "SEND",
                "ok",
                "queued",
                0,
                None,
            ),
        )
        self.conn.commit()

        result = review_prospects(self.conn, self.config)
        self.assertEqual(result["counts"]["HOLD"], 1)
        review_row = self.conn.execute("SELECT decision, reason FROM review_results WHERE contact_id = 1").fetchone()
        self.assertEqual(review_row["decision"], "HOLD")
        self.assertEqual(review_row["reason"], "exact email already contacted")

        status_row = self.conn.execute("SELECT status FROM outreach_status WHERE contact_id = 1").fetchone()
        self.assertEqual(status_row["status"], "contacted")

        draft_result = generate_drafts(self.conn, self.config)
        self.assertEqual(draft_result["created"], 0)
        self.assertEqual(draft_result["archived"], 1)
        draft_row = self.conn.execute("SELECT status FROM drafts WHERE contact_id = 1").fetchone()
        self.assertEqual(draft_row["status"], "archived")

    @patch(
        "src.draft_generator.generate_draft_content",
        return_value=DraftContent(subject="Hello", body="Body", campaign_type="museum"),
    )
    def test_targeted_generation_only_builds_missing_promoted_threads(self, mocked_generate_draft_content) -> None:
        for contact_id, email, organization in (
            (1, "missing@example.com", "Missing Draft Museum"),
            (2, "existing@example.com", "Existing Draft Museum"),
            (3, "hold@example.com", "Held Museum"),
        ):
            self.conn.execute(
                """
                INSERT INTO contacts (
                    id, email, normalized_email, domain, contact_name, organization, category, subcategory, source,
                    source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    contact_id,
                    email,
                    email,
                    "example.com",
                    f"Contact {contact_id}",
                    organization,
                    "museum",
                    "science_museum",
                    "csv_import",
                    f"https://{contact_id}.example.com",
                    "Texas",
                    "",
                    90 - contact_id,
                    "high",
                    0,
                    "2026-03-20T00:00:00+00:00",
                    "2026-03-20T00:00:00+00:00",
                ),
            )
            self.conn.execute(
                """
                INSERT INTO outreach_threads (
                    id, contact_id, primary_email, primary_domain, source_contact_method, thread_status, success_state,
                    first_touch_at, last_outbound_at, last_inbound_at, last_touch_type, next_followup_due_at, followup_count,
                    last_message_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    contact_id,
                    contact_id,
                    email,
                    "example.com",
                    "email",
                    "new",
                    "no_reply",
                    "2026-03-24T00:00:00+00:00",
                    "2026-03-24T00:00:00+00:00",
                    None,
                    "first_touch",
                    None,
                    0,
                    f"<msg-{contact_id}@example.com>",
                    "2026-03-24T00:00:00+00:00",
                    "2026-03-24T00:00:00+00:00",
                ),
            )

        campaign_id = self.conn.execute("SELECT id FROM campaigns LIMIT 1").fetchone()[0]
        self.conn.execute(
            """
            INSERT INTO drafts (
                contact_id, thread_id, campaign_id, created_at, updated_at, campaign_type, touch_type, reply_target_message_id,
                subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder, prompt_version, generation_cache_key, lint_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                2,
                2,
                campaign_id,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
                "museum",
                "first_touch",
                "<msg-2@example.com>",
                "Existing",
                "Existing body",
                "SEND",
                "",
                "queued",
                0,
                None,
                "2026-04-02-a",
                "cache-2",
                "[]",
            ),
        )
        self.conn.execute(
            """
            INSERT INTO drafts (
                contact_id, thread_id, campaign_id, created_at, updated_at, campaign_type, touch_type, reply_target_message_id,
                subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder, prompt_version, generation_cache_key, lint_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                3,
                3,
                campaign_id,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
                "museum",
                "first_touch",
                "<msg-3@example.com>",
                "Held",
                "Held body",
                "HOLD",
                "held",
                "queued",
                0,
                None,
                "2026-04-02-a",
                "cache-3",
                "[]",
            ),
        )
        self.conn.execute(
            """
            INSERT INTO review_results (
                contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                3,
                "HOLD",
                "already contacted",
                "hold@example.com",
                "example.com",
                "Held Museum",
                "2026-03-25T00:00:00+00:00",
            ),
        )
        self.conn.commit()

        result = generate_drafts(
            self.conn,
            self.config,
            contact_ids=[1, 2],
            only_missing_drafts=True,
            archive_ineligible=False,
        )

        self.assertEqual(result["created"], 1)
        self.assertEqual(result["archived"], 0)
        self.assertEqual(result["target_contact_ids"], [1, 2])
        self.assertEqual(mocked_generate_draft_content.call_count, 1)
        created_for_contact_one = self.conn.execute(
            "SELECT COUNT(*) FROM drafts WHERE contact_id = 1 AND status != 'archived'"
        ).fetchone()[0]
        existing_for_contact_two = self.conn.execute(
            "SELECT COUNT(*) FROM drafts WHERE contact_id = 2 AND status = 'queued'"
        ).fetchone()[0]
        held_for_contact_three = self.conn.execute(
            "SELECT status FROM drafts WHERE contact_id = 3"
        ).fetchone()["status"]
        self.assertEqual(created_for_contact_one, 1)
        self.assertEqual(existing_for_contact_two, 1)
        self.assertEqual(held_for_contact_three, "queued")


if __name__ == "__main__":
    unittest.main()
