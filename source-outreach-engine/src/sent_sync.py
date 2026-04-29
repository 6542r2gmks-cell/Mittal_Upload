from __future__ import annotations

import json
import logging
import sqlite3
from datetime import UTC, datetime, timedelta

from .db import sync_outreach_threads, upsert_contact
from .email_parser import parse_message
from .imap_client import IMAPClient
from .normalize import infer_organization_from_domain, normalize_email
from .utils import utc_now_iso

LOGGER = logging.getLogger(__name__)

SYNC_NAME = "sent_mail"


def _normalized_subject(value: str) -> str:
    subject = (value or "").strip().lower()
    while subject.startswith(("re:", "fw:", "fwd:")):
        subject = subject.split(":", 1)[1].strip()
    return " ".join(subject.split())


def _get_last_uid(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT last_uid FROM sync_state WHERE sync_name = ?", (SYNC_NAME,)).fetchone()
    return row[0] if row else None


def _set_last_uid(conn: sqlite3.Connection, last_uid: str | None) -> None:
    conn.execute(
        """
        INSERT INTO sync_state (sync_name, last_uid, last_run_at)
        VALUES (?, ?, ?)
        ON CONFLICT(sync_name) DO UPDATE SET last_uid = excluded.last_uid, last_run_at = excluded.last_run_at
        """,
        (SYNC_NAME, last_uid, utc_now_iso()),
    )
    conn.commit()


def _clear_sent_sync(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM sent_messages")
    conn.execute("DELETE FROM sync_state WHERE sync_name = ?", (SYNC_NAME,))
    conn.commit()


def _dedupe_message_key(base_message_id: str, recipient_email: str) -> str:
    return f"{base_message_id}|{recipient_email}"


def _reconcile_matching_staged_draft(
    conn: sqlite3.Connection,
    *,
    contact_id: int,
    subject: str,
    sent_at: str,
    sent_message_id: str,
) -> None:
    if not contact_id:
        return
    drafts = conn.execute(
        """
        SELECT id, subject, updated_at, created_at
        FROM drafts
        WHERE contact_id = ?
          AND status = 'staged'
          AND imap_draft_saved = 1
        ORDER BY COALESCE(updated_at, created_at) DESC, id DESC
        """,
        (contact_id,),
    ).fetchall()
    if not drafts:
        return
    normalized_subject = _normalized_subject(subject)
    draft = None
    for candidate in drafts:
        if normalized_subject and _normalized_subject(candidate["subject"]) == normalized_subject:
            draft = candidate
            break
    if draft is None and len(drafts) == 1:
        draft = drafts[0]
    if draft is None:
        for candidate in drafts:
            candidate_ts = candidate["updated_at"] or candidate["created_at"] or ""
            if candidate_ts and candidate_ts <= sent_at:
                draft = candidate
                break
    if draft is None:
        return
    conn.execute(
        """
        UPDATE drafts
        SET status = 'sent_external',
            imap_draft_saved = 0,
            updated_at = ?,
            reason = COALESCE(NULLIF(reason, ''), 'sent from mailbox after staging')
        WHERE id = ?
        """,
        (sent_at, int(draft["id"])),
    )
    conn.execute(
        """
        INSERT INTO contact_events (contact_id, event_type, payload_json, occurred_at, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            contact_id,
            "draft_sent_external",
            json.dumps(
                {
                    "summary": "Draft sent from mailbox",
                    "draft_id": int(draft["id"]),
                    "sent_message_id": sent_message_id,
                }
            ),
            sent_at,
            sent_at,
        ),
    )


def reconcile_staged_drafts_against_sent_messages(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        """
        SELECT d.id AS draft_id,
               d.contact_id,
               d.subject,
               d.updated_at,
               d.created_at,
               sm.sent_at,
               sm.message_id,
               sm.subject AS sent_subject
        FROM drafts d
        JOIN contacts c ON c.id = d.contact_id
        JOIN sent_messages sm
          ON (
              LOWER(COALESCE(sm.to_email, '')) = LOWER(COALESCE(c.email, ''))
              OR LOWER(COALESCE(sm.to_email, '')) = LOWER(COALESCE(c.normalized_email, ''))
         )
        WHERE d.status = 'staged'
          AND d.imap_draft_saved = 1
        ORDER BY sm.sent_at DESC, d.id DESC
        """
    ).fetchall()
    updated = 0
    seen_drafts: set[int] = set()
    for row in rows:
        draft_id = int(row["draft_id"])
        if draft_id in seen_drafts:
            continue
        normalized_draft_subject = _normalized_subject(row["subject"])
        normalized_sent_subject = _normalized_subject(row["sent_subject"])
        draft_ts = row["updated_at"] or row["created_at"] or ""
        recent_match = False
        if draft_ts and draft_ts <= row["sent_at"]:
            try:
                draft_dt = datetime.fromisoformat(draft_ts).astimezone(UTC)
                sent_dt = datetime.fromisoformat(row["sent_at"]).astimezone(UTC)
                recent_match = sent_dt - draft_dt <= timedelta(days=14)
            except Exception:
                recent_match = False
        subject_match = normalized_draft_subject and normalized_draft_subject == normalized_sent_subject
        if not subject_match and not recent_match:
            continue
        seen_drafts.add(draft_id)
        conn.execute(
            """
            UPDATE drafts
            SET status = 'sent_external',
                imap_draft_saved = 0,
                updated_at = ?,
                reason = COALESCE(NULLIF(reason, ''), 'sent from mailbox after staging')
            WHERE id = ?
            """,
            (row["sent_at"], draft_id),
        )
        conn.execute(
            """
            INSERT INTO contact_events (contact_id, event_type, payload_json, occurred_at, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                int(row["contact_id"]),
                "draft_sent_external",
                json.dumps(
                    {
                        "summary": "Draft reconciled to sent mailbox message",
                        "draft_id": draft_id,
                        "sent_message_id": row["message_id"],
                    }
                ),
                row["sent_at"],
                row["sent_at"],
            ),
        )
        updated += 1
    return updated


def archive_non_draftable_active_drafts(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        """
        SELECT d.id, d.contact_id
        FROM drafts d
        LEFT JOIN outreach_threads ot ON ot.id = d.thread_id OR ot.contact_id = d.contact_id
        WHERE d.status IN ('queued', 'edited', 'approved', 'staged')
          AND COALESCE(ot.thread_status, '') IN ('sent_first_touch', 'replied', 'suppressed', 'closed')
        """
    ).fetchall()
    archived = 0
    for row in rows:
        conn.execute(
            """
            UPDATE drafts
            SET status = 'archived',
                imap_draft_saved = 0,
                imap_draft_folder = NULL,
                updated_at = ?,
                reason = COALESCE(NULLIF(reason, ''), 'Archived after sent sync because thread is no longer draftable')
            WHERE id = ?
            """,
            (utc_now_iso(), int(row["id"])),
        )
        conn.execute(
            """
            INSERT INTO contact_events (contact_id, event_type, payload_json, occurred_at, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                int(row["contact_id"]),
                "draft_archived",
                json.dumps({"summary": "Draft archived after sent reconciliation", "draft_id": int(row["id"])}),
                utc_now_iso(),
                utc_now_iso(),
            ),
        )
        archived += 1
    return archived


def rebuild_outreach_status(conn: sqlite3.Connection, cooldown_days_exact_email: int) -> None:
    existing_rows = {
        row["contact_id"]: dict(row)
        for row in conn.execute("SELECT * FROM outreach_status").fetchall()
    }
    rows = conn.execute("SELECT id, email, normalized_email FROM contacts WHERE email IS NOT NULL AND email != ''").fetchall()
    now = utc_now_iso()
    processed: set[int] = set()
    for row in rows:
        contact_id = row["id"]
        email_candidates = [row["email"], row["normalized_email"]]
        email_candidates = [item for item in email_candidates if item]
        if not email_candidates:
            continue
        message_rows = conn.execute(
            f"""
            SELECT sent_at, subject FROM sent_messages
            WHERE to_email IN ({",".join("?" for _ in email_candidates)})
            ORDER BY sent_at DESC
            """,
            tuple(email_candidates),
        ).fetchall()
        manual_summary = conn.execute(
            """
            SELECT COUNT(*) AS outreach_count, MAX(created_at) AS last_contacted_at
            FROM manual_outreach
            WHERE contact_id = ?
            """,
            (contact_id,),
        ).fetchone()
        manual_count = int(manual_summary["outreach_count"] or 0)
        last_manual_at = manual_summary["last_contacted_at"]
        existing = existing_rows.get(contact_id, {})
        if not message_rows and not manual_count and not existing:
            continue
        processed.add(contact_id)
        last_sent_at = message_rows[0]["sent_at"] if message_rows else None
        last_contacted_at = max([item for item in (last_sent_at, last_manual_at) if item], default=None)
        cooldown_until = None
        if last_contacted_at:
            cooldown_until = (
                datetime.fromisoformat(last_contacted_at).astimezone(UTC) + timedelta(days=cooldown_days_exact_email)
            ).replace(microsecond=0).isoformat()
        reply_outcome = existing.get("reply_outcome")
        followup_due_at = existing.get("followup_due_at")
        next_action = existing.get("next_action")
        last_reviewed_at = existing.get("last_reviewed_at")
        duplicate_risk = existing.get("duplicate_risk") or "none"
        existing_status = (existing.get("status") or "").strip()
        if existing_status in {"declined", "responded", "closed"}:
            status = existing_status
        elif last_contacted_at:
            status = "contacted"
        else:
            status = existing_status or "not_contacted"
        conn.execute(
            """
            INSERT INTO outreach_status (
                contact_id, last_contacted_at, times_contacted, last_subject, status, cooldown_until,
                duplicate_risk, reply_outcome, followup_due_at, next_action, last_reviewed_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(contact_id) DO UPDATE SET
                last_contacted_at = excluded.last_contacted_at,
                times_contacted = excluded.times_contacted,
                last_subject = excluded.last_subject,
                status = excluded.status,
                cooldown_until = excluded.cooldown_until,
                duplicate_risk = excluded.duplicate_risk,
                reply_outcome = excluded.reply_outcome,
                followup_due_at = excluded.followup_due_at,
                next_action = excluded.next_action,
                last_reviewed_at = excluded.last_reviewed_at,
                updated_at = excluded.updated_at
            """,
            (
                contact_id,
                last_contacted_at,
                len(message_rows) + manual_count,
                message_rows[0]["subject"] if message_rows else None,
                status,
                cooldown_until,
                duplicate_risk,
                reply_outcome,
                followup_due_at,
                next_action,
                last_reviewed_at,
                now,
            ),
        )
    for contact_id, existing in existing_rows.items():
        if contact_id in processed:
            continue
        sticky = any(
            [
                existing.get("reply_outcome"),
                existing.get("followup_due_at"),
                existing.get("next_action"),
                (existing.get("status") or "") in {"declined", "responded", "closed"},
            ]
        )
        manual_count = conn.execute("SELECT COUNT(*) FROM manual_outreach WHERE contact_id = ?", (contact_id,)).fetchone()[0]
        if sticky or manual_count:
            continue
        conn.execute("DELETE FROM outreach_status WHERE contact_id = ?", (contact_id,))
    conn.commit()


def sync_sent_mail(conn: sqlite3.Connection, config, full_resync: bool = False, since: str | None = None) -> dict:
    if full_resync:
        _clear_sent_sync(conn)

    last_uid = None if full_resync else _get_last_uid(conn)
    messages_read = 0
    recipients_stored = 0
    max_uid = last_uid

    with IMAPClient(config.imap_host, config.imap_port, config.imap_username, config.imap_password) as client:
        uids = client.search_uids(config.sent_folder, last_uid=last_uid, since=since)
        for uid in uids:
            raw_message = client.fetch_message(uid)
            if not raw_message:
                continue
            messages_read += 1
            parsed = parse_message(raw_message, config.sent_folder)
            for recipient in parsed["recipients"]:
                normalized_to_email = normalize_email(recipient["to_email"], config.plus_address_domains)
                message_key = _dedupe_message_key(parsed["message_id"], normalized_to_email or recipient["to_email"])
                exists = conn.execute("SELECT 1 FROM sent_messages WHERE message_id = ? LIMIT 1", (message_key,)).fetchone()
                if exists:
                    continue
                organization_guess = infer_organization_from_domain(recipient["domain"]) or parsed["organization_guess"]
                conn.execute(
                    """
                    INSERT INTO sent_messages (
                        message_id, base_message_id, sent_at, subject, body_snippet, to_email, to_name, domain, organization_guess,
                        mailbox_folder, raw_hash, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        message_key,
                        parsed["message_id"],
                        parsed["sent_at"],
                        parsed["subject"],
                        parsed["body_snippet"],
                        normalized_to_email or recipient["to_email"],
                        recipient["to_name"],
                        recipient["domain"],
                        organization_guess,
                        config.sent_folder,
                        parsed["raw_hash"],
                        utc_now_iso(),
                    ),
                )
                contact_id, _ = upsert_contact(
                    conn,
                    {
                        "email": normalized_to_email or recipient["to_email"],
                        "contact_name": recipient["to_name"],
                        "organization": organization_guess,
                        "category": "",
                        "subcategory": "",
                        "source": "sent_sync",
                        "source_url": "",
                        "location": "",
                        "notes": "",
                    },
                    config.plus_address_domains,
                )
                _reconcile_matching_staged_draft(
                    conn,
                    contact_id=contact_id,
                    subject=parsed["subject"],
                    sent_at=parsed["sent_at"],
                    sent_message_id=message_key,
                )
                recipients_stored += 1
            max_uid = uid
        conn.commit()

    reconcile_staged_drafts_against_sent_messages(conn)
    rebuild_outreach_status(conn, config.cooldown_days_exact_email)
    sync_outreach_threads(conn)
    archive_non_draftable_active_drafts(conn)
    sync_outreach_threads(conn)
    _set_last_uid(conn, max_uid)
    return {"messages_read": messages_read, "recipients_stored": recipients_stored, "last_uid": max_uid or ""}
