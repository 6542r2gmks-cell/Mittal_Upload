from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from .db import clear_review_results, sync_outreach_threads
from .dedupe import DedupeContext, decide_outreach
from .normalize import extract_domain_from_url, normalize_organization
from .utils import utc_now_iso, write_csv


def _latest_contacted_at(conn: sqlite3.Connection, query: str, params: tuple) -> str:
    row = conn.execute(query, params).fetchone()
    return row[0] if row and row[0] else ""


def _suppression_match(conn: sqlite3.Connection, contact: dict) -> dict:
    email = contact.get("normalized_email") or contact.get("email") or ""
    domain = contact.get("domain") or ""
    organization = contact.get("organization") or ""
    result = {"email": "", "domain": "", "organization": ""}
    if email:
        row = conn.execute("SELECT email FROM suppression_list WHERE email = ? LIMIT 1", (email,)).fetchone()
        if row:
            result["email"] = row[0]
    if domain:
        row = conn.execute("SELECT domain FROM suppression_list WHERE domain = ? LIMIT 1", (domain,)).fetchone()
        if row:
            result["domain"] = row[0]
    if organization:
        rows = conn.execute("SELECT organization FROM suppression_list WHERE organization IS NOT NULL").fetchall()
        org_key = normalize_organization(organization)
        for row in rows:
            if normalize_organization(row[0]) == org_key:
                result["organization"] = row[0]
                break
    return result


def _contact_rows(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT c.*, os.last_contacted_at, os.status AS outreach_status,
               do.decision AS override_decision, do.reason AS override_reason
        FROM contacts c
        LEFT JOIN outreach_status os ON os.contact_id = c.id
        LEFT JOIN decision_overrides do ON do.contact_id = c.id
        WHERE c.source != 'sent_sync'
        ORDER BY c.priority_score DESC, c.organization ASC
        """
    ).fetchall()
    return [dict(row) for row in rows]


def _status_from_review(decision: str, reason: str, existing_status: str) -> str:
    sticky_statuses = {"responded", "closed", "declined"}
    normalized_existing = (existing_status or "").strip().lower()
    if normalized_existing in sticky_statuses:
        return normalized_existing
    if decision == "HOLD":
        if reason in {"exact email already contacted", "manual outreach already logged for contact"}:
            return "contacted"
        return "suppressed"
    if decision == "SEND":
        return "contacted" if normalized_existing == "contacted" else "ready"
    return "review"


def review_prospects(conn: sqlite3.Connection, config) -> dict:
    clear_review_results(conn)
    created_at = utc_now_iso()
    rules = {
        "cooldown_days_exact_email": config.cooldown_days_exact_email,
        "cooldown_days_same_domain": config.cooldown_days_same_domain,
        "cooldown_days_same_org": config.cooldown_days_same_org,
    }
    now = datetime.now(UTC)
    rows_for_csv = []
    counts = {"SEND": 0, "HOLD": 0, "REVIEW": 0}

    for contact in _contact_rows(conn):
        suppression = _suppression_match(conn, contact)
        domain = (contact.get("domain") or "").lower()
        if not domain:
            domain = extract_domain_from_url(contact.get("source_url", ""))
        exact_contacted_at = _latest_contacted_at(
            conn,
            "SELECT MAX(sent_at) FROM sent_messages WHERE to_email IN (?, ?)",
            (contact.get("normalized_email") or "", contact.get("email") or ""),
        )
        manual_contacted_at = _latest_contacted_at(
            conn,
            "SELECT MAX(created_at) FROM manual_outreach WHERE contact_id = ?",
            (contact["id"],),
        )
        domain_contacted_at = ""
        if domain and domain not in config.same_domain_review_excluded_domains:
            domain_contacted_at = _latest_contacted_at(
                conn,
                "SELECT MAX(sent_at) FROM sent_messages WHERE domain = ?",
                (domain,),
            )
            if not domain_contacted_at:
                domain_contacted_at = _latest_contacted_at(
                    conn,
                    """
                    SELECT MAX(mo.created_at)
                    FROM manual_outreach mo
                    JOIN contacts c ON c.id = mo.contact_id
                    WHERE c.domain = ? OR c.source_url LIKE ?
                    """,
                    (domain, f"%{domain}%"),
                )
        org_contacted_at = ""
        organization = contact.get("organization") or ""
        if organization:
            sent_rows = conn.execute(
                "SELECT MAX(sent_at), organization_guess FROM sent_messages WHERE organization_guess IS NOT NULL AND organization_guess != '' GROUP BY organization_guess"
            ).fetchall()
            contact_org_key = normalize_organization(organization)
            for sent_row in sent_rows:
                if normalize_organization(sent_row[1]) == contact_org_key:
                    org_contacted_at = sent_row[0]
                    break
            if not org_contacted_at:
                manual_rows = conn.execute(
                    """
                    SELECT MAX(mo.created_at), c.organization
                    FROM manual_outreach mo
                    JOIN contacts c ON c.id = mo.contact_id
                    WHERE c.organization IS NOT NULL AND c.organization != ''
                    GROUP BY c.organization
                    """
                ).fetchall()
                for manual_row in manual_rows:
                    if normalize_organization(manual_row[1]) == contact_org_key:
                        org_contacted_at = manual_row[0]
                        break

        decision = decide_outreach(
            DedupeContext(
                exact_contacted_at=exact_contacted_at,
                manual_contacted_at=manual_contacted_at,
                domain_contacted_at=domain_contacted_at,
                org_contacted_at=org_contacted_at,
                declined=(contact.get("outreach_status") == "declined"),
                suppressed_email=suppression["email"],
                suppressed_domain=suppression["domain"],
                suppressed_organization=suppression["organization"],
                missing_email=bool(contact.get("missing_email")),
            ),
            rules,
            now=now,
        )

        if not suppression["email"] and not suppression["domain"] and not suppression["organization"]:
            if contact.get("override_decision"):
                decision = {
                    "decision": contact["override_decision"],
                    "reason": contact.get("override_reason") or "manual override",
                    "matched_email": "",
                    "matched_domain": "",
                    "matched_organization": "",
                }

        matched_email = suppression["email"] or (contact.get("email") if decision["reason"].startswith("exact email") else "")
        matched_domain = suppression["domain"] or (contact.get("domain") if "same domain" in decision["reason"] else "")
        matched_organization = suppression["organization"] or (contact.get("organization") if "same organization" in decision["reason"] else "")

        conn.execute(
            """
            INSERT INTO review_results (
                contact_id, decision, reason, matched_email, matched_domain, matched_organization, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                contact["id"],
                decision["decision"],
                decision["reason"],
                matched_email,
                matched_domain,
                matched_organization,
                created_at,
            ),
        )
        existing_status = conn.execute(
            "SELECT id, status, times_contacted, reply_outcome, followup_due_at, next_action FROM outreach_status WHERE contact_id = ?",
            (contact["id"],),
        ).fetchone()
        next_status = _status_from_review(
            decision["decision"],
            decision["reason"],
            existing_status["status"] if existing_status else "",
        )
        if existing_status:
            conn.execute(
                """
                UPDATE outreach_status
                SET status = ?, duplicate_risk = ?, last_reviewed_at = ?, updated_at = ?
                WHERE contact_id = ?
                """,
                (
                    next_status,
                    "high" if decision["decision"] == "HOLD" else "medium" if decision["decision"] == "REVIEW" else "none",
                    created_at,
                    created_at,
                    contact["id"],
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO outreach_status (
                    contact_id, last_contacted_at, times_contacted, last_subject, status, cooldown_until, duplicate_risk,
                    reply_outcome, followup_due_at, next_action, last_reviewed_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    contact["id"],
                    exact_contacted_at or manual_contacted_at or domain_contacted_at or org_contacted_at or None,
                    0,
                    "",
                    next_status,
                    None,
                    "high" if decision["decision"] == "HOLD" else "medium" if decision["decision"] == "REVIEW" else "none",
                    None,
                    None,
                    "",
                    created_at,
                    created_at,
                ),
            )
        counts[decision["decision"]] += 1
        rows_for_csv.append(
            {
                "email": contact.get("email", ""),
                "contact_name": contact.get("contact_name", ""),
                "organization": contact.get("organization", ""),
                "category": contact.get("category", ""),
                "subcategory": contact.get("subcategory", ""),
                "decision": decision["decision"],
                "reason": decision["reason"],
                "last_contacted_at": exact_contacted_at or manual_contacted_at or domain_contacted_at or org_contacted_at,
                "matched_email": matched_email,
                "matched_domain": matched_domain,
                "matched_organization": matched_organization,
                "priority_score": contact.get("priority_score", 0),
                "priority_label": contact.get("priority_label", ""),
                "missing_email": contact.get("missing_email", 0),
            }
        )
    conn.commit()
    sync_outreach_threads(conn)
    output_path = config.data_dir / "review_results.csv"
    write_csv(
        output_path,
        rows_for_csv,
        [
            "email",
            "contact_name",
            "organization",
            "category",
            "subcategory",
            "decision",
            "reason",
            "last_contacted_at",
            "matched_email",
            "matched_domain",
            "matched_organization",
            "priority_score",
            "priority_label",
            "missing_email",
        ],
    )
    return {"counts": counts, "output_path": str(output_path), "rows": rows_for_csv}
