import json
import sqlite3
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch
from datetime import UTC, datetime, timedelta

from src.config import AppConfig
from src.db import init_db, sync_outreach_threads
from src.llm import LLMCooldownError
from src.models import DraftContent
from src.ui_server import create_handler, dataset_descriptors, dataset_payload, summary_payload


class UiServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.project_root = Path(self.temp_dir.name)
        (self.project_root / "data").mkdir()
        (self.project_root / "logs").mkdir()
        (self.project_root.parent / "sibling.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        (self.project_root / "data" / "review_results.csv").write_text(
            "email,organization,decision\nhello@example.com,Example Museum,SEND\n",
            encoding="utf-8",
        )
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        init_db(conn)
        campaign_id = conn.execute("SELECT id FROM campaigns LIMIT 1").fetchone()[0]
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
                "https://museum.example",
                "Texas",
                "note",
                90,
                "high",
                0,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO review_results (contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (1, "SEND", "ok", "", "", "", "2026-03-23T00:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                None,
                None,
                "museum.example",
                "Programs Team",
                "Form Only Museum",
                "museum",
                "science_museum",
                "csv_import",
                "https://museum.example/contact",
                "Texas",
                "Needs form submission",
                88,
                "high",
                1,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO review_results (contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (2, "REVIEW", "missing email; manual follow-up required", "", "", "", "2026-03-23T00:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO sent_messages (message_id, sent_at, subject, body_snippet, to_email, to_name, domain, organization_guess, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<sent-1@example.com>",
                "2026-03-23T00:00:00+00:00",
                "Hello",
                "Body",
                "hello@example.com",
                "Alex",
                "example.com",
                "Example Museum",
                "Sent",
                "hash1",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<inbox-1@example.com>",
                "2026-03-24T00:00:00+00:00",
                "Re: Hello",
                "Thanks for reaching out",
                "hello@example.com",
                "Alex",
                "example.com",
                "",
                "",
                "INBOX",
                "hash2",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO response_matches (contact_id, inbox_message_id, matched_by, outcome, notes, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (1, 1, "exact_email", "positive", "good response", "2026-03-24T00:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO outreach_status (contact_id, last_contacted_at, times_contacted, last_subject, status, cooldown_until, duplicate_risk, reply_outcome, followup_due_at, next_action, last_reviewed_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                1,
                "2026-03-23T00:00:00+00:00",
                1,
                "Hello",
                "responded",
                None,
                "none",
                "positive",
                "2026-03-30",
                "Send follow-up packet",
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO drafts (contact_id, campaign_id, created_at, updated_at, campaign_type, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                1,
                campaign_id,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
                "museum",
                "Subject",
                "Body",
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
                2,
                campaign_id,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
                "museum",
                "Archived subject",
                "Archived body",
                "HOLD",
                "already contacted",
                "archived",
                0,
                None,
            ),
        )
        conn.execute(
            "INSERT INTO discovery_runs (keyword, started_at, completed_at, status, result_count, notes) VALUES (?, ?, ?, ?, ?, ?)",
            (
                "Science Museums Curated",
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:02:00+00:00",
                "completed",
                1,
                '{"source_type": "museums", "source_name": "Science Museums Curated", "seed_urls": 1, "sites_considered": 1, "pages_fetched": 2, "browser_fetches": 0, "contact_pages_fetched": 1, "candidates_seen": 1, "accepted_rows": 0, "inserted_rows": 0, "review_candidate_rows": 1, "discarded_rows": 0, "rejected_reasons": {}, "accepted_samples": []}',
            ),
        )
        conn.execute(
            "INSERT INTO discovery_candidates (run_id, keyword, source_type, source_name, organization, contact_name, email, domain, category, subcategory, source_url, website_url, website_label, evidence_snippet, confidence_score, auto_outcome, decision, decision_reason, state, promoted_contact_id, created_at, updated_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                1,
                "Science Museums Curated",
                "museums",
                "Science Museums Curated",
                "Candidate Museum",
                "Alex Programs",
                "hello@candidate.example",
                "candidate.example",
                "museum",
                "science_museum",
                "https://candidate.example/contact",
                "https://candidate.example/",
                "candidate.example",
                "Evidence",
                52,
                "review_candidate",
                "pending",
                "email-qualified curated lead",
                "pending",
                None,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        sync_outreach_threads(conn)
        conn.commit()
        conn.close()
        self.config = AppConfig(
            project_root=self.project_root,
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
            draft_output_dir=self.project_root / "data" / "draft_eml",
            log_file=self.project_root / "logs" / "app.log",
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
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(self.config))
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=5)
        self.temp_dir.cleanup()
        sibling = self.project_root.parent / "sibling.csv"
        if sibling.exists():
            sibling.unlink()

    def _request_json(self, method: str, path: str, payload: dict | None = None) -> dict:
        body = None
        headers = {}
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(f"{self.base_url}{path}", data=body, method=method, headers=headers)
        with urlopen(request) as response:
            return json.loads(response.read().decode("utf-8"))

    def _request_json_error(self, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
        body = None
        headers = {}
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(f"{self.base_url}{path}", data=body, method=method, headers=headers)
        try:
            with urlopen(request) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_dataset_descriptors_include_modules_and_csvs(self) -> None:
        names = {descriptor.name for descriptor in dataset_descriptors(self.config)}
        self.assertIn("command-center", names)
        self.assertIn("draft-studio", names)
        self.assertIn("discovery-lab", names)
        self.assertTrue(any(name.startswith("csv-") for name in names))

    def test_summary_payload_counts(self) -> None:
        payload = summary_payload(self.config)
        self.assertEqual(payload["contacts"], 2)
        self.assertEqual(payload["send_count"], 1)
        self.assertEqual(payload["responded_count"], 1)
        self.assertEqual(payload["form_queue_count"], 1)
        self.assertEqual(payload["candidate_inbox_count"], 1)
        self.assertEqual(payload["candidate_pending_count"], 1)
        self.assertEqual(payload["candidate_shortlist_count"], 0)
        self.assertEqual(payload["candidate_deferred_count"], 0)
        self.assertEqual(payload["latest_discovery"]["sites_considered"], 1)
        self.assertEqual(payload["local_draft_count"], 1)
        self.assertEqual(payload["total_draft_count"], 2)
        self.assertEqual(payload["unstaged_local_drafts"], 1)
        self.assertEqual(payload["approved_unstaged_drafts"], 0)
        self.assertTrue(payload["imap_stale_warning"])
        self.assertIn("today_queue_count", payload)
        self.assertIn("promoted_no_draft_count", payload)
        self.assertIn("draft_needs_review_count", payload)
        self.assertIn("ready_to_stage_count", payload)
        self.assertIn("reply_needs_verification_count", payload)
        self.assertIn("form_queue_new_count", payload)
        self.assertIn("form_queue_followup_due_count", payload)
        self.assertIn("form_queue_waiting_count", payload)
        self.assertIn("ai_usage", payload)

    def test_sent_external_draft_is_hidden_from_active_draft_views(self) -> None:
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        campaign_id = conn.execute("SELECT id FROM campaigns LIMIT 1").fetchone()[0]
        conn.execute(
            """
            INSERT INTO drafts (contact_id, campaign_id, created_at, updated_at, campaign_type, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                campaign_id,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
                "museum",
                "Sent already",
                "Body",
                "SEND",
                "sent already",
                "sent_external",
                0,
                None,
            ),
        )
        conn.commit()
        conn.close()
        drafts = self._request_json("GET", "/api/drafts")["data"]
        subjects = {row["subject"] for row in drafts}
        self.assertNotIn("Sent already", subjects)
        payload = summary_payload(self.config)
        self.assertEqual(payload["local_draft_count"], 1)

    def test_draft_rows_expose_ready_to_stage_copy_for_approved_drafts(self) -> None:
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            UPDATE drafts
            SET status = 'approved', updated_at = '2026-03-25T00:00:00+00:00'
            WHERE contact_id = 1
            """
        )
        conn.commit()
        conn.close()

        drafts = self._request_json("GET", "/api/drafts")["data"]
        draft = next(row for row in drafts if row["contact_id"] == 1)
        self.assertEqual(draft["status"], "approved")
        self.assertEqual(draft["operator_state"], "ready_to_stage")
        self.assertEqual(draft["draft_status_label"], "Ready to stage")
        self.assertIn("already been approved", draft["why_here"].lower())
        self.assertIn("imap drafts folder", draft["recommended_action"].lower())

    def test_dataset_payload_for_review_csv(self) -> None:
        csv_descriptor = next(descriptor for descriptor in dataset_descriptors(self.config) if descriptor.kind == "csv")
        payload = dataset_payload(self.config, csv_descriptor.name)
        self.assertEqual(len(payload["rows"]), 1)

    def test_command_center_dataset(self) -> None:
        payload = dataset_payload(self.config, "command-center")
        self.assertEqual(len(payload["rows"]), 2)
        self.assertEqual(payload["rows"][0]["workflow_stage"], "responded")

    def test_discovery_lab_dataset(self) -> None:
        payload = dataset_payload(self.config, "discovery-lab")
        self.assertEqual(len(payload["rows"]), 1)
        self.assertEqual(payload["rows"][0]["decision"], "pending")
        self.assertEqual(payload["rows"][0]["email"], "hello@candidate.example")

    def test_discovery_candidates_api_includes_blank_contact_page_rows_for_contact_form_review(self) -> None:
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            INSERT INTO discovery_candidates (
                run_id, keyword, source_type, source_name, organization, contact_name, email, domain, category, subcategory,
                source_url, website_url, website_label, evidence_snippet, confidence_score, auto_outcome, decision,
                decision_reason, state, promoted_contact_id, created_at, updated_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                "Science Museums Curated",
                "museums",
                "Science Museums Curated",
                "Form Only Candidate",
                "",
                "",
                "formonly.example",
                "museum",
                "science_museum",
                "https://formonly.example/contact",
                "https://formonly.example/",
                "formonly.example",
                "Validated contact page",
                45,
                "review_candidate",
                "pending",
                "validated contact page",
                "researching",
                None,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        conn.commit()
        conn.close()

        active = self._request_json("GET", "/api/discovery/candidates")["data"]
        form_row = next(row for row in active if row["organization"] == "Form Only Candidate")
        self.assertEqual(form_row["email"], "")
        self.assertIn("contact-form", form_row["why_here"].lower())
        self.assertIn("mark it as contact form", form_row["recommended_action"].lower())

    def test_discovery_org_suppress_api_rejects_matching_candidates(self) -> None:
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            INSERT INTO discovery_candidates (
                run_id, keyword, source_type, source_name, organization, contact_name, email, domain, category, subcategory,
                source_url, website_url, website_label, evidence_snippet, confidence_score, auto_outcome, decision,
                decision_reason, state, promoted_contact_id, created_at, updated_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                "Science Museums Curated",
                "museums",
                "Science Museums Curated",
                "Candidate Museum, Inc.",
                "Programs",
                "programs@candidate.example",
                "candidate.example",
                "museum",
                "science_museum",
                "https://candidate.example/programs",
                "https://candidate.example/",
                "candidate.example",
                "More evidence",
                57,
                "review_candidate",
                "pending",
                "email-qualified curated lead",
                "pending",
                None,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        conn.commit()
        conn.close()

        payload = self._request_json(
            "POST",
            "/api/discovery/organization/suppress",
            {"organization": "Candidate Museum", "domain": "candidate.example", "reason": "Not a fit"},
        )
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["data"]["affected_candidates"], 2)

        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT state, decision, decision_reason FROM discovery_candidates WHERE domain = 'candidate.example' ORDER BY id"
        ).fetchall()
        suppression = conn.execute(
            "SELECT organization, domain, reason FROM suppression_list WHERE domain = 'candidate.example'"
        ).fetchone()
        conn.close()

        self.assertEqual(suppression["organization"], "Candidate Museum")
        self.assertEqual(suppression["reason"], "Not a fit")
        self.assertTrue(all(row["state"] == "junk" for row in rows))

    def test_response_monitor_dataset(self) -> None:
        payload = dataset_payload(self.config, "response-monitor")
        self.assertEqual(len(payload["rows"]), 1)
        self.assertEqual(payload["rows"][0]["reply_outcome"], "positive")
        self.assertEqual(payload["rows"][0]["reply_excerpt"], "Thanks for reaching out")
        self.assertEqual(payload["rows"][0]["reply_from_email"], "hello@example.com")
        self.assertEqual(payload["rows"][0]["crm_email"], "hello@example.com")
        self.assertEqual(payload["rows"][0]["classification_source"], "manual")
        self.assertEqual(payload["rows"][0]["classification_reason"], "good response")
        self.assertEqual(payload["rows"][0]["matched_by"], "exact_email")
        self.assertFalse(payload["rows"][0]["draft_blocked"])
        self.assertTrue(payload["rows"][0]["recommended_action"])

    def test_today_queue_dataset_prioritizes_response_review_and_promotable_work(self) -> None:
        payload = dataset_payload(self.config, "today-queue")
        self.assertGreaterEqual(len(payload["rows"]), 2)
        self.assertIn(payload["rows"][0]["queue_kind"], {"reply_needs_verification", "ready_to_promote", "needs_review", "ready_to_stage", "promoted_no_draft"})

    def test_contact_detail_includes_reply_review_evidence(self) -> None:
        payload = self._request_json("GET", "/api/contact/1/detail")
        review = payload["data"]["reply_review"]
        self.assertEqual(review["reply_subject"], "Re: Hello")
        self.assertEqual(review["reply_excerpt"], "Thanks for reaching out")
        self.assertEqual(review["matched_by"], "exact_email")
        self.assertEqual(review["reply_from_email"], "hello@example.com")

    def test_response_review_api_exposes_pending_review(self) -> None:
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<review-pending@example.com>",
                "2026-03-25T00:00:00+00:00",
                "Science Center of Iowa",
                "Please send a copy",
                "dan.raedeker@sciowa.org",
                "Dan Raedeker",
                "sciowa.org",
                "",
                "",
                "INBOX",
                "hash-review-pending",
                "2026-03-25T00:00:00+00:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO inbound_reply_reviews (
                inbox_message_id, candidate_contact_id, canonical_contact_id, match_confidence, match_reason,
                matched_by, review_state, review_notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                2,
                1,
                1,
                "low",
                "Organization mention requires verification.",
                "organization_mention",
                "pending",
                "Held for review",
                "2026-03-25T00:00:00+00:00",
                "2026-03-25T00:00:00+00:00",
            ),
        )
        conn.commit()
        conn.close()

        rows = self._request_json("GET", "/api/responses")["data"]
        self.assertEqual(rows[0]["review_state"], "pending")
        self.assertEqual(rows[0]["reply_from_email"], "dan.raedeker@sciowa.org")
        self.assertEqual(rows[0]["operator_state"], "needs_verification")

        detail = self._request_json("GET", "/api/response-review/1")
        self.assertEqual(detail["data"]["review"]["reply_from_email"], "dan.raedeker@sciowa.org")
        self.assertEqual(detail["data"]["review"]["matched_by"], "organization_mention")

    def test_response_monitor_separates_ignored_noise_from_live_reply_review(self) -> None:
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<noise-ui-1>",
                "2026-03-25T02:00:00+00:00",
                "Complete your registration",
                "Welcome to MyIdentifiers. Please keep this information safe to access the site.",
                "isbn-san@bowker.com",
                "Bowker",
                "bowker.com",
                "",
                "",
                "INBOX",
                "hash-noise-ui-1",
                "2026-03-25T02:00:00+00:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO inbound_reply_reviews (
                inbox_message_id, candidate_contact_id, canonical_contact_id, match_confidence, match_reason,
                matched_by, review_state, review_notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                2,
                1,
                1,
                "high",
                "Ignored as non-outreach inbox noise.",
                "noise_filter",
                "rejected",
                "Ignored as non-outreach inbox noise during reply audit.",
                "2026-03-25T02:00:00+00:00",
                "2026-03-25T02:00:00+00:00",
            ),
        )
        conn.commit()
        conn.close()

        rows = self._request_json("GET", "/api/responses")["data"]
        ignored = next(row for row in rows if row.get("reply_from_email") == "isbn-san@bowker.com")
        self.assertEqual(ignored["review_bucket"], "ignored_noise")
        self.assertTrue(ignored["is_noise"])
        self.assertEqual(ignored["operator_state"], "ignored_noise")
        self.assertIn("transactional", ignored["ignore_reason"].lower())

    def test_summary_payload_uses_decision_override(self) -> None:
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "INSERT INTO decision_overrides (contact_id, decision, reason, updated_at) VALUES (?, ?, ?, ?)",
            (1, "HOLD", "manual hold", "2026-03-24T01:00:00+00:00"),
        )
        conn.commit()
        conn.close()

        payload = summary_payload(self.config)
        self.assertEqual(payload["send_count"], 0)
        self.assertEqual(payload["hold_count"], 1)

        command_center = dataset_payload(self.config, "command-center")
        self.assertEqual(len(command_center["rows"]), 1)
        self.assertEqual(command_center["rows"][0]["organization"], "Form Only Museum")

    def test_response_monitor_includes_contact_without_review_result(self) -> None:
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "replyonly@example.org",
                "replyonly@example.org",
                "example.org",
                "Taylor",
                "Reply Only Org",
                "magazine",
                "oil_gas_publication",
                "manual_entry",
                "https://reply.example.org",
                "Texas",
                "",
                75,
                "medium",
                0,
                "2026-03-23T00:00:00+00:00",
                "2026-03-23T00:00:00+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO outreach_status (contact_id, last_contacted_at, times_contacted, last_subject, status, cooldown_until, duplicate_risk, reply_outcome, followup_due_at, next_action, last_reviewed_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                3,
                "2026-03-24T00:00:00+00:00",
                1,
                "Hello",
                "responded",
                None,
                "none",
                "positive",
                "",
                "",
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<inbox-2@example.org>",
                "2026-03-24T01:00:00+00:00",
                "Re: Hello",
                "Looping back",
                "replyonly@example.org",
                "Taylor",
                "example.org",
                "",
                "",
                "INBOX",
                "hash3",
                "2026-03-24T01:00:00+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO response_matches (contact_id, inbox_message_id, matched_by, outcome, notes, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (3, 2, "exact_email", "positive", "", "2026-03-24T01:00:00+00:00"),
        )
        conn.commit()
        conn.close()

        payload = dataset_payload(self.config, "response-monitor")
        organizations = {row["organization"] for row in payload["rows"]}
        self.assertIn("Reply Only Org", organizations)

    def test_summary_and_response_monitor_include_sent_sync_reply_contact(self) -> None:
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "INSERT INTO contacts (email, normalized_email, domain, contact_name, organization, category, subcategory, source, source_url, location, notes, priority_score, priority_label, missing_email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "replysync@example.net",
                "replysync@example.net",
                "example.net",
                "Inbox",
                "Sent Sync Org",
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
        conn.execute(
            "INSERT INTO inbox_messages (message_id, received_at, subject, body_snippet, from_email, from_name, domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "<inbox-3@example.net>",
                "2026-03-24T02:00:00+00:00",
                "Re: Sent sync",
                "Reply body",
                "replysync@example.net",
                "Inbox",
                "example.net",
                "",
                "",
                "INBOX",
                "hash4",
                "2026-03-24T02:00:00+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO response_matches (contact_id, inbox_message_id, matched_by, outcome, notes, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (3, 2, "exact_email", "positive", "", "2026-03-24T02:00:00+00:00"),
        )
        conn.commit()
        conn.close()

        payload = summary_payload(self.config)
        self.assertEqual(payload["responded_count"], 2)

        responses = dataset_payload(self.config, "response-monitor")
        organizations = {row["organization"] for row in responses["rows"]}
        self.assertIn("Sent Sync Org", organizations)

    def test_form_queue_dataset(self) -> None:
        payload = dataset_payload(self.config, "form-queue")
        self.assertEqual(len(payload["rows"]), 1)
        self.assertEqual(payload["rows"][0]["organization"], "Form Only Museum")

    def test_submit_contact_form_draft_api_marks_thread_contacted(self) -> None:
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "UPDATE review_results SET decision = 'SEND', reason = 'manual form workflow' WHERE contact_id = 2"
        )
        campaign_id = conn.execute("SELECT id FROM campaigns LIMIT 1").fetchone()[0]
        conn.execute(
            "INSERT INTO drafts (id, contact_id, campaign_id, created_at, updated_at, campaign_type, subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                3,
                2,
                campaign_id,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
                "museum",
                "Form subject",
                "Form body",
                "SEND",
                "queued for manual submission",
                "queued",
                0,
                None,
            ),
        )
        sync_outreach_threads(conn)
        conn.commit()
        conn.close()

        response = self._request_json(
            "POST",
            "/api/draft/3/submit-contact-form",
            {
                "subject": "Submitted form subject",
                "body": "Submitted form body",
                "contact_url": "https://museum.example/contact",
                "notes": "Submitted from UI",
                "status": "submitted",
            },
        )
        payload = response["data"]
        self.assertEqual(payload["status"], "sent_external")
        self.assertEqual(payload["channel"], "contact_form")
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        draft = conn.execute("SELECT status FROM drafts WHERE id = 3").fetchone()
        thread = conn.execute("SELECT thread_status, source_contact_method FROM outreach_threads WHERE contact_id = 2").fetchone()
        manual = conn.execute("SELECT channel, subject FROM manual_outreach WHERE contact_id = 2 ORDER BY id DESC LIMIT 1").fetchone()
        conn.close()
        self.assertEqual(draft["status"], "sent_external")
        self.assertEqual(thread["thread_status"], "sent_first_touch")
        self.assertEqual(thread["source_contact_method"], "contact_form")
        self.assertEqual(manual["channel"], "contact_form")
        self.assertEqual(manual["subject"], "Submitted form subject")

    def test_discovery_runs_api_returns_structured_metrics(self) -> None:
        payload = self._request_json("GET", "/api/discovery/runs")
        rows = payload["data"]
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["has_structured_metrics"])
        self.assertEqual(rows[0]["sites_considered"], 1)
        self.assertEqual(rows[0]["result_count"], 1)

    @patch("src.ui_server.start_operation")
    def test_discovery_run_api_supports_auto_review_mode(self, mocked_start_operation) -> None:
        mocked_start_operation.return_value = {
            "id": 77,
            "operation_type": "auto_review_discovery",
            "status": "running",
            "payload": {"mode": "auto_review", "candidate_ids": [11, 12], "limit": 2},
        }

        payload = self._request_json(
            "POST",
            "/api/discovery/run",
            {"mode": "auto_review", "candidate_ids": [11, 12], "limit": 2, "source_type": "educators"},
        )

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["data"]["operation_type"], "auto_review_discovery")
        mocked_start_operation.assert_called_once()
        _, operation_type, operation_payload = mocked_start_operation.call_args.args
        self.assertEqual(operation_type, "auto_review_discovery")
        self.assertEqual(operation_payload["candidate_ids"], [11, 12])
        self.assertEqual(operation_payload["limit"], 2)
        self.assertEqual(operation_payload["mode"], "auto_review")

    def test_discovery_candidates_api_includes_website_label_and_email(self) -> None:
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "INSERT INTO discovery_candidates (run_id, keyword, organization, contact_name, email, domain, category, subcategory, source_url, evidence_snippet, confidence_score, auto_outcome, decision, decision_reason, promoted_contact_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                1,
                "science museums Texas",
                "Curated Science Museum",
                "Sam",
                "editor@curated.example",
                "curated.example",
                "museum",
                "science_museum",
                "https://curated.example/contact",
                "Curated evidence",
                42,
                "discard",
                "discarded",
                "blocked target",
                None,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        conn.commit()
        conn.close()

        payload = self._request_json("GET", "/api/discovery/candidates?include_discarded=true")
        rows = payload["data"]
        curated = next(row for row in rows if row["organization"] == "Curated Science Museum")
        self.assertEqual(curated["email"], "editor@curated.example")
        self.assertEqual(curated["website_label"], "curated.example")

        active = self._request_json("GET", "/api/discovery/candidates")["data"]
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["decision"], "pending")
        self.assertEqual(active[0]["org_contact_count"], 1)
        self.assertEqual(active[0]["org_best_email"], active[0]["email"])

    def test_discovery_status_api_exposes_backlog_target_and_llm_budget(self) -> None:
        payload = self._request_json("GET", "/api/discovery/status")
        data = payload["data"]
        self.assertIn("active_org_count", data)
        self.assertEqual(data["target_org_count"], 75)
        self.assertIn("llm_budget", data)

    def test_discovery_candidate_reject_api_updates_state_and_notes(self) -> None:
        payload = self._request_json("POST", "/api/discovery/candidate/1/reject", {"decision": "deferred", "reason": "Needs a better fit"})
        self.assertEqual(payload["data"]["candidate_id"], 1)
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT decision, decision_reason FROM discovery_candidates WHERE id = 1").fetchone()
        conn.close()
        self.assertEqual(row["decision"], "deferred")
        self.assertEqual(row["decision_reason"], "Needs a better fit")

    def test_discovery_candidate_update_api_saves_manual_email(self) -> None:
        payload = self._request_json(
            "POST",
            "/api/discovery/candidate/1/update",
            {
                "email": "Alex.Programs@candidate.example",
                "contact_name": "Alex Programs",
                "organization": "Candidate Museum",
                "category": "museum",
                "subcategory": "science_museum",
                "source_url": "https://candidate.example/contact-us",
                "review_notes": "Email found manually on website",
            },
        )
        self.assertEqual(payload["data"]["candidate"]["email"], "alex.programs@candidate.example")
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT email, review_notes, website_url FROM discovery_candidates WHERE id = 1").fetchone()
        conn.close()
        self.assertEqual(row["email"], "alex.programs@candidate.example")
        self.assertEqual(row["review_notes"], "Email found manually on website")
        self.assertEqual(row["website_url"], "https://candidate.example/contact-us")

    def test_discovery_candidate_add_contact_api_appends_new_org_contact(self) -> None:
        payload = self._request_json(
            "POST",
            "/api/discovery/candidate/1/add-contact",
            {
                "email": "science@candidate.example",
                "contact_name": "Science Team",
                "organization": "Candidate Museum",
                "category": "museum",
                "subcategory": "science_museum",
                "source_url": "https://candidate.example/science-team",
                "review_notes": "Added from science department page",
            },
        )
        created = payload["data"]["candidate"]
        self.assertEqual(created["email"], "science@candidate.example")
        self.assertEqual(created["contact_name"], "Science Team")
        self.assertEqual(created["source_url"], "https://candidate.example/science-team")
        self.assertEqual(created["website_url"], "https://candidate.example/science-team")

        rows = self._request_json("GET", "/api/discovery/candidates")["data"]
        matching = [row for row in rows if row["organization"] == "Candidate Museum"]
        self.assertEqual(len(matching), 2)
        self.assertTrue(any(row["email"] == "science@candidate.example" for row in matching))

    def test_contact_detail_includes_alternate_emails_from_discovery_candidates(self) -> None:
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            INSERT INTO discovery_candidates (
                run_id, keyword, source_type, source_name, organization, contact_name, email, domain, category, subcategory,
                source_url, website_url, website_label, evidence_snippet, confidence_score, auto_outcome, decision,
                decision_reason, state, promoted_contact_id, created_at, updated_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                "Science Museums Curated",
                "museums",
                "Science Museums Curated",
                "Example Museum",
                "Programs Team",
                "alt-team@example.org",
                "example.org",
                "museum",
                "science_museum",
                "https://museum.example/contact",
                "https://museum.example/",
                "museum.example",
                "Alternate inbox",
                61,
                "review_candidate",
                "pending",
                "email-qualified curated lead",
                "pending",
                None,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        conn.commit()
        conn.close()

        payload = self._request_json("GET", "/api/contact/1/detail")
        alternate_emails = payload["data"]["alternate_emails"]
        self.assertTrue(any(row["email"] == "alt-team@example.org" for row in alternate_emails))
        alternate = next(row for row in alternate_emails if row["email"] == "alt-team@example.org")
        self.assertEqual(alternate["match_type"], "same_org")
        self.assertEqual(alternate["source_type"], "museums")
        self.assertGreaterEqual(alternate["confidence_score"], 0)
        self.assertEqual(alternate["state"], "pending")

    def test_mark_bounced_api_returns_recovery_metadata_and_hides_active_draft(self) -> None:
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            INSERT INTO discovery_candidates (
                run_id, keyword, source_type, source_name, organization, contact_name, email, domain, category, subcategory,
                source_url, website_url, website_label, evidence_snippet, confidence_score, auto_outcome, decision,
                decision_reason, state, promoted_contact_id, created_at, updated_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                "Science Museums Curated",
                "museums",
                "Science Museums Curated",
                "Example Museum",
                "Programs Team",
                "alt-team@example.org",
                "example.org",
                "museum",
                "science_museum",
                "https://museum.example/contact",
                "https://museum.example/",
                "museum.example",
                "Alternate inbox",
                61,
                "review_candidate",
                "pending",
                "email-qualified curated lead",
                "pending",
                None,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        conn.commit()
        conn.close()

        payload = self._request_json(
            "POST",
            "/api/contact/1/mark-bounced",
            {"reason": "Mailbox rejected delivery"},
        )
        data = payload["data"]
        self.assertTrue(data["is_bounced"])
        self.assertEqual(data["current_contact_state"], "bounced")
        self.assertEqual(data["archived_draft_count"], 1)
        self.assertEqual(data["alternate_email_count"], 1)
        self.assertFalse(data["draftable"])
        self.assertIn("Swap Email + Return To Queue", data["recommended_action"])

        detail = self._request_json("GET", "/api/contact/1/detail")["data"]
        self.assertTrue(detail["is_bounced"])
        self.assertEqual(detail["bounce_reason"], "Mailbox rejected delivery")
        self.assertTrue(detail["bounce_recovery_available"])
        self.assertEqual(detail["alternate_email_count"], 1)
        self.assertIn("Swap Email + Return To Queue", detail["recommended_action"])

        drafts = self._request_json("GET", "/api/drafts")["data"]
        self.assertFalse(any(row["contact_id"] == 1 for row in drafts))

    def test_swap_email_and_queue_api_recovers_bounced_contact(self) -> None:
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            INSERT INTO discovery_candidates (
                run_id, keyword, source_type, source_name, organization, contact_name, email, domain, category, subcategory,
                source_url, website_url, website_label, evidence_snippet, confidence_score, auto_outcome, decision,
                decision_reason, state, promoted_contact_id, created_at, updated_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                "Science Museums Curated",
                "museums",
                "Science Museums Curated",
                "Example Museum",
                "Programs Team",
                "alt-team@example.org",
                "example.org",
                "museum",
                "science_museum",
                "https://museum.example/contact",
                "https://museum.example/",
                "museum.example",
                "Alternate inbox",
                61,
                "review_candidate",
                "pending",
                "email-qualified curated lead",
                "pending",
                None,
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
                "2026-03-24T00:00:00+00:00",
            ),
        )
        conn.commit()
        conn.close()

        self._request_json("POST", "/api/contact/1/mark-bounced", {"reason": "Mailbox bounced"})
        payload = self._request_json(
            "POST",
            "/api/contact/1/swap-email-and-queue",
            {
                "email": "alt-team@example.org",
                "contact_name": "Programs Team",
                "organization": "Example Museum",
                "source_url": "https://museum.example/contact",
                "notes": "Recovered after bounce",
            },
        )
        data = payload["data"]
        self.assertEqual(data["new_email"], "alt-team@example.org")
        self.assertTrue(data["restored"])
        self.assertFalse(data["created"])
        self.assertEqual(data["operator_state"], "queued")
        self.assertEqual(data["thread_status"], "replied")

        detail = self._request_json("GET", "/api/contact/1/detail")["data"]
        self.assertFalse(detail["is_bounced"])
        self.assertEqual(detail["contact"]["email"], "alt-team@example.org")
        self.assertEqual(detail["alternate_email_count"], 0)

        drafts = self._request_json("GET", "/api/drafts")["data"]
        draft = next(row for row in drafts if row["contact_id"] == 1)
        self.assertEqual(draft["email"], "alt-team@example.org")
        self.assertEqual(draft["status"], "queued")

    def test_contact_update_api_can_switch_email_after_bounce(self) -> None:
        payload = self._request_json(
            "POST",
            "/api/contact/1/update",
            {
                "email": "new-contact@example.org",
                "contact_name": "Alex Programs",
                "organization": "Example Museum",
                "source_url": "https://museum.example/contact",
                "notes": "Switched to alternate inbox after bounce",
            },
        )
        contact = payload["data"]
        self.assertEqual(contact["email"], "new-contact@example.org")
        self.assertEqual(contact["domain"], "example.org")
        drafts = self._request_json("GET", "/api/drafts")["data"]
        updated_row = next(row for row in drafts if row["contact_id"] == 1)
        self.assertEqual(updated_row["email"], "new-contact@example.org")

    def test_contact_update_api_resyncs_thread_primary_email(self) -> None:
        self._request_json(
            "POST",
            "/api/contact/1/update",
            {
                "email": "switchboard@example.org",
                "contact_name": "Programs Team",
                "organization": "Example Museum",
                "source_url": "https://museum.example/contact",
                "notes": "Switched from individual email to reviewed org inbox",
            },
        )

        thread = self._request_json("GET", "/api/thread/1")["data"]["thread"]
        self.assertEqual(thread["primary_email"], "switchboard@example.org")
        self.assertEqual(thread["contact_id"], 1)

    def test_today_queue_includes_bounce_recovery_work(self) -> None:
        self._request_json("POST", "/api/contact/1/mark-bounced", {"reason": "Mailbox bounced"})
        payload = dataset_payload(self.config, "today-queue")
        bounce_row = next(row for row in payload["rows"] if row["contact_id"] == 1)
        self.assertEqual(bounce_row["queue_kind"], "bounce_recovery")
        self.assertEqual(bounce_row["operator_state"], "bounced")
        self.assertIn("bounced", bounce_row["why_here"].lower())
        self.assertIn("swap", bounce_row["recommended_action"].lower())

    def test_discovery_review_org_api_hides_reviewed_candidates_from_active_queue(self) -> None:
        payload = self._request_json(
            "POST",
            "/api/discovery/organization/review",
            {"organization": "Candidate Museum", "domain": "candidate.example", "reason": "Reviewed already"},
        )
        self.assertTrue(payload["ok"])
        active = self._request_json("GET", "/api/discovery/candidates")["data"]
        self.assertEqual(active, [])
        all_rows = self._request_json("GET", "/api/discovery/candidates?include_discarded=true")["data"]
        self.assertEqual(all_rows[0]["state"], "reviewed")

    def test_promoted_candidate_leaves_active_discovery_queue(self) -> None:
        with patch(
            "src.actions.generate_draft_content",
            return_value=DraftContent(
                subject="Mock subject",
                body="Mock body",
                campaign_type="museum",
            ),
        ):
            self._request_json("POST", "/api/discovery/candidate/1/promote", {})
        active = self._request_json("GET", "/api/discovery/candidates")["data"]
        self.assertEqual(active, [])
        all_rows = self._request_json("GET", "/api/discovery/candidates?include_discarded=true")["data"]
        self.assertEqual(all_rows[0]["state"], "promoted")

    def test_discovery_helper_csv_rows_stay_in_reports_until_explicit_import(self) -> None:
        (self.project_root / "data" / "discovery_manual_extract.csv").write_text(
            "\n".join(
                [
                    "organization,source_type,source_name,website_url,domain,email,contact_name,confidence_score,state,decision_reason,updated_at,evidence_snippet,source_url",
                    "CSV Lead,educators,CSV Manual Queue,https://csvlead.example/,csvlead.example,,,65,researching,manual extraction needed from protected or hidden email page,2026-03-25T00:00:00+00:00,Manual review lead,https://csvlead.example/contact",
                ]
            ),
            encoding="utf-8",
        )
        rows = self._request_json("GET", "/api/discovery/candidates")["data"]
        self.assertFalse(any(row["organization"] == "CSV Lead" for row in rows))
        raw_csv = self._request_json("GET", "/api/raw/csv")["data"]
        self.assertTrue(any(row["name"] == "discovery_manual_extract.csv" for row in raw_csv))

    def test_preview_draft_returns_structured_llm_cooldown_error(self) -> None:
        retry_at = datetime.now(UTC) + timedelta(seconds=45)
        with patch(
            "src.ui_server.generate_draft_content",
            side_effect=LLMCooldownError(
                "Draft generation is currently in cooldown and will resume after 12:00:00 PM. Please try again then.",
                retry_at=retry_at,
                retry_after_seconds=45,
            ),
        ):
            status, payload = self._request_json_error("GET", "/api/preview-draft/2")
        self.assertEqual(status, 429)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "llm_unavailable")
        self.assertEqual(payload["error"]["details"]["retry_after_seconds"], 45)
        self.assertEqual(payload["error"]["details"]["retry_at"], retry_at.isoformat())

    def test_preview_draft_reuses_existing_draft_without_generation(self) -> None:
        with patch("src.ui_server.generate_draft_content") as mocked_generate:
            payload = self._request_json("GET", "/api/preview-draft/1")
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["data"]["used_cache"])
        self.assertEqual(payload["data"]["subject"], "Subject")
        mocked_generate.assert_not_called()

    def test_preview_draft_returns_prompt_version_and_lint(self) -> None:
        with patch(
            "src.ui_server.generate_draft_content",
            return_value=DraftContent(
                subject="Museum subject",
                body="Hello Example Museum team,\n\nBody.\n\nBest,\nTaylor Bloomquist\nCorpus Christi, TX\nFueling Curiosity\nhttps://fuelingcuriosity.com\nGame demo: https://fuelingcuriosity.com/game",
                campaign_type="museum",
                prompt_version="2026-04-02-a",
                lint=[{"level": "warn", "code": "generic_salutation", "message": "Test warning"}],
            ),
        ):
            payload = self._request_json("GET", "/api/preview-draft/2")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["data"]["prompt_version"], "2026-04-02-a")
        self.assertEqual(payload["data"]["lint"][0]["code"], "generic_salutation")
        self.assertFalse(payload["data"]["used_cache"])

    def test_summary_and_sync_status_include_latest_sync_workspace_operation(self) -> None:
        conn = sqlite3.connect(self.project_root / "data" / "outreach_engine.db")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            INSERT INTO operations (
                operation_type, payload_json, status, started_at, heartbeat_at, timeout_seconds,
                completed_at, summary_json, error_code, error_message, recovery_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "sync_workspace",
                "{}",
                "completed",
                "2026-04-03T12:00:00+00:00",
                "2026-04-03T12:01:00+00:00",
                1800,
                "2026-04-03T12:01:00+00:00",
                json.dumps(
                    {
                        "operation_type": "sync_workspace",
                        "result": {
                            "overall_status": "completed",
                            "current_step": None,
                            "steps": [
                                {"step": "sync_sent", "status": "completed", "summary": "Sent sync completed: 4 recipients stored across 5 messages."},
                                {"step": "sync_inbox", "status": "completed", "summary": "Inbox sync completed: 1 messages stored, 1 matched."},
                                {"step": "review", "status": "completed", "summary": "Review completed: 2 send, 1 review, 0 hold."},
                            ],
                        },
                    }
                ),
                None,
                None,
                None,
            ),
        )
        conn.commit()
        conn.close()

        payload = summary_payload(self.config)
        self.assertEqual(payload["latest_sync_operation"]["operation_type"], "sync_workspace")
        self.assertEqual(payload["latest_sync_operation"]["summary"]["result"]["overall_status"], "completed")

        sync_payload = self._request_json("GET", "/api/sync-status")
        self.assertTrue(sync_payload["ok"])
        self.assertEqual(sync_payload["data"]["operation_type"], "sync_workspace")

    def test_favicon_returns_no_content(self) -> None:
        request = Request(f"{self.base_url}/favicon.ico")
        with urlopen(request) as response:
            self.assertEqual(response.status, 204)

    def test_operations_post_without_operation_type_returns_recent_operations(self) -> None:
        payload = self._request_json("POST", "/api/operations", {})
        self.assertTrue(payload["ok"])
        self.assertIsInstance(payload["data"], list)


if __name__ == "__main__":
    unittest.main()
