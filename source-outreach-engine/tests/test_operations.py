import sqlite3
import tempfile
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from src.config import AppConfig
from src.db import init_db
from src.operations import _touch_operation_with_retry, get_operation, start_operation, startup_reconcile


class OperationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        (self.root / "data").mkdir()
        (self.root / "logs").mkdir()
        conn = sqlite3.connect(self.root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        init_db(conn)
        conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                88,
                "high",
                0,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        campaign_id = conn.execute("SELECT id FROM campaigns LIMIT 1").fetchone()[0]
        conn.execute(
            "INSERT INTO drafts (contact_id, campaign_id, created_at, updated_at, campaign_type, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                1,
                campaign_id,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
                "museum",
                "Draft 1",
                "Body 1",
                "SEND",
                "ok",
                "queued",
                0,
                None,
            ),
        )
        conn.execute(
            "INSERT INTO drafts (contact_id, campaign_id, created_at, updated_at, campaign_type, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                1,
                campaign_id,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
                "museum",
                "Draft 2",
                "Body 2",
                "SEND",
                "ok",
                "edited",
                0,
                None,
            ),
        )
        conn.execute(
            "INSERT INTO drafts (contact_id, campaign_id, created_at, updated_at, campaign_type, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                1,
                campaign_id,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
                "museum",
                "Archived draft",
                "Body 3",
                "HOLD",
                "already contacted",
                "archived",
                0,
                None,
            ),
        )
        conn.commit()
        conn.close()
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
        self.temp_dir.cleanup()

    def _wait_for_operation(self, operation_id: int) -> dict[str, object]:
        latest = get_operation(self.config, operation_id)
        for _ in range(100):
            latest = get_operation(self.config, operation_id)
            if latest["status"] != "running" and latest.get("completed_at"):
                break
            time.sleep(0.05)
        return latest

    def test_review_operation_completes(self) -> None:
        operation = start_operation(self.config, "review", {})
        latest = self._wait_for_operation(operation["id"])
        self.assertEqual(latest["status"], "completed")
        self.assertIn("result", latest["summary"])
        self.assertEqual(latest["payload"], {})

    @patch("src.operations.stage_drafts", return_value={"success": 2, "failure": 0, "folder": "Drafts", "dry_run": False, "cleared": 4, "scope": "approved_all"})
    def test_restage_current_drafts_operation_reports_counts(self, mocked_stage_drafts) -> None:
        operation = start_operation(self.config, "restage_current_drafts", {"clear_imap_folder": True})
        latest = self._wait_for_operation(operation["id"])
        self.assertEqual(latest["status"], "completed")
        result = latest["summary"]["result"]
        self.assertEqual(result["approved"], 2)
        self.assertEqual(result["staged"]["success"], 2)
        mocked_stage_drafts.assert_called_once()

    @patch("src.operations.review_prospects", return_value={"counts": {"SEND": 2, "REVIEW": 1, "HOLD": 0}})
    @patch("src.operations.sync_inbox", return_value={"messages_stored": 3, "responses_matched": 1, "messages_read": 4, "last_uid": "14"})
    @patch("src.operations.sync_sent_mail", return_value={"messages_read": 8, "recipients_stored": 6, "last_uid": "12"})
    def test_sync_workspace_runs_steps_in_order(self, mocked_sync_sent, mocked_sync_inbox, mocked_review) -> None:
        operation = start_operation(self.config, "sync_workspace", {})
        latest = self._wait_for_operation(operation["id"])
        self.assertEqual(latest["status"], "completed")
        result = latest["summary"]["result"]
        self.assertEqual(result["overall_status"], "completed")
        self.assertEqual([step["step"] for step in result["steps"]], ["sync_sent", "sync_inbox", "review"])
        self.assertTrue(all(step["status"] == "completed" for step in result["steps"]))
        mocked_sync_sent.assert_called_once()
        mocked_sync_inbox.assert_called_once()
        mocked_review.assert_called_once()

    @patch("src.operations.sync_sent_mail", side_effect=RuntimeError("sent broke"))
    def test_sync_workspace_stops_on_sync_sent_failure(self, mocked_sync_sent) -> None:
        operation = start_operation(self.config, "sync_workspace", {})
        latest = self._wait_for_operation(operation["id"])
        self.assertEqual(latest["status"], "failed")
        self.assertEqual(latest["error_message"], "sent broke")
        result = latest["summary"]["result"]
        self.assertEqual(result["overall_status"], "failed")
        self.assertEqual(result["steps"][0]["status"], "failed")
        mocked_sync_sent.assert_called_once()

    @patch("src.operations.review_prospects")
    @patch("src.operations.sync_inbox", side_effect=RuntimeError("inbox broke"))
    @patch("src.operations.sync_sent_mail", return_value={"messages_read": 2, "recipients_stored": 2, "last_uid": "5"})
    def test_sync_workspace_stops_before_review_on_sync_inbox_failure(self, mocked_sync_sent, mocked_sync_inbox, mocked_review) -> None:
        operation = start_operation(self.config, "sync_workspace", {})
        latest = self._wait_for_operation(operation["id"])
        self.assertEqual(latest["status"], "partial_failure")
        result = latest["summary"]["result"]
        self.assertEqual(result["overall_status"], "partial_failure")
        self.assertEqual(result["steps"][0]["status"], "completed")
        self.assertEqual(result["steps"][1]["status"], "failed")
        self.assertEqual(len(result["steps"]), 2)
        mocked_review.assert_not_called()

    @patch("src.operations.review_prospects", side_effect=RuntimeError("review broke"))
    @patch("src.operations.sync_inbox", return_value={"messages_stored": 1, "responses_matched": 0, "messages_read": 1, "last_uid": "8"})
    @patch("src.operations.sync_sent_mail", return_value={"messages_read": 1, "recipients_stored": 1, "last_uid": "7"})
    def test_sync_workspace_reports_partial_failure_when_review_fails(self, mocked_sync_sent, mocked_sync_inbox, mocked_review) -> None:
        operation = start_operation(self.config, "sync_workspace", {})
        latest = self._wait_for_operation(operation["id"])
        self.assertEqual(latest["status"], "partial_failure")
        result = latest["summary"]["result"]
        self.assertEqual(result["overall_status"], "partial_failure")
        self.assertEqual([step["status"] for step in result["steps"]], ["completed", "completed", "failed"])
        mocked_review.assert_called_once()

    @patch("src.operations.export_drafts", return_value={"files_written": 0})
    @patch("src.operations.generate_drafts", return_value={"created": 2, "archived": 0, "failure_count": 0})
    @patch("src.operations.review_prospects")
    def test_rebuild_drafts_promoted_no_draft_skips_review_and_targets_missing_rows(self, mocked_review, mocked_generate, mocked_export) -> None:
        operation = start_operation(
            self.config,
            "rebuild_drafts",
            {"mode": "promoted_no_draft", "contact_ids": [1, "2"], "thread_ids": [5]},
        )
        latest = self._wait_for_operation(operation["id"])
        self.assertEqual(latest["status"], "completed")
        result = latest["summary"]["result"]
        self.assertEqual(result["mode"], "promoted_no_draft")
        self.assertIsNone(result["review"])
        mocked_review.assert_not_called()
        mocked_generate.assert_called_once_with(
            unittest.mock.ANY,
            self.config,
            category=None,
            dry_run=False,
            contact_ids=[1, 2],
            thread_ids=[5],
            only_missing_drafts=True,
            archive_ineligible=False,
        )
        mocked_export.assert_called_once()

    def test_discover_operation_reuses_running_operation(self) -> None:
        now = datetime.now(UTC).replace(microsecond=0).isoformat()
        conn = sqlite3.connect(self.root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            INSERT INTO operations (operation_type, status, started_at, heartbeat_at, timeout_seconds, summary_json, error_code, error_message)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("discover", "running", now, now, 900, "{}", None, None),
        )
        existing_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.commit()
        conn.close()

        operation = start_operation(self.config, "discover", {"source_type": "educators"})
        self.assertEqual(operation["id"], existing_id)
        self.assertEqual(operation["status"], "running")

    def test_daily_refill_reuses_running_discovery_operation(self) -> None:
        now = datetime.now(UTC).replace(microsecond=0).isoformat()
        conn = sqlite3.connect(self.root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            INSERT INTO operations (operation_type, payload_json, status, started_at, heartbeat_at, timeout_seconds, summary_json, error_code, error_message)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("discover", "{}", "running", now, now, 900, "{}", None, None),
        )
        existing_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.commit()
        conn.close()

        operation = start_operation(self.config, "daily_discovery_refill", {"mode": "daily_refill"})
        self.assertEqual(operation["id"], existing_id)
        self.assertEqual(operation["status"], "running")

    def test_auto_review_reuses_running_discovery_operation(self) -> None:
        now = datetime.now(UTC).replace(microsecond=0).isoformat()
        conn = sqlite3.connect(self.root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            INSERT INTO operations (operation_type, payload_json, status, started_at, heartbeat_at, timeout_seconds, summary_json, error_code, error_message)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("discover", "{}", "running", now, now, 900, "{}", None, None),
        )
        existing_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.commit()
        conn.close()

        operation = start_operation(self.config, "auto_review_discovery", {"mode": "auto_review", "candidate_ids": [1]})
        self.assertEqual(operation["id"], existing_id)
        self.assertEqual(operation["status"], "running")

    @patch("src.operations.time.sleep", return_value=None)
    @patch("src.operations.touch_operation")
    def test_touch_operation_with_retry_recovers_from_lock(self, mocked_touch, mocked_sleep) -> None:
        mocked_touch.side_effect = [sqlite3.OperationalError("database is locked"), None]
        result = _touch_operation_with_retry(object(), 99, attempts=3, delay_seconds=0.01)
        self.assertTrue(result)
        self.assertEqual(mocked_touch.call_count, 2)
        mocked_sleep.assert_called_once()

    @patch("src.operations.time.sleep", return_value=None)
    @patch("src.operations.touch_operation", side_effect=sqlite3.OperationalError("database is locked"))
    def test_touch_operation_with_retry_gives_up_on_repeated_lock(self, mocked_touch, mocked_sleep) -> None:
        result = _touch_operation_with_retry(object(), 99, attempts=2, delay_seconds=0.01)
        self.assertFalse(result)
        self.assertEqual(mocked_touch.call_count, 2)
        mocked_sleep.assert_called_once()

    def test_audit_reply_system_operation_reclassifies_noise(self) -> None:
        conn = sqlite3.connect(self.root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<audit-noise>",
                "2026-03-24T01:00:00+00:00",
                "Complete your registration",
                "Welcome to MyIdentifiers. Please keep this information safe.",
                "isbn-san@bowker.com",
                "Bowker",
                "bowker.com",
                "",
                "",
                "INBOX",
                "hash-audit-noise",
                "2026-03-24T01:00:00+00:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO inbound_reply_reviews (
                inbox_message_id, candidate_contact_id, candidate_thread_id, canonical_contact_id,
                match_confidence, match_reason, matched_by, review_state, review_notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                1,
                None,
                1,
                "low",
                "Organization mention requires verification.",
                "organization_mention",
                "pending",
                "Held for review",
                "2026-03-24T01:00:00+00:00",
                "2026-03-24T01:00:00+00:00",
            ),
        )
        conn.commit()
        conn.close()

        operation = start_operation(self.config, "audit_reply_system", {})
        latest = self._wait_for_operation(operation["id"])
        self.assertEqual(latest["status"], "completed")
        result = latest["summary"]["result"]["audit"]
        self.assertEqual(result["ignored_review_rows"], 1)

        conn = sqlite3.connect(self.root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        review = conn.execute("SELECT review_state, matched_by FROM inbound_reply_reviews WHERE inbox_message_id = 1").fetchone()
        conn.close()
        self.assertEqual(review["review_state"], "rejected")
        self.assertEqual(review["matched_by"], "noise_filter")

    def test_audit_reply_system_operation_reclassifies_low_confidence_org_mention(self) -> None:
        conn = sqlite3.connect(self.root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<audit-low-confidence>",
                "2026-03-24T01:00:00+00:00",
                "Launch Your Product on SaasHunt & DevHub",
                "Quick promotional outreach about listing your product.",
                "product@focusapps.app",
                "Focus Apps",
                "focusapps.app",
                "",
                "",
                "INBOX",
                "hash-audit-low-confidence",
                "2026-03-24T01:00:00+00:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO inbound_reply_reviews (
                inbox_message_id, candidate_contact_id, candidate_thread_id, canonical_contact_id,
                match_confidence, match_reason, matched_by, review_state, review_notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                1,
                None,
                1,
                "low",
                "Organization mention requires verification.",
                "organization_mention",
                "pending",
                "Held for review",
                "2026-03-24T01:00:00+00:00",
                "2026-03-24T01:00:00+00:00",
            ),
        )
        conn.commit()
        conn.close()

        operation = start_operation(self.config, "audit_reply_system", {})
        latest = self._wait_for_operation(operation["id"])
        self.assertEqual(latest["status"], "completed")

        conn = sqlite3.connect(self.root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        review = conn.execute("SELECT review_state, matched_by, match_reason FROM inbound_reply_reviews WHERE inbox_message_id = 1").fetchone()
        conn.close()
        self.assertEqual(review["review_state"], "rejected")
        self.assertEqual(review["matched_by"], "low_confidence_nonreply")
        self.assertIn("lacked reply-like signals", review["match_reason"])

    def test_startup_reconcile_marks_stale_running_operations_failed(self) -> None:
        conn = sqlite3.connect(self.root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            INSERT INTO operations (operation_type, payload_json, status, started_at, heartbeat_at, timeout_seconds, summary_json, error_code, error_message)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "discover",
                "{}",
                "running",
                "2026-03-20T00:00:00+00:00",
                "2026-03-20T00:00:00+00:00",
                30,
                "{}",
                None,
                None,
            ),
        )
        operation_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.commit()
        conn.close()

        result = startup_reconcile(self.config)
        self.assertEqual(result["recovered_operations"], 1)

        latest = get_operation(self.config, operation_id)
        self.assertEqual(latest["status"], "failed")
        self.assertTrue(latest["recovery_reason"])


if __name__ == "__main__":
    unittest.main()
