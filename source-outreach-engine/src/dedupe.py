from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta


@dataclass(slots=True)
class DedupeContext:
    exact_contacted_at: str = ""
    manual_contacted_at: str = ""
    domain_contacted_at: str = ""
    org_contacted_at: str = ""
    declined: bool = False
    suppressed_email: str = ""
    suppressed_domain: str = ""
    suppressed_organization: str = ""
    missing_email: bool = False


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def within_days(value: str | None, days: int, now: datetime | None = None) -> bool:
    timestamp = parse_iso(value)
    if timestamp is None:
        return False
    now = now or datetime.now(UTC)
    return timestamp >= now - timedelta(days=days)


def decide_outreach(context: DedupeContext, rules: dict[str, int], now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)

    if context.declined:
        return {"decision": "HOLD", "reason": "contact status is declined", "matched_email": "", "matched_domain": "", "matched_organization": ""}
    if context.suppressed_email:
        return {
            "decision": "HOLD",
            "reason": "email is on suppression list",
            "matched_email": context.suppressed_email,
            "matched_domain": "",
            "matched_organization": "",
        }
    if context.suppressed_domain:
        return {
            "decision": "HOLD",
            "reason": "domain is on suppression list",
            "matched_email": "",
            "matched_domain": context.suppressed_domain,
            "matched_organization": "",
        }
    if context.suppressed_organization:
        return {
            "decision": "HOLD",
            "reason": "organization is on suppression list",
            "matched_email": "",
            "matched_domain": "",
            "matched_organization": context.suppressed_organization,
        }
    if parse_iso(context.exact_contacted_at):
        return {
            "decision": "HOLD",
            "reason": "exact email already contacted",
            "matched_email": "",
            "matched_domain": "",
            "matched_organization": "",
        }
    if parse_iso(context.manual_contacted_at):
        return {
            "decision": "HOLD",
            "reason": "manual outreach already logged for contact",
            "matched_email": "",
            "matched_domain": "",
            "matched_organization": "",
        }
    if context.missing_email:
        return {"decision": "REVIEW", "reason": "missing email; manual follow-up required", "matched_email": "", "matched_domain": "", "matched_organization": ""}
    if within_days(context.domain_contacted_at, rules["cooldown_days_same_domain"], now):
        return {
            "decision": "REVIEW",
            "reason": "same domain contacted within cooldown window",
            "matched_email": "",
            "matched_domain": "",
            "matched_organization": "",
        }
    if within_days(context.org_contacted_at, rules["cooldown_days_same_org"], now):
        return {
            "decision": "REVIEW",
            "reason": "same organization contacted within cooldown window",
            "matched_email": "",
            "matched_domain": "",
            "matched_organization": "",
        }
    return {"decision": "SEND", "reason": "no blocking outreach history found", "matched_email": "", "matched_domain": "", "matched_organization": ""}


def context_to_dict(context: DedupeContext) -> dict:
    return asdict(context)
