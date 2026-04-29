from __future__ import annotations

import json
import sqlite3

from .inbox_sync import _classify_matched_reply
from .db import (
    canonical_contact_id,
    contact_alternate_email_candidates,
    contact_bounce_status,
    dedupe_active_drafts,
    ensure_default_campaign,
    fetch_contact,
    fetch_draft,
    fetch_thread,
    log_contact_event,
    outreach_conflict_status,
    sync_outreach_threads,
    thread_id_for_contact,
    upsert_contact,
)
from .draft_generator import PROMPT_VERSION, draft_generation_cache_key, generate_draft_content, lint_draft_content
from .llm import LLMConfigurationError, LLMCooldownError, LLMError
from .normalize import extract_domain
from .normalize import extract_domain_from_url
from .normalize import normalize_email
from .normalize import normalize_email_literal
from .normalize import normalize_organization
from .contact_form_submitter import submit_contact_form_with_browser
from .utils import utc_now_iso

CONTACT_FORM_MARKERS = {
    "contact form",
    "contact_form",
    "form only",
    "contact-form",
}


def _is_contact_form_placeholder(value: str | None) -> bool:
    literal = normalize_email_literal(value)
    return literal in CONTACT_FORM_MARKERS


def _archive_active_drafts_for_contact(conn: sqlite3.Connection, contact_id: int, summary: str) -> int:
    rows = conn.execute(
        """
        SELECT id, status, imap_draft_saved
        FROM drafts
        WHERE contact_id = ?
          AND status IN ('queued', 'edited', 'approved', 'staged')
        ORDER BY id ASC
        """,
        (contact_id,),
    ).fetchall()
    archived = 0
    for row in rows:
        conn.execute(
            """
            UPDATE drafts
            SET status = 'archived',
                updated_at = ?,
                imap_draft_saved = 0,
                imap_draft_folder = NULL
            WHERE id = ?
            """,
            (utc_now_iso(), row["id"]),
        )
        log_contact_event(
            conn,
            contact_id,
            "draft_archived",
            {
                "summary": summary,
                "draft_id": row["id"],
                "previous_status": row["status"],
                "had_imap_draft": bool(row["imap_draft_saved"]),
            },
        )
        archived += 1
    return archived


def _contact_recovery_payload(conn: sqlite3.Connection, contact_id: int, *, recommended_action: str = "") -> dict:
    bounce = contact_bounce_status(conn, contact_id)
    alternates = contact_alternate_email_candidates(conn, contact_id)
    thread_id = thread_id_for_contact(conn, contact_id)
    thread_status = ""
    if thread_id:
        try:
            thread_status = str(fetch_thread(conn, thread_id).get("thread_status") or "")
        except KeyError:
            thread_status = ""
    has_archived_draft = bool(
        conn.execute(
            "SELECT 1 FROM drafts WHERE contact_id = ? AND status = 'archived' LIMIT 1",
            (contact_id,),
        ).fetchone()
    )
    has_active_draft = bool(
        conn.execute(
            """
            SELECT 1
            FROM drafts
            WHERE contact_id = ?
              AND status NOT IN ('archived', 'sent_external', 'cancelled')
            LIMIT 1
            """,
            (contact_id,),
        ).fetchone()
    )
    draftable_after_swap = bool(has_archived_draft or has_active_draft or thread_status in {"new", "followup_due"})
    return {
        "is_bounced": bool(bounce.get("is_bounced")),
        "bounce_reason": bounce.get("bounce_reason", "") or "",
        "bounce_event_at": bounce.get("bounce_event_at", "") or "",
        "bounced_email": bounce.get("bounced_email", "") or "",
        "bounce_recovery_available": bool(alternates),
        "alternate_email_count": len(alternates),
        "draftable_after_swap": draftable_after_swap,
        "recommended_action": recommended_action
        or (
            "Choose an alternate organization email, then use Swap Email + Return To Queue."
            if bounce.get("is_bounced")
            else "Return this contact to queue when you are ready to work it again."
        ),
        "thread_id": thread_id,
        "thread_status": thread_status,
    }


def _current_override(conn: sqlite3.Connection, contact_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT decision, reason, updated_at FROM decision_overrides WHERE contact_id = ?",
        (contact_id,),
    ).fetchone()


def _restore_override(conn: sqlite3.Connection, contact_id: int, override: sqlite3.Row | None) -> None:
    if override is None:
        return
    conn.execute(
        """
        INSERT INTO decision_overrides (contact_id, decision, reason, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(contact_id) DO UPDATE SET
            decision = excluded.decision,
            reason = excluded.reason,
            updated_at = excluded.updated_at
        """,
        (contact_id, override["decision"], override["reason"], override["updated_at"] or utc_now_iso()),
    )


def _apply_contact_updates(conn: sqlite3.Connection, contact_id: int, updates: dict[str, str], *, summary: str, commit: bool) -> dict:
    contact = fetch_contact(conn, contact_id)
    merged = contact.copy()
    if "email" in updates:
        email = normalize_email_literal(updates.get("email"))
        if _is_contact_form_placeholder(email):
            email = ""
        normalized_email = normalize_email(email, set()) if email else ""
        if normalized_email:
            existing = conn.execute(
                "SELECT id FROM contacts WHERE (normalized_email = ? OR email = ?) AND id != ? LIMIT 1",
                (normalized_email, email, contact_id),
            ).fetchone()
            if existing:
                raise ValueError("That email is already assigned to another contact. Merge the contacts before reusing it.")
        merged["email"] = email or None
        merged["normalized_email"] = normalized_email or None
        merged["domain"] = (
            extract_domain(email)
            if email
            else (extract_domain_from_url((merged.get("source_url") or "").strip()) or (merged.get("domain") or ""))
        )
        merged["missing_email"] = 0 if email else 1
    for field in ("contact_name", "organization", "category", "subcategory", "source_url", "notes", "location"):
        if field in updates:
            merged[field] = (updates.get(field) or "").strip()
    if "email" not in updates:
        merged["missing_email"] = 0 if normalize_email_literal(merged.get("email")) else 1
    conn.execute(
        """
        UPDATE contacts
        SET email = ?, normalized_email = ?, domain = ?, contact_name = ?, organization = ?, category = ?,
            subcategory = ?, source_url = ?, notes = ?, location = ?, missing_email = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            merged.get("email"),
            merged.get("normalized_email"),
            merged.get("domain"),
            merged.get("contact_name", ""),
            merged.get("organization", ""),
            merged.get("category", ""),
            merged.get("subcategory", ""),
            merged.get("source_url", ""),
            merged.get("notes", ""),
            merged.get("location", ""),
            int(merged.get("missing_email") or 0),
            utc_now_iso(),
            contact_id,
        ),
    )
    log_contact_event(
        conn,
        contact_id,
        "contact_updated",
        {"summary": summary, "fields": sorted(updates.keys())},
    )
    if commit:
        sync_outreach_threads(conn)
        conn.commit()
    return fetch_contact(conn, contact_id)


def _queue_contact_after_override_cleared(conn: sqlite3.Connection, config, contact_id: int, reason: str = "") -> dict:
    now = utc_now_iso()
    active = conn.execute(
        """
        SELECT id
        FROM drafts
        WHERE contact_id = ?
          AND status NOT IN ('archived', 'sent_external', 'cancelled')
        ORDER BY id DESC
        LIMIT 1
        """,
        (contact_id,),
    ).fetchone()
    if active:
        draft_id = int(active["id"])
        log_contact_event(
            conn,
            contact_id,
            "draft_returned_to_queue",
            {"summary": "Existing active draft kept in queue", "draft_id": draft_id},
        )
        return {
            "contact_id": contact_id,
            "draft_id": draft_id,
            "restored": True,
            "created": False,
            "reason": "",
        }

    archived = conn.execute(
        """
        SELECT id
        FROM drafts
        WHERE contact_id = ?
          AND status = 'archived'
        ORDER BY COALESCE(updated_at, created_at) DESC, id DESC
        LIMIT 1
        """,
        (contact_id,),
    ).fetchone()
    if archived:
        draft_id = int(archived["id"])
        conn.execute(
            """
            UPDATE drafts
            SET status = 'queued',
                updated_at = ?,
                imap_draft_saved = 0,
                imap_draft_folder = NULL,
                reason = COALESCE(NULLIF(?, ''), reason)
            WHERE id = ?
            """,
            (now, reason.strip() or "Returned to active queue", draft_id),
        )
        log_contact_event(
            conn,
            contact_id,
            "draft_returned_to_queue",
            {"summary": "Archived draft returned to queue", "draft_id": draft_id},
        )
        sync_outreach_threads(conn)
        dedupe_active_drafts(conn)
        return {
            "contact_id": contact_id,
            "draft_id": draft_id,
            "restored": True,
            "created": False,
            "reason": "",
        }

    thread_row = conn.execute("SELECT id FROM outreach_threads WHERE contact_id = ?", (contact_id,)).fetchone()
    if not thread_row:
        return {
            "contact_id": contact_id,
            "draft_id": None,
            "restored": False,
            "created": False,
            "reason": "No thread exists for this contact.",
        }
    thread = fetch_thread(conn, int(thread_row["id"]))
    if thread["thread_status"] not in {"new", "followup_due"}:
        return {
            "contact_id": contact_id,
            "draft_id": None,
            "restored": False,
            "created": False,
            "reason": f"Thread is not draftable while in state {thread['thread_status']}.",
        }
    contact = fetch_contact(conn, contact_id)
    content = generate_draft_content(contact, config)
    campaign_id = ensure_default_campaign(conn)
    cursor = conn.execute(
        """
        INSERT INTO drafts (
            contact_id, thread_id, campaign_id, created_at, updated_at, campaign_type, touch_type, reply_target_message_id,
            subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder, prompt_version, generation_cache_key, lint_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            contact_id,
            thread["id"],
            campaign_id,
            now,
            now,
            content.campaign_type,
            "followup_1" if thread["thread_status"] == "followup_due" else "first_touch",
            thread.get("last_message_id"),
            content.subject,
            content.body,
            "SEND",
            reason.strip() or "Returned to queue",
            "queued",
            0,
            None,
            content.prompt_version,
            content.generation_cache_key,
            json.dumps(content.lint, ensure_ascii=False),
        ),
    )
    draft_id = int(cursor.lastrowid)
    log_contact_event(
        conn,
        contact_id,
        "draft_returned_to_queue",
        {"summary": "New draft created when returning contact to queue", "draft_id": draft_id},
    )
    sync_outreach_threads(conn)
    dedupe_active_drafts(conn)
    return {
        "contact_id": contact_id,
        "draft_id": draft_id,
        "restored": False,
        "created": True,
        "reason": "",
    }


def set_decision_override(conn: sqlite3.Connection, contact_id: int, decision: str, reason: str) -> None:
    normalized_decision = decision.upper()
    conn.execute(
        """
        INSERT INTO decision_overrides (contact_id, decision, reason, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(contact_id) DO UPDATE SET
            decision = excluded.decision,
            reason = excluded.reason,
            updated_at = excluded.updated_at
        """,
        (contact_id, normalized_decision, reason.strip(), utc_now_iso()),
    )
    if normalized_decision in {"REVIEW", "HOLD"}:
        _archive_active_drafts_for_contact(
            conn,
            contact_id,
            f"Draft archived because decision changed to {normalized_decision}",
        )
    log_contact_event(conn, contact_id, "decision_override", {"summary": f"Override set to {normalized_decision}", "reason": reason.strip()})
    sync_outreach_threads(conn)
    conn.commit()


def clear_decision_override(conn: sqlite3.Connection, contact_id: int) -> None:
    conn.execute("DELETE FROM decision_overrides WHERE contact_id = ?", (contact_id,))
    log_contact_event(conn, contact_id, "decision_override_cleared", {"summary": "Decision override cleared"})
    sync_outreach_threads(conn)
    conn.commit()


def suppress_contact(conn: sqlite3.Connection, contact_id: int, reason: str) -> None:
    contact = fetch_contact(conn, contact_id)
    payload = {
        "email": normalize_email_literal(contact.get("email")) or None,
        "domain": (contact.get("domain") or "").strip().lower() or None,
        "organization": (contact.get("organization") or "").strip() or None,
        "reason": reason.strip() or "Suppressed from UI",
        "created_at": utc_now_iso(),
    }
    existing = None
    if payload["email"]:
        existing = conn.execute("SELECT id FROM suppression_list WHERE email = ?", (payload["email"],)).fetchone()
    elif payload["organization"]:
        existing = conn.execute("SELECT id FROM suppression_list WHERE organization = ?", (payload["organization"],)).fetchone()
    elif payload["domain"]:
        existing = conn.execute("SELECT id FROM suppression_list WHERE domain = ?", (payload["domain"],)).fetchone()
    if existing:
        conn.execute(
            "UPDATE suppression_list SET domain = ?, organization = ?, reason = ? WHERE id = ?",
            (payload["domain"], payload["organization"], payload["reason"], existing["id"]),
        )
    else:
        conn.execute(
            "INSERT INTO suppression_list (email, domain, organization, reason, created_at) VALUES (?, ?, ?, ?, ?)",
            (payload["email"], payload["domain"], payload["organization"], payload["reason"], payload["created_at"]),
        )
    _archive_active_drafts_for_contact(conn, contact_id, "Draft archived because contact was suppressed")
    log_contact_event(conn, contact_id, "suppressed", {"summary": "Contact suppressed", "reason": payload["reason"]})
    sync_outreach_threads(conn)
    conn.commit()


def unsuppress_contact(conn: sqlite3.Connection, contact_id: int) -> None:
    contact = fetch_contact(conn, contact_id)
    conn.execute(
        """
        DELETE FROM suppression_list
        WHERE email = ? OR domain = ? OR organization = ?
        """,
        (
            normalize_email_literal(contact.get("email")) or "",
            (contact.get("domain") or "").strip().lower(),
            (contact.get("organization") or "").strip(),
        ),
    )
    log_contact_event(conn, contact_id, "unsuppressed", {"summary": "Contact unsuppressed"})
    sync_outreach_threads(conn)
    conn.commit()


def mark_contact_bounced(conn: sqlite3.Connection, contact_id: int, reason: str = "") -> dict:
    contact = fetch_contact(conn, contact_id)
    thread_id = thread_id_for_contact(conn, contact_id)
    summary = reason.strip() or "Email bounced; use an alternate organization address before re-queueing."
    conn.execute(
        """
        INSERT INTO decision_overrides (contact_id, decision, reason, updated_at)
        VALUES (?, 'REVIEW', ?, ?)
        ON CONFLICT(contact_id) DO UPDATE SET
            decision = 'REVIEW',
            reason = excluded.reason,
            updated_at = excluded.updated_at
        """,
        (contact_id, summary, utc_now_iso()),
    )
    archived = _archive_active_drafts_for_contact(conn, contact_id, "Draft archived because the current contact email bounced")
    log_contact_event(
        conn,
        contact_id,
        "bounced",
        {
            "summary": "Contact marked bounced",
            "reason": summary,
            "archived_drafts": archived,
            "email": contact.get("email") or "",
            "thread_id": thread_id,
        },
    )
    sync_outreach_threads(conn)
    payload = _contact_recovery_payload(
        conn,
        contact_id,
        recommended_action="Choose an alternate organization email, then use Swap Email + Return To Queue.",
    )
    conn.commit()
    return {
        "contact_id": contact_id,
        "decision": "REVIEW",
        "current_contact_state": "bounced",
        "archived_drafts": archived,
        "archived_draft_count": archived,
        "reason": summary,
        "draftable": False,
        **payload,
    }


def log_manual_outreach(
    conn: sqlite3.Connection,
    contact_id: int,
    channel: str,
    subject: str,
    body: str,
    contact_url: str,
    notes: str = "",
    status: str = "submitted",
) -> None:
    created_at = utc_now_iso()
    _record_manual_outreach(
        conn,
        contact_id,
        channel=channel,
        subject=subject,
        body=body,
        contact_url=contact_url,
        notes=notes,
        status=status,
        created_at=created_at,
    )
    conn.commit()


def update_deal_tracker(
    conn: sqlite3.Connection,
    contact_id: int,
    *,
    stage: str,
    next_action: str = "",
    notes: str = "",
) -> dict:
    contact = fetch_contact(conn, contact_id)
    normalized_stage = (stage or "new").strip().lower() or "new"
    now = utc_now_iso()
    conn.execute(
        """
        INSERT INTO deal_tracker (contact_id, stage, next_action, notes, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(contact_id) DO UPDATE SET
            stage = excluded.stage,
            next_action = excluded.next_action,
            notes = excluded.notes,
            updated_at = excluded.updated_at
        """,
        (
            contact_id,
            normalized_stage,
            next_action.strip(),
            notes.strip(),
            now,
            now,
        ),
    )
    log_contact_event(
        conn,
        contact_id,
        "deal_tracker_updated",
        {
            "summary": f"Sales tracker updated to {normalized_stage.replace('_', ' ')}",
            "organization": contact.get("organization") or "",
            "stage": normalized_stage,
            "next_action": next_action.strip(),
        },
        occurred_at=now,
    )
    conn.commit()
    return {
        "contact_id": contact_id,
        "stage": normalized_stage,
        "next_action": next_action.strip(),
        "notes": notes.strip(),
        "updated_at": now,
    }


def _record_manual_outreach(
    conn: sqlite3.Connection,
    contact_id: int,
    *,
    channel: str,
    subject: str,
    body: str,
    contact_url: str,
    notes: str = "",
    status: str = "submitted",
    created_at: str | None = None,
) -> str:
    created_at = created_at or utc_now_iso()
    conn.execute(
        """
        INSERT INTO manual_outreach (contact_id, created_at, channel, subject, body, contact_url, notes, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            contact_id,
            created_at,
            channel,
            subject.strip(),
            body.strip(),
            contact_url.strip(),
            notes.strip(),
            status,
        ),
    )
    conn.execute(
        """
        INSERT INTO outreach_status (contact_id, last_contacted_at, times_contacted, last_subject, status, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(contact_id) DO UPDATE SET
            last_contacted_at = excluded.last_contacted_at,
            times_contacted = outreach_status.times_contacted + 1,
            last_subject = excluded.last_subject,
            updated_at = excluded.updated_at
        """,
        (contact_id, created_at, 1, subject.strip(), "contacted", created_at),
    )
    log_contact_event(
        conn,
        contact_id,
        "manual_outreach",
        {
            "summary": subject.strip() or f"Manual outreach via {channel}",
            "channel": channel,
            "contact_url": contact_url.strip(),
            "notes": notes.strip(),
        },
        occurred_at=created_at,
    )
    sync_outreach_threads(conn)
    return created_at


def submit_contact_form_draft(
    conn: sqlite3.Connection,
    draft_id: int,
    *,
    subject: str,
    body: str,
    contact_url: str = "",
    notes: str = "",
    status: str = "submitted",
) -> dict:
    draft = fetch_draft(conn, draft_id)
    thread = fetch_thread(conn, int(draft["thread_id"])) if draft.get("thread_id") else None
    source_contact_method = str((thread or {}).get("source_contact_method") or "")
    if source_contact_method != "contact_form":
        raise ValueError("This draft is not using the contact form workflow.")
    contact = fetch_contact(conn, int(draft["contact_id"]))
    url = (contact_url or thread.get("source_url") or contact.get("source_url") or "").strip()
    if not url:
        raise ValueError("A contact form page is required before this draft can be marked submitted.")
    lint = lint_draft_content(contact, str(draft.get("campaign_type") or "museum"), subject.strip(), body.strip())
    occurred_at = utc_now_iso()
    conn.execute(
        """
        UPDATE drafts
        SET subject = ?,
            body = ?,
            status = 'sent_external',
            updated_at = ?,
            imap_draft_saved = 0,
            imap_draft_folder = NULL,
            reason = ?,
            lint_json = ?,
            prompt_version = COALESCE(prompt_version, ?)
        WHERE id = ?
        """,
        (
            subject.strip(),
            body.strip(),
            occurred_at,
            "Contact form submitted manually from Draft Studio",
            json.dumps(lint, ensure_ascii=False),
            PROMPT_VERSION,
            draft_id,
        ),
    )
    _record_manual_outreach(
        conn,
        int(draft["contact_id"]),
        channel="contact_form",
        subject=subject,
        body=body,
        contact_url=url,
        notes=notes,
        status=status,
        created_at=occurred_at,
    )
    log_contact_event(
        conn,
        int(draft["contact_id"]),
        "contact_form_submitted",
        {
            "summary": "Contact form submitted from Draft Studio",
            "draft_id": draft_id,
            "contact_url": url,
            "status": status,
        },
        occurred_at=occurred_at,
    )
    sync_outreach_threads(conn)
    conn.commit()
    thread = fetch_thread(conn, int(draft["thread_id"])) if draft.get("thread_id") else None
    return {
        "draft_id": draft_id,
        "contact_id": int(draft["contact_id"]),
        "thread_id": int(draft["thread_id"]) if draft.get("thread_id") else None,
        "thread_status": (thread or {}).get("thread_status") or "",
        "status": "sent_external",
        "channel": "contact_form",
        "contact_url": url,
        "operator_state": "sent",
        "summary": "Contact form submission logged and reply monitoring is now active for this thread.",
    }


def auto_submit_contact_form_draft(
    conn: sqlite3.Connection,
    config,
    draft_id: int,
    *,
    dry_run: bool = False,
) -> dict:
    draft = fetch_draft(conn, draft_id)
    thread = fetch_thread(conn, int(draft["thread_id"])) if draft.get("thread_id") else None
    if str((thread or {}).get("source_contact_method") or "") != "contact_form":
        raise ValueError("This draft is not using the contact form workflow.")
    if str(draft.get("status") or "") == "sent_external":
        return {
            "draft_id": draft_id,
            "contact_id": int(draft["contact_id"]),
            "status": "skipped",
            "reason": "Contact form draft has already been logged as externally sent.",
        }
    contact = fetch_contact(conn, int(draft["contact_id"]))
    url = str((thread or {}).get("source_url") or contact.get("source_url") or draft.get("source_url") or "").strip()
    result = submit_contact_form_with_browser(
        contact,
        draft,
        config,
        contact_url=url,
        dry_run=dry_run,
    )
    status = str(result.get("status") or "")
    if status == "submitted":
        notes = json.dumps(
            {
                "mode": "autonomous_form_submit",
                "reason": result.get("reason") or "",
                "fields_filled": result.get("fields_filled") or [],
                "audit": result.get("audit") or {},
            },
            ensure_ascii=False,
        )
        logged = submit_contact_form_draft(
            conn,
            draft_id,
            subject=str(draft.get("subject") or ""),
            body=str(draft.get("body") or ""),
            contact_url=str(result.get("contact_url") or url),
            notes=notes,
            status="auto_submitted",
        )
        return {**result, **logged, "auto_submit_status": "submitted"}
    event_type = "contact_form_auto_submit_ready" if status == "dry_run_passed" else "contact_form_user_assistance"
    log_contact_event(
        conn,
        int(draft["contact_id"]),
        event_type,
        {
            "summary": result.get("reason") or "Contact form needs operator assistance.",
            "draft_id": draft_id,
            "contact_url": result.get("contact_url") or url,
            "status": status,
            "fields_filled": result.get("fields_filled") or [],
            "audit": result.get("audit") or {},
        },
    )
    conn.commit()
    return {
        "draft_id": draft_id,
        "contact_id": int(draft["contact_id"]),
        "thread_id": int(draft["thread_id"]) if draft.get("thread_id") else None,
        "status": status or "needs_user_assistance",
        "auto_submit_status": status or "needs_user_assistance",
        "reason": result.get("reason") or "Contact form needs operator assistance.",
        "requires_user_assistance": bool(result.get("requires_user_assistance")),
        "contact_url": result.get("contact_url") or url,
        "fields_filled": result.get("fields_filled") or [],
        "audit": result.get("audit") or {},
    }


def start_contact_form_assist(
    conn: sqlite3.Connection,
    draft_id: int,
    *,
    contact_url: str = "",
) -> dict:
    draft = fetch_draft(conn, draft_id)
    thread = fetch_thread(conn, int(draft["thread_id"])) if draft.get("thread_id") else None
    if str((thread or {}).get("source_contact_method") or "") != "contact_form":
        raise ValueError("This draft is not using the contact form workflow.")
    contact = fetch_contact(conn, int(draft["contact_id"]))
    url = (contact_url or (thread or {}).get("source_url") or contact.get("source_url") or "").strip()
    if not url:
        raise ValueError("A contact form page is required before starting assisted submission.")
    subject = str(draft.get("subject") or "").strip()
    body = str(draft.get("body") or "").strip()
    if not body:
        raise ValueError("Build or edit the form copy before starting assisted submission.")
    occurred_at = utc_now_iso()
    log_contact_event(
        conn,
        int(draft["contact_id"]),
        "contact_form_assist_started",
        {
            "summary": "Contact form opened for human-assisted submission",
            "draft_id": draft_id,
            "thread_id": int(draft["thread_id"]) if draft.get("thread_id") else None,
            "contact_url": url,
            "subject": subject,
        },
        occurred_at=occurred_at,
    )
    conn.execute(
        """
        UPDATE drafts
        SET updated_at = ?,
            reason = ?
        WHERE id = ?
        """,
        (occurred_at, "Contact form assisted-submit handoff started", draft_id),
    )
    conn.commit()
    return {
        "draft_id": draft_id,
        "contact_id": int(draft["contact_id"]),
        "thread_id": int(draft["thread_id"]) if draft.get("thread_id") else None,
        "contact_url": url,
        "subject": subject,
        "body": body,
        "form_pack": f"Subject: {subject}\n\nMessage:\n{body}",
        "status": "assist_started",
        "summary": "Form opened/prepared. After the human CAPTCHA/submission step, capture it with Capture Submitted Form.",
    }


def update_contact_fields(conn: sqlite3.Connection, contact_id: int, updates: dict[str, str]) -> dict:
    return _apply_contact_updates(conn, contact_id, updates, summary="Contact fields updated", commit=True)


def archive_draft(conn: sqlite3.Connection, draft_id: int, reason: str = "") -> dict:
    draft = fetch_draft(conn, draft_id)
    summary = reason.strip() or "Draft archived from Draft Studio"
    conn.execute(
        """
        UPDATE drafts
        SET status = 'archived',
            updated_at = ?,
            imap_draft_saved = 0,
            imap_draft_folder = NULL,
            reason = COALESCE(NULLIF(?, ''), reason)
        WHERE id = ?
        """,
        (utc_now_iso(), summary, draft_id),
    )
    log_contact_event(
        conn,
        draft["contact_id"],
        "draft_archived",
        {"summary": summary, "draft_id": draft_id, "previous_status": draft["status"]},
    )
    sync_outreach_threads(conn)
    conn.commit()
    return fetch_draft(conn, draft_id)


def remove_draft_from_queue(conn: sqlite3.Connection, draft_id: int, reason: str = "") -> dict:
    draft = fetch_draft(conn, draft_id)
    contact_id = int(draft["contact_id"])
    contact = fetch_contact(conn, contact_id)
    if contact.get("missing_email") == 1 and not contact.get("email"):
        suppress_contact(conn, contact_id, reason or "Contact form failed and no email options exist")
        return fetch_draft(conn, draft_id)
    return archive_draft(conn, draft_id, reason or "Draft removed from active queue")


def move_draft_to_review(conn: sqlite3.Connection, draft_id: int, reason: str = "") -> dict:
    draft = fetch_draft(conn, draft_id)
    set_decision_override(conn, int(draft["contact_id"]), "REVIEW", reason or "Moved to review from Draft Studio")
    return {"draft_id": draft_id, "contact_id": int(draft["contact_id"]), "decision": "REVIEW"}


def hold_draft(conn: sqlite3.Connection, draft_id: int, reason: str = "") -> dict:
    draft = fetch_draft(conn, draft_id)
    set_decision_override(conn, int(draft["contact_id"]), "HOLD", reason or "Held from Draft Studio")
    return {"draft_id": draft_id, "contact_id": int(draft["contact_id"]), "decision": "HOLD"}


def return_contact_to_queue(conn: sqlite3.Connection, config, contact_id: int, reason: str = "") -> dict:
    bounce = contact_bounce_status(conn, contact_id)
    if bounce.get("is_bounced"):
        result = {
            "contact_id": contact_id,
            "draft_id": None,
            "restored": False,
            "created": False,
            "reason": "This contact is marked bounced. Choose an alternate email and use Swap Email + Return To Queue.",
            "operator_state": "bounced",
        }
        result.update(
            _contact_recovery_payload(
                conn,
                contact_id,
                recommended_action="Choose an alternate organization email, then use Swap Email + Return To Queue.",
            )
        )
        conn.commit()
        return result

    existing_override = _current_override(conn, contact_id)
    if existing_override is not None:
        conn.execute("DELETE FROM decision_overrides WHERE contact_id = ?", (contact_id,))
        sync_outreach_threads(conn)
    result = _queue_contact_after_override_cleared(conn, config, contact_id, reason)
    if not result.get("draft_id") and existing_override is not None:
        _restore_override(conn, contact_id, existing_override)
        sync_outreach_threads(conn)
    result.update(
        _contact_recovery_payload(
            conn,
            contact_id,
            recommended_action="Return this contact to queue once the email and thread are ready.",
        )
    )
    result["operator_state"] = "queued" if result.get("draft_id") else "held"
    conn.commit()
    return result


def return_draft_to_queue(conn: sqlite3.Connection, config, draft_id: int, reason: str = "") -> dict:
    draft = fetch_draft(conn, draft_id)
    return return_contact_to_queue(conn, config, int(draft["contact_id"]), reason=reason)


def swap_contact_email_and_requeue(conn: sqlite3.Connection, config, contact_id: int, updates: dict[str, str], reason: str = "") -> dict:
    contact = fetch_contact(conn, contact_id)
    previous_email = normalize_email_literal(contact.get("email"))
    new_email = normalize_email_literal(updates.get("email"))
    if not new_email:
        raise ValueError("Choose or enter a replacement email before returning this contact to queue.")
    existing_override = _current_override(conn, contact_id)
    _apply_contact_updates(
        conn,
        contact_id,
        updates,
        summary="Contact fields updated for bounce recovery",
        commit=False,
    )
    if existing_override is not None:
        conn.execute("DELETE FROM decision_overrides WHERE contact_id = ?", (contact_id,))
    sync_outreach_threads(conn)
    result = _queue_contact_after_override_cleared(
        conn,
        config,
        contact_id,
        reason or "Returned to queue after replacing a bounced email",
    )
    if not result.get("draft_id"):
        _restore_override(conn, contact_id, existing_override)
        sync_outreach_threads(conn)
        result.update(
            _contact_recovery_payload(
                conn,
                contact_id,
                recommended_action="The email was updated, but this thread still is not draftable. Review the thread state before trying again.",
            )
        )
        result.update(
            {
                "new_email": new_email,
                "operator_state": "bounced",
                "reason": result.get("reason") or "Email updated, but the thread is not draftable yet.",
            }
        )
        conn.commit()
        return result

    log_contact_event(
        conn,
        contact_id,
        "bounce_recovered",
        {
            "summary": "Bounce recovered with alternate email",
            "old_email": previous_email or "",
            "new_email": new_email,
            "draft_id": result.get("draft_id"),
            "restored": bool(result.get("restored")),
            "created": bool(result.get("created")),
            "thread_id": thread_id_for_contact(conn, contact_id),
        },
    )
    result.update(
        _contact_recovery_payload(
            conn,
            contact_id,
            recommended_action=(
                "Draft restored to queue. Review it in Draft Studio before staging."
                if result.get("restored")
                else "New draft created and returned to queue. Review it in Draft Studio before staging."
            ),
        )
    )
    result.update(
        {
            "new_email": new_email,
            "operator_state": "queued",
            "reason": (
                "Draft restored to queue."
                if result.get("restored")
                else "New draft created and returned to queue."
            ),
        }
    )
    conn.commit()
    return result


def save_draft(conn: sqlite3.Connection, draft_id: int, subject: str, body: str, status: str = "edited") -> dict:
    draft = fetch_draft(conn, draft_id)
    contact = fetch_contact(conn, int(draft["contact_id"]))
    lint = lint_draft_content(contact, str(draft.get("campaign_type") or "museum"), subject.strip(), body.strip())
    conn.execute(
        """
        UPDATE drafts
        SET subject = ?, body = ?, status = ?, updated_at = ?, imap_draft_saved = 0, imap_draft_folder = NULL, lint_json = ?, prompt_version = COALESCE(prompt_version, ?)
        WHERE id = ?
        """,
        (subject.strip(), body.strip(), status, utc_now_iso(), json.dumps(lint, ensure_ascii=False), PROMPT_VERSION, draft_id),
    )
    log_contact_event(conn, draft["contact_id"], "draft_saved", {"summary": f"Draft {status}", "draft_id": draft_id, "status": status})
    conn.commit()
    return fetch_draft(conn, draft_id)


def approve_drafts(conn: sqlite3.Connection, draft_ids: list[int]) -> int:
    if not draft_ids:
        return 0
    placeholders = ",".join("?" for _ in draft_ids)
    conn.execute(
        f"UPDATE drafts SET status = 'approved', updated_at = ?, imap_draft_saved = 0, imap_draft_folder = NULL WHERE id IN ({placeholders})",
        (utc_now_iso(), *draft_ids),
    )
    for draft_id in draft_ids:
        draft = fetch_draft(conn, draft_id)
        log_contact_event(conn, draft["contact_id"], "draft_approved", {"summary": "Draft approved", "draft_id": draft_id})
    sync_outreach_threads(conn)
    conn.commit()
    return len(draft_ids)


def regenerate_draft(conn: sqlite3.Connection, config, draft_id: int) -> dict:
    draft = fetch_draft(conn, draft_id)
    contact = fetch_contact(conn, draft["contact_id"])
    current_cache_key = draft_generation_cache_key(contact, str(draft.get("campaign_type") or "museum"))
    if (
        draft.get("generation_cache_key") == current_cache_key
        and draft.get("prompt_version") == PROMPT_VERSION
        and str(draft.get("status") or "") not in {"edited"}
        and str(draft.get("subject") or "").strip()
        and str(draft.get("body") or "").strip()
    ):
        return fetch_draft(conn, draft_id)
    content = generate_draft_content(contact, config)
    return save_draft(conn, draft_id, content.subject, content.body, status="queued")


def update_reply_outcome(
    conn: sqlite3.Connection,
    contact_id: int,
    outcome: str,
    notes: str = "",
    followup_due_at: str = "",
    next_action: str = "",
) -> None:
    canonical_id = canonical_contact_id(conn, contact_id)
    thread_id = thread_id_for_contact(conn, canonical_id)
    now = utc_now_iso()
    if outcome:
        _archive_active_drafts_for_contact(
            conn,
            canonical_id,
            f"Draft archived because the contact reply was marked {outcome}",
        )
    existing = conn.execute("SELECT id FROM outreach_status WHERE contact_id = ?", (canonical_id,)).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE outreach_status
            SET reply_outcome = ?, followup_due_at = ?, next_action = ?, last_reviewed_at = ?, updated_at = ?, status = ?
            WHERE contact_id = ?
            """,
            (
                outcome,
                followup_due_at or None,
                next_action.strip(),
                now,
                now,
                "responded" if outcome != "closed" else "closed",
                canonical_id,
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO outreach_status (
                contact_id, last_contacted_at, times_contacted, last_subject, status, cooldown_until,
                duplicate_risk, reply_outcome, followup_due_at, next_action, last_reviewed_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                canonical_id,
                None,
                0,
                "",
                "responded" if outcome != "closed" else "closed",
                None,
                "none",
                outcome,
                followup_due_at or None,
                next_action.strip(),
                now,
                now,
            ),
        )
    if thread_id:
        conn.execute(
            "UPDATE response_matches SET outcome = ?, notes = ? WHERE thread_id = ?",
            (outcome, notes.strip(), thread_id),
        )
    else:
        conn.execute(
            "UPDATE response_matches SET outcome = ?, notes = ? WHERE COALESCE(canonical_contact_id, contact_id) = ?",
            (outcome, notes.strip(), canonical_id),
        )
    log_contact_event(
        conn,
        canonical_id,
        "reply_outcome",
        {
            "summary": f"Reply marked {outcome}",
            "outcome": outcome,
            "notes": notes.strip(),
            "followup_due_at": followup_due_at,
            "next_action": next_action.strip(),
        },
    )
    sync_outreach_threads(conn)
    conn.commit()


def _confirm_response_review_mapping(
    conn: sqlite3.Connection,
    *,
    review_id: int,
    contact_id: int,
    thread_id: int | None,
    matched_by: str,
    match_reason: str,
) -> dict:
    review = conn.execute("SELECT * FROM inbound_reply_reviews WHERE id = ?", (review_id,)).fetchone()
    if review is None:
        raise KeyError(f"Missing response_review_id={review_id}")
    inbox_row = conn.execute("SELECT * FROM inbox_messages WHERE id = ?", (int(review["inbox_message_id"]),)).fetchone()
    if inbox_row is None:
        raise KeyError(f"Missing inbox_message_id={review['inbox_message_id']}")
    canonical_id = canonical_contact_id(conn, contact_id)
    resolved_thread_id = thread_id or thread_id_for_contact(conn, canonical_id)
    conn.execute("DELETE FROM response_matches WHERE inbox_message_id = ?", (int(review["inbox_message_id"]),))
    conn.execute(
        """
        INSERT INTO response_matches (
            contact_id, canonical_contact_id, thread_id, inbox_message_id, matched_by,
            match_confidence, match_reason, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            canonical_id,
            canonical_id,
            resolved_thread_id,
            int(review["inbox_message_id"]),
            matched_by,
            "manual",
            match_reason.strip(),
            utc_now_iso(),
        ),
    )
    try:
        outcome, notes = _classify_matched_reply(conn, None, canonical_id, inbox_row)
    except Exception:
        outcome, notes = ("", "")
    if outcome:
        conn.execute(
            "UPDATE response_matches SET outcome = ?, notes = ? WHERE inbox_message_id = ?",
            (outcome, notes, int(review["inbox_message_id"])),
        )
    conn.execute(
        """
        UPDATE inbound_reply_reviews
        SET candidate_contact_id = ?,
            candidate_thread_id = ?,
            canonical_contact_id = ?,
            matched_by = ?,
            match_reason = ?,
            match_confidence = 'manual',
            review_state = 'confirmed',
            updated_at = ?
        WHERE id = ?
        """,
        (contact_id, resolved_thread_id, canonical_id, matched_by, match_reason.strip(), utc_now_iso(), review_id),
    )
    log_contact_event(
        conn,
        canonical_id,
        "reply_match_confirmed",
        {
            "summary": "Reply match confirmed from review queue",
            "review_id": review_id,
            "thread_id": resolved_thread_id,
            "inbox_message_id": int(review["inbox_message_id"]),
        },
        occurred_at=inbox_row["received_at"],
    )
    sync_outreach_threads(conn)
    conn.commit()
    return {"review_id": review_id, "contact_id": canonical_id, "thread_id": resolved_thread_id, "outcome": outcome}


def confirm_response_review(conn: sqlite3.Connection, review_id: int) -> dict:
    review = conn.execute("SELECT * FROM inbound_reply_reviews WHERE id = ?", (review_id,)).fetchone()
    if review is None:
        raise KeyError(f"Missing response_review_id={review_id}")
    contact_id = int(review["candidate_contact_id"] or review["canonical_contact_id"] or 0)
    if not contact_id:
        raise ValueError("This reply has no proposed contact to confirm. Use remap instead.")
    return _confirm_response_review_mapping(
        conn,
        review_id=review_id,
        contact_id=contact_id,
        thread_id=int(review["candidate_thread_id"]) if review["candidate_thread_id"] else None,
        matched_by="manual_confirm",
        match_reason="Operator confirmed the proposed reply mapping.",
    )


def remap_response_review(conn: sqlite3.Connection, review_id: int, contact_id: int | None = None, thread_id: int | None = None) -> dict:
    if not contact_id and not thread_id:
        raise ValueError("contact_id or thread_id is required to remap a reply.")
    resolved_contact_id = contact_id
    resolved_thread_id = thread_id
    if resolved_thread_id and not resolved_contact_id:
        resolved_contact_id = int(fetch_thread(conn, int(resolved_thread_id))["contact_id"])
    if resolved_contact_id and not resolved_thread_id:
        resolved_thread_id = thread_id_for_contact(conn, int(resolved_contact_id))
    if not resolved_contact_id:
        raise ValueError("Unable to resolve a contact for this remap request.")
    return _confirm_response_review_mapping(
        conn,
        review_id=review_id,
        contact_id=int(resolved_contact_id),
        thread_id=int(resolved_thread_id) if resolved_thread_id else None,
        matched_by="manual_remap",
        match_reason="Operator remapped the reply to a different CRM thread.",
    )


def reject_response_review(conn: sqlite3.Connection, review_id: int, notes: str = "") -> dict:
    review = conn.execute("SELECT * FROM inbound_reply_reviews WHERE id = ?", (review_id,)).fetchone()
    if review is None:
        raise KeyError(f"Missing response_review_id={review_id}")
    conn.execute(
        """
        UPDATE inbound_reply_reviews
        SET review_state = 'rejected',
            review_notes = COALESCE(NULLIF(?, ''), review_notes),
            updated_at = ?
        WHERE id = ?
        """,
        (notes.strip(), utc_now_iso(), review_id),
    )
    conn.commit()
    return {"review_id": review_id, "review_state": "rejected"}


def promote_discovery_candidate(conn: sqlite3.Connection, config, candidate_id: int) -> dict:
    candidate = conn.execute("SELECT * FROM discovery_candidates WHERE id = ?", (candidate_id,)).fetchone()
    if candidate is None:
        raise KeyError(f"Missing candidate_id={candidate_id}")
    payload = dict(candidate)
    promoted_contact_id = payload.get("promoted_contact_id")
    if payload.get("state") == "promoted" and promoted_contact_id:
        contact_id = int(promoted_contact_id)
    else:
        contact_id = None
    raw_email = normalize_email_literal(payload.get("email"))
    contact_form_candidate = _is_contact_form_placeholder(raw_email)
    email = "" if contact_form_candidate else raw_email
    if not email and not contact_form_candidate:
        raise ValueError("Add a direct email to this lead before promoting it into the outreach pipeline.")
    organization_key = normalize_organization(payload.get("organization"))
    candidate_domain = (
        payload.get("domain")
        or extract_domain(email)
        or extract_domain_from_url(payload.get("website_url") or payload.get("source_url"))
    ).strip().lower()
    payload["source"] = "discovery_candidate"
    payload["notes"] = payload.get("evidence_snippet") or payload.get("decision_reason") or ""
    payload["email"] = email
    payload["missing_email"] = 1 if contact_form_candidate else 0
    payload["source_url"] = payload.get("source_url") or payload.get("website_url") or ""
    if contact_id is None:
        conflict = outreach_conflict_status(
            conn,
            email=email,
            domain=candidate_domain,
            organization=payload.get("organization", ""),
            source_url=payload.get("source_url", ""),
        )
        if conflict["blocked"]:
            reason = str(conflict["reason"] or "organization already contacted")
            state = "suppressed" if reason.startswith("suppressed") or "declined" in reason else "reviewed_skip"
            conn.execute(
                """
                UPDATE discovery_candidates
                SET state = ?,
                    decision = ?,
                    decision_reason = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (state, "rejected" if state == "suppressed" else "reviewed", reason, utc_now_iso(), candidate_id),
            )
            conn.commit()
            raise ValueError(reason)
        contact_id, _ = upsert_contact(conn, payload, config.plus_address_domains)
        conn.execute(
            """
            UPDATE discovery_candidates
            SET decision = 'promoted', state = 'promoted', decision_reason = ?, promoted_contact_id = ?, updated_at = ?
            WHERE id = ?
            """,
            ("Promoted from candidate inbox", contact_id, utc_now_iso(), candidate_id),
        )
        sibling_rows = conn.execute(
            """
            SELECT id, organization, domain
            FROM discovery_candidates
            WHERE id != ?
              AND state NOT IN ('promoted', 'reviewed', 'junk')
            """,
            (candidate_id,),
        ).fetchall()
        sibling_ids: list[int] = []
        for row in sibling_rows:
            same_domain = candidate_domain and (row["domain"] or "").strip().lower() == candidate_domain
            same_org = organization_key and normalize_organization(row["organization"]) == organization_key
            if same_domain or same_org:
                sibling_ids.append(int(row["id"]))
        if sibling_ids:
            placeholders = ",".join("?" for _ in sibling_ids)
            conn.execute(
                f"""
            UPDATE discovery_candidates
            SET state = 'reviewed',
                decision = 'reviewed',
                decision_reason = ?,
                updated_at = ?
            WHERE id IN ({placeholders})
            """,
                (
                    "Organization already promoted into the outreach pipeline; sibling lead archived from the active queue",
                    utc_now_iso(),
                    *sibling_ids,
                ),
            )
    sync_outreach_threads(conn)
    thread = fetch_thread(conn, conn.execute("SELECT id FROM outreach_threads WHERE contact_id = ?", (contact_id,)).fetchone()["id"])
    active_draft = conn.execute(
        """
        SELECT id
        FROM drafts
        WHERE contact_id = ?
          AND status NOT IN ('archived', 'sent_external', 'cancelled')
        LIMIT 1
        """,
        (contact_id,),
    ).fetchone()
    draft_id = int(active_draft["id"]) if active_draft else None
    warning = ""
    if not active_draft and thread["thread_status"] in {"new", "followup_due"}:
        try:
            campaign_id = ensure_default_campaign(conn)
            contact = fetch_contact(conn, contact_id)
            content = generate_draft_content(contact, config)
            cursor = conn.execute(
                """
                INSERT INTO drafts (
                    contact_id, thread_id, campaign_id, created_at, updated_at, campaign_type, touch_type, reply_target_message_id,
                    subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder, prompt_version, generation_cache_key, lint_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    contact_id,
                    thread["id"],
                    campaign_id,
                    utc_now_iso(),
                    utc_now_iso(),
                    content.campaign_type,
                    "followup_1" if thread["thread_status"] == "followup_due" else "first_touch",
                    thread.get("last_message_id"),
                    content.subject,
                    content.body,
                    "SEND",
                    "Promoted from Discovery Lab",
                    "queued",
                    0,
                    None,
                    content.prompt_version,
                    content.generation_cache_key,
                    json.dumps(content.lint, ensure_ascii=False),
                ),
            )
            draft_id = int(cursor.lastrowid)
            log_contact_event(
                conn,
                contact_id,
                "draft_generated",
                {"summary": "Draft created immediately after candidate promotion", "candidate_id": candidate_id, "draft_id": draft_id},
            )
        except (LLMError, LLMCooldownError, LLMConfigurationError) as exc:
            warning = str(exc)
            log_contact_event(
                conn,
                contact_id,
                "draft_generation_blocked",
                {"summary": "Candidate promoted but draft generation was blocked", "candidate_id": candidate_id, "warning": warning},
            )
    log_contact_event(conn, contact_id, "candidate_promoted", {"summary": "Promoted from discovery candidate", "candidate_id": candidate_id})
    sync_outreach_threads(conn)
    dedupe_active_drafts(conn)
    conn.commit()
    return {
        "candidate_id": candidate_id,
        "contact_id": contact_id,
        "draft_id": draft_id,
        "draft_created": bool(draft_id),
        "warning": warning,
        "source_contact_method": thread.get("source_contact_method") or ("contact_form" if contact_form_candidate else "email"),
        "delivery_mode": "contact_form" if (thread.get("source_contact_method") == "contact_form" or contact_form_candidate) else "email",
    }


def reject_discovery_candidate(conn: sqlite3.Connection, candidate_id: int, reason: str, decision: str = "rejected") -> None:
    conn.execute(
        """
        UPDATE discovery_candidates
        SET decision = ?, state = ?, decision_reason = ?, updated_at = ?
        WHERE id = ?
        """,
        (decision, _decision_to_state(decision), reason.strip(), utc_now_iso(), candidate_id),
    )
    conn.commit()


def update_discovery_candidate_state(conn: sqlite3.Connection, candidate_id: int, state: str, reason: str = "") -> None:
    normalized = (state or "pending").strip().lower()
    decision = _state_to_decision(normalized)
    conn.execute(
        """
        UPDATE discovery_candidates
        SET state = ?, decision = ?, decision_reason = COALESCE(NULLIF(?, ''), decision_reason), updated_at = ?
        WHERE id = ?
        """,
        (normalized, decision, reason.strip(), utc_now_iso(), candidate_id),
    )
    conn.commit()


def update_discovery_candidate_notes(conn: sqlite3.Connection, candidate_id: int, notes: str) -> None:
    conn.execute(
        "UPDATE discovery_candidates SET review_notes = ?, updated_at = ? WHERE id = ?",
        ((notes or "").strip(), utc_now_iso(), candidate_id),
    )
    conn.commit()


def update_discovery_candidate_fields(conn: sqlite3.Connection, candidate_id: int, updates: dict[str, str]) -> dict:
    candidate = conn.execute("SELECT * FROM discovery_candidates WHERE id = ?", (candidate_id,)).fetchone()
    if candidate is None:
        raise KeyError(f"Missing candidate_id={candidate_id}")
    row = dict(candidate)
    email = normalize_email_literal(updates.get("email", row.get("email")))
    source_url = (updates.get("source_url", row.get("source_url")) or "").strip()
    website_url = source_url or (row.get("website_url") or "").strip()
    domain = extract_domain(email) or (row.get("domain") or "").strip().lower()
    website_label = row.get("website_label") or domain or "website"
    if website_url and "://" in website_url:
        try:
            hostname = website_url.split("://", 1)[1].split("/", 1)[0].lower()
            website_label = hostname.removeprefix("www.") or website_label
        except Exception:
            pass
    conn.execute(
        """
        UPDATE discovery_candidates
        SET email = ?,
            contact_name = ?,
            organization = ?,
            category = ?,
            subcategory = ?,
            source_url = ?,
            website_url = ?,
            website_label = ?,
            domain = ?,
            review_notes = ?,
            updated_at = ?,
            last_seen_at = COALESCE(last_seen_at, ?)
        WHERE id = ?
        """,
        (
            email,
            (updates.get("contact_name", row.get("contact_name")) or "").strip(),
            (updates.get("organization", row.get("organization")) or "").strip(),
            (updates.get("category", row.get("category")) or "").strip(),
            (updates.get("subcategory", row.get("subcategory")) or "").strip(),
            source_url,
            website_url,
            website_label,
            domain,
            (updates.get("review_notes", row.get("review_notes")) or "").strip(),
            utc_now_iso(),
            utc_now_iso(),
            candidate_id,
        ),
    )
    refreshed = dict(conn.execute("SELECT * FROM discovery_candidates WHERE id = ?", (candidate_id,)).fetchone())
    conn.commit()
    return refreshed


def mark_discovery_candidate_contact_form(conn: sqlite3.Connection, candidate_id: int, reason: str = "") -> dict:
    candidate = conn.execute("SELECT * FROM discovery_candidates WHERE id = ?", (candidate_id,)).fetchone()
    if candidate is None:
        raise KeyError(f"Missing candidate_id={candidate_id}")
    row = dict(candidate)
    source_url = (row.get("source_url") or row.get("website_url") or "").strip()
    if not source_url:
        raise ValueError("Add a validation page before marking this lead as a contact form.")
    notes = (row.get("review_notes") or "").strip()
    marker_note = reason.strip() or "Marked as a contact-form-only lead during discovery review."
    if marker_note and marker_note not in notes:
        notes = f"{notes}\n{marker_note}".strip() if notes else marker_note
    conn.execute(
        """
        UPDATE discovery_candidates
        SET email = 'contact form',
            domain = COALESCE(NULLIF(domain, ''), ?),
            review_notes = ?,
            updated_at = ?,
            last_seen_at = COALESCE(last_seen_at, ?)
        WHERE id = ?
        """,
        (
            extract_domain_from_url(source_url),
            notes,
            utc_now_iso(),
            utc_now_iso(),
            candidate_id,
        ),
    )
    refreshed = dict(conn.execute("SELECT * FROM discovery_candidates WHERE id = ?", (candidate_id,)).fetchone())
    conn.commit()
    return refreshed


def add_discovery_org_contact(conn: sqlite3.Connection, candidate_id: int, updates: dict[str, str]) -> dict:
    candidate = conn.execute("SELECT * FROM discovery_candidates WHERE id = ?", (candidate_id,)).fetchone()
    if candidate is None:
        raise KeyError(f"Missing candidate_id={candidate_id}")
    row = dict(candidate)
    email = normalize_email_literal(updates.get("email"))
    if not email:
        raise ValueError("An email address is required to add an organization contact.")
    normalized_email = normalize_email(email, set())
    existing_candidate = conn.execute(
        """
        SELECT id
        FROM discovery_candidates
        WHERE LOWER(COALESCE(email, '')) = ?
        LIMIT 1
        """,
        (normalized_email.lower(),),
    ).fetchone()
    if existing_candidate:
        raise ValueError("That email already exists in Discovery Lab.")

    organization = (updates.get("organization") or row.get("organization") or "").strip()
    source_url = (updates.get("source_url") or row.get("source_url") or "").strip()
    if not source_url:
        raise ValueError("A source URL is required to add an organization contact.")
    website_url = source_url or (row.get("website_url") or "").strip()
    domain = extract_domain(email) or (row.get("domain") or "").strip().lower()
    website_label = row.get("website_label") or domain or "website"
    if website_url and "://" in website_url:
        try:
            hostname = website_url.split("://", 1)[1].split("/", 1)[0].lower()
            website_label = hostname.removeprefix("www.") or website_label
        except Exception:
            pass

    state = str(row.get("state") or "pending").strip().lower() or "pending"
    decision = str(row.get("decision") or "pending").strip().lower() or "pending"
    if state in {"promoted", "reviewed", "reviewed_skip", "junk", "suppressed"}:
        state = "pending"
    if decision in {"promoted", "reviewed", "rejected"}:
        decision = "pending"

    now = utc_now_iso()
    cursor = conn.execute(
        """
        INSERT INTO discovery_candidates (
            run_id, keyword, source_type, source_name, organization, contact_name, email, domain, category, subcategory,
            source_url, website_url, website_label, evidence_snippet, confidence_score, auto_outcome, decision,
            decision_reason, review_notes, state, promoted_contact_id, created_at, updated_at, last_seen_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            row.get("run_id"),
            row.get("keyword") or "",
            row.get("source_type") or "",
            row.get("source_name") or "",
            organization,
            (updates.get("contact_name") or "").strip(),
            email,
            domain,
            (updates.get("category") or row.get("category") or "").strip(),
            (updates.get("subcategory") or row.get("subcategory") or "").strip(),
            source_url,
            website_url,
            website_label,
            row.get("evidence_snippet") or "Manual org contact added during discovery review",
            int(row.get("confidence_score") or 0),
            row.get("auto_outcome") or "review_candidate",
            decision,
            row.get("decision_reason") or "Manual org contact added during discovery review",
            (updates.get("review_notes") or "").strip(),
            state,
            None,
            now,
            now,
            now,
        ),
    )
    new_id = int(cursor.lastrowid)
    refreshed = dict(conn.execute("SELECT * FROM discovery_candidates WHERE id = ?", (new_id,)).fetchone())
    conn.commit()
    return refreshed


def suppress_discovery_organization(conn: sqlite3.Connection, organization: str, domain: str = "", reason: str = "") -> int:
    organization = (organization or "").strip()
    domain = (domain or "").strip().lower()
    reason = reason.strip() or "Organization suppressed from Discovery Lab"
    if not organization and not domain:
        raise ValueError("organization or domain is required")

    existing = None
    if organization:
        rows = conn.execute("SELECT id, organization FROM suppression_list WHERE organization IS NOT NULL AND organization != ''").fetchall()
        wanted = normalize_organization(organization)
        for row in rows:
            if normalize_organization(row["organization"]) == wanted:
                existing = row["id"]
                break
    if existing is None and domain:
        row = conn.execute("SELECT id FROM suppression_list WHERE domain = ?", (domain,)).fetchone()
        existing = row["id"] if row else None

    if existing:
        conn.execute(
            "UPDATE suppression_list SET domain = COALESCE(NULLIF(?, ''), domain), organization = COALESCE(NULLIF(?, ''), organization), reason = ? WHERE id = ?",
            (domain, organization, reason, existing),
        )
    else:
        conn.execute(
            "INSERT INTO suppression_list (email, domain, organization, reason, created_at) VALUES (?, ?, ?, ?, ?)",
            (None, domain or None, organization or None, reason, utc_now_iso()),
        )

    affected_ids: set[int] = set()
    if domain:
        rows = conn.execute(
            "SELECT id FROM discovery_candidates WHERE LOWER(COALESCE(domain, '')) = ?",
            (domain,),
        ).fetchall()
        affected_ids.update(int(row["id"]) for row in rows)
    if organization:
        wanted = normalize_organization(organization)
        if wanted:
            rows = conn.execute(
                "SELECT id, organization FROM discovery_candidates WHERE organization IS NOT NULL AND organization != ''"
            ).fetchall()
            for row in rows:
                if normalize_organization(row["organization"]) == wanted:
                    affected_ids.add(int(row["id"]))

    if not affected_ids:
        conn.commit()
        return 0

    placeholders = ",".join("?" for _ in affected_ids)
    conn.execute(
        f"""
        UPDATE discovery_candidates
        SET state = 'junk',
            decision = 'rejected',
            decision_reason = ?,
            updated_at = ?
        WHERE id IN ({placeholders})
        """,
        (reason, utc_now_iso(), *sorted(affected_ids)),
    )
    conn.commit()
    return len(affected_ids)


def review_discovery_organization(conn: sqlite3.Connection, organization: str, domain: str = "", reason: str = "") -> int:
    organization = (organization or "").strip()
    domain = (domain or "").strip().lower()
    reason = reason.strip() or "Organization reviewed and cleared from the active Discovery Lab queue"
    if not organization and not domain:
        raise ValueError("organization or domain is required")

    affected_ids: set[int] = set()
    if domain:
        rows = conn.execute(
            "SELECT id FROM discovery_candidates WHERE LOWER(COALESCE(domain, '')) = ?",
            (domain,),
        ).fetchall()
        affected_ids.update(int(row["id"]) for row in rows)
    if organization:
        wanted = normalize_organization(organization)
        if wanted:
            rows = conn.execute(
                "SELECT id, organization FROM discovery_candidates WHERE organization IS NOT NULL AND organization != ''"
            ).fetchall()
            for row in rows:
                if normalize_organization(row["organization"]) == wanted:
                    affected_ids.add(int(row["id"]))

    if not affected_ids:
        conn.commit()
        return 0

    placeholders = ",".join("?" for _ in affected_ids)
    conn.execute(
        f"""
        UPDATE discovery_candidates
        SET state = 'reviewed',
            decision = 'reviewed',
            decision_reason = ?,
            updated_at = ?
        WHERE id IN ({placeholders})
          AND state NOT IN ('promoted', 'junk')
        """,
        (reason, utc_now_iso(), *sorted(affected_ids)),
    )
    conn.commit()
    return len(affected_ids)


def _state_to_decision(state: str) -> str:
    mapping = {
        "pending": "pending",
        "researching": "pending",
        "shortlist": "shortlist",
        "ready_to_promote": "shortlist",
        "retry_later": "deferred",
        "reviewed_keep": "reviewed",
        "reviewed": "reviewed",
        "reviewed_skip": "reviewed",
        "junk": "rejected",
        "suppressed": "rejected",
        "promoted": "promoted",
    }
    return mapping.get(state, "pending")


def _decision_to_state(decision: str) -> str:
    mapping = {
        "pending": "pending",
        "shortlist": "shortlist",
        "deferred": "retry_later",
        "reviewed": "reviewed",
        "rejected": "junk",
        "discarded": "junk",
        "promoted": "promoted",
    }
    return mapping.get((decision or "").strip().lower(), "pending")


def merge_contacts(conn: sqlite3.Connection, source_contact_id: int, target_contact_id: int, plus_domains: set[str]) -> int:
    if source_contact_id == target_contact_id:
        raise ValueError("Cannot merge a contact into itself")
    source = fetch_contact(conn, source_contact_id)
    target = fetch_contact(conn, target_contact_id)
    merged_payload = target.copy()
    for key in ("contact_name", "organization", "category", "subcategory", "source_url", "location", "notes", "email"):
        if not merged_payload.get(key) and source.get(key):
            merged_payload[key] = source[key]
    upsert_contact(conn, merged_payload, plus_domains)
    for table_name, column_name in (
        ("drafts", "contact_id"),
        ("review_results", "contact_id"),
        ("outreach_status", "contact_id"),
        ("response_matches", "contact_id"),
        ("manual_outreach", "contact_id"),
        ("decision_overrides", "contact_id"),
        ("contact_events", "contact_id"),
    ):
        conn.execute(f"UPDATE {table_name} SET {column_name} = ? WHERE {column_name} = ?", (target_contact_id, source_contact_id))
    conn.execute(
        "UPDATE discovery_candidates SET promoted_contact_id = ? WHERE promoted_contact_id = ?",
        (target_contact_id, source_contact_id),
    )
    conn.execute("DELETE FROM contacts WHERE id = ?", (source_contact_id,))
    log_contact_event(conn, target_contact_id, "contact_merged", {"summary": "Merged duplicate contact", "merged_contact_id": source_contact_id})
    sync_outreach_threads(conn)
    conn.commit()
    return target_contact_id


def queue_followup_touch(conn: sqlite3.Connection, thread_id: int) -> int | None:
    thread = fetch_thread(conn, thread_id)
    existing = conn.execute(
        """
        SELECT id
        FROM drafts
        WHERE thread_id = ? AND touch_type = 'followup_1' AND status IN ('queued', 'edited', 'approved', 'staged')
        LIMIT 1
        """,
        (thread_id,),
    ).fetchone()
    if existing:
        return int(existing["id"])
    if thread["thread_status"] not in {"followup_due", "sent_first_touch"}:
        return None
    conn.execute(
        """
        UPDATE outreach_threads
        SET thread_status = 'followup_due', next_followup_due_at = COALESCE(next_followup_due_at, ?), updated_at = ?
        WHERE id = ?
        """,
        (utc_now_iso(), utc_now_iso(), thread_id),
    )
    log_contact_event(conn, int(thread["contact_id"]), "followup_queued", {"summary": "Thread marked for follow-up", "thread_id": thread_id})
    conn.commit()
    return None


def classify_thread_reply(
    conn: sqlite3.Connection,
    thread_id: int,
    outcome: str,
    notes: str = "",
    followup_due_at: str = "",
    next_action: str = "",
) -> None:
    thread = fetch_thread(conn, thread_id)
    update_reply_outcome(
        conn,
        canonical_contact_id(conn, int(thread["contact_id"])),
        outcome,
        notes=notes,
        followup_due_at=followup_due_at,
        next_action=next_action,
    )


def close_thread(conn: sqlite3.Connection, thread_id: int) -> None:
    thread = fetch_thread(conn, thread_id)
    conn.execute(
        """
        UPDATE outreach_threads
        SET thread_status = 'closed', success_state = COALESCE(NULLIF(success_state, ''), 'neutral'), updated_at = ?
        WHERE id = ?
        """,
        (utc_now_iso(), thread_id),
    )
    log_contact_event(conn, int(thread["contact_id"]), "thread_closed", {"summary": "Thread closed", "thread_id": thread_id})
    conn.commit()


def reopen_thread(conn: sqlite3.Connection, thread_id: int) -> None:
    thread = fetch_thread(conn, thread_id)
    status = "replied" if thread.get("last_inbound_at") else "followup_due" if thread.get("next_followup_due_at") else "new"
    conn.execute(
        "UPDATE outreach_threads SET thread_status = ?, updated_at = ? WHERE id = ?",
        (status, utc_now_iso(), thread_id),
    )
    log_contact_event(conn, int(thread["contact_id"]), "thread_reopened", {"summary": "Thread reopened", "thread_id": thread_id})
    conn.commit()
