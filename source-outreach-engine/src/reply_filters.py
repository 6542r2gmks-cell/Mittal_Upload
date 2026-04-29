from __future__ import annotations

import re
from typing import Any

from .normalize import extract_domain, normalize_email_literal
from .utils import compact_whitespace

SYSTEM_LOCAL_PART_PREFIXES = (
    "noreply",
    "no-reply",
    "do-not-reply",
    "donotreply",
    "mailer-daemon",
    "postmaster",
    "notifications",
    "notification",
    "accounts",
    "accountservices",
)

SYSTEM_DOMAIN_SNIPPETS = (
    "github.com",
    "githubapp.com",
    "mailchimp.com",
    "mandrillapp.com",
    "sendgrid.net",
    "mailgun.org",
    "cloudflare.net",
    "em1.cloudflare.com",
    "cloudflareemail.com",
    "cloudflare-mail.com",
    "bowker.com",
    "ingramspark.com",
    "ingramcontent.com",
    "lightningsource.com",
    "redditads.com",
    "producthunt.com",
    "supabase.com",
)

SYSTEM_SUBJECT_PATTERNS = (
    re.compile(r"\bverification code\b", re.I),
    re.compile(r"\bverify your (email|account)\b", re.I),
    re.compile(r"\bcomplete your registration\b", re.I),
    re.compile(r"\bwelcome to\b", re.I),
    re.compile(r"\byou now have access to\b", re.I),
    re.compile(r"\baccount (services|verification)\b", re.I),
    re.compile(r"\bconfirm your (subscription|email)\b", re.I),
    re.compile(r"\bpassword reset\b", re.I),
    re.compile(r"\bweekly insights\b", re.I),
    re.compile(r"\bdaily list status update\b", re.I),
    re.compile(r"\byou have been awarded a badge\b", re.I),
    re.compile(r"\bclaim your \$?\d+ credit\b", re.I),
    re.compile(r"\bcongrats on passing\b", re.I),
    re.compile(r"\bview in browser\b", re.I),
    re.compile(r"\bautomatic reply\b", re.I),
    re.compile(r"\border confirmation\b", re.I),
    re.compile(r"\bconversion tracking tag\b", re.I),
    re.compile(r"\bproject .* paused\b", re.I),
    re.compile(r"\bintroducing dynamic workers\b", re.I),
    re.compile(r"\bthinking about choosing the pro plan\b", re.I),
)

SYSTEM_BODY_PATTERNS = (
    re.compile(r"\bverification code\b", re.I),
    re.compile(r"\bkeep this information safe\b", re.I),
    re.compile(r"\busername:\b", re.I),
    re.compile(r"\bwelcome to myidentifiers\b", re.I),
    re.compile(r"\bgithub copilot\b", re.I),
    re.compile(r"\bmanage preferences\b", re.I),
    re.compile(r"\bunsubscribe\b", re.I),
    re.compile(r"\bconfirm your (subscription|email)\b", re.I),
    re.compile(r"\bcomplete your registration\b", re.I),
    re.compile(r"\baccess the site\b", re.I),
    re.compile(r"\bview in browser\b", re.I),
    re.compile(r"\bview email dashboard\b", re.I),
    re.compile(r"\bweekly summary\b", re.I),
    re.compile(r"\bdaily list status update\b", re.I),
    re.compile(r"\byou have been awarded a badge\b", re.I),
    re.compile(r"\bproduct hunt\b", re.I),
    re.compile(r"\breddit pro\b", re.I),
    re.compile(r"\bingramspark\b", re.I),
    re.compile(r"\bautomatic reply\b", re.I),
    re.compile(r"\border confirmation\b", re.I),
    re.compile(r"\bconversion tracking tag\b", re.I),
    re.compile(r"\byour .* project .* paused\b", re.I),
)

REPLY_SUBJECT_PREFIX = re.compile(r"^\s*(re|fw|fwd)\s*:", re.I)
EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

BOUNCE_SUBJECT_PATTERNS = (
    re.compile(r"\bundeliver(?:able|ed)?\b", re.I),
    re.compile(r"\bdelivery status notification\b", re.I),
    re.compile(r"\bmail returned to sender\b", re.I),
    re.compile(r"\breturned to sender\b", re.I),
    re.compile(r"\bfailed to deliver\b", re.I),
)

BOUNCE_BODY_PATTERNS = (
    re.compile(r"\bcould(?: not|n't) be delivered\b", re.I),
    re.compile(r"\bwas not delivered\b", re.I),
    re.compile(r"\bdelivery to the following recipient", re.I),
    re.compile(r"\bmailbox unavailable\b", re.I),
    re.compile(r"\bwasn't found at\b", re.I),
    re.compile(r"\btried to contact\b", re.I),
)

FAILED_RECIPIENT_PATTERNS = (
    re.compile(r"\byour message to\s+<?([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})>?\s+could(?: not|n't)\s+be delivered\b", re.I),
    re.compile(r"\bmessage to\s+<?([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})>?\s+could(?: not|n't)\s+be delivered\b", re.I),
    re.compile(r"\bdelivery to the following recipient(?:s)? failed(?: permanently)?:?\s*<?([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})>?", re.I),
    re.compile(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b[^\\n]{0,120}\b(?:could(?: not|n't) be delivered|wasn't found at|not found at)\b", re.I),
)

FAILED_LOCAL_PART_PATTERNS = (
    re.compile(r"\bgroup you tried to contact\s+\(([^)@\s]+)\)", re.I),
    re.compile(r"\brecipient(?: address)?\s+([A-Za-z0-9._%+-]+)\s+(?:may not exist|was not found)\b", re.I),
)

HUMAN_REPLY_PATTERNS = (
    re.compile(r"\b(thank you|thanks|happy to|glad to|would be happy|we'd be happy|interested|not interested)\b", re.I),
    re.compile(r"\b(please send|please stop|remove me|let me know|review copy|send a copy)\b", re.I),
    re.compile(r"\b(we would love|we'd love|i would love|i'd love|happy to receive)\b", re.I),
)


def detect_failed_delivery_notice(
    *,
    from_email: str | None,
    subject: str | None,
    body_snippet: str | None,
) -> bool:
    email = normalize_email_literal(from_email)
    subject_text = str(subject or "").strip()
    body_text = str(body_snippet or "").strip()
    local = email.split("@", 1)[0].lower() if "@" in email else email.lower()
    if local and (local.startswith("mailer-daemon") or local.startswith("postmaster")):
        return True
    return any(pattern.search(subject_text) for pattern in BOUNCE_SUBJECT_PATTERNS) or any(
        pattern.search(body_text) for pattern in BOUNCE_BODY_PATTERNS
    )


def extract_failed_delivery_target(
    *,
    from_email: str | None,
    subject: str | None,
    body_snippet: str | None,
) -> dict[str, str]:
    subject_text = compact_whitespace(str(subject or ""))
    body_text = compact_whitespace(str(body_snippet or ""))
    haystack = " ".join(part for part in (subject_text, body_text) if part).strip()
    if not haystack:
        return {"failed_email": "", "failed_local_part": ""}

    emails: list[str] = []
    for pattern in FAILED_RECIPIENT_PATTERNS:
        for match in pattern.findall(haystack):
            normalized = normalize_email_literal(match)
            if normalized and normalized not in emails:
                emails.append(normalized)

    local_part = ""
    for pattern in FAILED_LOCAL_PART_PATTERNS:
        matched = pattern.search(haystack)
        if matched:
            candidate = str(matched.group(1) or "").strip().strip("<>()[]{}").lower()
            if candidate and "@" not in candidate:
                local_part = candidate
                break

    return {
        "failed_email": emails[0] if emails else "",
        "failed_local_part": local_part,
    }


def classify_reply_noise(
    *,
    from_email: str | None,
    subject: str | None,
    body_snippet: str | None,
    from_name: str | None = None,
) -> dict[str, Any]:
    email = normalize_email_literal(from_email)
    subject_text = str(subject or "").strip()
    body_text = str(body_snippet or "").strip()
    sender_name = str(from_name or "").strip()
    local = email.split("@", 1)[0].lower() if "@" in email else email.lower()
    domain = extract_domain(email).lower()
    haystack = " ".join(part for part in (subject_text, body_text, sender_name) if part).strip()

    if local and (any(local.startswith(prefix) for prefix in SYSTEM_LOCAL_PART_PREFIXES) or "noreply" in local.replace("-", "")):
        return {
            "is_noise": True,
            "bucket": "ignored_noise",
            "reason": f"Sender address {email or local} looks like an automated no-reply or system mailbox.",
        }

    if domain and any(snippet in domain for snippet in SYSTEM_DOMAIN_SNIPPETS):
        if any(pattern.search(subject_text) for pattern in SYSTEM_SUBJECT_PATTERNS) or any(
            pattern.search(haystack) for pattern in SYSTEM_BODY_PATTERNS
        ):
            return {
                "is_noise": True,
                "bucket": "ignored_noise",
                "reason": f"Sender domain {domain} and message content match transactional or newsletter mail, not an outreach reply.",
            }

    if any(pattern.search(subject_text) for pattern in SYSTEM_SUBJECT_PATTERNS) and any(
        pattern.search(haystack) for pattern in SYSTEM_BODY_PATTERNS
    ):
        return {
            "is_noise": True,
            "bucket": "ignored_noise",
            "reason": "Subject and message content match account verification or transactional system mail.",
        }

    return {"is_noise": False, "bucket": "", "reason": ""}


def classify_low_confidence_reply(
    *,
    from_email: str | None,
    subject: str | None,
    body_snippet: str | None,
    from_name: str | None = None,
    in_reply_to: str | None = None,
    references_header: str | None = None,
) -> dict[str, Any]:
    noise = classify_reply_noise(
        from_email=from_email,
        subject=subject,
        body_snippet=body_snippet,
        from_name=from_name,
    )
    if noise["is_noise"]:
        return {
            "keep_for_review": False,
            "bucket": "ignored_noise",
            "reason": str(noise["reason"] or "Ignored as non-outreach inbox noise."),
        }

    subject_text = str(subject or "").strip()
    body_text = str(body_snippet or "").strip()
    has_thread_headers = bool(str(in_reply_to or "").strip() or str(references_header or "").strip())
    looks_like_reply_subject = bool(REPLY_SUBJECT_PREFIX.search(subject_text))
    has_human_reply_language = any(pattern.search(body_text) for pattern in HUMAN_REPLY_PATTERNS)
    if has_thread_headers or looks_like_reply_subject or has_human_reply_language:
        return {
            "keep_for_review": True,
            "bucket": "needs_verification",
            "reason": "Low-confidence organization mention kept for review because the message still looks like a real reply.",
        }

    return {
        "keep_for_review": False,
        "bucket": "ignored_noise",
        "reason": "Low-confidence organization mention lacked reply-like signals and was ignored as non-outreach mail.",
    }
