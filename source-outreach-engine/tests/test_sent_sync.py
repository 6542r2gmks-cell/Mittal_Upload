import sqlite3
import tempfile
import unittest
from pathlib import Path

from src.db import init_db
from src.sent_sync import _reconcile_matching_staged_draft, rebuild_outreach_status


class SentSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "outreach_engine.db"
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        init_db(self.conn)

    def tearDown(self) -> None:
        self.conn.close()
        self.temp_dir.cleanup()

    def test_rebuild_outreach_status_preserves_reply_fields_and_manual_activity(self) -> None:
        self.conn.execute(
            """
            INSERT INTO contacts (
                email, normalized_email, domain, contact_name, organization, category, subcategory,
                source, source_url, location, notes, priority_score, priority_label, missing_email,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "hello@example.com",
                "hello@example.com",
                "example.com",
                "Alex",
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
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            """
            INSERT INTO sent_messages (
                message_id, sent_at, subject, body_snippet, to_email, to_name, domain, organization_guess,
                mailbox_folder, raw_hash, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "msg-1",
                "2026-03-24T10:00:00+00:00",
                "Hello",
                "Body",
                "hello@example.com",
                "Alex",
                "example.com",
                "Example Org",
                "Sent",
                "hash-1",
                "2026-03-24T10:00:00+00:00",
            ),
        )
        self.conn.execute(
            """
            INSERT INTO manual_outreach (
                contact_id, created_at, channel, subject, body, contact_url, notes, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                "2026-03-24T11:00:00+00:00",
                "contact_form",
                "Follow-up",
                "Body",
                "https://example.com/contact",
                "",
                "submitted",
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
                "2026-03-24T09:00:00+00:00",
                1,
                "Hello",
                "responded",
                None,
                "none",
                "needs_followup",
                "2026-03-31",
                "Send packet",
                "2026-03-24T12:00:00+00:00",
                "2026-03-24T12:00:00+00:00",
            ),
        )
        self.conn.commit()

        rebuild_outreach_status(self.conn, 45)

        row = self.conn.execute("SELECT * FROM outreach_status WHERE contact_id = 1").fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "responded")
        self.assertEqual(row["reply_outcome"], "needs_followup")
        self.assertEqual(row["followup_due_at"], "2026-03-31")
        self.assertEqual(row["next_action"], "Send packet")
        self.assertEqual(row["times_contacted"], 2)
        self.assertEqual(row["last_contacted_at"], "2026-03-24T11:00:00+00:00")

    def test_reconcile_matching_staged_draft_marks_draft_sent_external(self) -> None:
        self.conn.execute(
            """
            INSERT INTO contacts (
                email, normalized_email, domain, contact_name, organization, category, subcategory,
                source, source_url, location, notes, priority_score, priority_label, missing_email,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "editor@example.com",
                "editor@example.com",
                "example.com",
                "Editor",
                "Example Pub",
                "magazine",
                "oil_gas_publication",
                "csv_import",
                "https://example.com",
                "",
                "",
                90,
                "high",
                0,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            """
            INSERT INTO drafts (
                contact_id, thread_id, campaign_id, created_at, updated_at, campaign_type, touch_type,
                reply_target_message_id, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                None,
                None,
                "2026-03-24T09:00:00+00:00",
                "2026-03-24T09:00:00+00:00",
                "magazine",
                "first_touch",
                None,
                "Hello",
                "Body",
                "SEND",
                "",
                "staged",
                1,
                "Drafts",
            ),
        )
        self.conn.commit()

        _reconcile_matching_staged_draft(
            self.conn,
            contact_id=1,
            subject="Hello",
            sent_at="2026-03-24T10:00:00+00:00",
            sent_message_id="<msg-1@example.com>|editor@example.com",
        )
        self.conn.commit()

        draft = self.conn.execute("SELECT status, imap_draft_saved FROM drafts WHERE id = 1").fetchone()
        self.assertEqual(draft["status"], "sent_external")
        self.assertEqual(draft["imap_draft_saved"], 0)


if __name__ == "__main__":
    unittest.main()
