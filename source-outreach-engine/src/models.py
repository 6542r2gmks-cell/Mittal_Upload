from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class ContactCandidate:
    organization: str = ""
    contact_name: str = ""
    email: str = ""
    normalized_email: str = ""
    domain: str = ""
    category: str = ""
    subcategory: str = ""
    source: str = ""
    source_url: str = ""
    location: str = ""
    notes: str = ""
    missing_email: int = 0
    priority_score: int = 0
    priority_label: str = "low"
    metadata: dict = field(default_factory=dict)


@dataclass(slots=True)
class ReviewDecision:
    decision: str
    reason: str
    matched_email: str = ""
    matched_domain: str = ""
    matched_organization: str = ""
    last_contacted_at: str = ""


@dataclass(slots=True)
class DraftContent:
    subject: str
    body: str
    campaign_type: str
    prompt_version: str = ""
    generation_cache_key: str = ""
    lint: list[dict] = field(default_factory=list)
    deterministic_fallback: bool = False
