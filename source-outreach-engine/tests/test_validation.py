import sqlite3
import tempfile
import unittest
from pathlib import Path

from src.config import AppConfig
from src.db import ensure_thread, init_db
from src.validation import run_database_validation, run_validation_loop


class ValidationTests(unittest.TestCase):
    def _config(self) -> AppConfig:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        (root / "data").mkdir()
        (root / "logs").mkdir()
        return AppConfig(
            project_root=root,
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
            llm_models=["gemini-2.5-flash-lite", "gemini-2.5-flash"],
            draft_output_dir=root / "data" / "draft_eml",
            log_file=root / "logs" / "app.log",
            discovery_user_agent="agent",
            discovery_timeout_seconds=10,
            discovery_max_pages_per_keyword=5,
            discovery_search_result_pages=2,
            discovery_follow_link_limit=3,
            discovery_allowed_domains=[],
            discovery_blocked_domains=[],
            discovery_keywords_default=[],
            discovery_allowed_subcategories={"education", "science_museum"},
            discovery_require_email=True,
            discovery_require_recent_influencers=True,
            discovery_influencer_recent_days=183,
            plus_address_domains=set(),
            same_domain_review_excluded_domains=set(),
            scoring_rules={},
        )

    def test_database_validation_passes_on_clean_database(self) -> None:
        config = self._config()
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        conn.close()

        result = run_database_validation(config)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["failed_checks"], 0)

    def test_database_validation_detects_reply_thread_mismatch(self) -> None:
        config = self._config()
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        conn.execute(
            """
            INSERT INTO contacts (
                email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url,
                location, notes, priority_score, priority_label, missing_email, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "one@example.com",
                "one@example.com",
                "example.com",
                "One",
                "Org One",
                "education",
                "education",
                "manual",
                "https://example.com/contact",
                "",
                "",
                80,
                "high",
                0,
                "2026-04-18T00:00:00+00:00",
                "2026-04-18T00:00:00+00:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO contacts (
                email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url,
                location, notes, priority_score, priority_label, missing_email, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "two@example.com",
                "two@example.com",
                "example.com",
                "Two",
                "Org Two",
                "education",
                "education",
                "manual",
                "https://example.com/contact",
                "",
                "",
                80,
                "high",
                0,
                "2026-04-18T00:00:00+00:00",
                "2026-04-18T00:00:00+00:00",
            ),
        )
        thread_id = ensure_thread(conn, 1, primary_email="one@example.com", primary_domain="example.com")
        conn.execute(
            """
            INSERT INTO inbox_messages (
                message_id, received_at, subject, body_snippet, from_email, from_name, domain,
                in_reply_to, references_header, mailbox_folder, raw_hash, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "<reply-1@example.com>",
                "2026-04-18T01:00:00+00:00",
                "Re: Hello",
                "Thanks",
                "two@example.com",
                "Two",
                "example.com",
                "",
                "",
                "INBOX",
                "hash-1",
                "2026-04-18T01:00:00+00:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO response_matches (
                contact_id, canonical_contact_id, thread_id, inbox_message_id, matched_by, match_confidence, match_reason, outcome, notes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                2,
                2,
                thread_id,
                1,
                "manual",
                "high",
                "forced mismatch",
                "positive",
                "",
                "2026-04-18T01:00:00+00:00",
            ),
        )
        conn.commit()
        conn.close()

        result = run_database_validation(config)
        self.assertEqual(result["status"], "failed")
        mismatch = next(check for check in result["checks"] if check["name"] == "reply_thread_ownership")
        self.assertEqual(mismatch["status"], "failed")
        self.assertEqual(mismatch["details"]["mismatch_count"], 1)

    def test_validation_loop_uses_database_status_in_overall_result(self) -> None:
        config = self._config()
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        conn.close()

        result = run_validation_loop(config, include_compile=False, include_tests=False, include_db=True)
        self.assertEqual(result["status"], "passed")
        self.assertIn("database", result["results"])


if __name__ == "__main__":
    unittest.main()
