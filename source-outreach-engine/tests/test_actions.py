import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.actions import (
    archive_draft,
    approve_drafts,
    clear_decision_override,
    hold_draft,
    mark_contact_bounced,
    mark_discovery_candidate_contact_form,
    move_draft_to_review,
    promote_discovery_candidate,
    reject_discovery_candidate,
    remove_draft_from_queue,
    return_contact_to_queue,
    review_discovery_organization,
    regenerate_draft,
    save_draft,
    set_decision_override,
    submit_contact_form_draft,
    start_contact_form_assist,
    suppress_contact,
    suppress_discovery_organization,
    swap_contact_email_and_requeue,
    add_discovery_org_contact,
    auto_submit_contact_form_draft,
    update_contact_fields,
    update_discovery_candidate_fields,
    update_reply_outcome,
)
from src.config import AppConfig
from src.db import fetch_draft, init_db
from src.draft_generator import PROMPT_VERSION, draft_generation_cache_key
from src.llm import LLMError
from src.models import DraftContent


class ActionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        (self.root / "data").mkdir()
        (self.root / "logs").mkdir()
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
        self.conn.execute(
            "INSERT INTO drafts (contact_id, campaign_id, created_at, updated_at, campaign_type, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                1,
                campaign_id,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
                "museum",
                "Original subject",
                "Original body",
                "SEND",
                "ok",
                "queued",
                0,
                None,
            ),
        )
        self.conn.execute(
            "INSERT INTO discovery_runs (keyword, started_at, completed_at, status, result_count, notes) VALUES (?, ?, ?, ?, ?, ?)",
            ("science museums Texas", "2026-03-23T00:00:00+00:00", "2026-03-23T00:01:00+00:00", "completed", 0, "{}"),
        )
        self.conn.execute(
            "INSERT INTO discovery_candidates (run_id, keyword, organization, contact_name, email, domain, category, subcategory, source_url, evidence_snippet, confidence_score, auto_outcome, decision, decision_reason, promoted_contact_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                1,
                "science museums Texas",
                "Candidate Org",
                "Jordan",
                "jordan@candidate.org",
                "candidate.org",
                "museum",
                "science_museum",
                "https://candidate.org/contact",
                "Evidence",
                60,
                "review_candidate",
                "pending",
                "needs review",
                None,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        self.conn.commit()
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
            discovery_allowed_subcategories={
                "science_museum",
                "oil_gas_publication",
                "stem_influencer",
                "education",
                "oil_gas_advocacy",
                "government_energy",
            },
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

    def _insert_contact_form_draft(self, draft_id: int = 20, contact_id: int = 20) -> None:
        self.conn.execute(
            "INSERT INTO contacts (id, email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                contact_id,
                None,
                None,
                "formonly.org",
                "Programs Team",
                "Form Only Org",
                "museum",
                "science_museum",
                "csv_import",
                "https://formonly.org/contact",
                "Texas",
                "",
                75,
                "high",
                1,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO review_results (contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (contact_id, "SEND", "manual form workflow", "", "", "", "2026-03-23T00:00:00+00:00"),
        )
        self.conn.execute(
            "INSERT INTO drafts (id, contact_id, campaign_id, created_at, updated_at, campaign_type, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                draft_id,
                contact_id,
                1,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
                "museum",
                "Original form subject",
                "Original form body",
                "SEND",
                "ok",
                "queued",
                0,
                None,
            ),
        )
        self.conn.commit()
        from src.db import sync_outreach_threads

        sync_outreach_threads(self.conn)

    def test_save_and_approve_draft(self) -> None:
        draft = save_draft(self.conn, 1, "Updated subject", "Updated body")
        self.assertEqual(draft["status"], "edited")
        self.assertEqual(fetch_draft(self.conn, 1)["subject"], "Updated subject")
        approved = approve_drafts(self.conn, [1])
        self.assertEqual(approved, 1)
        self.assertEqual(fetch_draft(self.conn, 1)["status"], "approved")
        self.assertEqual(fetch_draft(self.conn, 1)["prompt_version"], PROMPT_VERSION)
        self.assertIsInstance(fetch_draft(self.conn, 1)["lint"], list)

    def test_review_override_archives_active_draft(self) -> None:
        set_decision_override(self.conn, 1, "REVIEW", "Need another pass")
        draft = fetch_draft(self.conn, 1)
        self.assertEqual(draft["status"], "archived")
        override = self.conn.execute("SELECT decision FROM decision_overrides WHERE contact_id = 1").fetchone()
        self.assertEqual(override["decision"], "REVIEW")

    def test_suppress_contact_archives_active_draft(self) -> None:
        self.conn.execute(
            "UPDATE drafts SET status = 'staged', imap_draft_saved = 1, imap_draft_folder = 'Drafts' WHERE id = 1"
        )
        self.conn.commit()
        suppress_contact(self.conn, 1, "Bad fit")
        draft = fetch_draft(self.conn, 1)
        self.assertEqual(draft["status"], "archived")
        self.assertEqual(draft["imap_draft_saved"], 0)

    def test_clear_override_keeps_archived_draft_until_manual_rebuild(self) -> None:
        set_decision_override(self.conn, 1, "HOLD", "Pause")
        clear_decision_override(self.conn, 1)
        draft = fetch_draft(self.conn, 1)
        self.assertEqual(draft["status"], "archived")

    def test_update_reply_outcome(self) -> None:
        update_reply_outcome(self.conn, 1, "needs_followup", notes="Respond soon", followup_due_at="2026-04-01", next_action="Send sample")
        row = self.conn.execute("SELECT reply_outcome, followup_due_at, next_action FROM outreach_status WHERE contact_id = 1").fetchone()
        self.assertEqual(row["reply_outcome"], "needs_followup")
        self.assertEqual(row["followup_due_at"], "2026-04-01")
        draft = fetch_draft(self.conn, 1)
        self.assertEqual(draft["status"], "archived")

    def test_promote_discovery_candidate(self) -> None:
        self.conn.execute(
            """
            INSERT INTO discovery_candidates (
                run_id, keyword, organization, contact_name, email, domain, category, subcategory,
                source_url, evidence_snippet, confidence_score, auto_outcome, decision, decision_reason,
                state, created_at, updated_at, website_url, website_label, source_type, source_name, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                "science museums Texas",
                "Candidate Org, Inc.",
                "Editorial",
                "editor@candidate.org",
                "candidate.org",
                "museum",
                "science_museum",
                "https://candidate.org/editorial",
                "Sibling lead",
                55,
                "review_candidate",
                "pending",
                "needs review",
                "pending",
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
                "https://candidate.org",
                "candidate.org",
                "museums",
                "Science Museums Curated",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        self.conn.commit()
        with patch(
            "src.actions.generate_draft_content",
            return_value=DraftContent(
                subject="Mock subject",
                body="Mock body",
                campaign_type="museum",
            ),
        ):
            result = promote_discovery_candidate(self.conn, self.config, 1)
        contact_id = result["contact_id"]
        self.assertGreater(contact_id, 0)
        self.assertTrue(result["draft_created"])
        row = self.conn.execute("SELECT decision, promoted_contact_id FROM discovery_candidates WHERE id = 1").fetchone()
        self.assertEqual(row["decision"], "promoted")
        self.assertEqual(row["promoted_contact_id"], contact_id)
        sibling = self.conn.execute("SELECT state, decision FROM discovery_candidates WHERE id = 2").fetchone()
        self.assertEqual(sibling["state"], "reviewed")
        self.assertEqual(sibling["decision"], "reviewed")
        draft = self.conn.execute("SELECT status, touch_type, subject FROM drafts WHERE contact_id = ? ORDER BY id DESC LIMIT 1", (contact_id,)).fetchone()
        self.assertEqual(draft["status"], "queued")
        self.assertEqual(draft["touch_type"], "first_touch")
        contact = self.conn.execute("SELECT email, source_url, notes FROM contacts WHERE id = ?", (contact_id,)).fetchone()
        self.assertEqual(contact["email"], "jordan@candidate.org")
        self.assertEqual(contact["source_url"], "https://candidate.org/contact")
        self.assertEqual(contact["notes"], "Evidence")

    def test_promote_discovery_candidate_blocks_previously_contacted_org(self) -> None:
        self.conn.execute("UPDATE contacts SET organization = 'Candidate Org' WHERE id = 1")
        self.conn.execute(
            """
            INSERT INTO outreach_status (
                contact_id, last_contacted_at, times_contacted, last_subject, status, cooldown_until,
                duplicate_risk, reply_outcome, followup_due_at, next_action, last_reviewed_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                "2026-03-24T00:00:00+00:00",
                1,
                "Original subject",
                "contacted",
                None,
                "none",
                None,
                None,
                "",
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        self.conn.commit()

        with self.assertRaisesRegex(ValueError, "organization already contacted"):
            promote_discovery_candidate(self.conn, self.config, 1)

        candidate = self.conn.execute(
            "SELECT state, decision, decision_reason FROM discovery_candidates WHERE id = 1"
        ).fetchone()
        self.assertEqual(candidate["state"], "reviewed_skip")
        self.assertEqual(candidate["decision"], "reviewed")
        self.assertIn("already contacted", candidate["decision_reason"])

    def test_mark_discovery_candidate_contact_form_enables_promotion(self) -> None:
        self.conn.execute(
            """
            INSERT INTO discovery_candidates (
                run_id, keyword, organization, contact_name, email, domain, category, subcategory,
                source_url, evidence_snippet, confidence_score, auto_outcome, decision, decision_reason,
                state, created_at, updated_at, website_url, website_label, source_type, source_name, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                "science museums Texas",
                "Form Candidate",
                "",
                "",
                "formcandidate.org",
                "museum",
                "science_museum",
                "https://formcandidate.org/contact",
                "Validated contact page",
                50,
                "review_candidate",
                "pending",
                "needs review",
                "researching",
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
                "https://formcandidate.org/",
                "formcandidate.org",
                "museums",
                "Science Museums Curated",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        self.conn.commit()
        refreshed = mark_discovery_candidate_contact_form(self.conn, 2)
        self.assertEqual(refreshed["email"], "contact form")
        self.assertIn("contact-form", refreshed["review_notes"].lower())
        with patch(
            "src.actions.generate_draft_content",
            return_value=DraftContent(
                subject="Mock subject",
                body="Mock body",
                campaign_type="museum",
            ),
        ):
            result = promote_discovery_candidate(self.conn, self.config, 2)
        self.assertEqual(result["delivery_mode"], "contact_form")
        contact = self.conn.execute("SELECT missing_email, source_url FROM contacts WHERE id = ?", (result["contact_id"],)).fetchone()
        self.assertEqual(contact["missing_email"], 1)
        self.assertEqual(contact["source_url"], "https://formcandidate.org/contact")

    def test_promote_candidate_succeeds_even_if_draft_generation_fails(self) -> None:
        with patch(
            "src.actions.generate_draft_content",
            side_effect=LLMError("Draft generation missed a required fact: browser game. Please try again after cooldown reopens."),
        ):
            result = promote_discovery_candidate(self.conn, self.config, 1)
        self.assertGreater(result["contact_id"], 0)
        self.assertFalse(result["draft_created"])
        self.assertIn("browser game", result["warning"])
        row = self.conn.execute("SELECT state, decision FROM discovery_candidates WHERE id = 1").fetchone()
        self.assertEqual(row["state"], "promoted")

    def test_promote_discovery_candidate_contact_form_creates_manual_draft(self) -> None:
        self.conn.execute(
            """
            INSERT INTO discovery_candidates (
                run_id, keyword, organization, contact_name, email, domain, category, subcategory,
                source_url, website_url, evidence_snippet, confidence_score, auto_outcome, decision, decision_reason,
                state, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                "science museums Texas",
                "Form Museum",
                "Programs Team",
                "contact form",
                "formmuseum.org",
                "museum",
                "science_museum",
                "https://formmuseum.org/contact",
                "https://formmuseum.org/contact",
                "Validated contact form",
                77,
                "review_candidate",
                "pending",
                "manual extraction via contact form",
                "pending",
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        self.conn.commit()
        with patch(
            "src.actions.generate_draft_content",
            return_value=DraftContent(
                subject="Form subject",
                body="Form body",
                campaign_type="museum",
            ),
        ):
            result = promote_discovery_candidate(self.conn, self.config, 2)
        self.assertEqual(result["delivery_mode"], "contact_form")
        self.assertEqual(result["source_contact_method"], "contact_form")
        self.assertTrue(result["draft_created"])
        contact = self.conn.execute("SELECT email, missing_email, source_url FROM contacts WHERE id = ?", (result["contact_id"],)).fetchone()
        self.assertIsNone(contact["email"])
        self.assertEqual(contact["missing_email"], 1)
        self.assertEqual(contact["source_url"], "https://formmuseum.org/contact")
        thread = self.conn.execute("SELECT source_contact_method, thread_status FROM outreach_threads WHERE contact_id = ?", (result["contact_id"],)).fetchone()
        self.assertEqual(thread["source_contact_method"], "contact_form")
        self.assertEqual(thread["thread_status"], "new")

    def test_submit_contact_form_draft_logs_manual_outreach_and_marks_sent_external(self) -> None:
        self.conn.execute(
            "INSERT INTO contacts (id, email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                2,
                None,
                None,
                "formonly.org",
                "Programs Team",
                "Form Only Org",
                "museum",
                "science_museum",
                "csv_import",
                "https://formonly.org/contact",
                "Texas",
                "",
                75,
                "high",
                1,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        self.conn.execute(
            "INSERT INTO review_results (contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (2, "SEND", "manual form workflow", "", "", "", "2026-03-23T00:00:00+00:00"),
        )
        self.conn.execute(
            "INSERT INTO drafts (id, contact_id, campaign_id, created_at, updated_at, campaign_type, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                2,
                2,
                1,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
                "museum",
                "Original form subject",
                "Original form body",
                "SEND",
                "ok",
                "queued",
                0,
                None,
            ),
        )
        self.conn.commit()
        from src.db import sync_outreach_threads

        sync_outreach_threads(self.conn)
        result = submit_contact_form_draft(
            self.conn,
            2,
            subject="Form outreach subject",
            body="Form outreach body",
            contact_url="https://formonly.org/contact",
            notes="Submitted via site form",
        )
        self.assertEqual(result["status"], "sent_external")
        draft = fetch_draft(self.conn, 2)
        self.assertEqual(draft["status"], "sent_external")
        manual = self.conn.execute("SELECT channel, subject, body, contact_url, status FROM manual_outreach WHERE contact_id = 2").fetchone()
        self.assertEqual(manual["channel"], "contact_form")
        self.assertEqual(manual["subject"], "Form outreach subject")
        self.assertEqual(manual["contact_url"], "https://formonly.org/contact")
        thread = self.conn.execute("SELECT thread_status, source_contact_method FROM outreach_threads WHERE contact_id = 2").fetchone()
        self.assertEqual(thread["source_contact_method"], "contact_form")
        self.assertEqual(thread["thread_status"], "sent_first_touch")

    def test_auto_submit_contact_form_success_logs_manual_outreach(self) -> None:
        self._insert_contact_form_draft(draft_id=20, contact_id=20)
        with patch(
            "src.actions.submit_contact_form_with_browser",
            return_value={
                "status": "submitted",
                "reason": "Contact form submitted and success confirmation was detected.",
                "contact_url": "https://formonly.org/contact",
                "fields_filled": ["name", "email", "message"],
                "audit": {"success_confirmed": True},
            },
        ):
            result = auto_submit_contact_form_draft(self.conn, self.config, 20)
        self.assertEqual(result["auto_submit_status"], "submitted")
        self.assertEqual(fetch_draft(self.conn, 20)["status"], "sent_external")
        manual = self.conn.execute(
            "SELECT status, channel, contact_url FROM manual_outreach WHERE contact_id = 20 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(manual["status"], "auto_submitted")
        self.assertEqual(manual["channel"], "contact_form")

    def test_auto_submit_contact_form_captcha_routes_to_user_assistance(self) -> None:
        self._insert_contact_form_draft(draft_id=21, contact_id=21)
        with patch(
            "src.actions.submit_contact_form_with_browser",
            return_value={
                "status": "needs_user_assistance",
                "reason": "Human assistance required: captcha or bot challenge detected.",
                "contact_url": "https://formonly.org/contact",
                "fields_filled": [],
                "audit": {"captcha_marker": "recaptcha"},
                "requires_user_assistance": True,
            },
        ):
            result = auto_submit_contact_form_draft(self.conn, self.config, 21)
        self.assertEqual(result["auto_submit_status"], "needs_user_assistance")
        self.assertTrue(result["requires_user_assistance"])
        self.assertEqual(fetch_draft(self.conn, 21)["status"], "queued")
        manual_count = self.conn.execute("SELECT COUNT(*) FROM manual_outreach WHERE contact_id = 21").fetchone()[0]
        self.assertEqual(manual_count, 0)
        event = self.conn.execute(
            "SELECT event_type FROM contact_events WHERE contact_id = 21 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(event["event_type"], "contact_form_user_assistance")

    def test_start_contact_form_assist_logs_handoff_without_marking_sent(self) -> None:
        self._insert_contact_form_draft(draft_id=22, contact_id=22)
        result = start_contact_form_assist(
            self.conn,
            22,
            contact_url="https://formonly.org/contact",
        )

        self.assertEqual(result["status"], "assist_started")
        self.assertIn("Subject:", result["form_pack"])
        self.assertEqual(fetch_draft(self.conn, 22)["status"], "queued")
        manual_count = self.conn.execute("SELECT COUNT(*) FROM manual_outreach WHERE contact_id = 22").fetchone()[0]
        self.assertEqual(manual_count, 0)
        event = self.conn.execute(
            "SELECT event_type, payload_json FROM contact_events WHERE contact_id = 22 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(event["event_type"], "contact_form_assist_started")
        self.assertIn("https://formonly.org/contact", event["payload_json"])

    def test_regenerate_draft_returns_cached_content_when_inputs_unchanged(self) -> None:
        contact = self.conn.execute("SELECT * FROM contacts WHERE id = 1").fetchone()
        cache_key = draft_generation_cache_key(dict(contact), "museum")
        self.conn.execute(
            """
            UPDATE drafts
            SET subject = ?, body = ?, status = 'queued', campaign_type = 'museum',
                prompt_version = ?, generation_cache_key = ?, lint_json = ?
            WHERE id = 1
            """,
            (
                "Cached subject",
                "Hello Example Org team,\n\nI’m a refinery engineer in Corpus Christi.\n\nBest,\nTaylor Bloomquist\nCorpus Christi, TX\nFueling Curiosity\nhttps://fuelingcuriosity.com\nGame demo: https://fuelingcuriosity.com/game",
                PROMPT_VERSION,
                cache_key,
                "[]",
            ),
        )
        self.conn.commit()
        with patch("src.actions.generate_draft_content") as mocked_generate:
            draft = regenerate_draft(self.conn, self.config, 1)
        mocked_generate.assert_not_called()
        self.assertEqual(draft["subject"], "Cached subject")
        self.assertEqual(draft["prompt_version"], PROMPT_VERSION)

    def test_update_discovery_candidate_fields(self) -> None:
        updated = update_discovery_candidate_fields(
            self.conn,
            1,
            {
                "email": "Jordan+biz@Candidate.org",
                "contact_name": "Jordan Lee",
                "organization": "Candidate Org",
                "category": "educators",
                "subcategory": "education",
                "source_url": "https://candidate.org/about/contact",
                "review_notes": "Email found manually on contact page",
            },
        )
        self.assertEqual(updated["email"], "jordan+biz@candidate.org")
        self.assertEqual(updated["contact_name"], "Jordan Lee")
        self.assertEqual(updated["domain"], "candidate.org")
        self.assertEqual(updated["website_url"], "https://candidate.org/about/contact")
        self.assertEqual(updated["review_notes"], "Email found manually on contact page")

    def test_add_discovery_org_contact_creates_new_candidate_for_same_org(self) -> None:
        created = add_discovery_org_contact(
            self.conn,
            1,
            {
                "email": "science@candidate.org",
                "contact_name": "Science Team",
                "organization": "Candidate Org",
                "category": "educators",
                "subcategory": "science",
                "source_url": "https://candidate.org/science-staff",
                "review_notes": "Added during org review",
            },
        )
        self.assertNotEqual(created["id"], 1)
        self.assertEqual(created["email"], "science@candidate.org")
        self.assertEqual(created["contact_name"], "Science Team")
        self.assertEqual(created["organization"], "Candidate Org")
        self.assertEqual(created["website_url"], "https://candidate.org/science-staff")
        self.assertEqual(created["source_url"], "https://candidate.org/science-staff")
        self.assertEqual(created["domain"], "candidate.org")
        count = self.conn.execute("SELECT COUNT(*) FROM discovery_candidates WHERE organization = 'Candidate Org'").fetchone()[0]
        self.assertEqual(count, 2)

    def test_update_contact_fields_can_switch_email(self) -> None:
        updated = update_contact_fields(
            self.conn,
            1,
            {
                "email": "team@alternate.org",
                "contact_name": "Jordan Lee",
                "organization": "Example Org",
                "source_url": "https://alternate.org/contact",
                "notes": "Switched after bounce",
            },
        )
        self.assertEqual(updated["email"], "team@alternate.org")
        self.assertEqual(updated["normalized_email"], "team@alternate.org")
        self.assertEqual(updated["domain"], "alternate.org")
        self.assertEqual(updated["source_url"], "https://alternate.org/contact")

    def test_update_contact_fields_can_convert_placeholder_email_to_contact_form(self) -> None:
        self.conn.execute(
            """
            UPDATE contacts
            SET email = 'contact form',
                normalized_email = 'contact form',
                domain = 'example.org',
                source_url = 'https://example.org/contact'
            WHERE id = 1
            """
        )
        self.conn.commit()

        updated = update_contact_fields(self.conn, 1, {"email": "contact form"})

        self.assertIsNone(updated["email"])
        self.assertEqual(updated["domain"], "example.org")
        self.assertEqual(updated["missing_email"], 1)

    def test_move_draft_to_review_archives_draft(self) -> None:
        result = move_draft_to_review(self.conn, 1, "Need a different contact")
        draft = fetch_draft(self.conn, 1)
        self.assertEqual(draft["status"], "archived")
        self.assertEqual(result["decision"], "REVIEW")
        override = self.conn.execute("SELECT decision, reason FROM decision_overrides WHERE contact_id = 1").fetchone()
        self.assertEqual(override["decision"], "REVIEW")
        self.assertIn("different contact", override["reason"])

    def test_hold_draft_archives_draft(self) -> None:
        result = hold_draft(self.conn, 1, "Wait until fall")
        draft = fetch_draft(self.conn, 1)
        self.assertEqual(draft["status"], "archived")
        self.assertEqual(result["decision"], "HOLD")
        override = self.conn.execute("SELECT decision, reason FROM decision_overrides WHERE contact_id = 1").fetchone()
        self.assertEqual(override["decision"], "HOLD")
        self.assertIn("Wait until fall", override["reason"])

    def test_remove_draft_from_queue_archives_without_override(self) -> None:
        result = remove_draft_from_queue(self.conn, 1, "Not now")
        self.assertEqual(result["status"], "archived")
        override = self.conn.execute("SELECT id FROM decision_overrides WHERE contact_id = 1").fetchone()
        self.assertIsNone(override)

    def test_archive_draft_archives_without_override(self) -> None:
        result = archive_draft(self.conn, 1, "manual archive")
        self.assertEqual(result["status"], "archived")
        override = self.conn.execute("SELECT id FROM decision_overrides WHERE contact_id = 1").fetchone()
        self.assertIsNone(override)

    def test_return_contact_to_queue_restores_archived_draft(self) -> None:
        archive_draft(self.conn, 1, "manual archive")
        restored = return_contact_to_queue(self.conn, self.config, 1, "retry with alternate inbox")
        self.assertEqual(restored["draft_id"], 1)
        self.assertTrue(restored["restored"])
        self.assertFalse(restored["created"])
        draft = fetch_draft(self.conn, 1)
        self.assertEqual(draft["status"], "queued")
        override = self.conn.execute("SELECT id FROM decision_overrides WHERE contact_id = 1").fetchone()
        self.assertIsNone(override)

    def test_mark_contact_bounced_archives_active_draft_and_returns_recovery_metadata(self) -> None:
        self.conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "programs@example.com",
                "programs@example.com",
                "example.com",
                "Programs Team",
                "Example Org",
                "museum",
                "science_museum",
                "manual",
                "https://example.com/contact",
                "Texas",
                "",
                80,
                "high",
                0,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        self.conn.commit()

        result = mark_contact_bounced(self.conn, 1, "Mailbox rejected the message")

        draft = fetch_draft(self.conn, 1)
        self.assertEqual(draft["status"], "archived")
        self.assertTrue(result["is_bounced"])
        self.assertEqual(result["archived_drafts"], 1)
        self.assertGreaterEqual(result["alternate_email_count"], 1)
        override = self.conn.execute("SELECT decision FROM decision_overrides WHERE contact_id = 1").fetchone()
        self.assertEqual(override["decision"], "REVIEW")
        sibling_override = self.conn.execute("SELECT id FROM decision_overrides WHERE contact_id = 2").fetchone()
        self.assertIsNone(sibling_override)

    def test_return_contact_to_queue_blocks_bounced_contacts_until_recovered(self) -> None:
        mark_contact_bounced(self.conn, 1, "Mailbox rejected the message")

        result = return_contact_to_queue(self.conn, self.config, 1, "try again")

        self.assertFalse(result["created"])
        self.assertFalse(result["restored"])
        self.assertEqual(result["operator_state"], "bounced")
        self.assertIn("Swap Email + Return To Queue", result["reason"])
        override = self.conn.execute("SELECT decision FROM decision_overrides WHERE contact_id = 1").fetchone()
        self.assertEqual(override["decision"], "REVIEW")

    def test_swap_contact_email_and_requeue_restores_archived_draft_after_bounce(self) -> None:
        mark_contact_bounced(self.conn, 1, "Mailbox rejected the message")

        result = swap_contact_email_and_requeue(
            self.conn,
            self.config,
            1,
            {
                "email": "programs@example.com",
                "contact_name": "Programs Team",
                "organization": "Example Org",
                "source_url": "https://example.com/contact",
                "notes": "Recovered after bounce",
            },
            "recover bounced thread",
        )

        updated = self.conn.execute("SELECT email, domain FROM contacts WHERE id = 1").fetchone()
        self.assertEqual(updated["email"], "programs@example.com")
        self.assertEqual(updated["domain"], "example.com")
        draft = fetch_draft(self.conn, 1)
        self.assertEqual(draft["status"], "queued")
        self.assertTrue(result["restored"])
        self.assertFalse(result["is_bounced"])
        override = self.conn.execute("SELECT id FROM decision_overrides WHERE contact_id = 1").fetchone()
        self.assertIsNone(override)
        recovered = self.conn.execute(
            "SELECT payload_json FROM contact_events WHERE contact_id = 1 AND event_type = 'bounce_recovered' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertIsNotNone(recovered)
        self.assertIn("programs@example.com", recovered["payload_json"])

    def test_swap_contact_email_and_requeue_can_create_new_draft_when_none_exists(self) -> None:
        self.conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "bounceonly@example.net",
                "bounceonly@example.net",
                "example.net",
                "Jordan Bounce",
                "Bounce Org",
                "museum",
                "science_museum",
                "manual",
                "https://bounce.example.net",
                "Texas",
                "",
                70,
                "medium",
                0,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        self.conn.commit()
        self.conn.execute("DELETE FROM drafts WHERE contact_id = 2")
        self.conn.commit()
        mark_contact_bounced(self.conn, 2, "Mailbox rejected the message")

        with patch(
            "src.actions.generate_draft_content",
            return_value=DraftContent(
                subject="Recovered subject",
                body="Recovered body",
                campaign_type="museum",
                prompt_version=PROMPT_VERSION,
                generation_cache_key="bounce-recovered",
                lint=[],
            ),
        ):
            result = swap_contact_email_and_requeue(
                self.conn,
                self.config,
                2,
                {"email": "fresh@example.net", "contact_name": "Jordan Bounce"},
                "recover bounced thread",
            )

        self.assertTrue(result["created"])
        self.assertIsNotNone(result["draft_id"])
        draft = fetch_draft(self.conn, int(result["draft_id"]))
        self.assertEqual(draft["status"], "queued")

    def test_swap_contact_email_and_requeue_rejects_duplicate_email(self) -> None:
        self.conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "existing@example.org",
                "existing@example.org",
                "example.org",
                "Already Taken",
                "Sibling Org",
                "museum",
                "science_museum",
                "manual",
                "https://example.org",
                "Texas",
                "",
                60,
                "medium",
                0,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        self.conn.commit()
        mark_contact_bounced(self.conn, 1, "Mailbox rejected the message")

        with self.assertRaises(ValueError):
            swap_contact_email_and_requeue(self.conn, self.config, 1, {"email": "existing@example.org"}, "recover bounced thread")

    def test_review_discovery_organization_archives_without_suppression(self) -> None:
        self.conn.execute(
            """
            INSERT INTO discovery_candidates (
                run_id, keyword, organization, contact_name, email, domain, category, subcategory,
                source_url, evidence_snippet, confidence_score, auto_outcome, decision, decision_reason,
                state, created_at, updated_at, website_url, website_label, source_type, source_name, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                "science museums Texas",
                "Candidate Org, Inc.",
                "Jordan Two",
                "editor@candidate.org",
                "candidate.org",
                "museum",
                "science_museum",
                "https://candidate.org/editorial",
                "Evidence two",
                61,
                "review_candidate",
                "pending",
                "needs review",
                "pending",
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
                "https://candidate.org",
                "candidate.org",
                "museums",
                "Science Museums Curated",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        self.conn.commit()

        affected = review_discovery_organization(self.conn, "Candidate Org", reason="Reviewed already; leaving out of current batch")

        self.assertEqual(affected, 2)
        states = self.conn.execute(
            "SELECT state, decision, decision_reason FROM discovery_candidates WHERE domain = 'candidate.org' ORDER BY id"
        ).fetchall()
        self.assertTrue(all(row["state"] == "reviewed" for row in states))
        self.assertTrue(all(row["decision"] == "reviewed" for row in states))
        suppressed = self.conn.execute(
            "SELECT COUNT(*) FROM suppression_list WHERE organization = ?",
            ("Candidate Org",),
        ).fetchone()[0]
        self.assertEqual(suppressed, 0)

    def test_reject_discovery_candidate_with_custom_decision(self) -> None:
        reject_discovery_candidate(self.conn, 1, "Strong but not ready", decision="deferred")
        row = self.conn.execute("SELECT decision, decision_reason FROM discovery_candidates WHERE id = 1").fetchone()
        self.assertEqual(row["decision"], "deferred")
        self.assertEqual(row["decision_reason"], "Strong but not ready")

    def test_suppress_discovery_organization_blocks_matching_candidates(self) -> None:
        self.conn.execute(
            """
            INSERT INTO discovery_candidates (
                run_id, keyword, organization, contact_name, email, domain, category, subcategory,
                source_url, evidence_snippet, confidence_score, auto_outcome, decision, decision_reason,
                created_at, updated_at, website_url, website_label, source_type, source_name, state, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                "science museums Texas",
                "Candidate Org, Inc.",
                "Jordan Two",
                "editor@candidate.org",
                "candidate.org",
                "museum",
                "science_museum",
                "https://candidate.org/editorial",
                "Evidence two",
                61,
                "review_candidate",
                "pending",
                "needs review",
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
                "https://candidate.org",
                "candidate.org",
                "museums",
                "Science Museums Curated",
                "pending",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        self.conn.commit()

        affected = suppress_discovery_organization(self.conn, "Candidate Org", reason="Not relevant to downstream")

        self.assertEqual(affected, 2)
        suppressed = self.conn.execute(
            "SELECT COUNT(*) FROM suppression_list WHERE organization = ?",
            ("Candidate Org",),
        ).fetchone()[0]
        self.assertEqual(suppressed, 1)
        states = self.conn.execute(
            "SELECT state, decision, decision_reason FROM discovery_candidates WHERE domain = 'candidate.org' ORDER BY id"
        ).fetchall()
        self.assertTrue(all(row["state"] == "junk" for row in states))
        self.assertTrue(all(row["decision"] == "rejected" for row in states))
        self.assertTrue(all(row["decision_reason"] == "Not relevant to downstream" for row in states))


if __name__ == "__main__":
    unittest.main()
