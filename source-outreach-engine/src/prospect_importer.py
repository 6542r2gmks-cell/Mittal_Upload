from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

from .db import upsert_contact
from .enrichment import enrich_contact
from .normalize import normalize_email_literal
from .utils import utc_now_iso

PROSPECT_COLUMNS = {"organization", "contact_name", "email", "category", "subcategory", "source", "source_url", "location", "notes"}
SUPPRESSION_COLUMNS = {"email", "domain", "organization", "reason"}
FIELD_ALIASES = {
    "organization": ["organization", "influencer"],
    "contact_name": ["contact_name", "contact name"],
    "email": ["email", "contact email"],
    "category": ["category"],
    "subcategory": ["subcategory"],
    "source": ["source"],
    "source_url": ["source_url", "source url", "url", "website"],
    "location": ["location"],
    "notes": ["notes"],
    "platform_focus": ["platform/focus", "platform", "focus"],
}


def _canonical_header_map(fieldnames: list[str] | None) -> dict[str, str]:
    mapping: dict[str, str] = {}
    normalized_headers = {header.strip().lower(): header for header in (fieldnames or [])}
    for target, aliases in FIELD_ALIASES.items():
        for alias in aliases:
            if alias in normalized_headers:
                mapping[target] = normalized_headers[alias]
                break
    return mapping


def _row_value(row: dict[str, str], header_map: dict[str, str], field: str) -> str:
    header = header_map.get(field)
    return (row.get(header, "") if header else "").strip()


def _clean_email(value: str) -> str:
    email = normalize_email_literal(value)
    if "[email" in email or "protected]" in email or "email protected" in email:
        return ""
    return email


def _normalized_prospect_row(row: dict[str, str], header_map: dict[str, str], csv_path: Path) -> dict[str, str]:
    category = _row_value(row, header_map, "category").lower()
    if not category and "influencer" in csv_path.stem.lower():
        category = "influencer"

    organization = _row_value(row, header_map, "organization")
    contact_name = _row_value(row, header_map, "contact_name")
    platform_focus = _row_value(row, header_map, "platform_focus")
    notes = _row_value(row, header_map, "notes")
    if platform_focus:
        notes = f"{platform_focus}. {notes}".strip(". ").strip()

    return {
        "organization": organization,
        "contact_name": contact_name,
        "email": _clean_email(_row_value(row, header_map, "email")),
        "category": category,
        "subcategory": _row_value(row, header_map, "subcategory"),
        "source": _row_value(row, header_map, "source") or "csv_import",
        "source_url": _row_value(row, header_map, "source_url"),
        "location": _row_value(row, header_map, "location"),
        "notes": notes,
    }


def import_prospects(conn: sqlite3.Connection, config, csv_path: str | Path) -> dict:
    path = Path(csv_path)
    inserted = 0
    updated = 0
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(line for line in handle if line.strip())
        header_map = _canonical_header_map(reader.fieldnames)
        required_core = {"organization", "email"}
        if not required_core.issubset(header_map):
            raise ValueError(
                "Prospect CSV must include organization/influencer and email/contact email columns"
            )
        for row in reader:
            normalized = _normalized_prospect_row(row, header_map, path)
            enriched = enrich_contact(
                normalized,
                config.scoring_rules,
            )
            _, was_inserted = upsert_contact(conn, enriched, config.plus_address_domains)
            inserted += int(was_inserted)
            updated += int(not was_inserted)
    conn.commit()
    return {"inserted": inserted, "updated": updated, "path": str(path)}


def import_suppression(conn: sqlite3.Connection, csv_path: str | Path) -> dict:
    path = Path(csv_path)
    inserted = 0
    updated = 0
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(line for line in handle if line.strip())
        missing = SUPPRESSION_COLUMNS - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Missing required columns: {', '.join(sorted(missing))}")
        for row in reader:
            payload = {
                "email": normalize_email_literal(row.get("email", "")) or None,
                "domain": (row.get("domain", "") or "").strip().lower() or None,
                "organization": (row.get("organization", "") or "").strip() or None,
                "reason": (row.get("reason", "") or "").strip(),
                "created_at": utc_now_iso(),
            }
            existing = None
            if payload["email"]:
                existing = conn.execute("SELECT id FROM suppression_list WHERE email = ?", (payload["email"],)).fetchone()
            elif payload["domain"]:
                existing = conn.execute("SELECT id FROM suppression_list WHERE domain = ?", (payload["domain"],)).fetchone()
            elif payload["organization"]:
                existing = conn.execute("SELECT id FROM suppression_list WHERE organization = ?", (payload["organization"],)).fetchone()
            if existing:
                conn.execute(
                    "UPDATE suppression_list SET domain = ?, organization = ?, reason = ? WHERE id = ?",
                    (payload["domain"], payload["organization"], payload["reason"], existing["id"]),
                )
                updated += 1
            else:
                conn.execute(
                    "INSERT INTO suppression_list (email, domain, organization, reason, created_at) VALUES (?, ?, ?, ?, ?)",
                    (payload["email"], payload["domain"], payload["organization"], payload["reason"], payload["created_at"]),
                )
                inserted += 1
    conn.commit()
    return {"inserted": inserted, "updated": updated, "path": str(path)}
