from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .db import (
    _parse_iso_datetime,
    canonical_contact_id,
    contact_alternate_email_candidates,
    contact_bounce_status,
    connect,
    contact_timeline,
    fetch_deal_tracker,
    outreach_conflict_status,
    fetch_contact,
    fetch_thread,
    get_stats,
    init_db,
    thread_id_for_contact,
    thread_timeline,
)
from .discovery import (
    active_discovery_org_count,
    discovery_added_today,
    discovery_last_refill_status,
    discovery_llm_budget_state,
    list_discovery_sources,
)
from .normalize import normalize_organization
from .normalize import normalize_email_literal
from .reply_filters import classify_reply_noise
from .utils import slugify


@dataclass(slots=True)
class ModuleDescriptor:
    name: str
    title: str
    source: str
    description: str
    group: str


def module_descriptors() -> list[ModuleDescriptor]:
    return [
        ModuleDescriptor("today-queue", "Today Queue", "discovery + drafts + replies", "Run the daily operator loop from one prioritized queue.", "workspace"),
        ModuleDescriptor("pipeline", "Pipeline", "outreach_threads + contacts", "Threaded queue for new prospects, first touch, follow-up, and replies.", "workspace"),
        ModuleDescriptor("draft-studio", "Draft Studio", "drafts + outreach_threads", "Active first-touch and follow-up drafts.", "workspace"),
        ModuleDescriptor("response-monitor", "Response Monitor", "outreach_threads + inbox_messages", "Thread-first reply and follow-up tracking.", "workspace"),
        ModuleDescriptor("form-queue", "Contact Form Sprint", "outreach_threads + contacts", "Fast manual outreach lane for validated contact-form leads.", "workspace"),
        ModuleDescriptor("discovery-lab", "Discovery Lab", "discovery_runs + discovery_candidates", "Review candidate websites and recent discovery diagnostics.", "discovery"),
        ModuleDescriptor("suppression-manager", "Suppression Manager", "suppression_list", "Manage suppressed emails, domains, and organizations.", "workspace"),
        ModuleDescriptor("raw-data", "Raw Data", "mail + csv", "Inspect raw mail and exported files for debugging.", "admin"),
    ]


def _parse_json(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {"raw": value}


def _website_label(source_url: str, domain: str = "") -> str:
    try:
        hostname = urlparse(source_url).hostname or ""
        hostname = hostname.replace("www.", "")
        return hostname or domain or "website"
    except Exception:
        return domain or "website"


def _discovery_org_key(organization: str, domain: str, website_url: str) -> str:
    organization_key = normalize_organization(organization)
    if organization_key:
        return organization_key
    domain_key = (domain or "").strip().lower()
    if domain_key:
        return domain_key
    try:
        hostname = (urlparse(website_url).hostname or "").replace("www.", "")
    except Exception:
        hostname = ""
    return hostname


def _discovery_org_metadata(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    org_keys = sorted(
        {
            _discovery_org_key(
                str(row.get("organization") or ""),
                str(row.get("domain") or ""),
                str(row.get("website_url") or row.get("source_url") or ""),
            )
            for row in rows
        }
        - {""}
    )
    if not org_keys:
        return {}
    placeholders = ",".join("?" for _ in org_keys)
    result = conn.execute(
        f"""
        SELECT org_key, novelty_status, novelty_score, novelty_reason, contact_method_hint
        FROM discovery_org_candidates
        WHERE org_key IN ({placeholders})
        """,
        org_keys,
    ).fetchall()
    return {
        str(row["org_key"]): {
            "org_novelty_status": row["novelty_status"] or "",
            "org_novelty_score": int(row["novelty_score"] or 0),
            "org_novelty_reason": row["novelty_reason"] or "",
            "org_contact_method_hint": row["contact_method_hint"] or "",
        }
        for row in result
    }


def _bounce_context(conn: sqlite3.Connection, contact_id: int, *, thread_status: str = "", include_alternates: bool = False) -> dict[str, Any]:
    bounce = contact_bounce_status(conn, contact_id)
    payload = {
        "is_bounced": bool(bounce.get("is_bounced")),
        "bounce_reason": bounce.get("bounce_reason", "") or "",
        "bounce_event_at": bounce.get("bounce_event_at", "") or "",
        "bounced_email": bounce.get("bounced_email", "") or "",
        "bounce_recovery_available": False,
        "alternate_email_count": 0,
        "draftable_after_swap": False,
    }
    if not payload["is_bounced"] and not include_alternates:
        return payload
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
    payload["draftable_after_swap"] = bool(has_archived_draft or has_active_draft or thread_status in {"new", "followup_due"})
    if include_alternates or payload["is_bounced"]:
        alternates = contact_alternate_email_candidates(conn, contact_id)
        payload["bounce_recovery_available"] = bool(alternates)
        payload["alternate_email_count"] = len(alternates)
    return payload


def _contact_quality_payload(row: dict[str, Any]) -> dict[str, Any]:
    email = normalize_email_literal(row.get("email") or row.get("primary_email") or row.get("crm_email"))
    source_url = str(row.get("source_url") or row.get("contact_url") or row.get("website_url") or "").strip().lower()
    notes = " ".join(
        str(row.get(key) or "").strip().lower()
        for key in ("notes", "review_notes", "decision_reason", "evidence_snippet", "subcategory", "category")
    )
    local = email.split("@", 1)[0].strip().lower() if "@" in email else ""
    if email in {"contact form", "contact_form", "form only", "contact-form"} or (not email and "contact" in source_url):
        return {
            "contact_quality_score": 68,
            "contact_quality_label": "Validated form",
            "contact_quality_reason": "No direct email is public, but the validation page confirms a usable contact form route.",
        }
    if not email:
        return {
            "contact_quality_score": 18,
            "contact_quality_label": "Missing email",
            "contact_quality_reason": "This lead still needs a real contact route before promotion.",
        }
    if local in {
        "group", "groups", "groupvisits", "groupvisit", "reservations", "reservation", "tickets", "ticketing",
        "boxoffice", "events", "eventsales", "sales", "schoolprograms", "fieldtrips", "fieldtrip",
    }:
        return {
            "contact_quality_score": 34,
            "contact_quality_label": "Group sales inbox",
            "contact_quality_reason": "This address looks tied to reservations, group visits, or ticketing rather than general outreach.",
        }
    if local in {
        "education", "educator", "educators", "outreach", "programs", "program", "communications", "communication",
        "media", "press", "community", "marketing", "guestservices", "guestservice", "visitorservices",
    }:
        return {
            "contact_quality_score": 94,
            "contact_quality_label": "Department fit",
            "contact_quality_reason": "This inbox looks like an education, outreach, communications, or guest-services route that can plausibly own the request.",
        }
    if local in {"info", "contact", "hello", "team", "admin", "support", "office"}:
        return {
            "contact_quality_score": 78,
            "contact_quality_label": "General inbox",
            "contact_quality_reason": "A general inquiries inbox is workable when no stronger department contact is available.",
        }
    contact_name = str(row.get("contact_name") or "").strip()
    if contact_name and "@" in email and any(token in local for token in {".", "_"}):
        return {
            "contact_quality_score": 84,
            "contact_quality_label": "Named contact",
            "contact_quality_reason": "This appears to be a real named contact with a direct mailbox.",
        }
    if "@" in email and contact_name:
        return {
            "contact_quality_score": 74,
            "contact_quality_label": "Direct mailbox",
            "contact_quality_reason": "This is a direct mailbox, but it should still be checked for role fit before promotion.",
        }
    if "general" in notes or "inquiries" in notes or "outreach" in notes:
        return {
            "contact_quality_score": 72,
            "contact_quality_label": "Usable inbox",
            "contact_quality_reason": "The notes suggest this route is still usable even if the mailbox naming is generic.",
        }
    return {
        "contact_quality_score": 64,
        "contact_quality_label": "Needs judgment",
        "contact_quality_reason": "This address may work, but it is worth checking whether a better general or department inbox exists.",
    }


def _segment_playbook_payload(row: dict[str, Any]) -> dict[str, str]:
    blob = " ".join(
        str(row.get(key) or "").strip().lower()
        for key in ("organization", "category", "subcategory", "notes", "review_notes", "source_url", "website_url")
    )
    if row.get("source_contact_method") == "contact_form" or "contact form" in blob:
        return {
            "segment_playbook": "contact_form_operator",
            "segment_playbook_label": "Contact form operator",
            "segment_playbook_reason": "This lead needs copy that is easy to paste into a validated contact form workflow.",
        }
    if any(token in blob for token in ("museum", "science center", "children's museum", "discovery place", "planetarium", "aquarium", "maritime")):
        return {
            "segment_playbook": "museum_direct",
            "segment_playbook_label": "Museum direct",
            "segment_playbook_reason": "Use museum-safe copy that connects the book and game to family STEM, exhibits, and educator programming.",
        }
    if any(token in blob for token in ("school district", "curriculum", "isd", "instructional", "teacher", "education service center")):
        return {
            "segment_playbook": "district_education",
            "segment_playbook_label": "District or curriculum",
            "segment_playbook_reason": "Use curriculum-facing copy focused on classroom fit, standards-adjacent STEM use, and educator distribution.",
        }
    if any(token in blob for token in ("university", "college", "engineering", "outreach", "k-12 engagement")):
        return {
            "segment_playbook": "university_outreach",
            "segment_playbook_label": "University outreach",
            "segment_playbook_reason": "Use outreach copy that ties the content to engineering pathways, K-12 engagement, and authentic industry context.",
        }
    if any(token in blob for token in ("homeschool", "lesson plan", "teachers pay teachers", "curriculum creator")):
        return {
            "segment_playbook": "curriculum_partner",
            "segment_playbook_label": "Curriculum partner",
            "segment_playbook_reason": "Use distribution-oriented copy that positions the product as ready-made STEM content for educators and homeschool families.",
        }
    if any(token in blob for token in ("podcast", "youtube", "creator", "influencer")):
        return {
            "segment_playbook": "creator_outreach",
            "segment_playbook_label": "Creator or media",
            "segment_playbook_reason": "Use story-led copy that frames the product as a distinctive STEM story rather than a cold sales pitch.",
        }
    if any(token in blob for token in ("government", "state", "energy office", "department", "commission", ".gov")):
        return {
            "segment_playbook": "public_sector",
            "segment_playbook_label": "Public sector",
            "segment_playbook_reason": "Use careful institutional copy that emphasizes public STEM value, industry awareness, and education outcomes.",
        }
    return {
        "segment_playbook": "general_outreach",
        "segment_playbook_label": "General outreach",
        "segment_playbook_reason": "Use the base outreach frame and tighten the intro to the specific organization before send.",
    }


def _draft_provenance_payload(conn: sqlite3.Connection, row: dict[str, Any]) -> dict[str, str]:
    draft_id = int(row.get("draft_id") or row.get("id") or 0)
    if not draft_id:
        return {
            "draft_provenance": "manual",
            "draft_provenance_label": "Manual",
            "draft_provenance_reason": "No generation metadata is attached to this draft.",
        }
    ai_row = conn.execute(
        """
        SELECT model, prompt_version, used_cache, deterministic_fallback, status
        FROM ai_calls
        WHERE draft_id = ?
          AND task_type = 'draft_generation'
        ORDER BY id DESC
        LIMIT 1
        """,
        (draft_id,),
    ).fetchone()
    if ai_row is None:
        if row.get("prompt_version"):
            return {
                "draft_provenance": "generated",
                "draft_provenance_label": "Generated",
                "draft_provenance_reason": "This draft has generation metadata but no retained AI audit row.",
            }
        return {
            "draft_provenance": "manual",
            "draft_provenance_label": "Manual",
            "draft_provenance_reason": "This draft was saved without an attached AI generation record.",
        }
    if int(ai_row["deterministic_fallback"] or 0):
        return {
            "draft_provenance": "fallback",
            "draft_provenance_label": "Fallback",
            "draft_provenance_reason": "This copy came from the deterministic fallback playbook because the AI drafting route was unavailable.",
        }
    if str(ai_row["status"] or "").strip().lower() == "success":
        return {
            "draft_provenance": "llm_cached" if int(ai_row["used_cache"] or 0) else "llm",
            "draft_provenance_label": "LLM cached" if int(ai_row["used_cache"] or 0) else "LLM",
            "draft_provenance_reason": "This draft was generated by the AI drafting route.",
        }
    return {
        "draft_provenance": "generated",
        "draft_provenance_label": "Generated",
        "draft_provenance_reason": "This draft was generated automatically, but the latest AI audit row was not a clean success.",
    }


def _contact_form_helper_payload(conn: sqlite3.Connection, contact: dict[str, Any], *, thread_status: str = "", source_contact_method: str = "") -> dict[str, Any]:
    method = source_contact_method or ("contact_form" if int(contact.get("missing_email") or 0) else "email")
    if method != "contact_form":
        return {
            "is_contact_form": False,
            "validation_page": "",
            "manual_outreach_count": 0,
            "last_manual_outreach_at": "",
            "last_manual_outreach_status": "",
            "latest_manual_outreach_url": "",
            "helper_copy": "",
        }
    manual_count = int(
        conn.execute(
            "SELECT COUNT(*) FROM manual_outreach WHERE contact_id = ? AND channel = 'contact_form'",
            (int(contact["id"]),),
        ).fetchone()[0]
    )
    latest = conn.execute(
        """
        SELECT created_at, status, contact_url
        FROM manual_outreach
        WHERE contact_id = ?
          AND channel = 'contact_form'
        ORDER BY created_at DESC, id DESC
        LIMIT 1
        """,
        (int(contact["id"]),),
    ).fetchone()
    assist = conn.execute(
        """
        SELECT occurred_at, payload_json
        FROM contact_events
        WHERE contact_id = ?
          AND event_type = 'contact_form_assist_started'
        ORDER BY occurred_at DESC, id DESC
        LIMIT 1
        """,
        (int(contact["id"]),),
    ).fetchone()
    assist_payload = _parse_json(assist["payload_json"]) if assist and assist["payload_json"] else {}
    validation_page = str(contact.get("source_url") or "").strip()
    if manual_count:
        helper_copy = "This lead is already in the manual contact-form lane. Review the saved copy, open the validated page, submit it, then mark it completed so reply monitoring stays accurate."
    elif thread_status in {"new", "followup_due"}:
        helper_copy = "Build the copy, open the validated contact page, paste the message, and then mark the contact form submitted so the thread moves into reply monitoring."
    else:
        helper_copy = "This thread uses a contact form route. Keep the validation page and copy together so manual submission stays fast."
    return {
        "is_contact_form": True,
        "validation_page": validation_page,
        "manual_outreach_count": manual_count,
        "last_manual_outreach_at": latest["created_at"] if latest else "",
        "last_manual_outreach_status": latest["status"] if latest else "",
        "latest_manual_outreach_url": latest["contact_url"] if latest else validation_page,
        "assist_started_at": assist["occurred_at"] if assist else "",
        "assist_contact_url": assist_payload.get("contact_url", "") or "",
        "assist_draft_id": assist_payload.get("draft_id") or None,
        "helper_copy": helper_copy,
    }


def _thread_reason(row: dict[str, Any]) -> str:
    if row.get("is_bounced"):
        return "The current email bounced. Choose an alternate organization address before returning this lead to queue."
    status = str(row.get("thread_status") or row.get("workflow_stage") or "").strip()
    if status == "new":
        return "New prospect ready for a first-touch draft."
    if status == "followup_due":
        return "A first touch was sent and the follow-up window is now due."
    if status == "followup_queued":
        return "A follow-up draft is already active for this thread."
    if status == "sent_first_touch":
        if int(row.get("followup_count") or 0) > 0:
            return "Follow-up has already been met by a later outbound send."
        return "First touch was sent and the thread is waiting on a reply or follow-up timing."
    if status == "replied":
        return "This thread has a reply and is being tracked in response management."
    if status == "suppressed":
        return "This thread is suppressed and should stay out of the draft queue."
    if status == "closed":
        return "This thread is closed and should stay out of active outreach."
    return ""


def _parse_response_note(note: str | None) -> dict[str, str]:
    text = (note or "").strip()
    if not text:
        return {"classification_source": "", "classification_reason": "", "keyword_hit": ""}
    if ":" in text:
        prefix, raw_value = text.split(":", 1)
        prefix = prefix.strip().lower()
        value = raw_value.strip()
        if prefix == "explicit_opt_out":
            return {
                "classification_source": "keyword",
                "classification_reason": "Deterministic opt-out keyword matched in the reply.",
                "keyword_hit": value,
            }
        if prefix == "keyword_decline":
            return {
                "classification_source": "keyword",
                "classification_reason": "Deterministic decline keyword matched in the reply.",
                "keyword_hit": value,
            }
        if prefix == "inferred_decline":
            return {
                "classification_source": "llm",
                "classification_reason": f"LLM inferred a decline from the reply text ({value}).",
                "keyword_hit": "",
            }
        if prefix == "llm":
            return {
                "classification_source": "llm",
                "classification_reason": f"LLM classified the reply as {value}.",
                "keyword_hit": "",
            }
    return {
        "classification_source": "manual",
        "classification_reason": text,
        "keyword_hit": "",
    }


def _hydrate_reply_evidence(row: sqlite3.Row | None) -> dict[str, Any]:
    if row is None:
        return {
            "reply_subject": "",
            "reply_excerpt": "",
            "reply_sender": "",
            "reply_from_email": "",
            "reply_received_at": "",
            "matched_by": "",
            "match_confidence": "",
            "match_reason": "",
            "classification_source": "",
            "classification_reason": "",
            "keyword_hit": "",
            "response_match_outcome": "",
            "review_state": "",
            "inbox_message_id": None,
        }
    row_keys = set(row.keys()) if hasattr(row, "keys") else set()
    note_value = row["notes"] if "notes" in row_keys else row["review_notes"] if "review_notes" in row_keys else ""
    parsed = _parse_response_note(note_value)
    sender = row["from_name"] or row["from_email"] or ""
    return {
        "reply_subject": row["subject"] or "",
        "reply_excerpt": row["body_snippet"] or "",
        "reply_sender": sender,
        "reply_from_email": row["from_email"] or "",
        "reply_received_at": row["received_at"] or "",
        "matched_by": row["matched_by"] or "",
        "match_confidence": row["match_confidence"] or "",
        "match_reason": row["match_reason"] or "",
        "classification_source": parsed["classification_source"],
        "classification_reason": parsed["classification_reason"] or row["match_reason"] or "",
        "keyword_hit": parsed["keyword_hit"],
        "response_match_outcome": row["outcome"] if "outcome" in row_keys and row["outcome"] else "",
        "review_state": row["review_state"] if "review_state" in row_keys else "confirmed",
        "inbox_message_id": row["inbox_message_id"] if "inbox_message_id" in row.keys() else None,
    }


def _reply_noise_payload(row: dict[str, Any]) -> dict[str, Any]:
    matched_by = str(row.get("matched_by") or "").strip().lower()
    if matched_by == "low_confidence_nonreply":
        return {
            "is_noise": True,
            "ignore_reason": str(row.get("match_reason") or "Ignored low-confidence organization mention."),
        }
    noise = classify_reply_noise(
        from_email=row.get("reply_from_email") or row.get("from_email"),
        subject=row.get("reply_subject") or row.get("subject"),
        body_snippet=row.get("reply_excerpt") or row.get("body_snippet"),
        from_name=row.get("reply_sender") or row.get("from_name"),
    )
    return {
        "is_noise": bool(noise["is_noise"]),
        "ignore_reason": str(noise["reason"] or "") if noise["is_noise"] else "",
    }


def _review_bucket(row: dict[str, Any]) -> str:
    review_state = str(row.get("review_state") or "").strip().lower()
    if review_state == "pending":
        return "needs_verification"
    if review_state == "rejected":
        return "ignored_noise" if row.get("is_noise") else "rejected_unmatched"
    return "confirmed_replies"


def _latest_thread_reply_evidence(conn: sqlite3.Connection, thread_id: int) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT
            rm.inbox_message_id,
            im.subject,
            im.body_snippet,
            im.from_email,
            im.from_name,
            im.received_at,
            rm.matched_by,
            rm.match_confidence,
            rm.match_reason,
            rm.outcome,
            rm.notes
        FROM response_matches rm
        JOIN inbox_messages im ON im.id = rm.inbox_message_id
        WHERE rm.thread_id = ?
        ORDER BY im.received_at DESC, rm.id DESC
        LIMIT 1
        """,
        (thread_id,),
    ).fetchone()
    return _hydrate_reply_evidence(row)


def _latest_contact_reply_evidence(conn: sqlite3.Connection, contact_id: int) -> dict[str, Any]:
    thread_id = thread_id_for_contact(conn, contact_id)
    if thread_id:
        return _latest_thread_reply_evidence(conn, thread_id)
    row = conn.execute(
        """
        SELECT
            rm.inbox_message_id,
            im.subject,
            im.body_snippet,
            im.from_email,
            im.from_name,
            im.received_at,
            rm.matched_by,
            rm.match_confidence,
            rm.match_reason,
            rm.outcome,
            rm.notes
        FROM response_matches rm
        JOIN inbox_messages im ON im.id = rm.inbox_message_id
        WHERE COALESCE(rm.canonical_contact_id, rm.contact_id) = ?
        ORDER BY im.received_at DESC, rm.id DESC
        LIMIT 1
        """,
        (contact_id,),
    ).fetchone()
    return _hydrate_reply_evidence(row)


def fetch_response_review_detail(conn: sqlite3.Connection, review_id: int) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT
            irr.*,
            im.subject,
            im.body_snippet,
            im.from_email,
            im.from_name,
            im.received_at,
            c.organization AS crm_organization,
            c.email AS crm_email,
            c.contact_name AS crm_contact_name
        FROM inbound_reply_reviews irr
        JOIN inbox_messages im ON im.id = irr.inbox_message_id
        LEFT JOIN contacts c ON c.id = COALESCE(irr.canonical_contact_id, irr.candidate_contact_id)
        WHERE irr.id = ?
        """,
        (review_id,),
    ).fetchone()
    if row is None:
        raise KeyError(f"Missing response_review_id={review_id}")
    payload = dict(row)
    payload.update(_hydrate_reply_evidence(row))
    payload.update(_reply_noise_payload(payload))
    payload["review_bucket"] = _review_bucket(payload)
    timeline = thread_timeline(conn, int(row["candidate_thread_id"])) if row["candidate_thread_id"] else []
    return {"review": payload, "timeline": timeline, "reply_review": payload}


def _draft_operator_state(row: dict[str, Any]) -> str:
    if row.get("is_bounced"):
        return "bounced"
    if row.get("source_contact_method") == "contact_form" and row.get("status") not in {"sent_external", "archived", "cancelled"}:
        return "contact_form_ready" if row.get("status") in {"queued", "edited", "approved"} else "contact_form"
    if row.get("status") == "staged":
        return "ready_to_send"
    if row.get("status") == "approved":
        return "ready_to_stage"
    if row.get("touch_type") == "followup_1" or row.get("thread_status") == "followup_due":
        return "follow_up_due"
    lint = row.get("lint") or []
    if row.get("status") == "edited" or lint:
        return "needs_review"
    return "queued"


def _draft_status_label(row: dict[str, Any]) -> str:
    status = str(row.get("status") or "").strip().lower()
    if row.get("source_contact_method") == "contact_form" and status not in {"sent_external", "archived", "cancelled"}:
        return "Manual form draft"
    if status == "approved":
        return "Ready to stage"
    if status == "staged":
        return "Staged in drafts folder"
    if status == "edited":
        return "Needs edits"
    if status == "queued":
        return "Draft built"
    return status.replace("_", " ") if status else ""


def _response_operator_state(row: dict[str, Any]) -> str:
    review_bucket = str(row.get("review_bucket") or "").strip().lower()
    if review_bucket == "ignored_noise":
        return "ignored_noise"
    if review_bucket == "rejected_unmatched":
        return "rejected_unmatched"
    if row.get("is_bounced") and str(row.get("review_state") or "").strip().lower() != "pending":
        return "bounced"
    if str(row.get("review_state") or "").strip().lower() == "pending":
        return "needs_verification"
    outcome = str(row.get("reply_outcome") or "").strip().lower()
    if not outcome:
        return "needs_verification"
    if outcome == "positive":
        return "positive"
    if outcome == "declined":
        return "declined"
    if outcome == "needs_followup":
        return "needs_followup"
    return "replied"


def _operator_state(row: dict[str, Any], module: str) -> str:
    if row.get("is_bounced") and module != "discovery":
        return "bounced"
    if module == "discovery":
        state = str(row.get("state") or "pending").strip().lower()
        if row.get("already_contacted"):
            return "already_contacted"
        if state == "pending":
            return "new"
        if state == "reviewed_skip":
            return "reviewed_skip"
        return state or "new"
    if module == "draft":
        return _draft_operator_state(row)
    if module == "response":
        return _response_operator_state(row)
    status = str(row.get("thread_status") or row.get("workflow_stage") or "").strip().lower()
    return status or "new"


def _discovery_contact_form_ready(row: dict[str, Any]) -> bool:
    email = normalize_email_literal(row.get("email"))
    if email in {"contact form", "contact_form", "form only", "contact-form"}:
        return True
    if email:
        return False
    source_url = str(row.get("source_url") or row.get("website_url") or "").strip().lower()
    notes = str(row.get("review_notes") or row.get("decision_reason") or "").strip().lower()
    return bool(
        ("contact" in source_url and source_url)
        or "contact form path" in notes
        or "contact-form-only" in notes
        or "contact form" in notes
    )


def _why_here(row: dict[str, Any], module: str) -> str:
    if row.get("is_bounced") and module != "discovery":
        return "The current address bounced, so this lead is blocked until you choose a replacement email for the same organization."
    if module == "discovery":
        if row.get("already_contacted"):
            reason = str(row.get("already_contacted_reason") or "").strip()
            if reason:
                return f"This organization is already blocked from fresh outreach: {reason}."
            return "This organization is already in your CRM, so review whether this discovered contact still adds value."
        if _discovery_contact_form_ready(row):
            return "This organization has a validated contact page but no public email, so it can move through the contact-form promotion path."
        if int(row.get("contact_quality_score") or 0) < 50 and str(row.get("email") or "").strip():
            return "This organization looks promising, but the current inbox appears low-quality, so it is worth checking for a stronger general or department contact before promotion."
        if not str(row.get("email") or "").strip():
            return "This organization looks promising, but it still needs a direct email before promotion."
        state = str(row.get("state") or "").strip().lower()
        if state == "ready_to_promote":
            return "This lead was reviewed and marked ready for promotion into the outreach pipeline."
        if state == "researching":
            return "This lead is still in research so you can verify fit and contact quality."
        return "This is a newly discovered organization that still needs intake review."
    if module == "draft":
        if row.get("source_contact_method") == "contact_form":
            return "This lead was promoted from a validated contact form page, so it needs a manual form submission instead of IMAP staging."
        if str(row.get("status") or "").strip().lower() == "approved":
            return "This draft has already been approved and is only waiting to be staged into the IMAP Drafts folder."
        if str(row.get("status") or "").strip().lower() == "staged":
            return "This draft is already staged in the IMAP Drafts folder and is waiting for you to send it."
        return row.get("thread_reason") or "This contact is currently draftable and waiting on review or staging."
    if module == "response":
        if _response_operator_state(row) == "needs_verification":
            return "A reply was matched, but the classification still needs a quick human verification pass."
        if _response_operator_state(row) == "ignored_noise":
            return "This inbox item was classified as non-outreach noise and removed from the active reply queue."
        if _response_operator_state(row) == "rejected_unmatched":
            return "This inbox item was rejected from reply handling and no longer affects CRM state."
        return "A reply was matched and classified, and the next step should be confirmed here."
    return row.get("thread_reason") or ""


def _recommended_action(row: dict[str, Any], module: str) -> str:
    if row.get("is_bounced") and module != "discovery":
        return "Pick an alternate organization email, then use Swap Email + Return To Queue to recover the draft path."
    if module == "discovery":
        if row.get("already_contacted"):
            return "Clear this org out of the active intake queue unless you intentionally need a better replacement contact."
        if _discovery_contact_form_ready(row):
            return "If the contact page is the best route, mark it as Contact Form and then promote it into Draft Studio's manual form workflow."
        if int(row.get("contact_quality_score") or 0) < 50 and str(row.get("email") or "").strip():
            return "Try to replace this inbox with a better general inquiries, education, outreach, or communications contact before promotion."
        if not str(row.get("email") or "").strip():
            return "Open the site, find a direct email, save it, then mark the lead ready to promote."
        if str(row.get("state") or "").strip().lower() == "ready_to_promote":
            return "Promote the best contact when you are ready to create a first-touch draft."
        return "Open the website, verify fit, then mark ready or review it out of the intake queue."
    if module == "draft":
        if row.get("source_contact_method") == "contact_form":
            return "Review the form copy, open the contact page, submit it manually, then mark Contact Form Submitted."
        if _draft_operator_state(row) == "ready_to_stage":
            return "Stage this draft into the IMAP Drafts folder when you are ready to send it."
        if _draft_operator_state(row) == "ready_to_send":
            return "Open the IMAP Drafts folder and send this staged draft when you are ready."
        if _draft_operator_state(row) == "needs_review":
            return "Tighten the copy, clear lint warnings, then approve and stage it."
        if _draft_operator_state(row) == "follow_up_due":
            return "Review the follow-up copy and stage it only if the thread still deserves another touch."
        return "Review the draft quickly, then approve and stage it if it is ready."
    if module == "response":
        operator_state = _response_operator_state(row)
        if operator_state == "needs_verification":
            return "Read the reply excerpt, confirm the classification, and set the next action."
        if operator_state == "ignored_noise":
            return "No action is required unless this message was filtered incorrectly."
        if operator_state == "rejected_unmatched":
            return "Remap it only if you can tie it to a real outreach thread."
        if operator_state == "declined":
            return "Verify the decline or opt-out language, then leave follow-up blocked."
        if operator_state == "positive":
            return "Confirm the reply is positive and choose the next action while the thread is warm."
        if operator_state == "needs_followup":
            return "Confirm the reply needs follow-up, then update the next action or due date."
        return "Verify the response and confirm that the current thread state still makes sense."
    return row.get("thread_reason") or ""


def _today_queue_sort_key(item: dict[str, Any]) -> tuple[int, float, str]:
    priority_map = {
        "reply_needs_verification": 0,
        "bounce_recovery": 1,
        "ready_to_promote": 2,
        "promoted_no_draft": 3,
        "ready_to_stage": 4,
        "needs_review": 5,
        "response_attention": 6,
    }
    stamp = (
        item.get("last_reply_date")
        or item.get("last_response_at")
        or item.get("updated_at")
        or item.get("draft_updated_at")
        or item.get("created_at")
        or ""
    )
    try:
        parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00")) if stamp else None
        epoch = parsed.timestamp() if parsed else 0.0
    except Exception:
        epoch = 0.0
    organization = str(item.get("organization") or item.get("crm_organization") or "").lower()
    return (priority_map.get(str(item.get("queue_kind") or ""), 99), -epoch, organization)


def pipeline_rows(conn: sqlite3.Connection, include_hold: bool = False, campaign_id: int | None = None) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT
            ot.id AS thread_id,
            ot.contact_id,
            ot.primary_email,
            ot.primary_domain,
            COALESCE(ot.source_contact_method, CASE WHEN c.missing_email = 1 THEN 'contact_form' ELSE 'email' END) AS source_contact_method,
            ot.thread_status,
            ot.success_state,
            ot.first_touch_at,
            ot.last_outbound_at,
            ot.last_inbound_at,
            ot.last_touch_type,
            ot.next_followup_due_at,
            ot.followup_count,
            ot.last_message_id,
            c.organization,
            c.contact_name,
            c.email,
            c.category,
            c.subcategory,
            c.priority_score,
            c.priority_label,
            c.location,
            c.source_url,
            c.notes,
            c.missing_email,
            c.source,
            COALESCE(do.decision, rr.decision, CASE WHEN c.missing_email = 1 THEN 'REVIEW' ELSE 'SEND' END) AS decision,
            COALESCE(do.reason, rr.reason, '') AS reason,
            os.reply_outcome,
            os.followup_due_at,
            os.next_action,
            os.last_contacted_at,
            (
                SELECT COUNT(*)
                FROM outreach_touches t
                WHERE t.thread_id = ot.id
                  AND t.touch_status = 'sent'
            ) AS sent_count
        FROM outreach_threads ot
        JOIN contacts c ON c.id = ot.contact_id
        LEFT JOIN review_results rr ON rr.contact_id = c.id
        LEFT JOIN decision_overrides do ON do.contact_id = c.id
        LEFT JOIN outreach_status os ON os.contact_id = c.id
        ORDER BY
            CASE ot.thread_status
                WHEN 'replied' THEN 0
                WHEN 'followup_due' THEN 1
                WHEN 'followup_queued' THEN 2
                WHEN 'new' THEN 3
                WHEN 'sent_first_touch' THEN 4
                WHEN 'suppressed' THEN 5
                WHEN 'closed' THEN 6
                ELSE 7
            END,
            COALESCE(c.priority_score, 0) DESC,
            COALESCE(c.organization, '') ASC
        """
    ).fetchall()
    payload: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        if not include_hold and item["thread_status"] in {"suppressed", "closed"}:
            continue
        draft_row = conn.execute(
            """
            SELECT d.id, d.status, d.updated_at, d.imap_draft_saved, d.campaign_id, d.touch_type, camp.name AS campaign_name
            FROM drafts d
            LEFT JOIN campaigns camp ON camp.id = d.campaign_id
            WHERE d.thread_id = ? AND d.status != 'archived'
              AND d.status NOT IN ('sent_external', 'cancelled')
            ORDER BY
                CASE d.status
                    WHEN 'approved' THEN 0
                    WHEN 'edited' THEN 1
                    WHEN 'queued' THEN 2
                    WHEN 'staged' THEN 3
                    ELSE 4
                END,
                COALESCE(d.updated_at, d.created_at) DESC,
                d.id DESC
            LIMIT 1
            """,
            (item["thread_id"],),
        ).fetchone()
        if campaign_id and draft_row and draft_row["campaign_id"] != campaign_id:
            continue
        payload.append(
            {
                **item,
                "workflow_stage": item["thread_status"],
                "last_response_at": item.get("last_inbound_at") or "",
                "last_contacted_at": item.get("last_contacted_at") or item.get("last_outbound_at") or "",
                "draft_id": draft_row["id"] if draft_row else None,
                "draft_status": draft_row["status"] if draft_row else "not_queued",
                "draft_updated_at": draft_row["updated_at"] if draft_row else "",
                "staged": int(draft_row["imap_draft_saved"]) if draft_row else 0,
                "campaign_id": draft_row["campaign_id"] if draft_row else None,
                "campaign_name": draft_row["campaign_name"] if draft_row else "",
                "active_draft_id": draft_row["id"] if draft_row else None,
                "active_draft_type": draft_row["touch_type"] if draft_row else "",
            }
        )
    for item in payload:
        item.update(_segment_playbook_payload(item))
        if item.get("draft_id"):
            item.update(_draft_provenance_payload(conn, item))
        item.update(_bounce_context(conn, int(item["contact_id"]), thread_status=str(item.get("thread_status") or "")))
        item["thread_reason"] = _thread_reason(item)
        item["why_here"] = _why_here(item, "pipeline")
        item["recommended_action"] = _recommended_action(item, "pipeline")
        item["operator_state"] = _operator_state(item, "pipeline")
    return payload


def today_queue_rows(conn: sqlite3.Connection, config=None) -> list[dict[str, Any]]:
    queue: list[dict[str, Any]] = []

    for row in discovery_candidate_rows(conn, state="ready_to_promote", config=config):
        queue.append(
            {
                **row,
                "source_module": "discovery-lab",
                "queue_kind": "ready_to_promote",
                "queue_priority": 0,
            }
        )

    for row in pipeline_rows(conn, include_hold=False):
        if row.get("is_bounced"):
            queue.append(
                {
                    **row,
                    "source_module": "pipeline",
                    "queue_kind": "bounce_recovery",
                    "queue_priority": 1,
                }
            )
            continue
        if row.get("draft_id"):
            continue
        if row.get("decision") != "SEND":
            continue
        if row.get("thread_status") not in {"new", "followup_due"}:
            continue
        queue.append(
            {
                **row,
                "source_module": "pipeline",
                "queue_kind": "promoted_no_draft",
                "queue_priority": 1 if row.get("thread_status") == "new" else 2,
                "operator_state": "promoted_no_draft",
                "why_here": "This thread is draftable, but there is no active draft attached to it yet.",
                "recommended_action": "Build or regenerate the draft, then review and approve it before staging.",
            }
        )

    for row in draft_rows(conn):
        if row.get("status") == "staged":
            continue
        if row.get("status") == "approved":
            queue.append(
                {
                    **row,
                    "source_module": "draft-studio",
                    "queue_kind": "ready_to_stage",
                    "queue_priority": 3,
                }
            )
            continue
        queue.append(
            {
                **row,
                "source_module": "draft-studio",
                "queue_kind": "needs_review",
                "queue_priority": 4 if row.get("operator_state") == "needs_review" else 5,
            }
        )

    for row in response_rows(conn):
        operator_state = row.get("operator_state")
        if operator_state not in {"needs_verification", "positive", "needs_followup", "replied", "bounced"}:
            continue
        queue.append(
            {
                **row,
                "source_module": "response-monitor",
                "queue_kind": (
                    "reply_needs_verification"
                    if operator_state == "needs_verification"
                    else "bounce_recovery"
                    if operator_state == "bounced"
                    else "response_attention"
                ),
                "queue_priority": -1 if operator_state == "needs_verification" else 1 if operator_state == "bounced" else 6,
            }
        )

    queue.sort(
        key=_today_queue_sort_key,
    )
    return queue


def workspace_rows(conn: sqlite3.Connection, include_hold: bool = False, campaign_id: int | None = None) -> list[dict[str, Any]]:
    return pipeline_rows(conn, include_hold=include_hold, campaign_id=campaign_id)


def draft_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT
            d.id AS draft_id,
            d.contact_id,
            d.thread_id,
            d.campaign_id,
            d.created_at,
            d.updated_at,
            d.status,
            d.imap_draft_saved,
            d.campaign_type,
            d.touch_type,
            d.reply_target_message_id,
            d.subject,
            d.body,
            d.reason,
            c.organization,
            c.contact_name,
            c.email,
            c.source_url,
            c.priority_score,
            c.priority_label,
            ot.source_contact_method,
            ot.thread_status,
            ot.success_state,
            camp.name AS campaign_name
        FROM drafts d
        JOIN contacts c ON c.id = d.contact_id
        LEFT JOIN outreach_threads ot ON ot.id = d.thread_id
        LEFT JOIN campaigns camp ON camp.id = d.campaign_id
        WHERE d.status NOT IN ('archived', 'sent_external', 'cancelled')
        ORDER BY
            CASE d.touch_type WHEN 'followup_1' THEN 0 ELSE 1 END,
            CASE d.status WHEN 'approved' THEN 0 WHEN 'edited' THEN 1 WHEN 'queued' THEN 2 WHEN 'staged' THEN 3 ELSE 4 END,
            d.id ASC
        """
    ).fetchall()
    payload = []
    for row in rows:
        item = dict(row)
        item.update(_segment_playbook_payload(item))
        item.update(_draft_provenance_payload(conn, item))
        item["sent_count"] = conn.execute(
            "SELECT COUNT(*) FROM outreach_touches WHERE thread_id = ? AND touch_status = 'sent'",
            (item["thread_id"],),
        ).fetchone()[0] if item.get("thread_id") else 0
        item["last_outbound_at"] = conn.execute(
            "SELECT last_outbound_at FROM outreach_threads WHERE id = ?",
            (item["thread_id"],),
        ).fetchone()[0] if item.get("thread_id") else None
        item["followup_count"] = conn.execute(
            "SELECT followup_count FROM outreach_threads WHERE id = ?",
            (item["thread_id"],),
        ).fetchone()[0] if item.get("thread_id") else 0
        item.update(_bounce_context(conn, int(item["contact_id"]), thread_status=str(item.get("thread_status") or "")))
        item["thread_reason"] = _thread_reason(item)
        item["why_here"] = _why_here(item, "draft")
        item["recommended_action"] = _recommended_action(item, "draft")
        item["operator_state"] = _operator_state(item, "draft")
        item["draft_status_label"] = _draft_status_label(item)
        payload.append(item)
    return payload


def response_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = [
        dict(row)
        for row in conn.execute(
        """
        SELECT
            ot.id AS thread_id,
            ot.contact_id,
            c.organization,
            c.organization AS crm_organization,
            c.contact_name,
            c.contact_name AS crm_contact_name,
            ot.primary_email AS email,
            ot.primary_email AS crm_email,
            c.category,
            c.subcategory,
            c.priority_score,
            c.priority_label,
            c.location,
            c.source_url,
            c.notes,
            ot.success_state AS reply_outcome,
            COALESCE(os.followup_due_at, ot.next_followup_due_at) AS followup_due_at,
            os.next_action,
            ot.last_outbound_at AS last_contacted_at,
            ot.last_inbound_at AS last_response_at,
           ot.thread_status,
            COUNT(CASE WHEN t.touch_type = 'inbound_reply' THEN 1 END) AS response_count
        FROM outreach_threads ot
        JOIN contacts c ON c.id = ot.contact_id
        LEFT JOIN outreach_status os ON os.contact_id = c.id
        LEFT JOIN outreach_touches t ON t.thread_id = ot.id
        WHERE ot.last_inbound_at IS NOT NULL
           OR COALESCE(os.reply_outcome, '') != ''
           OR COALESCE(os.followup_due_at, '') != ''
           OR COALESCE(os.next_action, '') != ''
        GROUP BY ot.id
        ORDER BY COALESCE(ot.last_inbound_at, '') DESC, COALESCE(c.organization, '') ASC
        """
    ).fetchall()
    ]
    included_contact_ids: set[int] = set()
    included_thread_ids: set[int] = set()
    for row in rows:
        if row.get("contact_id"):
            included_contact_ids.add(int(row["contact_id"]))
        if row.get("thread_id"):
            included_thread_ids.add(int(row["thread_id"]))
        evidence = _latest_thread_reply_evidence(conn, int(row["thread_id"]))
        row.update(evidence)
        row.update(_reply_noise_payload(row))
        row.update(_segment_playbook_payload(row))
        row.update(_bounce_context(conn, int(row["contact_id"]), thread_status=str(row.get("thread_status") or "")))
        row["last_reply_date"] = row.get("reply_received_at") or row.get("last_response_at") or ""
        row["review_state"] = "confirmed"
        row["review_bucket"] = _review_bucket(row)
        row["match_confidence"] = row.get("match_confidence") or "high"
        row["resulting_thread_status"] = row.get("thread_status") or ""
        row["draft_blocked"] = bool(
            row.get("reply_outcome") == "declined"
            or row.get("thread_status") in {"suppressed", "closed", "declined"}
            or row.get("is_bounced")
            or str(row.get("next_action") or "").lower().startswith("stop follow-up")
        )
        row["thread_reason"] = _thread_reason(row)
        row["why_here"] = _why_here(row, "response")
        row["recommended_action"] = _recommended_action(row, "response")
        row["operator_state"] = _operator_state(row, "response")

    fallback_rows = [
        dict(row)
        for row in conn.execute(
            """
            SELECT
                c.id AS contact_id,
                c.organization,
                c.organization AS crm_organization,
                c.contact_name,
                c.contact_name AS crm_contact_name,
                c.email,
                c.email AS crm_email,
                c.category,
                c.subcategory,
                c.priority_score,
                c.priority_label,
                c.location,
                c.source_url,
                c.notes,
                COALESCE(os.reply_outcome, '') AS reply_outcome,
                COALESCE(os.followup_due_at, '') AS followup_due_at,
                COALESCE(os.next_action, '') AS next_action,
                COALESCE(os.last_contacted_at, '') AS last_contacted_at
            FROM contacts c
            LEFT JOIN outreach_status os ON os.contact_id = c.id
            LEFT JOIN outreach_threads ot ON ot.contact_id = c.id
            WHERE ot.id IS NULL
              AND (
                    COALESCE(os.reply_outcome, '') != ''
                    OR COALESCE(os.followup_due_at, '') != ''
                    OR COALESCE(os.next_action, '') != ''
                    OR EXISTS(
                        SELECT 1
                        FROM response_matches rm
                        WHERE COALESCE(rm.canonical_contact_id, rm.contact_id) = c.id
                    )
                  )
            ORDER BY COALESCE(os.last_contacted_at, '') DESC, COALESCE(c.organization, '') ASC
            """
        ).fetchall()
    ]
    for row in fallback_rows:
        canonical_id = canonical_contact_id(conn, int(row["contact_id"]))
        if canonical_id in included_contact_ids:
            continue
        thread_id = thread_id_for_contact(conn, canonical_id)
        if thread_id and thread_id in included_thread_ids:
            continue
        evidence = _latest_contact_reply_evidence(conn, canonical_id)
        row["contact_id"] = canonical_id
        row["thread_id"] = thread_id
        row["reply_outcome"] = row.get("reply_outcome") or evidence.get("response_match_outcome") or ""
        row["thread_status"] = "replied" if row["reply_outcome"] or evidence.get("reply_from_email") else "needs_verification"
        row["response_count"] = conn.execute(
            """
            SELECT COUNT(*)
            FROM response_matches
            WHERE COALESCE(canonical_contact_id, contact_id) = ?
            """,
            (canonical_id,),
        ).fetchone()[0]
        row.update(evidence)
        row.update(_reply_noise_payload(row))
        row.update(_bounce_context(conn, canonical_id, thread_status=str(row.get("thread_status") or "")))
        row["last_response_at"] = row.get("reply_received_at") or ""
        row["last_reply_date"] = row.get("reply_received_at") or ""
        row["review_state"] = "confirmed"
        row["review_bucket"] = _review_bucket(row)
        row["match_confidence"] = row.get("match_confidence") or "high"
        row["resulting_thread_status"] = row.get("thread_status") or ""
        row["draft_blocked"] = bool(
            row.get("reply_outcome") == "declined"
            or row.get("thread_status") in {"suppressed", "closed", "declined"}
            or row.get("is_bounced")
            or str(row.get("next_action") or "").lower().startswith("stop follow-up")
        )
        row["thread_reason"] = _thread_reason(row)
        row["why_here"] = _why_here(row, "response")
        row["recommended_action"] = _recommended_action(row, "response")
        row["operator_state"] = _operator_state(row, "response")
        rows.append(row)
        included_contact_ids.add(canonical_id)
        if thread_id:
            included_thread_ids.add(int(thread_id))

    review_rows = [
        dict(row)
        for row in conn.execute(
        """
        SELECT
            irr.id AS review_id,
            irr.candidate_thread_id AS thread_id,
            COALESCE(irr.canonical_contact_id, irr.candidate_contact_id) AS contact_id,
            c.organization,
            c.organization AS crm_organization,
            c.contact_name,
            c.contact_name AS crm_contact_name,
            c.email AS email,
            c.email AS crm_email,
            c.category,
            c.subcategory,
            c.priority_score,
            c.priority_label,
            c.location,
            c.source_url,
            c.notes,
            '' AS reply_outcome,
            '' AS followup_due_at,
            '' AS next_action,
            '' AS last_contacted_at,
            im.received_at AS last_response_at,
            'needs_verification' AS thread_status,
            1 AS response_count,
            irr.review_state,
            irr.matched_by,
            irr.match_confidence,
            irr.match_reason,
            irr.inbox_message_id,
            im.subject,
            im.body_snippet,
            im.from_email,
            im.from_name,
            im.received_at,
            '' AS outcome,
            irr.review_notes AS notes
        FROM inbound_reply_reviews irr
        JOIN inbox_messages im ON im.id = irr.inbox_message_id
        LEFT JOIN contacts c ON c.id = COALESCE(irr.canonical_contact_id, irr.candidate_contact_id)
        WHERE irr.review_state IN ('pending', 'rejected')
        """
    ).fetchall()
    ]
    for row in review_rows:
        row.update(_hydrate_reply_evidence(row))
        row.update(_reply_noise_payload(row))
        if row.get("contact_id"):
            row.update(_bounce_context(conn, int(row["contact_id"]), thread_status="needs_verification"))
        row["organization"] = row.get("crm_organization") or row.get("reply_sender") or row.get("reply_from_email") or "Unmatched reply"
        row["email"] = row.get("crm_email") or ""
        row["last_reply_date"] = row.get("reply_received_at") or row.get("last_response_at") or ""
        row["review_bucket"] = _review_bucket(row)
        row["draft_blocked"] = bool(row.get("is_bounced") or row["review_bucket"] == "ignored_noise")
        row["resulting_thread_status"] = row["review_bucket"]
        if row["review_bucket"] == "ignored_noise":
            row["thread_reason"] = "This inbox item was filtered out as non-outreach noise."
            row["why_here"] = "The inbox sync identified this as likely transactional or system mail, so it was removed from the active reply queue."
            row["recommended_action"] = "No action is required unless this message was filtered incorrectly."
        elif row["review_bucket"] == "rejected_unmatched":
            row["thread_reason"] = "This reply was rejected from reply handling and is kept only for auditability."
            row["why_here"] = "The system could not safely tie this inbox item to a valid outreach thread."
            row["recommended_action"] = "Remap it only if you can verify the correct thread or contact."
        else:
            row["thread_reason"] = "This reply is held for manual verification before it can update CRM state."
            row["why_here"] = "The system found partial evidence for this reply, but not enough to auto-assign it safely."
            row["recommended_action"] = "Confirm the proposed match, remap it to the right thread, or mark it unmatched."
        row["operator_state"] = _response_operator_state(row)
        rows.append(row)
    priority = {
        "needs_verification": 0,
        "bounced": 1,
        "needs_followup": 2,
        "positive": 3,
        "declined": 4,
        "replied": 5,
        "ignored_noise": 6,
        "rejected_unmatched": 7,
    }
    rows.sort(
        key=lambda item: (
            priority.get(_response_operator_state(item), 5),
            str(item.get("last_response_at") or ""),
            str(item.get("organization") or ""),
        )
    )
    return rows


def form_queue_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = pipeline_rows(conn, include_hold=False)
    return [row for row in rows if row.get("source_contact_method") == "contact_form" and row.get("source_url")]


def suppression_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT id, email, domain, organization, reason, created_at FROM suppression_list ORDER BY organization, domain, email").fetchall()
    return [dict(row) for row in rows]


def discovery_run_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM discovery_runs ORDER BY id DESC").fetchall()
    payload: list[dict[str, Any]] = []
    for row in rows:
        notes = _parse_json(row["notes"])
        payload.append(
            {
                "id": row["id"],
                "keyword": row["keyword"],
                "status": row["status"],
                "started_at": row["started_at"],
                "completed_at": row["completed_at"],
                "result_count": row["result_count"],
                "has_structured_metrics": bool(notes),
                "source_type": notes.get("source_type", ""),
                "source_name": notes.get("source_name", row["keyword"]),
                "search_result_pages": notes.get("search_result_pages", 0),
                "search_results": notes.get("search_results", 0),
                "urls_considered": notes.get("urls_considered", 0),
                "seed_urls": notes.get("seed_urls", 0),
                "sites_considered": notes.get("sites_considered", 0),
                "pages_fetched": notes.get("pages_fetched", 0),
                "browser_fetches": notes.get("browser_fetches", 0),
                "follow_pages_fetched": notes.get("follow_pages_fetched", 0),
                "contact_pages_fetched": notes.get("contact_pages_fetched", 0),
                "candidates_seen": notes.get("candidates_seen", 0),
                "accepted_rows": notes.get("accepted_rows", 0),
                "inserted_rows": notes.get("inserted_rows", row["result_count"]),
                "review_candidate_rows": notes.get("review_candidate_rows", 0),
                "discarded_rows": notes.get("discarded_rows", 0),
                "rejected_reasons": notes.get("rejected_reasons", {}),
                "accepted_samples": notes.get("accepted_samples", []),
            }
        )
    return payload


def discovery_candidate_rows(
    conn: sqlite3.Connection,
    include_discarded: bool = False,
    *,
    state: str | None = None,
    source_type: str | None = None,
    config=None,
) -> list[dict[str, Any]]:
    query = """
        SELECT dc.*, c.organization AS promoted_organization
        FROM discovery_candidates dc
        LEFT JOIN contacts c ON c.id = dc.promoted_contact_id
        WHERE COALESCE(dc.website_url, dc.source_url, '') != ''
          AND (
                COALESCE(dc.email, '') != ''
                OR LOWER(COALESCE(dc.decision_reason, '')) LIKE 'manual extraction%'
                OR LOWER(COALESCE(dc.source_url, '')) LIKE '%contact%'
                OR LOWER(COALESCE(dc.website_url, '')) LIKE '%contact%'
                OR LOWER(COALESCE(dc.review_notes, '')) LIKE '%contact form%'
              )
    """
    if source_type:
        query += " AND COALESCE(dc.source_type, '') = ?"
    params: list[Any] = []
    if source_type:
        params.append(source_type)
    payload: list[dict[str, Any]] = []
    for row in [dict(item) for item in conn.execute(query, params).fetchall()]:
        row["website_url"] = row.get("website_url") or row.get("source_url") or ""
        row["website_label"] = row.get("website_label") or _website_label(str(row["website_url"]), str(row.get("domain") or ""))
        row["state"] = _effective_candidate_state(row)
        row["decision"] = row.get("decision") or _state_to_decision(row["state"])
        if not include_discarded and row["state"] in {"junk", "reviewed", "reviewed_skip", "promoted", "suppressed"}:
            continue
        if state and row["state"] != state:
            continue
        payload.append(row)
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in payload:
        key = _candidate_org_key(row)
        groups.setdefault(key, []).append(row)
    org_metadata = _discovery_org_metadata(conn, payload)
    active_limit = max(1, int(getattr(config, "discovery_max_active_emails_per_org", 3)))
    annotated: list[dict[str, Any]] = []
    for items in groups.values():
        items.sort(
            key=lambda item: (
                _state_priority(item["state"]),
                -_discovery_email_rank(str(item.get("email") or "")),
                -(item.get("confidence_score") or 0),
                item.get("updated_at") or item.get("created_at") or "",
            )
        )
        best_email = next((str(item.get("email") or "") for item in items if item.get("email")), "")
        org_state = min((item["state"] for item in items), key=_state_priority, default="pending")
        conflict = outreach_conflict_status(
            conn,
            email=best_email,
            domain=str(items[0].get("domain") or "").strip().lower(),
            organization=items[0].get("organization") or "",
            source_url=str(items[0].get("website_url") or items[0].get("source_url") or ""),
        )
        already_contacted = bool(any(item.get("promoted_contact_id") for item in items) or conflict["blocked"] or conflict["already_contacted"])
        org_key = _discovery_org_key(
            str(items[0].get("organization") or ""),
            str(items[0].get("domain") or ""),
            str(items[0].get("website_url") or items[0].get("source_url") or ""),
        )
        novelty = org_metadata.get(org_key, {})
        keep_items = items if include_discarded else items[:active_limit]
        for row in keep_items:
            row["org_contact_count"] = len(items)
            row["org_best_email"] = best_email
            row["org_state"] = org_state
            row["already_contacted"] = already_contacted
            row["already_contacted_reason"] = str(conflict["reason"] or "")
            row.update(_contact_quality_payload(row))
            row.update(_segment_playbook_payload(row))
            row.update(novelty)
            row["operator_state"] = _operator_state(row, "discovery")
            row["why_here"] = _why_here(row, "discovery")
            row["recommended_action"] = _recommended_action(row, "discovery")
            annotated.append(row)
    annotated.sort(
        key=lambda item: (
            _state_priority(item.get("org_state") or item["state"]),
            _state_priority(item["state"]),
            -(item.get("contact_quality_score") or 0),
            -(item.get("confidence_score") or 0),
            item.get("updated_at") or item.get("created_at") or "",
        )
    )
    return annotated


def discovery_candidate_detail(conn: sqlite3.Connection, candidate_id: int) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT dc.*, c.organization AS promoted_organization
        FROM discovery_candidates dc
        LEFT JOIN contacts c ON c.id = dc.promoted_contact_id
        WHERE dc.id = ?
        """,
        (candidate_id,),
    ).fetchone()
    if row is None:
        raise KeyError(f"Missing candidate_id={candidate_id}")
    payload = dict(row)
    payload["website_url"] = payload.get("website_url") or payload.get("source_url") or ""
    payload["website_label"] = payload.get("website_label") or _website_label(str(payload["website_url"]), str(payload.get("domain") or ""))
    payload["state"] = _effective_candidate_state(payload)
    payload.update(_contact_quality_payload(payload))
    payload.update(_segment_playbook_payload(payload))
    org_key = _discovery_org_key(
        str(payload.get("organization") or ""),
        str(payload.get("domain") or ""),
        str(payload.get("website_url") or payload.get("source_url") or ""),
    )
    payload.update(_discovery_org_metadata(conn, [payload]).get(org_key, {}))
    return payload


def discovery_source_rows() -> list[dict[str, str]]:
    return list_discovery_sources()


def campaign_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT c.id, c.name, c.status, c.description, c.created_at, c.updated_at,
               COUNT(d.id) AS draft_count
        FROM campaigns c
        LEFT JOIN drafts d ON d.campaign_id = c.id
        GROUP BY c.id
        ORDER BY c.name ASC
        """
    ).fetchall()
    return [dict(row) for row in rows]


def raw_csv_rows(config, include_siblings: bool = True) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    directories = [config.data_dir]
    if include_siblings:
        directories.append(config.project_root.parent)
    for directory in directories:
        if not directory.exists():
            continue
        for path in sorted(directory.glob("*.csv")):
            rows.append(
                {
                    "name": path.name,
                    "location": str(path),
                    "kind": "csv",
                    "slug": slugify(path.stem),
                }
            )
    return rows


def raw_mail_rows(conn: sqlite3.Connection, kind: str) -> list[dict[str, Any]]:
    if kind == "sent":
        rows = conn.execute(
            """
            SELECT sent_at, to_email, to_name, subject, body_snippet, mailbox_folder
            FROM sent_messages ORDER BY sent_at DESC LIMIT 200
            """
        ).fetchall()
        return [dict(row) for row in rows]
    rows = conn.execute(
        """
        SELECT received_at, from_email, from_name, subject, body_snippet, mailbox_folder
        FROM inbox_messages ORDER BY received_at DESC LIMIT 200
        """
    ).fetchall()
    return [dict(row) for row in rows]


def ai_usage_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = conn.execute(
        """
        SELECT task_type, status, model, COUNT(*) AS call_count
        FROM ai_calls
        WHERE created_at >= datetime('now', '-7 day')
        GROUP BY task_type, status, model
        ORDER BY task_type, status, model
        """
    ).fetchall()
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        task = row["task_type"]
        bucket = grouped.setdefault(task, {"calls": 0, "success": 0, "failed": 0, "models": {}})
        bucket["calls"] += int(row["call_count"] or 0)
        if row["status"] == "success":
            bucket["success"] += int(row["call_count"] or 0)
        else:
            bucket["failed"] += int(row["call_count"] or 0)
        bucket["models"][row["model"] or "unknown"] = int(row["call_count"] or 0)
    return grouped


def ai_call_rows(conn: sqlite3.Connection, limit: int = 100) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT *
        FROM ai_calls
        ORDER BY id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [dict(row) for row in rows]


def source_family_yield_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = discovery_run_rows(conn)
    cutoff = datetime.now().astimezone().replace(microsecond=0)
    payload: dict[str, dict[str, Any]] = {}
    for row in rows:
        started_at = row.get("started_at") or ""
        started = _parse_iso_datetime(started_at)
        if started is None:
            continue
        if (cutoff - started).days > 7:
            continue
        source_key = row.get("source_type") or "unknown"
        bucket = payload.setdefault(
            source_key,
            {
                "source_family": source_key,
                "runs": 0,
                "orgs_added": 0,
                "duplicates_pruned": 0,
                "already_contacted_filtered": 0,
                "suppressed_filtered": 0,
                "promotions": 0,
                "replies": 0,
            },
        )
        rejected = row.get("rejected_reasons") or {}
        bucket["runs"] += 1
        bucket["orgs_added"] += int(row.get("review_candidate_rows") or 0)
        bucket["duplicates_pruned"] += int(rejected.get("duplicate", 0)) + int(rejected.get("duplicate_org", 0))
        bucket["already_contacted_filtered"] += int(rejected.get("already known email", 0)) + int(rejected.get("already_contacted", 0))
        bucket["suppressed_filtered"] += int(rejected.get("suppressed organization", 0)) + int(rejected.get("suppressed domain", 0))
    return sorted(payload.values(), key=lambda item: (-item["orgs_added"], item["source_family"]))


def summary_payload(config) -> dict[str, Any]:
    conn = connect(config.db_path)
    try:
        init_db(conn)
        stats = get_stats(conn)
        pipeline = pipeline_rows(conn, include_hold=True)
        today_queue = today_queue_rows(conn, config=config)
        responses = response_rows(conn)
        runs = discovery_run_rows(conn)
        discovery_rows = discovery_candidate_rows(conn, config=config)
        form_rows = form_queue_rows(conn)
        discovery_status = discovery_status_payload(conn, config)
        draft_preflight = conn.execute(
            """
            SELECT
                COUNT(*) AS total_drafts,
                SUM(CASE WHEN status NOT IN ('archived', 'sent_external', 'cancelled') THEN 1 ELSE 0 END) AS local_drafts,
                SUM(CASE WHEN status IN ('archived', 'sent_external', 'cancelled') THEN 1 ELSE 0 END) AS archived_drafts,
                SUM(CASE WHEN status NOT IN ('archived', 'sent_external', 'cancelled') AND imap_draft_saved = 0 THEN 1 ELSE 0 END) AS unstaged_local_drafts,
                SUM(CASE WHEN status NOT IN ('archived', 'sent_external', 'cancelled') AND imap_draft_saved = 0 AND status = 'approved' THEN 1 ELSE 0 END) AS approved_unstaged_drafts,
                MAX(updated_at) AS latest_local_draft_updated_at
            FROM drafts
            """
        ).fetchone()
        latest_draft_at = draft_preflight["latest_local_draft_updated_at"] or ""
        running_discovery = conn.execute(
            """
            SELECT id, operation_type, started_at, payload_json
            FROM operations
            WHERE operation_type IN ('discover', 'daily_discovery_refill', 'auto_review_discovery') AND status = 'running'
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
        latest_sync_row = conn.execute(
            """
            SELECT id, operation_type, status, started_at, completed_at, heartbeat_at, timeout_seconds, summary_json, error_code, error_message, recovery_reason
            FROM operations
            WHERE operation_type IN ('sync_workspace', 'sync_sent', 'sync_inbox', 'review')
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
        latest_sync_operation = None
        if latest_sync_row is not None:
            latest_sync_operation = {
                "id": int(latest_sync_row["id"]),
                "operation_type": latest_sync_row["operation_type"],
                "status": latest_sync_row["status"],
                "started_at": latest_sync_row["started_at"],
                "completed_at": latest_sync_row["completed_at"],
                "heartbeat_at": latest_sync_row["heartbeat_at"],
                "timeout_seconds": int(latest_sync_row["timeout_seconds"] or 0),
                "summary": _parse_json(latest_sync_row["summary_json"]),
                "error_code": latest_sync_row["error_code"],
                "error_message": latest_sync_row["error_message"],
                "recovery_reason": latest_sync_row["recovery_reason"],
            }
        latest_reply_audit_row = conn.execute(
            """
            SELECT id, operation_type, status, started_at, completed_at, heartbeat_at, timeout_seconds, summary_json, error_code, error_message, recovery_reason
            FROM operations
            WHERE operation_type = 'audit_reply_system'
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
        latest_reply_audit_operation = None
        if latest_reply_audit_row is not None:
            latest_reply_audit_operation = {
                "id": int(latest_reply_audit_row["id"]),
                "operation_type": latest_reply_audit_row["operation_type"],
                "status": latest_reply_audit_row["status"],
                "started_at": latest_reply_audit_row["started_at"],
                "completed_at": latest_reply_audit_row["completed_at"],
                "heartbeat_at": latest_reply_audit_row["heartbeat_at"],
                "timeout_seconds": int(latest_reply_audit_row["timeout_seconds"] or 0),
                "summary": _parse_json(latest_reply_audit_row["summary_json"]),
                "error_code": latest_reply_audit_row["error_code"],
                "error_message": latest_reply_audit_row["error_message"],
                "recovery_reason": latest_reply_audit_row["recovery_reason"],
            }
        response_bucket_counts: dict[str, int] = {}
        for row in responses:
            bucket = str(row.get("review_bucket") or "confirmed_replies")
            response_bucket_counts[bucket] = response_bucket_counts.get(bucket, 0) + 1
        return {
            **stats,
            "new_prospect_count": sum(1 for row in pipeline if row["thread_status"] == "new"),
            "first_touch_sent_count": sum(1 for row in pipeline if row["thread_status"] == "sent_first_touch"),
            "followup_due_count": sum(1 for row in pipeline if row["thread_status"] == "followup_due"),
            "send_count": sum(1 for row in pipeline if row["decision"] == "SEND"),
            "hold_count": sum(1 for row in pipeline if row["decision"] == "HOLD"),
            "review_count": sum(1 for row in pipeline if row["decision"] == "REVIEW"),
            "responded_count": sum(
                1
                for row in responses
                if row.get("response_count") and str(row.get("review_bucket") or "") not in {"ignored_noise", "rejected_unmatched"}
            ),
            "positive_count": sum(1 for row in responses if row["reply_outcome"] == "positive"),
            "awaiting_response_count": sum(1 for row in pipeline if row["thread_status"] in {"sent_first_touch", "followup_due", "followup_queued"}),
            "form_queue_count": len(form_rows),
            "form_queue_new_count": sum(1 for row in form_rows if row.get("thread_status") == "new"),
            "form_queue_followup_due_count": sum(1 for row in form_rows if row.get("thread_status") == "followup_due"),
            "form_queue_waiting_count": sum(1 for row in form_rows if row.get("thread_status") in {"sent_first_touch", "followup_queued"}),
            "candidate_pending_count": sum(1 for row in discovery_rows if row["state"] == "pending"),
            "candidate_shortlist_count": sum(1 for row in discovery_rows if row["state"] in {"shortlist", "ready_to_promote"}),
            "candidate_deferred_count": sum(1 for row in discovery_rows if row["state"] == "retry_later"),
            "candidate_inbox_count": sum(1 for row in discovery_rows if row["state"] in {"pending", "shortlist", "retry_later", "researching", "ready_to_promote", "reviewed_keep"}),
            "latest_discovery": runs[0] if runs else None,
            "local_draft_count": int(draft_preflight["local_drafts"] or 0),
            "archived_draft_count": int(draft_preflight["archived_drafts"] or 0),
            "total_draft_count": int(draft_preflight["total_drafts"] or 0),
            "unstaged_local_drafts": int(draft_preflight["unstaged_local_drafts"] or 0),
            "approved_unstaged_drafts": int(draft_preflight["approved_unstaged_drafts"] or 0),
            "latest_local_draft_updated_at": latest_draft_at,
            "imap_stale_warning": bool((draft_preflight["unstaged_local_drafts"] or 0) > 0),
            "active_local_drafts": int(draft_preflight["local_drafts"] or 0),
            "sent_external_draft_count": int(stats["drafts"] - int(draft_preflight["local_drafts"] or 0) - int(draft_preflight["archived_drafts"] or 0)),
            "promoted_no_draft_count": sum(1 for row in today_queue if str(row.get("queue_kind") or "") == "promoted_no_draft"),
            "draft_needs_review_count": sum(1 for row in today_queue if str(row.get("queue_kind") or "") == "needs_review"),
            "ready_to_stage_count": sum(1 for row in today_queue if str(row.get("queue_kind") or "") == "ready_to_stage"),
            "reply_needs_verification_count": sum(1 for row in today_queue if str(row.get("queue_kind") or "") == "reply_needs_verification"),
            "active_org_count": discovery_status["active_org_count"],
            "discovery_target_org_count": discovery_status["target_org_count"],
            "discovery_last_run_status": discovery_status["last_run_status"],
            "discovery_added_today": discovery_status["added_today"],
            "followup_met_count": _followup_met_recipient_count(conn),
            "declined_count": int(conn.execute("SELECT COUNT(*) FROM outreach_threads WHERE success_state = 'declined'").fetchone()[0] or 0),
            "bounced_count": int(conn.execute("SELECT COUNT(*) FROM contact_events WHERE event_type = 'bounced'").fetchone()[0] or 0),
            "today_queue_count": len(today_queue),
            "today_queue": today_queue[:20],
            "ai_usage": ai_usage_summary(conn),
            "source_family_yield": source_family_yield_rows(conn),
            "latest_sync_operation": latest_sync_operation,
            "latest_reply_audit_operation": latest_reply_audit_operation,
            "response_bucket_counts": response_bucket_counts,
            "discovery_active_operation": {
                "id": int(running_discovery["id"]),
                "started_at": running_discovery["started_at"],
                "payload": _parse_json(running_discovery["payload_json"]),
            } if running_discovery else None,
            "discovery_status": discovery_status,
        }
    finally:
        conn.close()


def fetch_contact_detail(conn: sqlite3.Connection, contact_id: int) -> dict[str, Any]:
    contact = fetch_contact(conn, contact_id)
    thread = conn.execute("SELECT id FROM outreach_threads WHERE contact_id = ?", (contact_id,)).fetchone()
    thread_status = ""
    source_contact_method = "contact_form" if int(contact.get("missing_email") or 0) else "email"
    if thread:
        try:
            thread_payload = fetch_thread(conn, int(thread["id"]))
            thread_status = str(thread_payload.get("thread_status") or "")
            source_contact_method = str(thread_payload.get("source_contact_method") or source_contact_method)
        except KeyError:
            thread_status = ""
    alternates = contact_alternate_email_candidates(conn, contact_id)
    bounce = _bounce_context(conn, contact_id, thread_status=thread_status, include_alternates=True)
    deal_tracker = fetch_deal_tracker(conn, contact_id)
    contact_form_helper = _contact_form_helper_payload(
        conn,
        contact,
        thread_status=thread_status,
        source_contact_method=source_contact_method,
    )
    return {
        "contact": contact,
        "timeline": contact_timeline(conn, contact_id),
        "thread_id": int(thread["id"]) if thread else None,
        "alternate_emails": alternates,
        "reply_review": _latest_contact_reply_evidence(conn, canonical_contact_id(conn, contact_id)),
        "deal_tracker": deal_tracker,
        "contact_form_helper": contact_form_helper,
        **bounce,
        "recommended_action": (
            "Choose an alternate organization email, then use Swap Email + Return To Queue."
            if bounce.get("is_bounced")
            else "Save contact updates as needed."
        ),
    }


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


def _effective_candidate_state(row: dict[str, Any]) -> str:
    raw_state = (row.get("state") or "").strip().lower()
    raw_decision = (row.get("decision") or "").strip().lower()
    if raw_state and raw_state != "pending":
        return raw_state
    if raw_decision in {"shortlist", "deferred", "reviewed", "rejected", "discarded", "promoted"}:
        return _decision_to_state(raw_decision)
    return raw_state or _decision_to_state(raw_decision)


def discovery_status_payload(conn: sqlite3.Connection, config) -> dict[str, Any]:
    latest_refill = discovery_last_refill_status(conn)
    active_operation = conn.execute(
        """
        SELECT id, operation_type, started_at, payload_json
        FROM operations
        WHERE operation_type IN ('discover', 'daily_discovery_refill', 'auto_review_discovery')
          AND status = 'running'
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    return {
        "active_org_count": active_discovery_org_count(conn),
        "target_org_count": int(getattr(config, "discovery_target_active_orgs", 75)),
        "high_water_org_count": int(getattr(config, "discovery_high_water_active_orgs", 90)),
        "added_today": discovery_added_today(conn),
        "last_run_status": (latest_refill or {}).get("summary", {}).get("result", {}).get("status") if latest_refill else None,
        "skip_reason": (latest_refill or {}).get("summary", {}).get("result", {}).get("skip_reason") if latest_refill else None,
        "last_refill": latest_refill,
        "llm_budget": discovery_llm_budget_state(conn, config),
        "source_family_yield": source_family_yield_rows(conn),
        "active_operation": {
            "id": int(active_operation["id"]),
            "operation_type": active_operation["operation_type"],
            "started_at": active_operation["started_at"],
            "payload": _parse_json(active_operation["payload_json"]),
        } if active_operation else None,
    }


def _candidate_org_key(row: dict[str, Any]) -> str:
    normalized = normalize_organization(row.get("organization"))
    if normalized:
        return normalized
    domain = (row.get("domain") or "").strip().lower()
    if domain:
        return domain
    return _website_label(str(row.get("website_url") or row.get("source_url") or ""), domain)


def _state_priority(state: str) -> int:
    return {
        "ready_to_promote": 0,
        "shortlist": 1,
        "reviewed_keep": 2,
        "researching": 3,
        "pending": 4,
        "retry_later": 5,
        "reviewed": 6,
        "reviewed_skip": 7,
        "promoted": 8,
        "suppressed": 9,
        "junk": 10,
    }.get((state or "").strip().lower(), 99)


def _discovery_email_rank(email: str) -> int:
    local = (email or "").split("@")[0].strip().lower()
    if not local:
        return -100
    score = 20
    if local in {"press", "media", "editor", "editorial", "communications", "communication", "programs", "education", "outreach"}:
        score += 12
    if local in {"info", "hello", "contact", "team", "news", "support"}:
        score -= 4
    if local in {"security", "privacy", "legal", "records", "foia", "subscriptions", "orders", "tickets", "webmaster", "complaint", "complaints", "hotline"}:
        score -= 14
    return score


def _followup_met_recipient_count(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        """
        SELECT to_email, sent_at
        FROM sent_messages
        WHERE COALESCE(to_email, '') != ''
        ORDER BY LOWER(to_email), sent_at
        """
    ).fetchall()
    by_email: dict[str, list[str]] = {}
    for row in rows:
        email = (row["to_email"] or "").strip().lower()
        if email:
            by_email.setdefault(email, []).append(row["sent_at"])
    met = 0
    for sent_at_values in by_email.values():
        if len(sent_at_values) < 2:
            continue
        timestamps = [datetime.fromisoformat(value) for value in sent_at_values if value]
        if not timestamps:
            continue
        timestamps.sort()
        if any((later - earlier).total_seconds() >= 86400 for earlier, later in zip(timestamps, timestamps[1:])):
            met += 1
    return met


def fetch_thread_detail(conn: sqlite3.Connection, thread_id: int) -> dict[str, Any]:
    thread = fetch_thread(conn, thread_id)
    deal_tracker = fetch_deal_tracker(conn, int(thread["contact_id"]))
    contact_form_helper = _contact_form_helper_payload(
        conn,
        {
            "id": thread["contact_id"],
            "missing_email": 1 if thread.get("source_contact_method") == "contact_form" else 0,
            "source_url": thread.get("source_url") or "",
        },
        thread_status=str(thread.get("thread_status") or ""),
        source_contact_method=str(thread.get("source_contact_method") or ""),
    )
    bounce = _bounce_context(
        conn,
        int(thread["contact_id"]),
        thread_status=str(thread.get("thread_status") or ""),
        include_alternates=True,
    )
    return {
        "thread": {**thread, **bounce},
        "timeline": thread_timeline(conn, thread_id),
        "touches": thread_touch_rows(conn, thread_id),
        "reply_review": _latest_thread_reply_evidence(conn, thread_id),
        "deal_tracker": deal_tracker,
        "contact_form_helper": contact_form_helper,
        **bounce,
        "recommended_action": (
            "Choose an alternate organization email, then use Swap Email + Return To Queue."
            if bounce.get("is_bounced")
            else ""
        ),
    }


def thread_touch_rows(conn: sqlite3.Connection, thread_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT *
        FROM outreach_touches
        WHERE thread_id = ?
        ORDER BY occurred_at DESC, id DESC
        """,
        (thread_id,),
    ).fetchall()
    return [dict(row) for row in rows]
