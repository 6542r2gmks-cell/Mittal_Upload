from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .normalize import (
    extract_domain,
    extract_domain_from_url,
    normalize_email,
    normalize_email_literal,
    normalize_organization,
    organization_is_specific,
)
from .reply_filters import classify_low_confidence_reply, classify_reply_noise
from .utils import utc_now_iso

FOLLOWUP_QUEUE_DAYS = 5
THREAD_SYNC_STATE_NAME = "outreach_threads_fingerprint"

THREAD_SYNC_TABLES = {
    "contacts": ("updated_at", "created_at"),
    "sent_messages": ("sent_at", "created_at"),
    "inbox_messages": ("received_at", "created_at"),
    "response_matches": ("created_at",),
    "manual_outreach": ("created_at",),
    "decision_overrides": ("updated_at",),
    "review_results": ("created_at",),
    "outreach_status": ("updated_at",),
    "suppression_list": ("created_at",),
    "drafts": ("updated_at", "created_at"),
}

CONTACT_FORM_MARKERS = {
    "contact form",
    "contact_form",
    "form only",
    "contact-form",
}

SHARED_CONTACT_DOMAINS = {
    "gmail.com",
    "googlemail.com",
    "hotmail.com",
    "icloud.com",
    "outlook.com",
    "yahoo.com",
}


def _is_contact_form_placeholder(value: str | None) -> bool:
    return normalize_email_literal(value) in CONTACT_FORM_MARKERS

SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS contacts (
        id INTEGER PRIMARY KEY,
        email TEXT UNIQUE,
        normalized_email TEXT,
        domain TEXT,
        contact_name TEXT,
        organization TEXT,
        category TEXT,
        subcategory TEXT,
        source TEXT,
        source_url TEXT,
        location TEXT,
        notes TEXT,
        priority_score INTEGER DEFAULT 0,
        priority_label TEXT,
        missing_email INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sent_messages (
        id INTEGER PRIMARY KEY,
        message_id TEXT UNIQUE,
        base_message_id TEXT,
        sent_at TEXT NOT NULL,
        subject TEXT,
        body_snippet TEXT,
        to_email TEXT NOT NULL,
        to_name TEXT,
        domain TEXT,
        organization_guess TEXT,
        mailbox_folder TEXT,
        raw_hash TEXT,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS outreach_status (
        id INTEGER PRIMARY KEY,
        contact_id INTEGER NOT NULL,
        last_contacted_at TEXT,
        times_contacted INTEGER NOT NULL DEFAULT 0,
        last_subject TEXT,
        status TEXT NOT NULL DEFAULT 'not_contacted',
        cooldown_until TEXT,
        duplicate_risk TEXT NOT NULL DEFAULT 'none',
        reply_outcome TEXT,
        followup_due_at TEXT,
        next_action TEXT,
        last_reviewed_at TEXT,
        updated_at TEXT NOT NULL,
        FOREIGN KEY(contact_id) REFERENCES contacts(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS campaigns (
        id INTEGER PRIMARY KEY,
        name TEXT UNIQUE NOT NULL,
        status TEXT NOT NULL DEFAULT 'active',
        description TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS drafts (
        id INTEGER PRIMARY KEY,
        contact_id INTEGER NOT NULL,
        thread_id INTEGER,
        campaign_id INTEGER,
        created_at TEXT NOT NULL,
        updated_at TEXT,
        campaign_type TEXT NOT NULL,
        touch_type TEXT NOT NULL DEFAULT 'first_touch',
        reply_target_message_id TEXT,
        subject TEXT NOT NULL,
        body TEXT NOT NULL,
        decision TEXT NOT NULL,
        reason TEXT,
        status TEXT NOT NULL DEFAULT 'queued',
        imap_draft_saved INTEGER NOT NULL DEFAULT 0,
        imap_draft_folder TEXT,
        FOREIGN KEY(contact_id) REFERENCES contacts(id),
        FOREIGN KEY(thread_id) REFERENCES outreach_threads(id),
        FOREIGN KEY(campaign_id) REFERENCES campaigns(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS outreach_threads (
        id INTEGER PRIMARY KEY,
        contact_id INTEGER NOT NULL,
        primary_email TEXT,
        primary_domain TEXT,
        source_contact_method TEXT NOT NULL DEFAULT 'email',
        thread_status TEXT NOT NULL DEFAULT 'new',
        success_state TEXT NOT NULL DEFAULT 'no_reply',
        first_touch_at TEXT,
        last_outbound_at TEXT,
        last_inbound_at TEXT,
        last_touch_type TEXT,
        next_followup_due_at TEXT,
        followup_count INTEGER NOT NULL DEFAULT 0,
        last_message_id TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY(contact_id) REFERENCES contacts(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS outreach_touches (
        id INTEGER PRIMARY KEY,
        thread_id INTEGER NOT NULL,
        contact_id INTEGER NOT NULL,
        touch_type TEXT NOT NULL,
        channel TEXT NOT NULL,
        subject TEXT,
        body_excerpt TEXT,
        outbound_message_id TEXT,
        in_reply_to_message_id TEXT,
        touch_status TEXT NOT NULL,
        occurred_at TEXT NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY(thread_id) REFERENCES outreach_threads(id),
        FOREIGN KEY(contact_id) REFERENCES contacts(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sync_state (
        id INTEGER PRIMARY KEY,
        sync_name TEXT UNIQUE NOT NULL,
        last_uid TEXT,
        last_run_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS suppression_list (
        id INTEGER PRIMARY KEY,
        email TEXT UNIQUE,
        domain TEXT,
        organization TEXT,
        reason TEXT,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS discovery_runs (
        id INTEGER PRIMARY KEY,
        keyword TEXT NOT NULL,
        started_at TEXT NOT NULL,
        completed_at TEXT,
        status TEXT NOT NULL,
        result_count INTEGER NOT NULL DEFAULT 0,
        notes TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS discovery_candidates (
        id INTEGER PRIMARY KEY,
        run_id INTEGER NOT NULL,
        candidate_key TEXT UNIQUE,
        keyword TEXT NOT NULL,
        source_type TEXT,
        source_name TEXT,
        organization TEXT,
        contact_name TEXT,
        email TEXT,
        domain TEXT,
        category TEXT,
        subcategory TEXT,
        source_url TEXT,
        website_url TEXT,
        website_label TEXT,
        evidence_snippet TEXT,
        confidence_score INTEGER NOT NULL DEFAULT 0,
        auto_outcome TEXT NOT NULL DEFAULT 'review_candidate',
        decision TEXT NOT NULL DEFAULT 'pending',
        decision_reason TEXT,
        state TEXT NOT NULL DEFAULT 'pending',
        review_notes TEXT,
        last_seen_at TEXT,
        promoted_contact_id INTEGER,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY(run_id) REFERENCES discovery_runs(id),
        FOREIGN KEY(promoted_contact_id) REFERENCES contacts(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS discovery_org_candidates (
        id INTEGER PRIMARY KEY,
        run_id INTEGER NOT NULL,
        org_key TEXT UNIQUE,
        keyword TEXT NOT NULL,
        source_type TEXT,
        source_name TEXT,
        organization TEXT,
        domain TEXT,
        subcategory TEXT,
        source_url TEXT,
        website_url TEXT,
        website_label TEXT,
        evidence_snippet TEXT,
        contact_method_hint TEXT,
        novelty_status TEXT NOT NULL DEFAULT 'novel',
        novelty_score INTEGER NOT NULL DEFAULT 0,
        novelty_reason TEXT,
        state TEXT NOT NULL DEFAULT 'active',
        first_seen_at TEXT,
        last_seen_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY(run_id) REFERENCES discovery_runs(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS review_results (
        id INTEGER PRIMARY KEY,
        contact_id INTEGER NOT NULL,
        decision TEXT NOT NULL,
        reason TEXT NOT NULL,
        matched_email TEXT,
        matched_domain TEXT,
        matched_organization TEXT,
        created_at TEXT NOT NULL,
        FOREIGN KEY(contact_id) REFERENCES contacts(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS inbox_messages (
        id INTEGER PRIMARY KEY,
        message_id TEXT UNIQUE,
        received_at TEXT NOT NULL,
        subject TEXT,
        body_snippet TEXT,
        from_email TEXT,
        from_name TEXT,
        domain TEXT,
        in_reply_to TEXT,
        references_header TEXT,
        mailbox_folder TEXT,
        raw_hash TEXT,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS response_matches (
        id INTEGER PRIMARY KEY,
        contact_id INTEGER NOT NULL,
        canonical_contact_id INTEGER,
        thread_id INTEGER,
        inbox_message_id INTEGER NOT NULL,
        matched_by TEXT NOT NULL,
        match_confidence TEXT,
        match_reason TEXT,
        outcome TEXT,
        notes TEXT,
        created_at TEXT NOT NULL,
        UNIQUE(contact_id, inbox_message_id),
        FOREIGN KEY(contact_id) REFERENCES contacts(id),
        FOREIGN KEY(canonical_contact_id) REFERENCES contacts(id),
        FOREIGN KEY(thread_id) REFERENCES outreach_threads(id),
        FOREIGN KEY(inbox_message_id) REFERENCES inbox_messages(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS inbound_reply_reviews (
        id INTEGER PRIMARY KEY,
        inbox_message_id INTEGER NOT NULL UNIQUE,
        candidate_contact_id INTEGER,
        candidate_thread_id INTEGER,
        canonical_contact_id INTEGER,
        match_confidence TEXT NOT NULL DEFAULT 'low',
        match_reason TEXT,
        matched_by TEXT,
        review_state TEXT NOT NULL DEFAULT 'pending',
        review_notes TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY(inbox_message_id) REFERENCES inbox_messages(id),
        FOREIGN KEY(candidate_contact_id) REFERENCES contacts(id),
        FOREIGN KEY(candidate_thread_id) REFERENCES outreach_threads(id),
        FOREIGN KEY(canonical_contact_id) REFERENCES contacts(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS manual_outreach (
        id INTEGER PRIMARY KEY,
        contact_id INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        channel TEXT NOT NULL,
        subject TEXT,
        body TEXT,
        contact_url TEXT,
        notes TEXT,
        status TEXT NOT NULL DEFAULT 'submitted',
        FOREIGN KEY(contact_id) REFERENCES contacts(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS decision_overrides (
        id INTEGER PRIMARY KEY,
        contact_id INTEGER UNIQUE NOT NULL,
        decision TEXT NOT NULL,
        reason TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY(contact_id) REFERENCES contacts(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS contact_events (
        id INTEGER PRIMARY KEY,
        contact_id INTEGER NOT NULL,
        event_type TEXT NOT NULL,
        occurred_at TEXT NOT NULL,
        payload_json TEXT,
        created_at TEXT NOT NULL,
        FOREIGN KEY(contact_id) REFERENCES contacts(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS operations (
        id INTEGER PRIMARY KEY,
        operation_type TEXT NOT NULL,
        payload_json TEXT,
        status TEXT NOT NULL,
        started_at TEXT NOT NULL,
        heartbeat_at TEXT,
        timeout_seconds INTEGER,
        completed_at TEXT,
        summary_json TEXT,
        error_code TEXT,
        error_message TEXT,
        recovery_reason TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_calls (
        id INTEGER PRIMARY KEY,
        task_type TEXT NOT NULL,
        model TEXT,
        prompt_version TEXT,
        contact_id INTEGER,
        thread_id INTEGER,
        draft_id INTEGER,
        latency_ms INTEGER,
        status TEXT NOT NULL,
        retry_state TEXT,
        used_cache INTEGER NOT NULL DEFAULT 0,
        deterministic_fallback INTEGER NOT NULL DEFAULT 0,
        error_message TEXT,
        created_at TEXT NOT NULL,
        FOREIGN KEY(contact_id) REFERENCES contacts(id),
        FOREIGN KEY(thread_id) REFERENCES outreach_threads(id),
        FOREIGN KEY(draft_id) REFERENCES drafts(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS deal_tracker (
        id INTEGER PRIMARY KEY,
        contact_id INTEGER UNIQUE NOT NULL,
        stage TEXT NOT NULL DEFAULT 'new',
        next_action TEXT,
        notes TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY(contact_id) REFERENCES contacts(id)
    )
    """,
]

MIGRATION_COLUMNS = {
    "outreach_status": {
        "reply_outcome": "TEXT",
        "followup_due_at": "TEXT",
        "next_action": "TEXT",
        "last_reviewed_at": "TEXT",
    },
    "drafts": {
        "campaign_id": "INTEGER",
        "updated_at": "TEXT",
        "thread_id": "INTEGER",
        "touch_type": "TEXT NOT NULL DEFAULT 'first_touch'",
        "reply_target_message_id": "TEXT",
        "prompt_version": "TEXT",
        "generation_cache_key": "TEXT",
        "lint_json": "TEXT",
    },
    "sent_messages": {
        "base_message_id": "TEXT",
    },
    "response_matches": {
        "canonical_contact_id": "INTEGER",
        "thread_id": "INTEGER",
        "match_confidence": "TEXT",
        "match_reason": "TEXT",
        "outcome": "TEXT",
        "notes": "TEXT",
    },
    "discovery_candidates": {
        "candidate_key": "TEXT",
        "source_type": "TEXT",
        "source_name": "TEXT",
        "website_url": "TEXT",
        "website_label": "TEXT",
        "state": "TEXT NOT NULL DEFAULT 'pending'",
        "review_notes": "TEXT",
        "last_seen_at": "TEXT",
    },
    "operations": {
        "payload_json": "TEXT",
        "heartbeat_at": "TEXT",
        "timeout_seconds": "INTEGER",
        "recovery_reason": "TEXT",
    },
}

INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_contacts_normalized_email ON contacts(normalized_email)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_contacts_normalized_email_unique ON contacts(normalized_email) WHERE normalized_email IS NOT NULL AND normalized_email != ''",
    "CREATE INDEX IF NOT EXISTS idx_contacts_domain ON contacts(domain)",
    "CREATE INDEX IF NOT EXISTS idx_contacts_organization ON contacts(organization)",
    "CREATE INDEX IF NOT EXISTS idx_sent_messages_to_email ON sent_messages(to_email)",
    "CREATE INDEX IF NOT EXISTS idx_sent_messages_base_message_id ON sent_messages(base_message_id)",
    "CREATE INDEX IF NOT EXISTS idx_sent_messages_domain ON sent_messages(domain)",
    "CREATE INDEX IF NOT EXISTS idx_inbox_messages_from_email ON inbox_messages(from_email)",
    "CREATE INDEX IF NOT EXISTS idx_inbox_messages_domain ON inbox_messages(domain)",
    "CREATE INDEX IF NOT EXISTS idx_response_matches_contact_id ON response_matches(contact_id)",
    "CREATE INDEX IF NOT EXISTS idx_response_matches_canonical_contact_id ON response_matches(canonical_contact_id)",
    "CREATE INDEX IF NOT EXISTS idx_response_matches_thread_id ON response_matches(thread_id)",
    "CREATE INDEX IF NOT EXISTS idx_manual_outreach_contact_id ON manual_outreach(contact_id)",
    "CREATE INDEX IF NOT EXISTS idx_outreach_status_contact_id ON outreach_status(contact_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_outreach_status_contact_unique ON outreach_status(contact_id)",
    "CREATE INDEX IF NOT EXISTS idx_suppression_domain ON suppression_list(domain)",
    "CREATE INDEX IF NOT EXISTS idx_discovery_candidates_run_id ON discovery_candidates(run_id)",
    "CREATE INDEX IF NOT EXISTS idx_discovery_candidates_decision ON discovery_candidates(decision)",
    "CREATE INDEX IF NOT EXISTS idx_discovery_candidates_state ON discovery_candidates(state)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_discovery_candidates_candidate_key ON discovery_candidates(candidate_key)",
    "CREATE INDEX IF NOT EXISTS idx_discovery_org_candidates_run_id ON discovery_org_candidates(run_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_discovery_org_candidates_org_key ON discovery_org_candidates(org_key)",
    "CREATE INDEX IF NOT EXISTS idx_discovery_org_candidates_state ON discovery_org_candidates(state)",
    "CREATE INDEX IF NOT EXISTS idx_discovery_org_candidates_novelty_status ON discovery_org_candidates(novelty_status)",
    "CREATE INDEX IF NOT EXISTS idx_drafts_status ON drafts(status)",
    "CREATE INDEX IF NOT EXISTS idx_drafts_thread_id ON drafts(thread_id)",
    "CREATE INDEX IF NOT EXISTS idx_contact_events_contact_id ON contact_events(contact_id)",
    "CREATE INDEX IF NOT EXISTS idx_operations_status ON operations(status)",
    "CREATE INDEX IF NOT EXISTS idx_operations_started_at ON operations(started_at)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_outreach_threads_contact_unique ON outreach_threads(contact_id)",
    "CREATE INDEX IF NOT EXISTS idx_outreach_threads_status ON outreach_threads(thread_status)",
    "CREATE INDEX IF NOT EXISTS idx_outreach_touches_thread_id ON outreach_touches(thread_id)",
    "CREATE INDEX IF NOT EXISTS idx_inbound_reply_reviews_review_state ON inbound_reply_reviews(review_state)",
    "CREATE INDEX IF NOT EXISTS idx_inbound_reply_reviews_candidate_thread_id ON inbound_reply_reviews(candidate_thread_id)",
    "CREATE INDEX IF NOT EXISTS idx_ai_calls_task_type ON ai_calls(task_type)",
    "CREATE INDEX IF NOT EXISTS idx_ai_calls_created_at ON ai_calls(created_at)",
]


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {row[1] for row in rows}


def _ensure_column(conn: sqlite3.Connection, table_name: str, column_name: str, column_type: str) -> None:
    if column_name in _table_columns(conn, table_name):
        return
    conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}")


def ensure_default_campaign(conn: sqlite3.Connection, name: str = "General Outreach") -> int:
    row = conn.execute("SELECT id FROM campaigns WHERE name = ? LIMIT 1", (name,)).fetchone()
    if row:
        return int(row["id"])
    now = utc_now_iso()
    cursor = conn.execute(
        "INSERT INTO campaigns (name, status, description, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        (name, "active", "Default campaign for local outreach operations", now, now),
    )
    conn.commit()
    return int(cursor.lastrowid)


def init_db(conn: sqlite3.Connection) -> None:
    for statement in SCHEMA:
        conn.execute(statement)
    for table_name, columns in MIGRATION_COLUMNS.items():
        for column_name, column_type in columns.items():
            _ensure_column(conn, table_name, column_name, column_type)
    for statement in INDEXES:
        conn.execute(statement)
    ensure_default_campaign(conn)
    conn.commit()


def _table_change_stamp(conn: sqlite3.Connection, table_name: str, timestamp_columns: tuple[str, ...]) -> str:
    expr = ", ".join(timestamp_columns + ("''",))
    row = conn.execute(
        f"SELECT COUNT(*) AS row_count, MAX(COALESCE({expr})) AS last_seen FROM {table_name}"
    ).fetchone()
    return f"{table_name}:{int(row['row_count'] or 0)}:{row['last_seen'] or ''}"


def outreach_threads_fingerprint(conn: sqlite3.Connection) -> str:
    return "|".join(
        _table_change_stamp(conn, table_name, timestamp_columns)
        for table_name, timestamp_columns in THREAD_SYNC_TABLES.items()
    )


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def _parse_iso_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def log_contact_event(
    conn: sqlite3.Connection,
    contact_id: int,
    event_type: str,
    payload: dict[str, Any] | None = None,
    occurred_at: str | None = None,
    commit: bool = False,
) -> None:
    now = utc_now_iso()
    conn.execute(
        """
        INSERT INTO contact_events (contact_id, event_type, occurred_at, payload_json, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            contact_id,
            event_type,
            occurred_at or now,
            json.dumps(payload or {}, ensure_ascii=False),
            now,
        ),
    )
    if commit:
        conn.commit()


def create_operation(
    conn: sqlite3.Connection,
    operation_type: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout_seconds: int | None = None,
) -> int:
    now = utc_now_iso()
    cursor = conn.execute(
        """
        INSERT INTO operations (
            operation_type, payload_json, status, started_at, heartbeat_at, timeout_seconds,
            completed_at, summary_json, error_code, error_message, recovery_reason
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            operation_type,
            json.dumps(payload or {}, ensure_ascii=False),
            "running",
            now,
            now,
            timeout_seconds,
            None,
            None,
            None,
            None,
            None,
        ),
    )
    conn.commit()
    return int(cursor.lastrowid)


def touch_operation(conn: sqlite3.Connection, operation_id: int) -> None:
    conn.execute(
        "UPDATE operations SET heartbeat_at = ? WHERE id = ? AND status = 'running'",
        (utc_now_iso(), operation_id),
    )
    conn.commit()


def update_operation_progress(
    conn: sqlite3.Connection,
    operation_id: int,
    summary: dict[str, Any],
    *,
    status: str = "running",
    error_code: str | None = None,
    error_message: str | None = None,
) -> None:
    conn.execute(
        """
        UPDATE operations
        SET status = ?,
            heartbeat_at = ?,
            summary_json = ?,
            error_code = ?,
            error_message = ?
        WHERE id = ?
        """,
        (
            status,
            utc_now_iso(),
            json.dumps(summary, ensure_ascii=False),
            error_code,
            error_message,
            operation_id,
        ),
    )
    conn.commit()


def complete_operation(
    conn: sqlite3.Connection,
    operation_id: int,
    summary: dict[str, Any],
    status: str = "completed",
    error_code: str | None = None,
    error_message: str | None = None,
) -> None:
    conn.execute(
        """
        UPDATE operations
        SET status = ?, heartbeat_at = ?, completed_at = ?, summary_json = ?, error_code = ?, error_message = ?
        WHERE id = ?
        """,
        (
            status,
            utc_now_iso(),
            utc_now_iso(),
            json.dumps(summary, ensure_ascii=False),
            error_code,
            error_message,
            operation_id,
        ),
    )
    conn.commit()


def fetch_operation(conn: sqlite3.Connection, operation_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM operations WHERE id = ?", (operation_id,)).fetchone()
    if row is None:
        raise KeyError(f"Missing operation_id={operation_id}")
    payload = dict(row)
    payload["summary"] = json.loads(payload["summary_json"]) if payload.get("summary_json") else {}
    payload["payload"] = json.loads(payload["payload_json"]) if payload.get("payload_json") else {}
    return payload


def recover_stale_operations(conn: sqlite3.Connection, *, now: datetime | None = None) -> int:
    current = now or datetime.now(UTC)
    rows = conn.execute(
        """
        SELECT id, operation_type, started_at, heartbeat_at, timeout_seconds
        FROM operations
        WHERE status = 'running'
        """
    ).fetchall()
    recovered = 0
    for row in rows:
        timeout_seconds = int(row["timeout_seconds"] or 900)
        heartbeat = _parse_iso_datetime(row["heartbeat_at"]) or _parse_iso_datetime(row["started_at"])
        if heartbeat is None:
            continue
        if (current - heartbeat).total_seconds() < timeout_seconds:
            continue
        recovery_reason = f"Recovered stale running operation after {timeout_seconds}s without heartbeat."
        conn.execute(
            """
            UPDATE operations
            SET status = 'failed',
                completed_at = ?,
                error_code = COALESCE(error_code, 'stale_operation'),
                error_message = COALESCE(error_message, ?),
                recovery_reason = ?,
                heartbeat_at = ?
            WHERE id = ?
            """,
            (
                current.replace(microsecond=0).isoformat(),
                recovery_reason,
                recovery_reason,
                current.replace(microsecond=0).isoformat(),
                int(row["id"]),
            ),
        )
        recovered += 1
    if recovered:
        conn.commit()
    return recovered


def log_ai_call(
    conn: sqlite3.Connection,
    *,
    task_type: str,
    status: str,
    model: str = "",
    prompt_version: str = "",
    contact_id: int | None = None,
    thread_id: int | None = None,
    draft_id: int | None = None,
    latency_ms: int | None = None,
    retry_state: str = "",
    used_cache: bool = False,
    deterministic_fallback: bool = False,
    error_message: str = "",
) -> int:
    cursor = conn.execute(
        """
        INSERT INTO ai_calls (
            task_type, model, prompt_version, contact_id, thread_id, draft_id, latency_ms,
            status, retry_state, used_cache, deterministic_fallback, error_message, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            task_type,
            model.strip() or None,
            prompt_version.strip() or None,
            contact_id,
            thread_id,
            draft_id,
            latency_ms,
            status,
            retry_state.strip() or None,
            int(bool(used_cache)),
            int(bool(deterministic_fallback)),
            error_message.strip() or None,
            utc_now_iso(),
        ),
    )
    conn.commit()
    return int(cursor.lastrowid)


def fetch_deal_tracker(conn: sqlite3.Connection, contact_id: int) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT contact_id, stage, next_action, notes, created_at, updated_at
        FROM deal_tracker
        WHERE contact_id = ?
        """,
        (contact_id,),
    ).fetchone()
    if row is None:
        return {
            "contact_id": contact_id,
            "stage": "new",
            "next_action": "",
            "notes": "",
            "created_at": "",
            "updated_at": "",
        }
    return row_to_dict(row)


def _organizations_match(left: str | None, right: str | None) -> bool:
    left_key = normalize_organization(left)
    right_key = normalize_organization(right)
    if not left_key or not right_key:
        return False
    if not (organization_is_specific(left_key) and organization_is_specific(right_key)):
        return False
    return left_key == right_key


def suppression_reason(conn: sqlite3.Connection, *, email: str = "", domain: str = "", organization: str = "") -> str:
    normalized_email = normalize_email_literal(email)
    normalized_domain = (domain or "").strip().lower()
    organization_key = normalize_organization(organization)
    if normalized_email and conn.execute(
        "SELECT 1 FROM suppression_list WHERE LOWER(COALESCE(email, '')) = ? LIMIT 1",
        (normalized_email,),
    ).fetchone():
        return "suppressed email"
    if normalized_domain and conn.execute(
        "SELECT 1 FROM suppression_list WHERE LOWER(COALESCE(domain, '')) = ? LIMIT 1",
        (normalized_domain,),
    ).fetchone():
        return "suppressed domain"
    if organization_key and organization_is_specific(organization_key):
        rows = conn.execute(
            "SELECT organization FROM suppression_list WHERE COALESCE(organization, '') != ''"
        ).fetchall()
        for row in rows:
            if _organizations_match(row["organization"], organization_key):
                return "suppressed organization"
    return ""


def _domain_is_shared_for_identity(conn: sqlite3.Connection, domain: str) -> bool:
    normalized = (domain or "").strip().lower()
    if not normalized:
        return True
    if normalized in SHARED_CONTACT_DOMAINS:
        return True
    rows = conn.execute(
        """
        SELECT organization
        FROM contacts
        WHERE LOWER(COALESCE(domain, '')) = ?
          AND COALESCE(organization, '') != ''
        """,
        (normalized,),
    ).fetchall()
    org_keys = {
        normalize_organization(row["organization"])
        for row in rows
        if organization_is_specific(row["organization"])
    }
    return len(org_keys) > 1


def outreach_conflict_status(
    conn: sqlite3.Connection,
    *,
    email: str = "",
    domain: str = "",
    organization: str = "",
    source_url: str = "",
) -> dict[str, Any]:
    normalized_email = normalize_email_literal(email)
    source_url_value = (source_url or "").strip()
    organization_key = normalize_organization(organization)
    source_domain = extract_domain_from_url(source_url_value)
    normalized_domain = (domain or extract_domain(normalized_email) or source_domain).strip().lower()
    shared_domain = _domain_is_shared_for_identity(conn, normalized_domain)
    suppression = suppression_reason(
        conn,
        email=normalized_email,
        domain=normalized_domain,
        organization=organization_key,
    )
    result: dict[str, Any] = {
        "blocked": False,
        "reason": "",
        "already_contacted": False,
        "shared_domain": shared_domain,
        "matched_contact_id": None,
        "matched_thread_status": "",
    }
    if suppression:
        return {
            **result,
            "blocked": True,
            "reason": suppression,
        }

    rows = conn.execute(
        """
        SELECT
            c.id,
            c.email,
            c.normalized_email,
            c.domain,
            c.organization,
            c.source_url,
            os.last_contacted_at,
            os.times_contacted,
            os.cooldown_until,
            os.reply_outcome,
            do.decision AS override_decision,
            ot.thread_status,
            ot.first_touch_at,
            ot.last_outbound_at,
            ot.last_inbound_at
        FROM contacts c
        LEFT JOIN outreach_status os ON os.contact_id = c.id
        LEFT JOIN decision_overrides do ON do.contact_id = c.id
        LEFT JOIN outreach_threads ot ON ot.contact_id = c.id
        """
    ).fetchall()
    now = datetime.now(UTC)
    for row in rows:
        row_email = normalize_email_literal(row["email"])
        row_domain = (row["domain"] or "").strip().lower()
        row_source_url = (row["source_url"] or "").strip()
        email_match = bool(normalized_email and normalized_email in {row_email, normalize_email_literal(row["normalized_email"])})
        source_match = bool(source_url_value and row_source_url and source_url_value == row_source_url)
        org_match = bool(
            organization_key
            and organization_is_specific(organization_key)
            and _organizations_match(row["organization"], organization_key)
        )
        domain_match = bool(
            normalized_domain
            and not shared_domain
            and normalized_domain == row_domain
            and (org_match or not organization_key or not organization_is_specific(row["organization"]))
        )
        if not (email_match or source_match or org_match or domain_match):
            continue

        thread_status = str(row["thread_status"] or "").strip().lower()
        reply_outcome = str(row["reply_outcome"] or "").strip().lower()
        override_decision = str(row["override_decision"] or "").strip().upper()
        label = "contact" if email_match else "organization"
        already_contacted = bool(
            (row["times_contacted"] or 0)
            or row["last_contacted_at"]
            or row["first_touch_at"]
            or row["last_outbound_at"]
        )
        if already_contacted:
            result["already_contacted"] = True
        if email_match and conn.execute(
            "SELECT 1 FROM contact_events WHERE contact_id = ? AND event_type = 'bounced' LIMIT 1",
            (int(row["id"]),),
        ).fetchone():
            return {
                **result,
                "blocked": True,
                "reason": "contact already bounced",
                "matched_contact_id": int(row["id"]),
                "matched_thread_status": thread_status,
                "already_contacted": True,
            }
        if reply_outcome in {"declined", "closed"} or thread_status == "suppressed":
            return {
                **result,
                "blocked": True,
                "reason": f"{label} already declined or opted out",
                "matched_contact_id": int(row["id"]),
                "matched_thread_status": thread_status,
                "already_contacted": True,
            }
        if reply_outcome in {"positive", "neutral", "needs_followup", "replied", "responded"} or thread_status == "replied" or row["last_inbound_at"]:
            return {
                **result,
                "blocked": True,
                "reason": f"{label} already replied",
                "matched_contact_id": int(row["id"]),
                "matched_thread_status": thread_status,
                "already_contacted": True,
            }
        cooldown_until = _parse_iso_datetime(row["cooldown_until"])
        if cooldown_until and cooldown_until > now:
            return {
                **result,
                "blocked": True,
                "reason": f"{label} recently contacted",
                "matched_contact_id": int(row["id"]),
                "matched_thread_status": thread_status,
                "already_contacted": True,
            }
        if override_decision in {"REVIEW", "HOLD"} and already_contacted:
            return {
                **result,
                "blocked": True,
                "reason": f"{label} is blocked for review",
                "matched_contact_id": int(row["id"]),
                "matched_thread_status": thread_status,
                "already_contacted": True,
            }
        if already_contacted:
            return {
                **result,
                "blocked": True,
                "reason": f"{label} already contacted",
                "matched_contact_id": int(row["id"]),
                "matched_thread_status": thread_status,
                "already_contacted": True,
            }
    if normalized_email and conn.execute(
        "SELECT 1 FROM sent_messages WHERE LOWER(COALESCE(to_email, '')) = ? LIMIT 1",
        (normalized_email,),
    ).fetchone():
        return {
            **result,
            "blocked": True,
            "reason": "contact already contacted",
            "already_contacted": True,
        }
    if normalized_domain and not shared_domain and conn.execute(
        "SELECT 1 FROM sent_messages WHERE LOWER(COALESCE(domain, '')) = ? LIMIT 1",
        (normalized_domain,),
    ).fetchone():
        return {
            **result,
            "blocked": True,
            "reason": "organization already contacted",
            "already_contacted": True,
        }
    return result


def _find_existing_contact(conn: sqlite3.Connection, contact: dict[str, Any]) -> dict[str, Any] | None:
    email = normalize_email_literal(contact.get("email"))
    normalized_email = contact.get("normalized_email") or normalize_email(email, set())
    organization_key = normalize_organization(contact.get("organization"))
    if normalized_email:
        row = conn.execute(
            "SELECT * FROM contacts WHERE normalized_email = ? OR email = ? LIMIT 1",
            (normalized_email, email),
        ).fetchone()
        if row:
            return row_to_dict(row)

    source_url = (contact.get("source_url") or "").strip()
    if source_url:
        row = conn.execute("SELECT * FROM contacts WHERE source_url = ? LIMIT 1", (source_url,)).fetchone()
        if row:
            return row_to_dict(row)

    domain = (contact.get("domain") or extract_domain(email)).lower()
    if domain and organization_key:
        for row in conn.execute("SELECT * FROM contacts WHERE domain = ?", (domain,)).fetchall():
            candidate = row_to_dict(row)
            if _organizations_match(candidate.get("organization"), organization_key):
                return candidate

    source_domain = extract_domain_from_url(source_url)
    if source_domain and organization_key and organization_is_specific(organization_key):
        for row in conn.execute("SELECT * FROM contacts WHERE COALESCE(source_url, '') != ''").fetchall():
            candidate = row_to_dict(row)
            if not _organizations_match(candidate.get("organization"), organization_key):
                continue
            if extract_domain_from_url(candidate.get("source_url")) == source_domain:
                return candidate
    return None


def upsert_contact(conn: sqlite3.Connection, contact: dict[str, Any], plus_domains: set[str]) -> tuple[int, bool]:
    now = utc_now_iso()
    email = normalize_email_literal(contact.get("email"))
    normalized_email = normalize_email(email, plus_domains)
    domain = (contact.get("domain") or extract_domain(email)).lower()
    missing_email = int(contact.get("missing_email") or (0 if email else 1))
    payload = {
        "email": email or None,
        "normalized_email": normalized_email or None,
        "domain": domain or None,
        "contact_name": (contact.get("contact_name") or "").strip(),
        "organization": (contact.get("organization") or "").strip(),
        "category": (contact.get("category") or "").strip(),
        "subcategory": (contact.get("subcategory") or "").strip(),
        "source": (contact.get("source") or "").strip(),
        "source_url": (contact.get("source_url") or "").strip(),
        "location": (contact.get("location") or "").strip(),
        "notes": (contact.get("notes") or "").strip(),
        "priority_score": int(contact.get("priority_score") or 0),
        "priority_label": (contact.get("priority_label") or "").strip(),
        "missing_email": missing_email,
    }
    existing = _find_existing_contact(conn, payload)
    if existing:
        merged = existing.copy()
        for key, value in payload.items():
            if key == "missing_email":
                continue
            if value not in ("", None, 0):
                merged[key] = value
        merged["missing_email"] = int(not bool(merged.get("email")))
        conn.execute(
            """
            UPDATE contacts
            SET email = ?, normalized_email = ?, domain = ?, contact_name = ?, organization = ?,
                category = ?, subcategory = ?, source = ?, source_url = ?, location = ?, notes = ?,
                priority_score = ?, priority_label = ?, missing_email = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                merged.get("email"),
                merged.get("normalized_email"),
                merged.get("domain"),
                merged.get("contact_name"),
                merged.get("organization"),
                merged.get("category"),
                merged.get("subcategory"),
                merged.get("source"),
                merged.get("source_url"),
                merged.get("location"),
                merged.get("notes"),
                int(merged.get("priority_score") or 0),
                merged.get("priority_label"),
                int(merged.get("missing_email") or 0),
                now,
                existing["id"],
            ),
        )
        return existing["id"], False

    cursor = conn.execute(
        """
        INSERT INTO contacts (
            email, normalized_email, domain, contact_name, organization, category, subcategory,
            source, source_url, location, notes, priority_score, priority_label, missing_email,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            payload["email"],
            payload["normalized_email"],
            payload["domain"],
            payload["contact_name"],
            payload["organization"],
            payload["category"],
            payload["subcategory"],
            payload["source"],
            payload["source_url"],
            payload["location"],
            payload["notes"],
            payload["priority_score"],
            payload["priority_label"],
            payload["missing_email"],
            now,
            now,
        ),
    )
    return int(cursor.lastrowid), True


def fetch_contact(conn: sqlite3.Connection, contact_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM contacts WHERE id = ?", (contact_id,)).fetchone()
    if row is None:
        raise KeyError(f"Missing contact_id={contact_id}")
    return row_to_dict(row)


def fetch_draft(conn: sqlite3.Connection, draft_id: int) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT d.*, c.email, c.contact_name, c.organization, c.source_url, c.missing_email, ot.source_contact_method
        FROM drafts d
        JOIN contacts c ON c.id = d.contact_id
        LEFT JOIN outreach_threads ot ON ot.id = d.thread_id
        WHERE d.id = ?
        """,
        (draft_id,),
    ).fetchone()
    if row is None:
        raise KeyError(f"Missing draft_id={draft_id}")
    payload = row_to_dict(row)
    try:
        payload["lint"] = json.loads(payload.get("lint_json") or "[]")
    except json.JSONDecodeError:
        payload["lint"] = []
    return payload


def fetch_thread(conn: sqlite3.Connection, thread_id: int) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT
            ot.*,
            c.contact_name,
            c.organization,
            c.category,
            c.subcategory,
            c.priority_score,
            c.priority_label,
            c.source_url,
            c.notes,
            c.location,
            c.missing_email
        FROM outreach_threads ot
        JOIN contacts c ON c.id = ot.contact_id
        WHERE ot.id = ?
        """,
        (thread_id,),
    ).fetchone()
    if row is None:
        raise KeyError(f"Missing thread_id={thread_id}")
    return row_to_dict(row)


def contact_bounce_status(conn: sqlite3.Connection, contact_id: int) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT event_type, occurred_at, payload_json
        FROM contact_events
        WHERE contact_id = ?
          AND event_type IN ('bounced', 'bounce_recovered')
        ORDER BY occurred_at DESC, id DESC
        LIMIT 1
        """,
        (contact_id,),
    ).fetchone()
    if row is None:
        return {
            "is_bounced": False,
            "bounce_reason": "",
            "bounce_event_at": "",
            "bounced_email": "",
            "recovery_email": "",
            "recovery_event_at": "",
        }
    payload = json.loads(row["payload_json"]) if row["payload_json"] else {}
    if row["event_type"] == "bounce_recovered":
        return {
            "is_bounced": False,
            "bounce_reason": "",
            "bounce_event_at": "",
            "bounced_email": payload.get("old_email", "") or "",
            "recovery_email": payload.get("new_email", "") or "",
            "recovery_event_at": row["occurred_at"] or "",
        }
    return {
        "is_bounced": True,
        "bounce_reason": payload.get("reason", "") or payload.get("summary", "") or "",
        "bounce_event_at": row["occurred_at"] or "",
        "bounced_email": payload.get("email", "") or "",
        "recovery_email": "",
        "recovery_event_at": "",
    }


def contact_alternate_email_candidates(conn: sqlite3.Connection, contact_id: int) -> list[dict[str, Any]]:
    contact = fetch_contact(conn, contact_id)
    organization_key = normalize_organization(contact.get("organization"))
    domain = (contact.get("domain") or "").strip().lower()
    current_email = (contact.get("email") or "").strip().lower()
    alternates: dict[str, dict[str, Any]] = {}

    def _candidate_score(item: dict[str, Any]) -> tuple[int, float, str]:
        match_rank = 2 if item.get("match_type") == "same_org" else 1
        try:
            confidence = float(item.get("confidence_score") or 0)
        except (TypeError, ValueError):
            confidence = 0.0
        return (match_rank, confidence, str(item.get("email") or ""))

    def _upsert(item: dict[str, Any]) -> None:
        email = (item.get("email") or "").strip().lower()
        if not email or email == current_email:
            return
        existing = alternates.get(email)
        if existing is None or _candidate_score(item) > _candidate_score(existing):
            alternates[email] = item

    for row in conn.execute(
        """
        SELECT
            organization,
            email,
            contact_name,
            source_url,
            website_url,
            source_type,
            confidence_score,
            state,
            domain
        FROM discovery_candidates
        WHERE COALESCE(email, '') != ''
        ORDER BY COALESCE(confidence_score, 0) DESC, id DESC
        """
    ).fetchall():
        item = dict(row)
        email = (item.get("email") or "").strip().lower()
        if not email or email == current_email:
            continue
        same_org = bool(organization_key) and normalize_organization(item.get("organization")) == organization_key
        candidate_domain = (item.get("domain") or extract_domain(email) or "").strip().lower()
        same_domain = bool(domain) and candidate_domain == domain
        if not same_org and not same_domain:
            continue
        _upsert(
            {
                **item,
                "email": email,
                "match_type": "same_org" if same_org else "same_domain",
                "source_type": item.get("source_type") or "discovery_candidate",
                "confidence_score": item.get("confidence_score") or (80 if same_org else 65),
                "state": item.get("state") or "pending",
            }
        )

    for row in conn.execute(
        """
        SELECT
            organization,
            email,
            contact_name,
            source_url,
            domain,
            source
        FROM contacts
        WHERE id != ?
          AND COALESCE(email, '') != ''
        ORDER BY id DESC
        """,
        (contact_id,),
    ).fetchall():
        item = dict(row)
        email = (item.get("email") or "").strip().lower()
        if not email or email == current_email:
            continue
        same_org = bool(organization_key) and normalize_organization(item.get("organization")) == organization_key
        candidate_domain = (item.get("domain") or extract_domain(email) or "").strip().lower()
        same_domain = bool(domain) and candidate_domain == domain
        if not same_org and not same_domain:
            continue
        _upsert(
            {
                "organization": item.get("organization") or "",
                "email": email,
                "contact_name": item.get("contact_name") or "",
                "source_url": item.get("source_url") or "",
                "website_url": "",
                "source_type": item.get("source") or "contact",
                "confidence_score": 95 if same_org else 70,
                "state": "contact",
                "domain": candidate_domain,
                "match_type": "same_org" if same_org else "same_domain",
            }
        )

    return sorted(
        alternates.values(),
        key=lambda item: (
            0 if item.get("match_type") == "same_org" else 1,
            -(float(item.get("confidence_score") or 0)),
            str(item.get("email") or ""),
        ),
    )


def has_same_domain_reply(
    conn: sqlite3.Connection,
    contact_id: int,
    excluded_domains: set[str] | None = None,
) -> bool:
    contact = fetch_contact(conn, contact_id)
    domain = (contact.get("domain") or extract_domain(contact.get("email") or "")).strip().lower()
    if not domain:
        return False
    if domain in {item.strip().lower() for item in (excluded_domains or set()) if item}:
        return False
    row = conn.execute(
        """
        SELECT 1
        FROM outreach_threads ot
        JOIN contacts c ON c.id = ot.contact_id
        WHERE c.id != ?
          AND LOWER(COALESCE(c.domain, '')) = ?
          AND (ot.last_inbound_at IS NOT NULL OR ot.thread_status = 'replied')
        LIMIT 1
        """,
        (contact_id, domain),
    ).fetchone()
    if row is not None:
        return True
    row = conn.execute(
        """
        SELECT 1
        FROM response_matches rm
        JOIN inbox_messages im ON im.id = rm.inbox_message_id
        WHERE LOWER(substr(COALESCE(im.from_email, ''), instr(COALESCE(im.from_email, ''), '@') + 1)) = ?
        LIMIT 1
        """,
        (domain,),
    ).fetchone()
    if row is not None:
        return True
    row = conn.execute(
        """
        SELECT 1
        FROM inbound_reply_reviews ir
        JOIN inbox_messages im ON im.id = ir.inbox_message_id
        WHERE ir.review_state = 'pending'
          AND LOWER(substr(COALESCE(im.from_email, ''), instr(COALESCE(im.from_email, ''), '@') + 1)) = ?
        LIMIT 1
        """,
        (domain,),
    ).fetchone()
    return row is not None


def canonical_contact_id(conn: sqlite3.Connection, contact_id: int) -> int:
    contact = fetch_contact(conn, contact_id)
    email = normalize_email_literal(contact.get("email"))
    if not email:
        return contact_id
    normalized_email = contact.get("normalized_email") or email
    row = conn.execute(
        """
        SELECT c.id
        FROM contacts c
        LEFT JOIN review_results rr ON rr.contact_id = c.id
        WHERE c.normalized_email = ? OR c.email = ?
        ORDER BY
            CASE WHEN c.source != 'sent_sync' THEN 0 ELSE 1 END,
            CASE WHEN rr.contact_id IS NOT NULL THEN 0 ELSE 1 END,
            CASE WHEN c.missing_email = 0 THEN 0 ELSE 1 END,
            COALESCE(c.priority_score, 0) DESC,
            c.id ASC
        LIMIT 1
        """,
        (normalized_email, email),
    ).fetchone()
    return int(row["id"]) if row else contact_id


def canonical_contact_id_for_email(conn: sqlite3.Connection, email: str) -> int | None:
    normalized_email = normalize_email_literal(email)
    if not normalized_email:
        return None
    row = conn.execute(
        """
        SELECT c.id
        FROM contacts c
        LEFT JOIN review_results rr ON rr.contact_id = c.id
        WHERE c.normalized_email = ? OR c.email = ?
        ORDER BY
            CASE WHEN c.source != 'sent_sync' THEN 0 ELSE 1 END,
            CASE WHEN rr.contact_id IS NOT NULL THEN 0 ELSE 1 END,
            CASE WHEN c.missing_email = 0 THEN 0 ELSE 1 END,
            COALESCE(c.priority_score, 0) DESC,
            c.id ASC
        LIMIT 1
        """,
        (normalized_email, normalized_email),
    ).fetchone()
    return int(row["id"]) if row else None


def thread_id_for_contact(conn: sqlite3.Connection, contact_id: int) -> int | None:
    canonical_id = canonical_contact_id(conn, contact_id)
    row = conn.execute("SELECT id FROM outreach_threads WHERE contact_id = ? LIMIT 1", (canonical_id,)).fetchone()
    return int(row["id"]) if row else None


def upsert_inbound_reply_review(
    conn: sqlite3.Connection,
    *,
    inbox_message_id: int,
    candidate_contact_id: int | None = None,
    candidate_thread_id: int | None = None,
    canonical_contact_id: int | None = None,
    match_confidence: str = "low",
    match_reason: str = "",
    matched_by: str = "",
    review_state: str = "pending",
    review_notes: str = "",
) -> int:
    now = utc_now_iso()
    existing = conn.execute("SELECT id FROM inbound_reply_reviews WHERE inbox_message_id = ?", (inbox_message_id,)).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE inbound_reply_reviews
            SET candidate_contact_id = ?,
                candidate_thread_id = ?,
                canonical_contact_id = ?,
                match_confidence = ?,
                match_reason = ?,
                matched_by = ?,
                review_state = ?,
                review_notes = ?,
                updated_at = ?
            WHERE inbox_message_id = ?
            """,
            (
                candidate_contact_id,
                candidate_thread_id,
                canonical_contact_id,
                match_confidence,
                match_reason.strip(),
                matched_by.strip(),
                review_state,
                review_notes.strip(),
                now,
                inbox_message_id,
            ),
        )
        return int(existing["id"])
    cursor = conn.execute(
        """
        INSERT INTO inbound_reply_reviews (
            inbox_message_id, candidate_contact_id, candidate_thread_id, canonical_contact_id,
            match_confidence, match_reason, matched_by, review_state, review_notes, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            inbox_message_id,
            candidate_contact_id,
            candidate_thread_id,
            canonical_contact_id,
            match_confidence,
            match_reason.strip(),
            matched_by.strip(),
            review_state,
            review_notes.strip(),
            now,
            now,
        ),
    )
    return int(cursor.lastrowid)


def clear_inbound_reply_review(conn: sqlite3.Connection, inbox_message_id: int) -> None:
    conn.execute("DELETE FROM inbound_reply_reviews WHERE inbox_message_id = ?", (inbox_message_id,))


def _base_message_id(value: str | None) -> str:
    text = (value or "").strip()
    if "|" in text:
        return text.split("|", 1)[0].strip()
    return text


def ensure_thread(
    conn: sqlite3.Connection,
    contact_id: int,
    *,
    primary_email: str = "",
    primary_domain: str = "",
    source_contact_method: str = "email",
    thread_status: str = "new",
    success_state: str = "no_reply",
    first_touch_at: str | None = None,
    last_outbound_at: str | None = None,
    last_inbound_at: str | None = None,
    last_touch_type: str | None = None,
    next_followup_due_at: str | None = None,
    followup_count: int = 0,
    last_message_id: str | None = None,
) -> int:
    now = utc_now_iso()
    existing = conn.execute("SELECT id FROM outreach_threads WHERE contact_id = ?", (contact_id,)).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE outreach_threads
            SET primary_email = ?, primary_domain = ?, source_contact_method = ?, thread_status = ?,
                success_state = ?, first_touch_at = ?, last_outbound_at = ?, last_inbound_at = ?,
                last_touch_type = ?, next_followup_due_at = ?, followup_count = ?, last_message_id = ?, updated_at = ?
            WHERE contact_id = ?
            """,
            (
                primary_email or None,
                primary_domain or None,
                source_contact_method,
                thread_status,
                success_state,
                first_touch_at,
                last_outbound_at,
                last_inbound_at,
                last_touch_type,
                next_followup_due_at,
                int(followup_count or 0),
                last_message_id,
                now,
                contact_id,
            ),
        )
        return int(existing["id"])
    cursor = conn.execute(
        """
        INSERT INTO outreach_threads (
            contact_id, primary_email, primary_domain, source_contact_method, thread_status, success_state,
            first_touch_at, last_outbound_at, last_inbound_at, last_touch_type, next_followup_due_at,
            followup_count, last_message_id, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            contact_id,
            primary_email or None,
            primary_domain or None,
            source_contact_method,
            thread_status,
            success_state,
            first_touch_at,
            last_outbound_at,
            last_inbound_at,
            last_touch_type,
            next_followup_due_at,
            int(followup_count or 0),
            last_message_id,
            now,
            now,
        ),
    )
    return int(cursor.lastrowid)


def log_thread_touch(
    conn: sqlite3.Connection,
    thread_id: int,
    contact_id: int,
    *,
    touch_type: str,
    channel: str,
    subject: str = "",
    body_excerpt: str = "",
    outbound_message_id: str = "",
    in_reply_to_message_id: str = "",
    touch_status: str,
    occurred_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO outreach_touches (
            thread_id, contact_id, touch_type, channel, subject, body_excerpt, outbound_message_id,
            in_reply_to_message_id, touch_status, occurred_at, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            thread_id,
            contact_id,
            touch_type,
            channel,
            subject or None,
            body_excerpt or None,
            outbound_message_id or None,
            in_reply_to_message_id or None,
            touch_status,
            occurred_at,
            utc_now_iso(),
        ),
    )


def quarantine_unsafe_response_matches(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        """
        SELECT
            rm.id,
            rm.contact_id,
            rm.inbox_message_id,
            rm.matched_by,
            c.organization,
            c.domain AS contact_domain,
            c.email AS contact_email,
            im.subject,
            im.from_email,
            im.from_name,
            im.domain AS inbox_domain
        FROM response_matches rm
        JOIN contacts c ON c.id = rm.contact_id
        JOIN inbox_messages im ON im.id = rm.inbox_message_id
        WHERE rm.matched_by = 'organization_mention'
        """
    ).fetchall()
    quarantined = 0
    for row in rows:
        contact_email = normalize_email_literal(row["contact_email"])
        contact_domain = (row["contact_domain"] or "").strip().lower()
        from_email = normalize_email_literal(row["from_email"])
        from_domain = (row["inbox_domain"] or extract_domain(from_email)).strip().lower()
        if not from_domain:
            continue
        if from_email and contact_email and from_email == contact_email:
            continue
        if contact_domain and from_domain == contact_domain:
            continue
        canonical_id = canonical_contact_id(conn, int(row["contact_id"]))
        upsert_inbound_reply_review(
            conn,
            inbox_message_id=int(row["inbox_message_id"]),
            candidate_contact_id=int(row["contact_id"]),
            candidate_thread_id=thread_id_for_contact(conn, canonical_id),
            canonical_contact_id=canonical_id,
            match_confidence="low",
            match_reason=f"Historical organization mention match conflicted with sender domain {from_domain or 'unknown'}.",
            matched_by="organization_mention",
            review_state="pending",
            review_notes="Moved from auto-match into manual reply verification.",
        )
        conn.execute("DELETE FROM response_matches WHERE id = ?", (int(row["id"]),))
        quarantined += 1
    return quarantined


def audit_reply_system(conn: sqlite3.Connection) -> dict[str, Any]:
    quarantined_matches = quarantine_unsafe_response_matches(conn)
    scanned_reviews = 0
    scanned_matches = 0
    repaired_reviews = 0
    ignored_review_rows = 0
    ignored_matched_rows = 0

    review_rows = conn.execute(
        """
        SELECT
            irr.*,
            im.subject,
            im.body_snippet,
            im.from_email,
            im.from_name,
            im.in_reply_to,
            im.references_header,
            im.received_at
        FROM inbound_reply_reviews irr
        JOIN inbox_messages im ON im.id = irr.inbox_message_id
        """
    ).fetchall()
    for row in review_rows:
        scanned_reviews += 1
        review_id = int(row["id"])
        canonical_id = int(row["canonical_contact_id"]) if row["canonical_contact_id"] else (
            canonical_contact_id(conn, int(row["candidate_contact_id"])) if row["candidate_contact_id"] else None
        )
        candidate_thread_id = thread_id_for_contact(conn, canonical_id) if canonical_id else None
        updated = False
        if canonical_id and (
            int(row["canonical_contact_id"] or 0) != canonical_id
            or int(row["candidate_thread_id"] or 0) != int(candidate_thread_id or 0)
        ):
            conn.execute(
                """
                UPDATE inbound_reply_reviews
                SET canonical_contact_id = ?,
                    candidate_thread_id = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (canonical_id, candidate_thread_id, utc_now_iso(), review_id),
            )
            repaired_reviews += 1
            updated = True

        noise = classify_reply_noise(
            from_email=row["from_email"],
            subject=row["subject"],
            body_snippet=row["body_snippet"],
            from_name=row["from_name"],
        )
        if noise["is_noise"] and str(row["review_state"] or "").strip().lower() == "pending":
            conn.execute(
                """
                UPDATE inbound_reply_reviews
                SET review_state = 'rejected',
                    matched_by = ?,
                    match_confidence = 'high',
                    match_reason = ?,
                    review_notes = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    "noise_filter",
                    str(noise["reason"] or "Ignored as non-outreach inbox noise."),
                    "Ignored as non-outreach inbox noise during reply audit.",
                    utc_now_iso(),
                    review_id,
                ),
            )
            ignored_review_rows += 1
            updated = True
        if (
            not updated
            and str(row["matched_by"] or "").strip().lower() == "organization_mention"
            and str(row["review_state"] or "").strip().lower() == "pending"
        ):
            low_confidence = classify_low_confidence_reply(
                from_email=row["from_email"],
                subject=row["subject"],
                body_snippet=row["body_snippet"],
                from_name=row["from_name"],
                in_reply_to=row["in_reply_to"],
                references_header=row["references_header"],
            )
            if not low_confidence["keep_for_review"]:
                conn.execute(
                    """
                    UPDATE inbound_reply_reviews
                    SET review_state = 'rejected',
                        matched_by = ?,
                        match_confidence = 'low',
                        match_reason = ?,
                        review_notes = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        "low_confidence_nonreply",
                        str(low_confidence["reason"] or "Ignored low-confidence organization mention."),
                        "Ignored low-confidence organization mention during reply audit.",
                        utc_now_iso(),
                        review_id,
                    ),
                )
                ignored_review_rows += 1
                updated = True
        if updated:
            continue

    matched_rows = conn.execute(
        """
        SELECT
            rm.id,
            rm.contact_id,
            rm.thread_id,
            rm.inbox_message_id,
            rm.matched_by,
            rm.created_at,
            im.subject,
            im.body_snippet,
            im.from_email,
            im.from_name,
            im.in_reply_to,
            im.references_header
        FROM response_matches rm
        JOIN inbox_messages im ON im.id = rm.inbox_message_id
        WHERE rm.matched_by NOT IN ('thread_header', 'exact_email')
        """
    ).fetchall()
    for row in matched_rows:
        scanned_matches += 1
        noise = classify_reply_noise(
            from_email=row["from_email"],
            subject=row["subject"],
            body_snippet=row["body_snippet"],
            from_name=row["from_name"],
        )
        matched_by = str(row["matched_by"] or "").strip().lower()
        matched_by_result = "noise_filter"
        review_note = "Moved from matched reply into ignored noise during reply audit."
        if not noise["is_noise"]:
            if matched_by != "organization_mention":
                continue
            low_confidence = classify_low_confidence_reply(
                from_email=row["from_email"],
                subject=row["subject"],
                body_snippet=row["body_snippet"],
                from_name=row["from_name"],
                in_reply_to=row["in_reply_to"],
                references_header=row["references_header"],
            )
            if low_confidence["keep_for_review"]:
                continue
            noise = {"reason": str(low_confidence["reason"] or "Ignored low-confidence organization mention.")}
            matched_by_result = "low_confidence_nonreply"
            review_note = "Moved from matched reply into ignored low-confidence nonreply during reply audit."
        canonical_id = canonical_contact_id(conn, int(row["contact_id"]))
        upsert_inbound_reply_review(
            conn,
            inbox_message_id=int(row["inbox_message_id"]),
            candidate_contact_id=int(row["contact_id"]),
            candidate_thread_id=thread_id_for_contact(conn, canonical_id),
            canonical_contact_id=canonical_id,
            match_confidence="high",
            match_reason=str(noise["reason"] or "Ignored as non-outreach inbox noise."),
            matched_by=matched_by_result,
            review_state="rejected",
            review_notes=review_note,
        )
        conn.execute("DELETE FROM response_matches WHERE id = ?", (int(row["id"]),))
        ignored_matched_rows += 1

    conn.commit()
    return {
        "rows_scanned": scanned_reviews + scanned_matches,
        "reviews_scanned": scanned_reviews,
        "matches_scanned": scanned_matches,
        "rows_repaired": repaired_reviews + quarantined_matches,
        "rows_reclassified_as_noise": ignored_review_rows + ignored_matched_rows,
        "quarantined_matches": quarantined_matches,
        "ignored_review_rows": ignored_review_rows,
        "ignored_matched_rows": ignored_matched_rows,
    }


def sync_outreach_threads(conn: sqlite3.Connection, followup_days: int = FOLLOWUP_QUEUE_DAYS) -> None:
    quarantine_unsafe_response_matches(conn)
    decision_rows = conn.execute(
        """
        SELECT
            c.*,
            rr.decision AS review_decision,
            rr.reason AS review_reason,
            do.decision AS override_decision,
            do.reason AS override_reason,
            os.reply_outcome,
            os.followup_due_at,
            os.next_action,
            os.status AS outreach_status
        FROM contacts c
        LEFT JOIN review_results rr ON rr.contact_id = c.id
        LEFT JOIN decision_overrides do ON do.contact_id = c.id
        LEFT JOIN outreach_status os ON os.contact_id = c.id
        """
    ).fetchall()
    contacts = {int(row["id"]): dict(row) for row in decision_rows}
    now = datetime.now(UTC)

    threads: dict[int, dict[str, Any]] = {}
    touches: list[dict[str, Any]] = []

    def ensure(contact_id: int, source_contact_method: str | None = None) -> dict[str, Any]:
        canonical_id = canonical_contact_id(conn, contact_id)
        contact = contacts.get(canonical_id) or contacts[contact_id]
        thread = threads.get(canonical_id)
        is_contact_form_contact = bool(contact.get("missing_email")) or _is_contact_form_placeholder(contact.get("email"))
        resolved_primary_email = "" if is_contact_form_contact else (contact.get("email") or "")
        resolved_primary_domain = contact.get("domain") or extract_domain(contact.get("email") or "")
        resolved_contact_method = source_contact_method or ("contact_form" if is_contact_form_contact else "email")
        if thread:
            if resolved_contact_method == "contact_form":
                thread["source_contact_method"] = "contact_form"
                thread["primary_email"] = ""
                thread["primary_domain"] = resolved_primary_domain
            else:
                thread["source_contact_method"] = "email"
                thread["primary_email"] = resolved_primary_email
                thread["primary_domain"] = resolved_primary_domain
            return thread
        effective_decision = (contact.get("override_decision") or contact.get("review_decision") or "").upper()
        thread = {
            "contact_id": canonical_id,
            "primary_email": resolved_primary_email,
            "primary_domain": resolved_primary_domain,
            "source_contact_method": resolved_contact_method,
            "thread_status": "new",
            "success_state": "no_reply",
            "first_touch_at": None,
            "last_outbound_at": None,
            "last_inbound_at": None,
            "last_touch_type": None,
            "next_followup_due_at": None,
            "followup_count": 0,
            "followup_met": False,
            "last_message_id": None,
            "effective_decision": effective_decision,
            "outreach_status": contact.get("outreach_status") or "",
            "reply_outcome": contact.get("reply_outcome") or "",
            "followup_due_at_override": contact.get("followup_due_at") or "",
            "next_action": contact.get("next_action") or "",
        }
        threads[canonical_id] = thread
        return thread

    def _parse_iso(value: str | None) -> datetime | None:
        if not value:
            return None
        return datetime.fromisoformat(value).astimezone(UTC)

    sent_rows = conn.execute(
        """
        SELECT *
        FROM sent_messages
        ORDER BY sent_at ASC, id ASC
        """
    ).fetchall()
    sent_seen: dict[int, int] = {}
    last_qualified_followup_at: dict[int, datetime] = {}
    for row in sent_rows:
        contact_id = canonical_contact_id_for_email(conn, row["to_email"])
        if not contact_id:
            continue
        thread = ensure(contact_id, "email")
        sent_seen[contact_id] = sent_seen.get(contact_id, 0) + 1
        outbound_type = "first_touch" if sent_seen[contact_id] == 1 else "followup_1"
        base_message_id = _base_message_id(row["base_message_id"] or row["message_id"])
        sent_at = _parse_iso(row["sent_at"])
        if not thread["first_touch_at"]:
            thread["first_touch_at"] = row["sent_at"]
            if sent_at:
                last_qualified_followup_at[contact_id] = sent_at
        elif sent_at:
            prior_qualified = last_qualified_followup_at.get(contact_id) or _parse_iso(thread["first_touch_at"])
            if prior_qualified and (sent_at - prior_qualified) >= timedelta(days=1):
                thread["followup_count"] += 1
                thread["followup_met"] = True
                last_qualified_followup_at[contact_id] = sent_at
        thread["last_outbound_at"] = row["sent_at"]
        thread["last_touch_type"] = outbound_type
        thread["last_message_id"] = base_message_id
        touches.append(
            {
                "contact_id": contact_id,
                "touch_type": outbound_type,
                "channel": "email",
                "subject": row["subject"] or "",
                "body_excerpt": row["body_snippet"] or "",
                "outbound_message_id": base_message_id,
                "in_reply_to_message_id": "",
                "touch_status": "sent",
                "occurred_at": row["sent_at"],
            }
        )

    manual_rows = conn.execute(
        """
        SELECT *
        FROM manual_outreach
        ORDER BY created_at ASC, id ASC
        """
    ).fetchall()
    for row in manual_rows:
        contact_id = canonical_contact_id(conn, int(row["contact_id"]))
        thread = ensure(contact_id, "contact_form" if row["channel"] == "contact_form" else "email")
        if not thread["first_touch_at"]:
            thread["first_touch_at"] = row["created_at"]
        thread["last_outbound_at"] = row["created_at"]
        thread["last_touch_type"] = "manual_form" if row["channel"] == "contact_form" else "manual_email"
        touches.append(
            {
                "contact_id": contact_id,
                "touch_type": thread["last_touch_type"],
                "channel": row["channel"],
                "subject": row["subject"] or "",
                "body_excerpt": row["notes"] or row["body"] or "",
                "outbound_message_id": "",
                "in_reply_to_message_id": "",
                "touch_status": "sent" if row["status"] in {"submitted", "sent_external", "completed"} else "queued",
                "occurred_at": row["created_at"],
            }
        )

    reply_rows = conn.execute(
        """
        SELECT
            rm.id,
            rm.contact_id,
            rm.canonical_contact_id,
            rm.thread_id,
            rm.outcome,
            im.*
        FROM response_matches rm
        JOIN inbox_messages im ON im.id = rm.inbox_message_id
        ORDER BY im.received_at ASC, rm.id ASC
        """
    ).fetchall()
    for row in reply_rows:
        reply_contact_id = int(row["canonical_contact_id"] or row["contact_id"])
        contact_id = canonical_contact_id(conn, reply_contact_id)
        thread = ensure(contact_id)
        thread["last_inbound_at"] = row["received_at"]
        thread["last_touch_type"] = "inbound_reply"
        thread["success_state"] = (row["outcome"] or thread["reply_outcome"] or "replied").strip() or "replied"
        touches.append(
            {
                "contact_id": contact_id,
                "touch_type": "inbound_reply",
                "channel": "email",
                "subject": row["subject"] or "",
                "body_excerpt": row["body_snippet"] or "",
                "outbound_message_id": "",
                "in_reply_to_message_id": row["in_reply_to"] or "",
                "touch_status": "received",
                "occurred_at": row["received_at"],
            }
        )

    for contact_id, contact in contacts.items():
        effective_decision = (contact.get("override_decision") or contact.get("review_decision") or "").upper()
        if contact.get("source") == "sent_sync" and not (contact.get("email") or "").strip():
            continue
        if effective_decision in {"SEND", "REVIEW", "HOLD"} or contact.get("source_url") or contact.get("missing_email"):
            ensure(contact_id)

    conn.execute("DELETE FROM outreach_touches")
    conn.execute("UPDATE drafts SET thread_id = NULL")
    conn.execute("UPDATE response_matches SET thread_id = NULL")
    conn.execute("UPDATE inbound_reply_reviews SET candidate_thread_id = NULL")
    conn.execute("UPDATE ai_calls SET thread_id = NULL")
    conn.execute("DELETE FROM outreach_threads")

    thread_ids: dict[int, int] = {}
    for thread in threads.values():
        contact = contacts.get(thread["contact_id"], {})
        suppression_hit = suppression_reason(
            conn,
            email=normalize_email_literal(contact.get("email")),
            domain=(contact.get("domain") or "").strip().lower(),
            organization=(contact.get("organization") or "").strip(),
        )
        if suppression_hit:
            thread["thread_status"] = "suppressed"
        elif thread["reply_outcome"] in {"declined", "closed"}:
            thread["thread_status"] = "closed"
            thread["success_state"] = thread["reply_outcome"]
        elif thread["reply_outcome"] in {"positive", "neutral", "needs_followup", "replied", "responded"}:
            thread["thread_status"] = "replied"
            thread["success_state"] = thread["reply_outcome"]
        elif thread["last_inbound_at"]:
            thread["thread_status"] = "replied"
            if thread["success_state"] == "no_reply":
                thread["success_state"] = "replied"
        elif thread["last_outbound_at"]:
            base_due = thread["followup_due_at_override"]
            if not base_due and thread["first_touch_at"]:
                base_due = (
                    datetime.fromisoformat(thread["first_touch_at"]).astimezone(UTC) + timedelta(days=followup_days)
                ).replace(microsecond=0).isoformat()
            thread["next_followup_due_at"] = None if thread["followup_met"] else (base_due or None)
            active_followup = conn.execute(
                """
                SELECT 1
                FROM drafts
                WHERE contact_id = ? AND touch_type = 'followup_1' AND status IN ('queued', 'edited', 'approved', 'staged')
                LIMIT 1
                """,
                (thread["contact_id"],),
            ).fetchone()
            if active_followup:
                thread["thread_status"] = "followup_queued"
            elif thread["followup_met"]:
                # One follow-up is the terminal no-reply state for email outreach.
                thread["thread_status"] = "closed"
                if thread["success_state"] == "no_reply":
                    thread["success_state"] = "no_reply"
            elif base_due and datetime.fromisoformat(base_due).astimezone(UTC) <= now:
                thread["thread_status"] = "followup_due"
            else:
                thread["thread_status"] = "sent_first_touch"
        elif thread["effective_decision"] == "HOLD" and suppression_hit:
            thread["thread_status"] = "suppressed"
        else:
            thread["thread_status"] = "new"
        thread_ids[thread["contact_id"]] = ensure_thread(
            conn,
            thread["contact_id"],
            primary_email=thread["primary_email"],
            primary_domain=thread["primary_domain"],
            source_contact_method=thread["source_contact_method"],
            thread_status=thread["thread_status"],
            success_state=thread["success_state"],
            first_touch_at=thread["first_touch_at"],
            last_outbound_at=thread["last_outbound_at"],
            last_inbound_at=thread["last_inbound_at"],
            last_touch_type=thread["last_touch_type"],
            next_followup_due_at=thread["next_followup_due_at"],
            followup_count=thread["followup_count"],
            last_message_id=thread["last_message_id"],
        )

    for row in conn.execute("SELECT id, contact_id, canonical_contact_id FROM response_matches").fetchall():
        canonical_id = canonical_contact_id(conn, int(row["canonical_contact_id"] or row["contact_id"]))
        conn.execute(
            "UPDATE response_matches SET canonical_contact_id = ?, thread_id = ? WHERE id = ?",
            (canonical_id, thread_ids.get(canonical_id), int(row["id"])),
        )

    for row in conn.execute(
        "SELECT id, candidate_contact_id, canonical_contact_id FROM inbound_reply_reviews WHERE review_state = 'pending'"
    ).fetchall():
        canonical_id = None
        if row["canonical_contact_id"] or row["candidate_contact_id"]:
            canonical_id = canonical_contact_id(conn, int(row["canonical_contact_id"] or row["candidate_contact_id"]))
        conn.execute(
            """
            UPDATE inbound_reply_reviews
            SET canonical_contact_id = ?, candidate_thread_id = ?, updated_at = ?
            WHERE id = ?
            """,
            (canonical_id, thread_ids.get(canonical_id) if canonical_id else None, utc_now_iso(), int(row["id"])),
        )

    for row in conn.execute("SELECT id, contact_id FROM ai_calls WHERE contact_id IS NOT NULL").fetchall():
        canonical_id = canonical_contact_id(conn, int(row["contact_id"]))
        conn.execute(
            "UPDATE ai_calls SET contact_id = ?, thread_id = ? WHERE id = ?",
            (canonical_id, thread_ids.get(canonical_id), int(row["id"])),
        )

    for touch in touches:
        thread_id = thread_ids.get(touch["contact_id"])
        if not thread_id:
            continue
        touch_payload = dict(touch)
        contact_id = int(touch_payload.pop("contact_id"))
        log_thread_touch(conn, thread_id, contact_id, **touch_payload)

    for row in conn.execute("SELECT id, contact_id, touch_type FROM drafts").fetchall():
        canonical_id = canonical_contact_id(conn, int(row["contact_id"]))
        thread_id = thread_ids.get(canonical_id)
        if not thread_id:
            continue
        conn.execute(
            "UPDATE drafts SET contact_id = ?, thread_id = ?, touch_type = COALESCE(NULLIF(touch_type, ''), ?) WHERE id = ?",
            (canonical_id, thread_id, "first_touch", row["id"]),
        )

    dedupe_active_drafts(conn)
    conn.commit()


def dedupe_active_drafts(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        """
        SELECT
            id,
            contact_id,
            COALESCE(thread_id, 0) AS thread_id,
            COALESCE(touch_type, 'first_touch') AS touch_type,
            COALESCE(status, 'queued') AS status,
            COALESCE(updated_at, created_at, '') AS ordering_ts,
            COALESCE(subject, '') AS subject
        FROM drafts
        WHERE status NOT IN ('archived', 'sent_external', 'cancelled')
        """
    ).fetchall()
    status_rank = {"approved": 0, "edited": 1, "queued": 2, "staged": 3}
    groups: dict[tuple[int, int, str], list[dict[str, Any]]] = {}
    for row in rows:
        item = dict(row)
        key = (
            int(item["thread_id"]) if int(item["thread_id"] or 0) else -int(item["id"]),
            int(item["contact_id"]),
            str(item["touch_type"] or "first_touch"),
            " ".join(str(item["subject"] or "").strip().lower().split()),
        )
        groups.setdefault(key, []).append(item)

    archived = 0
    for items in groups.values():
        if len(items) < 2:
            continue
        items.sort(
            key=lambda item: (
                status_rank.get(str(item["status"]), 9),
                str(item["ordering_ts"] or ""),
                int(item["id"]),
            ),
            reverse=False,
        )
        keeper_id = int(items[0]["id"])
        for duplicate in items[1:]:
            conn.execute(
                """
                UPDATE drafts
                SET status = 'archived',
                    imap_draft_saved = 0,
                    imap_draft_folder = NULL,
                    updated_at = ?,
                    reason = COALESCE(NULLIF(reason, ''), 'Superseded by a newer active draft')
                WHERE id = ?
                """,
                (utc_now_iso(), int(duplicate["id"])),
            )
            log_contact_event(
                conn,
                int(duplicate["contact_id"]),
                "draft_archived",
                {
                    "summary": "Duplicate active draft archived",
                    "draft_id": int(duplicate["id"]),
                    "replacement_draft_id": keeper_id,
                },
            )
            archived += 1
    return archived


def sync_outreach_threads_if_needed(conn: sqlite3.Connection, followup_days: int = FOLLOWUP_QUEUE_DAYS) -> bool:
    fingerprint = outreach_threads_fingerprint(conn)
    row = conn.execute(
        "SELECT last_uid FROM sync_state WHERE sync_name = ?",
        (THREAD_SYNC_STATE_NAME,),
    ).fetchone()
    if row and (row["last_uid"] or "") == fingerprint:
        return False
    sync_outreach_threads(conn, followup_days=followup_days)
    conn.execute(
        """
        INSERT INTO sync_state (sync_name, last_uid, last_run_at)
        VALUES (?, ?, ?)
        ON CONFLICT(sync_name) DO UPDATE SET last_uid = excluded.last_uid, last_run_at = excluded.last_run_at
        """,
        (THREAD_SYNC_STATE_NAME, fingerprint, utc_now_iso()),
    )
    conn.commit()
    return True


def clear_review_results(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM review_results")
    conn.commit()


def contact_timeline(conn: sqlite3.Connection, contact_id: int) -> list[dict[str, Any]]:
    contact = fetch_contact(conn, contact_id)
    email = contact.get("email") or ""
    normalized_email = contact.get("normalized_email") or ""
    canonical_id = canonical_contact_id(conn, contact_id)
    events: list[dict[str, Any]] = []

    for row in conn.execute(
        """
        SELECT sent_at AS occurred_at, 'sent_email' AS event_type, subject, body_snippet, mailbox_folder
        FROM sent_messages
        WHERE to_email IN (?, ?)
        """,
        (email, normalized_email),
    ).fetchall():
        events.append({"occurred_at": row["occurred_at"], "event_type": row["event_type"], "summary": row["subject"], "details": dict(row)})

    for row in conn.execute(
        """
        SELECT mo.created_at AS occurred_at, 'manual_outreach' AS event_type, mo.subject, mo.notes, mo.channel, mo.contact_url
        FROM manual_outreach mo
        WHERE mo.contact_id = ?
        """,
        (contact_id,),
    ).fetchall():
        events.append({"occurred_at": row["occurred_at"], "event_type": row["event_type"], "summary": row["subject"], "details": dict(row)})

    for row in conn.execute(
        """
        SELECT im.received_at AS occurred_at, 'reply' AS event_type, im.subject, im.body_snippet, rm.matched_by, rm.outcome, rm.notes
        FROM response_matches rm
        JOIN inbox_messages im ON im.id = rm.inbox_message_id
        WHERE COALESCE(rm.canonical_contact_id, rm.contact_id) = ?
        """,
        (canonical_id,),
    ).fetchall():
        events.append({"occurred_at": row["occurred_at"], "event_type": row["event_type"], "summary": row["subject"], "details": dict(row)})

    for row in conn.execute(
        """
        SELECT ot.occurred_at, ot.touch_type AS event_type, ot.subject, ot.body_excerpt, ot.touch_status, ot.channel
        FROM outreach_touches ot
        JOIN outreach_threads th ON th.id = ot.thread_id
        WHERE th.contact_id = ?
        """,
        (canonical_id,),
    ).fetchall():
        events.append({"occurred_at": row["occurred_at"], "event_type": row["event_type"], "summary": row["subject"] or row["event_type"], "details": dict(row)})

    for row in conn.execute(
        "SELECT occurred_at, event_type, payload_json FROM contact_events WHERE contact_id = ?",
        (contact_id,),
    ).fetchall():
        payload = json.loads(row["payload_json"]) if row["payload_json"] else {}
        events.append({"occurred_at": row["occurred_at"], "event_type": row["event_type"], "summary": payload.get("summary", row["event_type"]), "details": payload})

    events.sort(key=lambda item: item["occurred_at"], reverse=True)
    return events


def thread_timeline(conn: sqlite3.Connection, thread_id: int) -> list[dict[str, Any]]:
    thread = fetch_thread(conn, thread_id)
    events: list[dict[str, Any]] = []
    for row in conn.execute(
        """
        SELECT occurred_at, touch_type AS event_type, subject, body_excerpt, touch_status, channel
        FROM outreach_touches
        WHERE thread_id = ?
        ORDER BY occurred_at DESC, id DESC
        """,
        (thread_id,),
    ).fetchall():
        events.append({"occurred_at": row["occurred_at"], "event_type": row["event_type"], "summary": row["subject"] or row["event_type"], "details": dict(row)})
    for row in conn.execute(
        """
        SELECT occurred_at, event_type, payload_json
        FROM contact_events
        WHERE contact_id = ?
        ORDER BY occurred_at DESC, id DESC
        """,
        (int(thread["contact_id"]),),
    ).fetchall():
        payload = json.loads(row["payload_json"]) if row["payload_json"] else {}
        if payload.get("thread_id") and int(payload["thread_id"]) != int(thread_id):
            continue
        events.append({"occurred_at": row["occurred_at"], "event_type": row["event_type"], "summary": payload.get("summary", row["event_type"]), "details": payload})
    events.sort(key=lambda item: item["occurred_at"], reverse=True)
    return events


def get_stats(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        "contacts": conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0],
        "sent_messages": conn.execute("SELECT COUNT(*) FROM sent_messages").fetchone()[0],
        "inbox_messages": conn.execute("SELECT COUNT(*) FROM inbox_messages").fetchone()[0],
        "response_matches": conn.execute("SELECT COUNT(*) FROM response_matches").fetchone()[0],
        "manual_outreach": conn.execute("SELECT COUNT(*) FROM manual_outreach").fetchone()[0],
        "suppression_entries": conn.execute("SELECT COUNT(*) FROM suppression_list").fetchone()[0],
        "review_results": conn.execute("SELECT COUNT(*) FROM review_results").fetchone()[0],
        "drafts": conn.execute("SELECT COUNT(*) FROM drafts").fetchone()[0],
        "staged_drafts": conn.execute("SELECT COUNT(*) FROM drafts WHERE imap_draft_saved = 1").fetchone()[0],
        "discovery_runs": conn.execute("SELECT COUNT(*) FROM discovery_runs").fetchone()[0],
        "discovery_candidates": conn.execute("SELECT COUNT(*) FROM discovery_candidates").fetchone()[0],
        "campaigns": conn.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0],
        "operations": conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0],
        "outreach_threads": conn.execute("SELECT COUNT(*) FROM outreach_threads").fetchone()[0],
        "outreach_touches": conn.execute("SELECT COUNT(*) FROM outreach_touches").fetchone()[0],
    }
