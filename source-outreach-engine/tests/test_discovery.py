import json
import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from requests import exceptions as requests_exceptions

from src.config import AppConfig
from src.db import init_db, upsert_contact
from src.discovery import (
    _store_candidate,
    active_discovery_org_count,
    auto_review_discovery_candidates,
    discover_targets,
    qualifies_discovery_candidate,
    run_daily_discovery_refill,
    sync_discovery_csv_exports,
)
from src.discovery_sources import get_curated_sources
from src.scraping import (
    extract_contact_points,
    extract_page_date,
    extract_social_platforms,
    fetch_url_with_fallback,
    parse_contact_rows,
    search_keyword,
)
from src.ui_queries import discovery_candidate_rows


SAMPLE_HTML = """
<html>
  <body>
    <div class="directory-item">
      <h2>Texas Science Museum</h2>
      <p>Email: education@texassciencemuseum.org</p>
      <a href="https://texassciencemuseum.org/contact">Contact</a>
    </div>
    <div class="directory-item">
      <h2>Gulf Energy Magazine</h2>
      <p>Editorial Desk</p>
      <a href="https://gulfenergymagazine.com/about">About</a>
    </div>
  </body>
</html>
"""


class DiscoveryTests(unittest.TestCase):
    def test_parse_contact_rows_from_listing_html(self) -> None:
        rows = parse_contact_rows(SAMPLE_HTML, "https://directory.example.com")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["organization"], "Texas Science Museum")
        self.assertEqual(rows[0]["email"], "education@texassciencemuseum.org")

    def test_missing_email_gets_flagged(self) -> None:
        rows = parse_contact_rows(SAMPLE_HTML, "https://directory.example.com")
        gulf = next(row for row in rows if row["organization"] == "Gulf Energy Magazine")
        self.assertEqual(gulf["missing_email"], 1)

    def test_duplicates_are_not_inserted_twice(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        init_db(conn)
        row = parse_contact_rows(SAMPLE_HTML, "https://directory.example.com")[0]
        first_id, first_inserted = upsert_contact(conn, row, {"gmail.com"})
        second_id, second_inserted = upsert_contact(conn, row, {"gmail.com"})
        self.assertEqual(first_id, second_id)
        self.assertTrue(first_inserted)
        self.assertFalse(second_inserted)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0], 1)
        conn.close()

    def test_extract_page_date(self) -> None:
        html = '<html><head><meta property="article:published_time" content="2026-03-01T10:00:00Z"></head></html>'
        self.assertEqual(extract_page_date(html), "2026-03-01")

    def test_extract_contact_points_decodes_cfemail_links(self) -> None:
        html = """
        <html><body>
          <a href="/cdn-cgi/l/email-protection#9cf5f2faf3dce8f9e4fdeffdf0f0f5fdf2fff9b2f3eefb">Email</a>
        </body></html>
        """
        points = extract_contact_points(html, "https://example.org/contact", organization="Energy Org")
        self.assertEqual(points[0]["email"], "info@texasalliance.org")

    def test_extract_social_platforms_detects_short_form_channels(self) -> None:
        html = """
        <html><body>
          <a href="https://www.instagram.com/creator/">Instagram</a>
          <a href="https://www.tiktok.com/@creator">TikTok</a>
          <a href="https://www.youtube.com/@creator">YouTube</a>
        </body></html>
        """
        self.assertEqual(extract_social_platforms(html), ["instagram", "tiktok", "youtube"])

    def test_fetch_url_with_fallback_uses_browser_for_blocked_page(self) -> None:
        blocked_html = "<html><body><title>Captcha</title><p>Verify you are human</p></body></html>"
        browser_html = """
        <html><body>
          <h1>Real page</h1>
          <p>This page includes a real staff contact for community outreach and education programs.</p>
          <p>Email our team any time for museum partnerships, exhibit planning, and classroom collaboration.</p>
          <a href='mailto:hello@example.org'>Email</a>
        </body></html>
        """
        with (
            patch("src.scraping.fetch_url", return_value=blocked_html),
            patch("src.scraping.browser_available", return_value=True),
            patch("src.scraping.browser_fetch_url", return_value=browser_html),
        ):
            html, via = fetch_url_with_fallback("https://example.org/contact", "agent", 10)
        self.assertEqual(via, "browser")
        self.assertIn("hello@example.org", html)

    def test_fetch_url_with_fallback_uses_browser_after_http_403(self) -> None:
        response = type("Resp", (), {"status_code": 403})()
        browser_html = """
        <html><body>
          <h1>Support</h1>
          <p>Reach our classroom team for curriculum questions and account help.</p>
          <p>Email is available for teachers, schools, and district outreach.</p>
          <a href='mailto:support@example.org'>Support</a>
        </body></html>
        """
        with (
            patch("src.scraping.fetch_url", side_effect=requests_exceptions.HTTPError(response=response)),
            patch("src.scraping.browser_available", return_value=True),
            patch("src.scraping.browser_fetch_url", return_value=browser_html),
        ):
            html, via = fetch_url_with_fallback("https://example.org/contact", "agent", 10)
        self.assertEqual(via, "browser")
        self.assertIn("support@example.org", html)

    def test_discovery_candidate_requires_email(self) -> None:
        config = self._config()
        allowed, reason = qualifies_discovery_candidate(
            {
                "organization": "Texas Science Museum",
                "email": "",
                "subcategory": "science_museum",
                "website_url": "https://museum.example/",
            },
            "<html></html>",
            config,
        )
        self.assertFalse(allowed)
        self.assertEqual(reason, "missing email")

    def test_discovery_candidate_rejects_old_influencer(self) -> None:
        config = self._config()
        allowed, reason = qualifies_discovery_candidate(
            {
                "organization": "Science Creator",
                "email": "hello@example.com",
                "subcategory": "stem_influencer",
                "website_url": "https://creator.example/",
            },
            "<html><time datetime='2025-01-01'>January 1, 2025</time></html>",
            config,
            now=datetime(2026, 3, 23, tzinfo=UTC),
        )
        self.assertFalse(allowed)
        self.assertIn("older than allowed window", reason)

    def test_discovery_candidate_accepts_recent_influencer(self) -> None:
        config = self._config()
        allowed, reason = qualifies_discovery_candidate(
            {
                "organization": "Science Creator",
                "email": "hello@example.com",
                "subcategory": "stem_influencer",
                "website_url": "https://creator.example/",
            },
            "<html><time datetime='2026-02-01'>February 1, 2026</time></html>",
            config,
            now=datetime(2026, 3, 23, tzinfo=UTC),
        )
        self.assertTrue(allowed)
        self.assertEqual(reason, "")

    def test_discovery_candidate_does_not_call_llm_relevance_gate_by_default(self) -> None:
        config = self._config()
        with patch("src.discovery.generate_text", side_effect=AssertionError("LLM should not be called during discovery by default")):
            allowed, reason = qualifies_discovery_candidate(
                {
                    "organization": "Texas Science Museum",
                    "email": "education@texassciencemuseum.org",
                    "subcategory": "science_museum",
                    "website_url": "https://museum.example/",
                },
                "<html><body><h1>Texas Science Museum</h1><p>Education programs for families.</p></body></html>",
                config,
            )
        self.assertTrue(allowed)
        self.assertEqual(reason, "")

    def test_discovery_candidate_uses_discovery_model_chain_when_llm_gate_enabled(self) -> None:
        config = self._config()
        config.discovery_use_llm_relevance = True
        config.llm_models_discovery = ["gemini-3.1-flash-lite", "gemini-2.5-flash-lite"]
        with patch("src.discovery.generate_text_with_metadata", return_value=("YES", {"model": "gemini-3.1-flash-lite"})) as mocked_llm:
            allowed, reason = qualifies_discovery_candidate(
                {
                    "organization": "Texas Science Museum",
                    "email": "education@texassciencemuseum.org",
                    "subcategory": "science_museum",
                    "website_url": "https://museum.example/",
                },
                "<html><body><h1>Texas Science Museum</h1><p>Education programs for families.</p></body></html>",
                config,
            )
        self.assertTrue(allowed)
        self.assertEqual(reason, "")
        self.assertEqual(mocked_llm.call_args.kwargs["model"], ["gemini-3.1-flash-lite", "gemini-2.5-flash-lite"])

    def test_search_keyword_collects_multiple_result_pages(self) -> None:
        responses = {
            "https://duckduckgo.com/html/?q=science+museums+Texas&s=0": """
                <html><body>
                    <a href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fone">One</a>
                    <a href="https://example.org/two">Two</a>
                </body></html>
            """,
            "https://duckduckgo.com/html/?q=science+museums+Texas&s=30": """
                <html><body>
                    <a href="https://example.org/two">Two</a>
                    <a href="https://example.org/three">Three</a>
                </body></html>
            """,
        }

        def fake_fetch(url: str, user_agent: str, timeout_seconds: int) -> str:
            return responses[url]

        results = search_keyword("science museums Texas", "agent", 10, result_pages=2, fetcher=fake_fetch)
        self.assertEqual(results, ["https://example.org/one", "https://example.org/two", "https://example.org/three"])

    def test_search_keyword_falls_back_to_bing_rss(self) -> None:
        responses = {
            "https://www.bing.com/search?q=science+museums+Texas&format=rss&first=1": """
                <rss version="2.0"><channel>
                  <item><link>https://example.org/one</link></item>
                  <item><link>https://example.org/two</link></item>
                </channel></rss>
            """,
            "https://www.bing.com/search?q=science+museums+Texas&format=rss&first=11": """
                <rss version="2.0"><channel>
                  <item><link>https://example.org/two</link></item>
                  <item><link>https://example.org/three</link></item>
                </channel></rss>
            """,
        }

        def fake_fetch(url: str, user_agent: str, timeout_seconds: int) -> str:
            if "duckduckgo.com" in url:
                raise requests_exceptions.HTTPError(response=type("Resp", (), {"status_code": 403})())
            return responses[url]

        results = search_keyword("science museums Texas", "agent", 10, result_pages=2, fetcher=fake_fetch)
        self.assertEqual(results, ["https://example.org/one", "https://example.org/two", "https://example.org/three"])

    def test_discover_targets_stores_curated_review_candidate(self) -> None:
        config = self._config()
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        try:
            bundle = {
                "seed_url": "https://museum.example/contact",
                "homepage_html": "<html><h1>Promising Science Museum</h1><a href='mailto:education@museum.example'>Email</a></html>",
                "homepage_via": "http",
                "extra_pages": [],
            }
            with patch("src.discovery._fetch_site_bundle", return_value=bundle):
                result = discover_targets(
                    conn,
                    config,
                    [],
                    source_type="museums",
                    source_name="Manual Novelty Validation",
                    seed_lines=["https://museum.example/contact"],
                )
            self.assertEqual(result["new_targets"], 0)
            self.assertGreaterEqual(result["candidate_rows"], 1)
            candidate = conn.execute(
                "SELECT source_type, source_name, organization, email, website_url, auto_outcome, state, evidence_snippet FROM discovery_candidates"
            ).fetchone()
            self.assertEqual(candidate["source_type"], "museums")
            self.assertEqual(candidate["auto_outcome"], "review_candidate")
            self.assertEqual(candidate["state"], "pending")
            self.assertEqual(candidate["email"], "education@museum.example")
            self.assertEqual(candidate["website_url"], "https://museum.example/")
            self.assertNotIn("Social signals:", candidate["evidence_snippet"] or "")
        finally:
            conn.close()

    def test_discover_targets_uses_keyword_search_sources(self) -> None:
        config = self._config()
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        try:
            bundle = {
                "seed_url": "https://museum.example/contact",
                "homepage_html": "<html><h1>Keyword Museum</h1><a href='mailto:education@museum.example'>Email</a></html>",
                "homepage_via": "http",
                "extra_pages": [],
            }
            with (
                patch("src.discovery.search_keyword", return_value=["https://museum.example/contact"]),
                patch("src.discovery._fetch_site_bundle", return_value=bundle),
            ):
                result = discover_targets(
                    conn,
                    config,
                    ["science museums Texas"],
                    source_type="museums",
                )
            self.assertEqual(result["candidate_rows"], 1)
            run = conn.execute("SELECT keyword, notes FROM discovery_runs ORDER BY id DESC LIMIT 1").fetchone()
            notes = json.loads(run["notes"] or "{}")
            self.assertEqual(run["keyword"], "Keyword Search: science museums Texas")
            self.assertEqual(notes["source_name"], "Keyword Search: science museums Texas")
        finally:
            conn.close()

    def test_discover_targets_includes_social_signal_in_evidence(self) -> None:
        config = self._config()
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        try:
            bundle = {
                "seed_url": "https://creator.example/contact",
                "homepage_html": """
                    <html>
                      <h1>Creator Lab</h1>
                      <a href='mailto:hello@creator.example'>Email</a>
                      <a href='https://www.instagram.com/creatorlab/'>Instagram</a>
                      <a href='https://www.tiktok.com/@creatorlab'>TikTok</a>
                    </html>
                """,
                "homepage_via": "http",
                "extra_pages": [],
            }
            with patch("src.discovery._fetch_site_bundle", return_value=bundle):
                discover_targets(conn, config, [], source_type="influencers", seed_lines=["https://creator.example/contact"])
            candidate = conn.execute("SELECT evidence_snippet, confidence_score FROM discovery_candidates").fetchone()
            self.assertIn("Social signals: Instagram, Tiktok.", candidate["evidence_snippet"])
            self.assertGreaterEqual(candidate["confidence_score"], 85)
        finally:
            conn.close()

    def test_discover_targets_dedupes_candidate_across_runs(self) -> None:
        config = self._config()
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        try:
            bundle = {
                "seed_url": "https://museum.example/contact",
                "homepage_html": "<html><h1>Promising Science Museum</h1><a href='mailto:education@museum.example'>Email</a></html>",
                "homepage_via": "http",
                "extra_pages": [],
            }
            with patch("src.discovery._fetch_site_bundle", return_value=bundle):
                discover_targets(conn, config, [], source_type="museums", seed_lines=["https://museum.example/contact"])
                discover_targets(conn, config, [], source_type="museums", seed_lines=["https://museum.example/contact"])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM discovery_candidates").fetchone()[0], 1)
        finally:
            conn.close()

    def test_discover_targets_tracks_org_novelty_metadata(self) -> None:
        config = self._config()
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        try:
            bundle = {
                "seed_url": "https://museum.example/contact",
                "homepage_html": "<html><h1>Promising Science Museum</h1><a href='mailto:education@museum.example'>Email</a></html>",
                "homepage_via": "http",
                "extra_pages": [],
            }
            with patch("src.discovery._fetch_site_bundle", return_value=bundle):
                result = discover_targets(
                    conn,
                    config,
                    [],
                    source_type="museums",
                    source_name="Manual Novelty Validation",
                    seed_lines=["https://museum.example/contact"],
                )
            org_row = conn.execute(
                """
                SELECT organization, novelty_status, novelty_score, contact_method_hint, source_url
                FROM discovery_org_candidates
                """
            ).fetchone()
            self.assertEqual(result["keyword_runs"][0]["novel_orgs"], 1)
            self.assertEqual(org_row["organization"], "Promising Science Museum")
            self.assertEqual(org_row["novelty_status"], "novel")
            self.assertEqual(org_row["novelty_score"], 100)
            self.assertEqual(org_row["contact_method_hint"], "direct_email")
            self.assertEqual(org_row["source_url"], "https://museum.example/contact")
            rows = discovery_candidate_rows(conn)
            self.assertEqual(rows[0]["org_novelty_status"], "novel")
            self.assertEqual(rows[0]["org_novelty_score"], 100)
        finally:
            conn.close()

    def test_discover_targets_skips_existing_backlog_org(self) -> None:
        config = self._config()
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        try:
            _store_candidate(
                conn,
                1,
                "Science Museums Curated",
                source_type="museums",
                source_name="Science Museums Curated",
                enriched={
                    "organization": "Promising Science Museum",
                    "contact_name": "Education Team",
                    "email": "education@museum.example",
                    "domain": "museum.example",
                    "category": "museum",
                    "subcategory": "science_museum",
                    "source_url": "https://museum.example/contact",
                    "website_url": "https://museum.example/",
                    "website_label": "museum.example",
                    "notes": "Existing backlog row",
                },
                confidence_score=90,
                auto_outcome="review_candidate",
                state="pending",
                decision_reason="Existing discovery backlog",
            )
            bundle = {
                "seed_url": "https://museum.example/contact",
                "homepage_html": "<html><h1>Promising Science Museum</h1><a href='mailto:curator@museum.example'>Email</a></html>",
                "homepage_via": "http",
                "extra_pages": [],
            }
            with patch("src.discovery._fetch_site_bundle", return_value=bundle):
                result = discover_targets(
                    conn,
                    config,
                    [],
                    source_type="museums",
                    source_name="Science Museums Curated",
                    seed_lines=["https://museum.example/contact"],
                )
            self.assertEqual(result["keyword_runs"][0]["non_novel_orgs"], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM discovery_candidates").fetchone()[0], 1)
            org_row = conn.execute(
                "SELECT novelty_status, novelty_reason, state FROM discovery_org_candidates WHERE organization = ?",
                ("Promising Science Museum",),
            ).fetchone()
            self.assertEqual(org_row["novelty_status"], "existing_backlog")
            self.assertEqual(org_row["state"], "blocked")
            self.assertIn("Existing discovery backlog", org_row["novelty_reason"])
        finally:
            conn.close()

    def test_daily_refill_skips_when_active_org_backlog_is_full(self) -> None:
        config = self._config()
        config.discovery_target_active_orgs = 1
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        try:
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
                    "STEM",
                    "educators",
                    "Manual Curriculum Distribution Refresh",
                    "Filled Queue Org",
                    "Alex",
                    "alex@queue.org",
                    "queue.org",
                    "education",
                    "education",
                    "https://queue.org/contact",
                    "https://queue.org/",
                    "queue.org",
                    "Seed",
                    88,
                    "review_candidate",
                    "pending",
                    "",
                    "pending",
                    None,
                    "2026-04-02T00:00:00+00:00",
                    "2026-04-02T00:00:00+00:00",
                    "2026-04-02T00:00:00+00:00",
                ),
            )
            conn.commit()
            self.assertEqual(active_discovery_org_count(conn), 1)
            result = run_daily_discovery_refill(conn, config)
            self.assertTrue(result["skipped"])
            self.assertEqual(result["skip_reason"], "skipped_backlog_full")
        finally:
            conn.close()

    @patch("src.discovery.discover_targets", return_value={"candidate_rows": 3, "rejected_reasons": {}})
    def test_daily_refill_runs_seed_sources_when_backlog_below_target(self, mocked_discover_targets) -> None:
        config = self._config()
        config.discovery_target_active_orgs = 5
        (config.data_dir / "manual_curriculum_distribution_refresh.txt").write_text("https://curriculum.example/contact\n", encoding="utf-8")
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        try:
            result = run_daily_discovery_refill(conn, config)
            self.assertFalse(result["skipped"])
            self.assertEqual(result["status"], "completed")
            self.assertEqual(len(result["sources_run"]), 1)
            mocked_discover_targets.assert_called_once()
        finally:
            conn.close()

    def test_store_candidate_prefers_exact_candidate_key_over_loose_secondary_match(self) -> None:
        config = self._config()
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        try:
            now = "2026-03-26T00:00:00+00:00"
            conn.execute(
                """
                INSERT INTO discovery_candidates (
                    run_id, candidate_key, keyword, source_type, source_name, organization, contact_name, email, domain,
                    category, subcategory, source_url, website_url, website_label, evidence_snippet, confidence_score,
                    auto_outcome, decision, decision_reason, state, review_notes, last_seen_at, promoted_contact_id,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    1,
                    "government|media@agency.gov|agency.gov",
                    "Government",
                    "government",
                    "Gov Seeds",
                    "Agency Exact",
                    "",
                    "media@agency.gov",
                    "agency.gov",
                    "government",
                    "government_energy",
                    "https://agency.gov/contact",
                    "https://agency.gov/",
                    "agency.gov",
                    "Exact row",
                    90,
                    "review_candidate",
                    "pending",
                    "",
                    "pending",
                    "",
                    now,
                    None,
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO discovery_candidates (
                    run_id, candidate_key, keyword, source_type, source_name, organization, contact_name, email, domain,
                    category, subcategory, source_url, website_url, website_label, evidence_snippet, confidence_score,
                    auto_outcome, decision, decision_reason, state, review_notes, last_seen_at, promoted_contact_id,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    1,
                    "government|media@agency.gov|legacy-agency.gov",
                    "Government",
                    "government",
                    "Gov Seeds",
                    "Agency Loose",
                    "",
                    "media@agency.gov",
                    "agency.gov",
                    "government",
                    "government_energy",
                    "https://legacy-agency.gov/contact",
                    "https://legacy-agency.gov/",
                    "legacy-agency.gov",
                    "Loose row",
                    75,
                    "review_candidate",
                    "pending",
                    "",
                    "pending",
                    "",
                    now,
                    None,
                    now,
                    now,
                ),
            )
            conn.commit()

            candidate_id = _store_candidate(
                conn,
                2,
                "Government Energy Offices",
                source_type="government",
                source_name="Government Energy Offices",
                enriched={
                    "organization": "Agency Exact",
                    "contact_name": "Media Team",
                    "email": "media@agency.gov",
                    "domain": "agency.gov",
                    "category": "government",
                    "subcategory": "government_energy",
                    "source_url": "https://agency.gov/contact",
                    "website_url": "https://agency.gov/",
                    "website_label": "agency.gov",
                    "notes": "Updated exact row",
                },
                confidence_score=93,
                auto_outcome="review_candidate",
                state="pending",
                decision_reason="Fresh run",
            )

            row = conn.execute(
                "SELECT organization, contact_name, evidence_snippet FROM discovery_candidates WHERE id = ?",
                (candidate_id,),
            ).fetchone()
            self.assertEqual(candidate_id, 1)
            self.assertEqual(row["organization"], "Agency Exact")
            self.assertEqual(row["contact_name"], "Media Team")
            self.assertEqual(row["evidence_snippet"], "Updated exact row")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM discovery_candidates").fetchone()[0], 2)
        finally:
            conn.close()

    def test_discover_targets_skips_rows_without_email(self) -> None:
        config = self._config()
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        try:
            bundle = {
                "seed_url": "https://museum.example/contact",
                "homepage_html": "<html><h1>River City Science Museum</h1><p>Programs and exhibits.</p></html>",
                "homepage_via": "http",
                "extra_pages": [],
            }
            with patch("src.discovery._fetch_site_bundle", return_value=bundle):
                result = discover_targets(
                    conn,
                    config,
                    [],
                    source_type="museums",
                    source_name="Manual Test Seed",
                    seed_lines=["https://museum.example/contact"],
                )
            self.assertEqual(result["candidate_rows"], 1)
            candidate = conn.execute(
                "SELECT email, source_url, state FROM discovery_candidates"
            ).fetchone()
            self.assertEqual(candidate["email"], "")
            self.assertEqual(candidate["source_url"], "https://museum.example/contact")
            self.assertEqual(candidate["state"], "researching")
        finally:
            conn.close()

    def test_discover_targets_records_zero_result_diagnostics(self) -> None:
        config = self._config()
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        try:
            bundle = {
                "seed_url": "https://agency.example/contact",
                "homepage_html": "<html><h1>Agency Energy Office</h1><p>No email here.</p></html>",
                "homepage_via": "http",
                "extra_pages": [],
            }
            with patch("src.discovery._fetch_site_bundle", return_value=bundle):
                result = discover_targets(conn, config, [], source_type="government", source_name="Government Energy Offices")
            self.assertEqual(result["processed"], 0)
            self.assertEqual(result["candidate_rows"], 0)
            run = conn.execute("SELECT status, result_count, notes FROM discovery_runs ORDER BY id DESC LIMIT 1").fetchone()
            notes = json.loads(run["notes"])
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["result_count"], 0)
            expected_sites = len(get_curated_sources(source_type="government")[0].seed_urls)
            self.assertEqual(notes["sites_considered"], expected_sites)
            self.assertEqual(notes["review_candidate_rows"], 0)
            self.assertEqual(notes["rejected_reasons"]["no direct email found"], expected_sites)
        finally:
            conn.close()

    def test_discover_targets_keeps_manual_extract_candidate_with_url(self) -> None:
        config = self._config()
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        try:
            bundle = {
                "seed_url": "https://advocacy.example/contact",
                "homepage_html": """
                    <html>
                      <h1>Advocacy Group</h1>
                      <a href='/cdn-cgi/l/email-protection#badhex'>Email us</a>
                    </html>
                """,
                "homepage_via": "http",
                "extra_pages": [],
            }
            with patch("src.discovery._fetch_site_bundle", return_value=bundle):
                result = discover_targets(
                    conn,
                    config,
                    [],
                    source_type="advocacy",
                    source_name="Manual Advocacy Seeds",
                    seed_lines=["https://advocacy.example/contact"],
                )
            self.assertEqual(result["candidate_rows"], 1)
            candidate = conn.execute(
                "SELECT email, source_url, website_url, state, decision_reason FROM discovery_candidates"
            ).fetchone()
            self.assertEqual(candidate["email"], "")
            self.assertEqual(candidate["source_url"], "https://advocacy.example/contact")
            self.assertEqual(candidate["website_url"], "https://advocacy.example/")
            self.assertEqual(candidate["state"], "researching")
            self.assertIn("manual extraction needed", candidate["decision_reason"])
        finally:
            conn.close()

    def test_sync_discovery_csv_preserves_processed_state_and_inherits_org_review(self) -> None:
        config = self._config()
        csv_path = config.data_dir / "discovery_creator_reels_shortlist.csv"
        csv_path.write_text(
            "\n".join(
                [
                    "source_type,source_name,organization,email,website_url,source_url,state,confidence_score",
                    "influencers,Creator Shortlist,Generation Genius,support@generationgenius.com,https://www.generationgenius.com/,https://www.generationgenius.com/help/,pending,98",
                    "educators,Priority Targets,Reviewed Org,team@reviewed.org,https://reviewed.org/,https://reviewed.org/contact,pending,88",
                ]
            ),
            encoding="utf-8",
        )
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        try:
            conn.execute(
                """
                INSERT INTO discovery_candidates (
                    run_id, keyword, source_type, source_name, organization, contact_name, email, domain,
                    category, subcategory, source_url, website_url, website_label, evidence_snippet,
                    confidence_score, auto_outcome, decision, decision_reason, state,
                    promoted_contact_id, created_at, updated_at, last_seen_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    1,
                    "Priority Targets",
                    "educators",
                    "Priority Targets",
                    "Generation Genius",
                    "Hours One",
                    "support@generationgenius.com",
                    "generationgenius.com",
                    "education",
                    "education",
                    "https://www.generationgenius.com/help/",
                    "https://www.generationgenius.com/",
                    "generationgenius.com",
                    "Existing promoted lead",
                    99,
                    "review_candidate",
                    "promoted",
                    "Promoted from candidate inbox",
                    "promoted",
                    77,
                    "2026-03-24T00:00:00+00:00",
                    "2026-03-24T00:00:00+00:00",
                    "2026-03-24T00:00:00+00:00",
                ),
            )
            conn.execute(
                """
                INSERT INTO discovery_candidates (
                    run_id, keyword, source_type, source_name, organization, contact_name, email, domain,
                    category, subcategory, source_url, website_url, website_label, evidence_snippet,
                    confidence_score, auto_outcome, decision, decision_reason, state,
                    promoted_contact_id, created_at, updated_at, last_seen_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    1,
                    "Priority Targets",
                    "educators",
                    "Priority Targets",
                    "Reviewed Org",
                    "",
                    "team@reviewed.org",
                    "reviewed.org",
                    "education",
                    "education",
                    "https://reviewed.org/contact",
                    "https://reviewed.org/",
                    "reviewed.org",
                    "Reviewed earlier",
                    85,
                    "review_candidate",
                    "reviewed",
                    "Reviewed and cleared from active queue",
                    "reviewed",
                    None,
                    "2026-03-24T00:00:00+00:00",
                    "2026-03-24T00:00:00+00:00",
                    "2026-03-24T00:00:00+00:00",
                ),
            )
            conn.commit()

            sync_discovery_csv_exports(conn, config)

            generation = conn.execute(
                """
                SELECT state, decision, decision_reason, promoted_contact_id
                FROM discovery_candidates
                WHERE source_type = 'influencers' AND email = 'support@generationgenius.com'
                """
            ).fetchone()
            self.assertEqual(generation["state"], "reviewed")
            self.assertEqual(generation["decision"], "reviewed")
            self.assertEqual(generation["promoted_contact_id"], 77)

            reviewed = conn.execute(
                """
                SELECT state, decision
                FROM discovery_candidates
                WHERE source_type = 'educators' AND email = 'team@reviewed.org'
                """
            ).fetchone()
            self.assertEqual(reviewed["state"], "reviewed")
            self.assertEqual(reviewed["decision"], "reviewed")
        finally:
            conn.close()

    def test_auto_review_promotes_contact_form_rows(self) -> None:
        config = self._config()
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        try:
            candidate_id = _store_candidate(
                conn,
                1,
                "Curriculum Backlog",
                source_type="educators",
                source_name="Curriculum Backlog",
                enriched={
                    "organization": "Northwest ISD Science",
                    "contact_name": "",
                    "email": "",
                    "domain": "nisdtx.org",
                    "category": "education",
                    "subcategory": "education",
                    "source_url": "https://www.nisdtx.org/departments/academics/meet-our-staff/curriculum-coordinators",
                    "website_url": "https://www.nisdtx.org/",
                    "website_label": "nisdtx.org",
                    "notes": "Discovery placeholder",
                },
                confidence_score=72,
                auto_outcome="review_candidate",
                state="pending",
                decision_reason="Initial discovery placeholder",
            )

            bundle = {
                "seed_url": "https://www.nisdtx.org/departments/academics/meet-our-staff/curriculum-coordinators",
                "homepage_html": "<html><h1>Science staff</h1></html>",
                "homepage_via": "http",
                "extra_pages": [],
            }
            manual_candidate = {
                "source_type": "educators",
                "source_name": "Curriculum Backlog",
                "organization": "Northwest ISD Science",
                "contact_name": "",
                "email": "",
                "domain": "nisdtx.org",
                "category": "education",
                "subcategory": "education",
                "source_url": "https://www.nisdtx.org/departments/academics/meet-our-staff/science",
                "website_url": "https://www.nisdtx.org/",
                "website_label": "nisdtx.org",
                "location": "",
                "notes": "Contact form or contact page detected. Extract email manually.",
                "missing_email": 1,
            }
            with (
                patch("src.discovery._fetch_site_bundle", return_value=bundle),
                patch("src.discovery._site_candidates", return_value=[]),
                patch("src.discovery._manual_review_candidate", return_value=manual_candidate),
            ):
                result = auto_review_discovery_candidates(conn, config, candidate_ids=[candidate_id], limit=1)

            self.assertEqual(result["counts"]["contact_form_ready"], 1)
            row = conn.execute(
                "SELECT email, state, decision_reason, auto_outcome, source_url FROM discovery_candidates WHERE id = ?",
                (candidate_id,),
            ).fetchone()
            self.assertEqual(row["email"], "contact form")
            self.assertEqual(row["state"], "ready_to_promote")
            self.assertEqual(row["auto_outcome"], "auto_review_contact_form")
            self.assertIn("contact form", row["decision_reason"].lower())
            self.assertIn("/science", row["source_url"])
        finally:
            conn.close()

    def test_auto_review_adds_direct_contact_rows_and_retires_placeholder(self) -> None:
        config = self._config()
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        try:
            candidate_id = _store_candidate(
                conn,
                1,
                "Curriculum Backlog",
                source_type="educators",
                source_name="Curriculum Backlog",
                enriched={
                    "organization": "Northwest ISD Science",
                    "contact_name": "Curriculum Coordinators",
                    "email": "contact@nisdtx.org",
                    "domain": "nisdtx.org",
                    "category": "education",
                    "subcategory": "education",
                    "source_url": "https://www.nisdtx.org/departments/academics/meet-our-staff/curriculum-coordinators",
                    "website_url": "https://www.nisdtx.org/",
                    "website_label": "nisdtx.org",
                    "notes": "Discovery placeholder",
                },
                confidence_score=72,
                auto_outcome="review_candidate",
                state="pending",
                decision_reason="Initial discovery placeholder",
            )

            bundle = {
                "seed_url": "https://www.nisdtx.org/departments/academics/meet-our-staff/curriculum-coordinators",
                "homepage_html": "<html><h1>Science staff</h1></html>",
                "homepage_via": "http",
                "extra_pages": [],
            }
            vetted_candidate = {
                "organization": "Northwest ISD Science",
                "contact_name": "Kelly Suarez",
                "email": "kelly.suarez@nisdtx.org",
                "domain": "nisdtx.org",
                "category": "education",
                "subcategory": "education",
                "source_url": "https://www.nisdtx.org/departments/academics/meet-our-staff/science",
                "website_url": "https://www.nisdtx.org/",
                "website_label": "nisdtx.org",
                "notes": "Science Coordinator - Elementary",
            }
            with (
                patch("src.discovery._fetch_site_bundle", return_value=bundle),
                patch("src.discovery._site_candidates", return_value=[(vetted_candidate, bundle["homepage_html"])]),
                patch("src.discovery.qualifies_discovery_candidate", return_value=(True, "")),
            ):
                result = auto_review_discovery_candidates(conn, config, candidate_ids=[candidate_id], limit=1)

            self.assertEqual(result["counts"]["direct_contacts_added"], 1)
            placeholder = conn.execute(
                "SELECT state, auto_outcome, decision_reason FROM discovery_candidates WHERE id = ?",
                (candidate_id,),
            ).fetchone()
            replacement = conn.execute(
                "SELECT contact_name, email, state, auto_outcome, source_url FROM discovery_candidates WHERE email = ?",
                ("kelly.suarez@nisdtx.org",),
            ).fetchone()
            self.assertEqual(placeholder["state"], "reviewed")
            self.assertEqual(placeholder["auto_outcome"], "auto_review_replaced")
            self.assertIn("more specific direct contact rows", placeholder["decision_reason"])
            self.assertEqual(replacement["contact_name"], "Kelly Suarez")
            self.assertEqual(replacement["state"], "ready_to_promote")
            self.assertEqual(replacement["auto_outcome"], "auto_review_confirmed")
            self.assertIn("/science", replacement["source_url"])
        finally:
            conn.close()

    def test_auto_review_marks_retry_when_validation_fetch_fails(self) -> None:
        config = self._config()
        conn = sqlite3.connect(config.db_path)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        try:
            candidate_id = _store_candidate(
                conn,
                1,
                "Curriculum Backlog",
                source_type="educators",
                source_name="Curriculum Backlog",
                enriched={
                    "organization": "Northwest ISD Science",
                    "contact_name": "",
                    "email": "",
                    "domain": "nisdtx.org",
                    "category": "education",
                    "subcategory": "education",
                    "source_url": "https://www.nisdtx.org/departments/academics/meet-our-staff/science",
                    "website_url": "https://www.nisdtx.org/",
                    "website_label": "nisdtx.org",
                    "notes": "Discovery placeholder",
                },
                confidence_score=72,
                auto_outcome="review_candidate",
                state="pending",
                decision_reason="Initial discovery placeholder",
            )

            with patch("src.discovery._fetch_site_bundle", side_effect=RuntimeError("timeout")):
                result = auto_review_discovery_candidates(conn, config, candidate_ids=[candidate_id], limit=1)

            self.assertEqual(result["counts"]["retry_later"], 1)
            row = conn.execute(
                "SELECT state, auto_outcome, decision_reason, review_notes FROM discovery_candidates WHERE id = ?",
                (candidate_id,),
            ).fetchone()
            self.assertEqual(row["state"], "retry_later")
            self.assertEqual(row["auto_outcome"], "auto_review_retry_later")
            self.assertIn("could not fetch", row["decision_reason"].lower())
            self.assertIn("timeout", row["review_notes"].lower())
        finally:
            conn.close()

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
            llm_models=["gemini-2.5-flash-lite", "gemini-2.5-flash", "gemini-flash-latest"],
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


if __name__ == "__main__":
    unittest.main()
