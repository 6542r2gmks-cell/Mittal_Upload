from __future__ import annotations

import logging
import sqlite3
import time
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from datetime import UTC, datetime, timedelta

from .email_parser import build_raw_hash, extract_body_snippet
from .db import (
    canonical_contact_id,
    clear_inbound_reply_review,
    log_ai_call,
    log_contact_event,
    sync_outreach_threads,
    thread_id_for_contact,
    upsert_inbound_reply_review,
)
from .imap_client import IMAPClient
from .normalize import (
    extract_domain,
    extract_domain_from_url,
    normalize_email,
    normalize_email_literal,
    normalize_organization,
    parse_display_name,
)
from .reply_filters import classify_low_confidence_reply, classify_reply_noise
from .reply_filters import detect_failed_delivery_notice, extract_failed_delivery_target
from .utils import compact_whitespace, utc_now_iso
from .llm import generate_text_with_metadata
from .sent_sync import archive_non_draftable_active_drafts

LOGGER = logging.getLogger(__name__)

SYNC_NAME = "inbox_mail"
OPT_OUT_KEYWORDS = (
    "unsubscribe",
    "remove me",
    "stop emailing",
    "do not contact",
    "please stop",
    "take me off",
)
DECLINE_KEYWORDS = (
    "not interested",
    "no thanks",
    "not a fit",
    "please remove",
    "stop reaching out",
    "stop contacting",
)
SAME_DOMAIN_RECENT_DAYS = 120


def _message_header_ids(value: str) -> list[str]:
    text = compact_whitespace(value or "")
    if not text:
        return []
    bracketed = [item.strip() for item in text.split() if item.strip().startswith("<") and item.strip().endswith(">")]
    return bracketed or [text]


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


def parse_inbox_message(raw_message: bytes, mailbox_folder: str) -> dict:
    message = BytesParser(policy=policy.default).parsebytes(raw_message)
    sender_name, sender_email = parse_display_name(message.get("From", ""))
    sender_email = normalize_email_literal(sender_email)
    received_at = utc_now_iso()
    if message.get("Date"):
        try:
            received_at = parsedate_to_datetime(message["Date"]).astimezone(UTC).replace(microsecond=0).isoformat()
        except Exception:
            received_at = utc_now_iso()
    return {
        "message_id": compact_whitespace(message.get("Message-ID", "")) or build_raw_hash(raw_message),
        "received_at": received_at,
        "subject": compact_whitespace(message.get("Subject", "")),
        "body_snippet": extract_body_snippet(message),
        "from_email": sender_email,
        "from_name": sender_name,
        "domain": extract_domain(sender_email),
        "in_reply_to": compact_whitespace(message.get("In-Reply-To", "")),
        "references_header": compact_whitespace(message.get("References", "")),
        "mailbox_folder": mailbox_folder,
        "raw_hash": build_raw_hash(raw_message),
    }


def _store_inbox_message(conn: sqlite3.Connection, payload: dict) -> int | None:
    existing = conn.execute("SELECT id FROM inbox_messages WHERE message_id = ? LIMIT 1", (payload["message_id"],)).fetchone()
    if existing:
        return None
    cursor = conn.execute(
        """
        INSERT INTO inbox_messages (
            message_id, received_at, subject, body_snippet, from_email, from_name,
            domain, in_reply_to, references_header, mailbox_folder, raw_hash, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            payload["message_id"],
            payload["received_at"],
            payload["subject"],
            payload["body_snippet"],
            payload["from_email"],
            payload["from_name"],
            payload["domain"],
            payload["in_reply_to"],
            payload["references_header"],
            payload["mailbox_folder"],
            payload["raw_hash"],
            utc_now_iso(),
        ),
    )
    return int(cursor.lastrowid)


def _reply_text_blob(inbox_row: sqlite3.Row) -> str:
    return compact_whitespace(
        " ".join(
            item
            for item in (
                inbox_row["subject"] or "",
                inbox_row["body_snippet"] or "",
            )
            if item
        )
    ).lower()


def _deterministic_reply_outcome(inbox_row: sqlite3.Row) -> tuple[str, str, str] | None:
    text = _reply_text_blob(inbox_row)
    for keyword in OPT_OUT_KEYWORDS:
        if keyword in text:
            return "declined", "explicit_opt_out", keyword
    for keyword in DECLINE_KEYWORDS:
        if keyword in text:
            return "declined", "keyword_decline", keyword
    return None


def _find_failed_delivery_contact(conn: sqlite3.Connection, failed_email: str, failed_local_part: str) -> tuple[int | None, str, str]:
    normalized_email = normalize_email_literal(failed_email)
    if normalized_email:
        row = conn.execute(
            """
            SELECT id
            FROM contacts
            WHERE normalized_email = ? OR email = ?
            LIMIT 1
            """,
            (normalized_email, normalized_email),
        ).fetchone()
        if row is not None:
            return int(row["id"]), normalized_email, "exact_email"

    local_part = (failed_local_part or "").strip().lower()
    if local_part:
        rows = conn.execute(
            """
            SELECT id, normalized_email
            FROM contacts
            WHERE instr(COALESCE(normalized_email, ''), '@') > 0
              AND lower(substr(normalized_email, 1, instr(normalized_email, '@') - 1)) = ?
            """,
            (local_part,),
        ).fetchall()
        if len(rows) == 1:
            return int(rows[0]["id"]), str(rows[0]["normalized_email"] or ""), "unique_local_part"

    return None, "", ""


def _handle_failed_delivery_notice(conn: sqlite3.Connection, inbox_row: sqlite3.Row) -> dict[str, object] | None:
    if not detect_failed_delivery_notice(
        from_email=inbox_row["from_email"],
        subject=inbox_row["subject"],
        body_snippet=inbox_row["body_snippet"],
    ):
        return None

    extracted = extract_failed_delivery_target(
        from_email=inbox_row["from_email"],
        subject=inbox_row["subject"],
        body_snippet=inbox_row["body_snippet"],
    )
    failed_email = str(extracted.get("failed_email") or "")
    failed_local_part = str(extracted.get("failed_local_part") or "")
    contact_id, resolved_email, resolution_mode = _find_failed_delivery_contact(conn, failed_email, failed_local_part)

    if contact_id is not None:
        from .actions import mark_contact_bounced

        evidence = failed_email or failed_local_part or inbox_row["from_email"] or "failed recipient"
        resolution_label = "failed recipient email" if resolution_mode == "exact_email" else "failed recipient alias"
        reason = (
            f"Mailbox bounce detected: failed delivery notice from {inbox_row['from_email'] or 'mailer-daemon'} "
            f"referenced {resolution_label} {evidence}."
        )
        mark_contact_bounced(conn, contact_id, reason)
        canonical_id = canonical_contact_id(conn, contact_id)
        upsert_inbound_reply_review(
            conn,
            inbox_message_id=row_id(inbox_row),
            candidate_contact_id=canonical_id,
            candidate_thread_id=thread_id_for_contact(conn, canonical_id),
            canonical_contact_id=canonical_id,
            match_confidence="high" if resolution_mode == "exact_email" else "medium",
            match_reason=f"Processed failed-delivery notice by extracting {resolution_label} from the message body.",
            matched_by="bounce_dsn",
            review_state="confirmed",
            review_notes=f"Processed as bounced contact for {resolved_email or evidence}.",
        )
        return {"handled": True, "processed": True}

    reason = "Detected failed-delivery notice, but no exact CRM contact could be resolved from the stored body snippet."
    upsert_inbound_reply_review(
        conn,
        inbox_message_id=row_id(inbox_row),
        candidate_contact_id=None,
        candidate_thread_id=None,
        canonical_contact_id=None,
        match_confidence="low",
        match_reason=reason,
        matched_by="bounce_dsn",
        review_state="rejected",
        review_notes="Ignored as a delivery-failure notice without a safely mappable recipient.",
    )
    return {"handled": True, "processed": False}


def _upsert_outreach_reply_state(
    conn: sqlite3.Connection,
    *,
    contact_id: int,
    outcome: str,
    next_action: str = "",
    status: str,
) -> None:
    now = utc_now_iso()
    existing = conn.execute("SELECT * FROM outreach_status WHERE contact_id = ?", (contact_id,)).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE outreach_status
            SET reply_outcome = ?,
                followup_due_at = NULL,
                next_action = ?,
                last_reviewed_at = ?,
                updated_at = ?,
                status = ?
            WHERE contact_id = ?
            """,
            (
                outcome,
                next_action or existing["next_action"] or "",
                now,
                now,
                status,
                contact_id,
            ),
        )
        return
    conn.execute(
        """
        INSERT INTO outreach_status (
            contact_id, last_contacted_at, times_contacted, last_subject, status, cooldown_until,
            duplicate_risk, reply_outcome, followup_due_at, next_action, last_reviewed_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            contact_id,
            None,
            0,
            None,
            status,
            None,
            "none",
            outcome,
            None,
            next_action,
            now,
            now,
        ),
    )


def _apply_declined_or_opt_out(
    conn: sqlite3.Connection,
    *,
    contact_id: int,
    inbox_row: sqlite3.Row,
    reason_type: str,
    matched_value: str,
) -> None:
    summary = f"Reply marked declined via {reason_type.replace('_', ' ')}"
    next_action = f"Stop follow-up: {matched_value}"
    _upsert_outreach_reply_state(
        conn,
        contact_id=contact_id,
        outcome="declined",
        next_action=next_action,
        status="declined",
    )
    conn.execute(
        """
        UPDATE drafts
        SET status = 'archived',
            imap_draft_saved = 0,
            imap_draft_folder = NULL,
            updated_at = ?,
            reason = COALESCE(NULLIF(reason, ''), 'Archived after explicit decline or opt-out reply')
        WHERE contact_id = ?
          AND status IN ('queued', 'edited', 'approved', 'staged')
        """,
        (utc_now_iso(), contact_id),
    )
    log_contact_event(
        conn,
        contact_id,
        "reply_declined",
        {
            "summary": summary,
            "reason_type": reason_type,
            "matched_value": matched_value,
            "inbox_message_id": row_id(inbox_row),
            "subject": inbox_row["subject"] or "",
        },
        occurred_at=inbox_row["received_at"],
    )


def row_id(row: sqlite3.Row) -> int:
    return int(row["id"])


def _contact_domain(contact: sqlite3.Row | dict) -> str:
    domain = contact["domain"] if isinstance(contact, sqlite3.Row) else contact.get("domain", "")
    if domain:
        return domain
    source_url = contact["source_url"] if isinstance(contact, sqlite3.Row) else contact.get("source_url", "")
    return extract_domain_from_url(source_url)


def _pick_preferred_contact(rows: list[sqlite3.Row]) -> tuple[int, str] | None:
    if not rows:
        return None
    ranked = sorted(
        rows,
        key=lambda row: (
            0 if row["source"] != "sent_sync" else 1,
            0 if row["has_review"] else 1,
            -(row["priority_score"] or 0),
            row["id"],
        ),
    )
    best = ranked[0]
    return int(best["id"]), str(best["matched_by"])


def _sender_compatible_with_contact(conn: sqlite3.Connection, inbox_row: sqlite3.Row, contact_id: int) -> bool:
    sender_email = normalize_email_literal(inbox_row["from_email"])
    sender_domain = (inbox_row["domain"] or extract_domain(sender_email)).strip().lower()
    contact = conn.execute("SELECT email, normalized_email, domain, source_url FROM contacts WHERE id = ?", (contact_id,)).fetchone()
    if contact is None:
        return False
    contact_email = normalize_email_literal(contact["email"])
    contact_domain = _contact_domain(contact).strip().lower()
    if sender_email and contact_email and sender_email == contact_email:
        return True
    return bool(sender_domain and contact_domain and sender_domain == contact_domain)


def _thread_candidate(conn: sqlite3.Connection, inbox_row: sqlite3.Row) -> tuple[int, str] | None:
    header_ids = _message_header_ids(inbox_row["in_reply_to"]) + _message_header_ids(inbox_row["references_header"])
    if not header_ids:
        return None
    rows: list[sqlite3.Row] = []
    seen: set[int] = set()
    for header_id in header_ids:
        matches = conn.execute(
            """
            SELECT c.id, c.source, c.priority_score, CASE WHEN rr.contact_id IS NOT NULL THEN 1 ELSE 0 END AS has_review,
                   'thread_header' AS matched_by
            FROM sent_messages sm
            JOIN contacts c ON sm.to_email = c.email OR sm.to_email = c.normalized_email
            LEFT JOIN review_results rr ON rr.contact_id = c.id
            WHERE sm.base_message_id = ? OR sm.message_id = ? OR sm.message_id LIKE ?
            """,
            (header_id, header_id, f"{header_id}|%"),
        ).fetchall()
        for row in matches:
            if row["id"] in seen:
                continue
            rows.append(row)
            seen.add(row["id"])
    return _pick_preferred_contact(rows)


def _classify_matched_reply(conn: sqlite3.Connection, config, contact_id: int, inbox_row: sqlite3.Row) -> tuple[str, str]:
    classification = _deterministic_reply_outcome(inbox_row)
    if classification:
        outcome_val, reason_type, matched_value = classification
        classification_note = f"{reason_type}:{matched_value}"
        _apply_declined_or_opt_out(
            conn,
            contact_id=contact_id,
            inbox_row=inbox_row,
            reason_type=reason_type,
            matched_value=matched_value,
        )
        return outcome_val, classification_note

    prompt = f"""You are analyzing an inbound email reply for an outreach campaign.
Subject: {inbox_row["subject"]}
Body snippet: {inbox_row["body_snippet"]}

Classify the intent of this reply into exactly ONE of the following precise categories:
- positive (They are interested, agreed to look, or asked a genuine buying question)
- declined (They explicitly said no, unsubscribe, or not interested)
- neutral (They answered a question but didn't accept or decline, or it's a general acknowledgment/out-of-office)

Return ONLY the single category string."""
    started = time.perf_counter()
    try:
        llm_response, metadata = generate_text_with_metadata(
            prompt,
            system_instruction="Output exactly one word. No formatting.",
            model=getattr(config, "llm_models_reply_classification", None),
        )
    except Exception as exc:
        log_ai_call(
            conn,
            task_type="reply_classification",
            status="failed",
            contact_id=contact_id,
            thread_id=thread_id_for_contact(conn, contact_id),
            latency_ms=int((time.perf_counter() - started) * 1000),
            error_message=str(exc),
        )
        raise
    log_ai_call(
        conn,
        task_type="reply_classification",
        status="success",
        model=str(metadata.get("model") or ""),
        contact_id=contact_id,
        thread_id=thread_id_for_contact(conn, contact_id),
        latency_ms=int((time.perf_counter() - started) * 1000),
    )
    llm_outcome = llm_response.strip().lower()
    outcome_val = "neutral"
    if "positive" in llm_outcome:
        outcome_val = "positive"
    elif "decline" in llm_outcome or "no" in llm_outcome:
        outcome_val = "declined"
    classification_note = f"llm:{llm_outcome}"
    if outcome_val == "declined":
        _apply_declined_or_opt_out(
            conn,
            contact_id=contact_id,
            inbox_row=inbox_row,
            reason_type="inferred_decline",
            matched_value=llm_outcome,
        )
    else:
        _upsert_outreach_reply_state(
            conn,
            contact_id=contact_id,
            outcome=outcome_val,
            next_action="",
            status="responded",
        )
    return outcome_val, classification_note


def _candidate_contacts(conn: sqlite3.Connection, inbox_row: sqlite3.Row, config) -> dict[str, object] | None:
    noise = classify_reply_noise(
        from_email=inbox_row["from_email"],
        subject=inbox_row["subject"],
        body_snippet=inbox_row["body_snippet"],
        from_name=inbox_row["from_name"],
    )
    if noise["is_noise"]:
        return {
            "mode": "ignore",
            "matched_by": "noise_filter",
            "match_confidence": "high",
            "match_reason": str(noise["reason"] or "Ignored as non-outreach inbox noise."),
            "review_state": "rejected",
            "review_notes": "Ignored as non-outreach inbox noise during inbox sync.",
        }
    low_confidence = classify_low_confidence_reply(
        from_email=inbox_row["from_email"],
        subject=inbox_row["subject"],
        body_snippet=inbox_row["body_snippet"],
        from_name=inbox_row["from_name"],
        in_reply_to=inbox_row["in_reply_to"],
        references_header=inbox_row["references_header"],
    )

    threaded = _thread_candidate(conn, inbox_row)
    if threaded:
        contact_id, matched_by = threaded
        if _sender_compatible_with_contact(conn, inbox_row, contact_id):
            canonical_id = canonical_contact_id(conn, contact_id)
            return {
                "mode": "match",
                "contact_id": canonical_id,
                "thread_id": thread_id_for_contact(conn, canonical_id),
                "matched_by": matched_by,
                "match_confidence": "high",
                "match_reason": "Reply headers matched a known outbound thread and the sender is compatible with that contact.",
            }
        canonical_id = canonical_contact_id(conn, contact_id)
        return {
            "mode": "review",
            "candidate_contact_id": canonical_id,
            "candidate_thread_id": thread_id_for_contact(conn, canonical_id),
            "canonical_contact_id": canonical_id,
            "matched_by": "thread_header_conflict",
            "match_confidence": "low",
            "match_reason": "Reply headers matched a known outbound message, but the sender email/domain conflicts with the matched contact.",
        }

    sender_email = normalize_email(inbox_row["from_email"], config.plus_address_domains)
    sender_domain = (inbox_row["domain"] or "").lower()
    subject_blob = " ".join(
        item
        for item in (
            inbox_row["subject"],
            inbox_row["body_snippet"],
            inbox_row["from_name"],
        )
        if item
    ).lower()

    if sender_email:
        rows = conn.execute(
            """
            SELECT c.id, c.source, c.priority_score, CASE WHEN rr.contact_id IS NOT NULL THEN 1 ELSE 0 END AS has_review,
                   'exact_email' AS matched_by
            FROM contacts c
            LEFT JOIN review_results rr ON rr.contact_id = c.id
            WHERE c.normalized_email = ? OR c.email = ?
            """,
            (sender_email, sender_email),
        ).fetchall()
        preferred = _pick_preferred_contact(rows)
        if preferred:
            canonical_id = canonical_contact_id(conn, int(preferred[0]))
            return {
                "mode": "match",
                "contact_id": canonical_id,
                "thread_id": thread_id_for_contact(conn, canonical_id),
                "matched_by": "exact_email",
                "match_confidence": "high",
                "match_reason": "Reply sender email exactly matched a known CRM contact.",
            }

    if sender_domain and sender_domain not in config.same_domain_review_excluded_domains:
        rows = conn.execute(
            """
            SELECT c.id, c.domain, c.source_url, c.source, c.priority_score,
                   CASE WHEN rr.contact_id IS NOT NULL THEN 1 ELSE 0 END AS has_review,
                   MAX(sm.sent_at) AS last_sent_at,
                   MAX(mo.created_at) AS last_manual_at,
                   'unique_domain' AS matched_by
            FROM contacts c
            LEFT JOIN review_results rr ON rr.contact_id = c.id
            LEFT JOIN sent_messages sm ON sm.to_email = c.email OR sm.to_email = c.normalized_email
            LEFT JOIN manual_outreach mo ON mo.contact_id = c.id
            WHERE (c.domain = ? OR c.source_url LIKE ?)
            GROUP BY c.id
            """,
            (sender_domain, f"%{sender_domain}%"),
        ).fetchall()
        recent_cutoff = datetime.now(UTC).replace(microsecond=0)
        filtered: list[sqlite3.Row] = []
        for row in rows:
            if _contact_domain(row) != sender_domain:
                continue
            recent_stamp = row["last_sent_at"] or row["last_manual_at"]
            if not recent_stamp:
                continue
            try:
                if (recent_cutoff - parsedate_to_datetime(recent_stamp).astimezone(UTC).replace(microsecond=0)).days > SAME_DOMAIN_RECENT_DAYS:
                    continue
            except Exception:
                try:
                    if (recent_cutoff - datetime.fromisoformat(recent_stamp).astimezone(UTC)).days > SAME_DOMAIN_RECENT_DAYS:
                        continue
                except Exception:
                    continue
            filtered.append(row)
        if len(filtered) == 1:
            if not low_confidence["keep_for_review"]:
                return {
                    "mode": "ignore",
                    "matched_by": "low_confidence_nonreply",
                    "match_confidence": "low",
                    "match_reason": str(low_confidence["reason"] or "Ignored low-confidence same-domain nonreply."),
                    "review_state": "rejected",
                    "review_notes": "Ignored low-confidence same-domain message without reply-like signals.",
                }
            canonical_id = canonical_contact_id(conn, int(filtered[0]["id"]))
            return {
                "mode": "match",
                "contact_id": canonical_id,
                "thread_id": thread_id_for_contact(conn, canonical_id),
                "matched_by": "unique_domain",
                "match_confidence": "medium",
                "match_reason": "Reply sender domain matched exactly one recently contacted eligible organization domain.",
            }
        if len(filtered) > 1:
            if not low_confidence["keep_for_review"]:
                return {
                    "mode": "ignore",
                    "matched_by": "low_confidence_nonreply",
                    "match_confidence": "low",
                    "match_reason": str(low_confidence["reason"] or "Ignored low-confidence same-domain nonreply."),
                    "review_state": "rejected",
                    "review_notes": "Ignored low-confidence same-domain ambiguous message without reply-like signals.",
                }
            preferred = _pick_preferred_contact(filtered)
            canonical_id = canonical_contact_id(conn, int(preferred[0])) if preferred else None
            return {
                "mode": "review",
                "candidate_contact_id": canonical_id,
                "candidate_thread_id": thread_id_for_contact(conn, canonical_id) if canonical_id else None,
                "canonical_contact_id": canonical_id,
                "matched_by": "same_domain_ambiguous",
                "match_confidence": "low",
                "match_reason": "Sender domain matched multiple recently contacted records, so the reply needs manual verification.",
            }

    contacted_rows = conn.execute(
        """
        SELECT DISTINCT c.id, c.organization, c.source_url, c.domain, c.source, c.priority_score,
               CASE WHEN rr.contact_id IS NOT NULL THEN 1 ELSE 0 END AS has_review,
               'organization_mention' AS matched_by
        FROM contacts c
        LEFT JOIN review_results rr ON rr.contact_id = c.id
        LEFT JOIN sent_messages sm ON sm.to_email = c.email OR sm.to_email = c.normalized_email
        LEFT JOIN manual_outreach mo ON mo.contact_id = c.id
        WHERE sm.id IS NOT NULL OR mo.id IS NOT NULL
        """
    ).fetchall()
    matches: list[sqlite3.Row] = []
    seen: set[int] = set()
    for row in contacted_rows:
        org_key = normalize_organization(row["organization"])
        if org_key and org_key in normalize_organization(subject_blob) and row["id"] not in seen:
            matches.append(row)
            seen.add(row["id"])

    preferred = _pick_preferred_contact(matches)
    if preferred:
        canonical_id = canonical_contact_id(conn, int(preferred[0]))
        if not low_confidence["keep_for_review"]:
            return {
                "mode": "ignore",
                "matched_by": "low_confidence_nonreply",
                "match_confidence": "low",
                "match_reason": str(low_confidence["reason"] or "Ignored low-confidence organization mention."),
                "review_state": "rejected",
                "review_notes": "Ignored low-confidence organization mention without reply-like signals.",
            }
        return {
            "mode": "review",
            "candidate_contact_id": canonical_id,
            "candidate_thread_id": thread_id_for_contact(conn, canonical_id),
            "canonical_contact_id": canonical_id,
            "matched_by": "organization_mention",
            "match_confidence": "low",
            "match_reason": "The reply mentioned an organization name, but organization mentions are advisory only and require manual verification.",
        }
    return None


def match_inbox_responses(conn: sqlite3.Connection, config) -> dict:
    inbox_rows = conn.execute(
        """
        SELECT im.*
        FROM inbox_messages im
        LEFT JOIN response_matches rm ON rm.inbox_message_id = im.id
        WHERE rm.id IS NULL
        ORDER BY im.received_at ASC
        """
    ).fetchall()
    matched = 0
    review_queued = 0
    ignored_noise = 0
    bounces_processed = 0
    for row in inbox_rows:
        existing_review = conn.execute(
            "SELECT matched_by, review_state FROM inbound_reply_reviews WHERE inbox_message_id = ?",
            (row_id(row),),
        ).fetchone()
        if existing_review is not None:
            matched_by = str(existing_review["matched_by"] or "").strip().lower()
            review_state = str(existing_review["review_state"] or "").strip().lower()
            if matched_by == "bounce_dsn" and review_state in {"confirmed", "rejected"}:
                continue

        bounce = _handle_failed_delivery_notice(conn, row)
        if bounce and bounce.get("handled"):
            if bounce.get("processed"):
                bounces_processed += 1
            else:
                ignored_noise += 1
            continue

        candidate = _candidate_contacts(conn, row, config)
        if not candidate:
            continue
        if candidate["mode"] == "ignore":
            upsert_inbound_reply_review(
                conn,
                inbox_message_id=row_id(row),
                candidate_contact_id=None,
                candidate_thread_id=None,
                canonical_contact_id=None,
                match_confidence=str(candidate.get("match_confidence") or "high"),
                match_reason=str(candidate.get("match_reason") or ""),
                matched_by=str(candidate.get("matched_by") or "noise_filter"),
                review_state=str(candidate.get("review_state") or "rejected"),
                review_notes=str(candidate.get("review_notes") or "Ignored as non-outreach inbox noise."),
            )
            ignored_noise += 1
            continue
        if candidate["mode"] == "review":
            upsert_inbound_reply_review(
                conn,
                inbox_message_id=row_id(row),
                candidate_contact_id=int(candidate["candidate_contact_id"]) if candidate.get("candidate_contact_id") else None,
                candidate_thread_id=int(candidate["candidate_thread_id"]) if candidate.get("candidate_thread_id") else None,
                canonical_contact_id=int(candidate["canonical_contact_id"]) if candidate.get("canonical_contact_id") else None,
                match_confidence=str(candidate.get("match_confidence") or "low"),
                match_reason=str(candidate.get("match_reason") or ""),
                matched_by=str(candidate.get("matched_by") or ""),
                review_state="pending",
                review_notes="Held for manual verification before the reply can affect CRM state.",
            )
            review_queued += 1
            continue

        contact_id = int(candidate["contact_id"])
        matched_by = str(candidate["matched_by"])
        match_confidence = str(candidate.get("match_confidence") or "high")
        match_reason = str(candidate.get("match_reason") or "")
        thread_id = int(candidate["thread_id"]) if candidate.get("thread_id") else None
        conn.execute(
            """
            INSERT OR IGNORE INTO response_matches (
                contact_id, canonical_contact_id, thread_id, inbox_message_id, matched_by, match_confidence, match_reason, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (contact_id, contact_id, thread_id, row["id"], matched_by, match_confidence, match_reason, utc_now_iso()),
        )
        clear_inbound_reply_review(conn, row_id(row))
        log_contact_event(
            conn,
            contact_id,
            "reply_matched",
            {
                "summary": row["subject"] or "Inbox reply matched",
                "matched_by": matched_by,
                "match_confidence": match_confidence,
                "match_reason": match_reason,
                "thread_id": thread_id,
                "inbox_message_id": row["id"],
            },
            occurred_at=row["received_at"],
        )
        outcome_val = ""
        classification_note = ""
        try:
            outcome_val, classification_note = _classify_matched_reply(conn, config, contact_id, row)
        except Exception:
            outcome_val = ""
            classification_note = ""
        if outcome_val:
            log_contact_event(
                conn,
                contact_id,
                "reply_classified",
                {
                    "summary": f"Reply classified as {outcome_val}",
                    "thread_id": thread_id,
                    "inbox_message_id": row["id"],
                    "outcome": outcome_val,
                },
                occurred_at=row["received_at"],
            )
            conn.execute(
                """
                UPDATE response_matches
                SET outcome = ?, notes = ?
                WHERE canonical_contact_id = ? AND inbox_message_id = ?
                """,
                (outcome_val, classification_note, contact_id, row["id"]),
            )

        matched += 1
    conn.commit()
    return {
        "matched": matched,
        "review_queued": review_queued,
        "ignored_noise": ignored_noise,
        "bounces_processed": bounces_processed,
    }


def sync_inbox(conn: sqlite3.Connection, config, full_resync: bool = False, since: str | None = None) -> dict:
    if full_resync:
        conn.execute("DELETE FROM response_matches")
        conn.execute("DELETE FROM inbox_messages")
        conn.execute("DELETE FROM sync_state WHERE sync_name = ?", (SYNC_NAME,))
        conn.commit()

    last_uid = None if full_resync else _get_last_uid(conn)
    messages_read = 0
    messages_stored = 0
    max_uid = last_uid

    with IMAPClient(config.imap_host, config.imap_port, config.imap_username, config.imap_password) as client:
        uids = client.search_uids(config.inbox_folder, last_uid=last_uid, since=since)
        for uid in uids:
            raw_message = client.fetch_message(uid)
            if not raw_message:
                continue
            messages_read += 1
            payload = parse_inbox_message(raw_message, config.inbox_folder)
            stored_id = _store_inbox_message(conn, payload)
            if stored_id is not None:
                messages_stored += 1
            max_uid = uid
        conn.commit()

    match_result = match_inbox_responses(conn, config)
    sync_outreach_threads(conn)
    archive_non_draftable_active_drafts(conn)
    sync_outreach_threads(conn)
    _set_last_uid(conn, max_uid)
    return {
        "messages_read": messages_read,
        "messages_stored": messages_stored,
        "responses_matched": match_result["matched"],
        "responses_review_queued": match_result["review_queued"],
        "responses_ignored_noise": match_result["ignored_noise"],
        "responses_bounced": match_result.get("bounces_processed", 0),
        "last_uid": max_uid or "",
    }
