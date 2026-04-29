from __future__ import annotations

import hashlib
import logging
from datetime import UTC
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime

from .normalize import extract_domain, infer_organization_from_domain, normalize_email_literal, parse_display_name
from .utils import compact_whitespace, utc_now_iso

LOGGER = logging.getLogger(__name__)


def build_raw_hash(raw_message: bytes) -> str:
    return hashlib.sha256(raw_message).hexdigest()


def extract_body_snippet(message) -> str:
    snippets: list[str] = []
    if message.is_multipart():
        for part in message.walk():
            if part.get_content_type() == "text/plain" and "attachment" not in str(part.get("Content-Disposition", "")).lower():
                try:
                    snippets.append(part.get_content())
                except Exception:
                    continue
    else:
        try:
            snippets.append(message.get_content())
        except Exception:
            snippets.append("")
    return compact_whitespace(" ".join(snippets))[:240]


def parse_recipients(header_values: list[str | None]) -> list[dict]:
    parsed: list[dict] = []
    for name, email in getaddresses([value or "" for value in header_values]):
        clean_name, clean_email = parse_display_name(f"{name} <{email}>")
        clean_email = normalize_email_literal(clean_email)
        if not clean_email or "@" not in clean_email:
            if name or email:
                LOGGER.warning("Skipping malformed recipient entry: %s <%s>", name, email)
            continue
        parsed.append({"to_name": clean_name, "to_email": clean_email, "domain": extract_domain(clean_email)})
    return parsed


def parse_message(raw_message: bytes, mailbox_folder: str) -> dict:
    message = BytesParser(policy=policy.default).parsebytes(raw_message)
    raw_hash = build_raw_hash(raw_message)
    sent_at = utc_now_iso()
    if message.get("Date"):
        try:
            sent_at = parsedate_to_datetime(message["Date"]).astimezone(UTC).replace(microsecond=0).isoformat()
        except Exception:
            sent_at = utc_now_iso()

    recipients = parse_recipients([message.get("To"), message.get("Cc")])
    message_id = compact_whitespace(message.get("Message-ID", "")) or raw_hash
    return {
        "message_id": message_id,
        "raw_hash": raw_hash,
        "sent_at": sent_at,
        "subject": compact_whitespace(message.get("Subject", "")),
        "body_snippet": extract_body_snippet(message),
        "organization_guess": infer_organization_from_domain(recipients[0]["domain"]) if recipients else "",
        "mailbox_folder": mailbox_folder,
        "recipients": recipients,
    }
