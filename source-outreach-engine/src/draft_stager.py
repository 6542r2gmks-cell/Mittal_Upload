from __future__ import annotations

import logging
import sqlite3

from .db import has_same_domain_reply, log_contact_event, sync_outreach_threads
from .export import build_email_message
from .imap_client import IMAPClient
from .utils import ensure_directory, slugify, utc_now_iso

LOGGER = logging.getLogger(__name__)


def _draft_rows(conn: sqlite3.Connection, draft_ids: list[int] | None = None, scope: str = "selected") -> list[dict]:
    params: list[object] = []
    query = """
        SELECT
            d.*,
            c.email,
            c.organization,
            ot.thread_status,
            COALESCE(ot.source_contact_method, CASE WHEN c.missing_email = 1 THEN 'contact_form' ELSE 'email' END) AS source_contact_method,
            COALESCE(do.decision, rr.decision, CASE WHEN c.missing_email = 1 THEN 'REVIEW' ELSE 'SEND' END) AS effective_decision
        FROM drafts d
        JOIN contacts c ON c.id = d.contact_id
        LEFT JOIN outreach_threads ot ON ot.id = d.thread_id
        LEFT JOIN review_results rr ON rr.contact_id = c.id
        LEFT JOIN decision_overrides do ON do.contact_id = c.id
        WHERE d.status NOT IN ('archived', 'sent_external', 'cancelled')
          AND COALESCE(do.decision, rr.decision, CASE WHEN c.missing_email = 1 THEN 'REVIEW' ELSE 'SEND' END) = 'SEND'
          AND COALESCE(ot.thread_status, 'new') NOT IN ('suppressed', 'closed', 'replied')
          AND COALESCE(ot.source_contact_method, CASE WHEN c.missing_email = 1 THEN 'contact_form' ELSE 'email' END) != 'contact_form'
    """
    if scope == "restage_active":
        query += " AND d.status IN ('approved', 'staged')"
    elif scope == "approved_all":
        query += " AND d.status = 'approved'"
    else:
        query += " AND d.status = 'approved'"
    if draft_ids:
        placeholders = ",".join("?" for _ in draft_ids)
        query += f" AND d.id IN ({placeholders})"
        params.extend(draft_ids)
    query += " ORDER BY d.id ASC"
    rows = conn.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def _filter_same_domain_replied_followups(conn: sqlite3.Connection, rows: list[dict], config) -> tuple[list[dict], list[int]]:
    filtered: list[dict] = []
    skipped_ids: list[int] = []
    for row in rows:
        if str(row.get("touch_type") or "") == "followup_1" and has_same_domain_reply(
            conn,
            int(row["contact_id"]),
            getattr(config, "same_domain_review_excluded_domains", set()),
        ):
            skipped_ids.append(int(row["id"]))
            continue
        filtered.append(row)
    return filtered, skipped_ids


def cleanup_ineligible_active_drafts(conn: sqlite3.Connection) -> dict:
    rows = conn.execute(
        """
        SELECT d.id, d.contact_id
        FROM drafts d
        JOIN contacts c ON c.id = d.contact_id
        LEFT JOIN outreach_threads ot ON ot.id = d.thread_id
        LEFT JOIN review_results rr ON rr.contact_id = c.id
        LEFT JOIN decision_overrides do ON do.contact_id = c.id
        WHERE d.status IN ('queued', 'edited', 'approved', 'staged')
          AND (
                (
                    COALESCE(ot.source_contact_method, CASE WHEN c.missing_email = 1 THEN 'contact_form' ELSE 'email' END) != 'contact_form'
                    AND COALESCE(do.decision, rr.decision, CASE WHEN c.missing_email = 1 THEN 'REVIEW' ELSE 'SEND' END) != 'SEND'
                )
                OR COALESCE(ot.thread_status, 'new') IN ('suppressed', 'closed', 'replied')
              )
        ORDER BY d.id ASC
        """
    ).fetchall()
    archived_ids: list[int] = []
    contact_ids: list[int] = []
    for row in rows:
        conn.execute(
            """
            UPDATE drafts
            SET status = 'archived',
                updated_at = ?,
                imap_draft_saved = 0,
                imap_draft_folder = NULL,
                reason = COALESCE(NULLIF(reason, ''), 'Archived during restage cleanup because contact is no longer draftable')
            WHERE id = ?
            """,
            (utc_now_iso(), int(row["id"])),
        )
        log_contact_event(
            conn,
            int(row["contact_id"]),
            "draft_archived",
            {"summary": "Draft archived during restage cleanup", "draft_id": int(row["id"])},
        )
        archived_ids.append(int(row["id"]))
        contact_ids.append(int(row["contact_id"]))
    conn.commit()
    return {"archived_count": len(archived_ids), "draft_ids": archived_ids, "contact_ids": sorted(set(contact_ids))}


def draft_stage_preflight(conn: sqlite3.Connection) -> dict:
    counts = conn.execute(
        """
        SELECT
            SUM(CASE WHEN status NOT IN ('archived', 'sent_external', 'cancelled') THEN 1 ELSE 0 END) AS active_local_drafts,
            SUM(CASE WHEN status = 'staged' THEN 1 ELSE 0 END) AS staged_local_drafts,
            SUM(CASE WHEN status = 'sent_external' THEN 1 ELSE 0 END) AS sent_external_drafts,
            SUM(CASE WHEN status = 'archived' THEN 1 ELSE 0 END) AS archived_drafts,
            SUM(CASE WHEN status IN ('approved', 'staged') THEN 1 ELSE 0 END) AS restage_candidate_count
        FROM drafts
        """
    ).fetchone()
    restage_ids = [int(row["id"]) for row in conn.execute(
        """
        SELECT d.id
        FROM drafts d
        JOIN contacts c ON c.id = d.contact_id
        LEFT JOIN outreach_threads ot ON ot.id = d.thread_id
        LEFT JOIN review_results rr ON rr.contact_id = c.id
        LEFT JOIN decision_overrides do ON do.contact_id = c.id
        WHERE d.status IN ('approved', 'staged')
          AND COALESCE(do.decision, rr.decision, CASE WHEN c.missing_email = 1 THEN 'REVIEW' ELSE 'SEND' END) = 'SEND'
          AND COALESCE(ot.thread_status, 'new') NOT IN ('suppressed', 'closed', 'replied')
          AND COALESCE(ot.source_contact_method, CASE WHEN c.missing_email = 1 THEN 'contact_form' ELSE 'email' END) != 'contact_form'
        ORDER BY d.id ASC
        """
    ).fetchall()]
    return {
        "active_local_drafts": int(counts["active_local_drafts"] or 0),
        "staged_local_drafts": int(counts["staged_local_drafts"] or 0),
        "sent_external_drafts": int(counts["sent_external_drafts"] or 0),
        "archived_drafts": int(counts["archived_drafts"] or 0),
        "restage_candidate_count": len(restage_ids),
        "draft_ids": restage_ids,
        "imap_stale_warning": bool(restage_ids),
    }


def stage_drafts(
    conn: sqlite3.Connection,
    config,
    dry_run: bool = False,
    draft_ids: list[int] | None = None,
    scope: str = "selected",
    clear_imap_folder: bool = False,
) -> dict:
    drafts = _draft_rows(conn, draft_ids=draft_ids, scope=scope)
    drafts, skipped_ids = _filter_same_domain_replied_followups(conn, drafts, config)
    ensure_directory(config.draft_output_dir)

    success = 0
    failure = 0
    cleared = 0
    staged_ids: list[int] = []
    contact_ids: list[int] = []
    if dry_run:
        for draft in drafts:
            message = build_email_message(draft, config.default_from_name, config.default_from_email)
            filename = f"{draft['id']:04d}-{slugify(draft.get('organization') or draft.get('email') or 'draft')}.eml"
            (config.draft_output_dir / filename).write_bytes(message.as_bytes())
            success += 1
            staged_ids.append(int(draft["id"]))
            contact_ids.append(int(draft["contact_id"]))
        return {
            "success": success,
            "failure": failure,
            "folder": config.drafts_folder,
            "dry_run": True,
            "cleared": cleared,
            "scope": scope,
            "draft_ids": staged_ids,
            "contact_ids": sorted(set(contact_ids)),
            "cleared_count": cleared,
            "staged_count": success,
            "skipped_count": len(skipped_ids),
            "skipped_draft_ids": skipped_ids,
        }

    with IMAPClient(config.imap_host, config.imap_port, config.imap_username, config.imap_password) as client:
        if clear_imap_folder:
            cleared = client.clear_folder(config.drafts_folder)
        for draft in drafts:
            try:
                message = build_email_message(draft, config.default_from_name, config.default_from_email)
                filename = f"{draft['id']:04d}-{slugify(draft.get('organization') or draft.get('email') or 'draft')}.eml"
                (config.draft_output_dir / filename).write_bytes(message.as_bytes())
                client.append_draft(config.drafts_folder, message.as_bytes())
                conn.execute(
                    "UPDATE drafts SET status = 'staged', updated_at = ?, imap_draft_saved = 1, imap_draft_folder = ? WHERE id = ?",
                    (utc_now_iso(), config.drafts_folder, draft["id"]),
                )
                log_contact_event(
                    conn,
                    draft["contact_id"],
                    "draft_staged",
                    {"summary": "Draft staged to IMAP", "draft_id": draft["id"], "folder": config.drafts_folder},
                )
                success += 1
                staged_ids.append(int(draft["id"]))
                contact_ids.append(int(draft["contact_id"]))
            except Exception:
                LOGGER.exception("Failed to stage draft_id=%s", draft["id"])
                failure += 1
    sync_outreach_threads(conn)
    conn.commit()
    return {
        "success": success,
        "failure": failure,
        "folder": config.drafts_folder,
        "dry_run": False,
        "cleared": cleared,
        "scope": scope,
        "draft_ids": staged_ids,
        "contact_ids": sorted(set(contact_ids)),
        "cleared_count": cleared,
        "staged_count": success,
        "skipped_count": len(skipped_ids),
        "skipped_draft_ids": skipped_ids,
    }
