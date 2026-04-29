from __future__ import annotations

from .normalize import extract_domain, extract_domain_from_url
from .scoring import canonical_subcategory, score_contact

RENEWABLE_BLOCK_TOKENS = {
    "renewable",
    "renewables",
    "solar",
    "wind",
    "clean energy",
    "green hydrogen",
    "battery storage",
}


def infer_category_from_text(text: str) -> tuple[str, str]:
    blob = (text or "").lower()
    if "science museum" in blob:
        return "museum", "science_museum"
    if any(token in blob for token in ("magazine", "publication", "editorial", "press")) and any(
        token in blob for token in ("oil", "gas", "refining", "petroleum", "energy")
    ):
        return "magazine", "oil_gas_publication"
    if any(token in blob for token in ("creator", "youtube", "podcast", "science activities", "stem", "science experiments")) and any(
        token in blob for token in ("kids", "children", "family", "education", "classroom", "teacher", "science")
    ):
        return "influencer", "stem_influencer"
    return "unknown", "unknown"


def is_blocked_target(text: str) -> bool:
    blob = (text or "").lower()
    return any(token in blob for token in RENEWABLE_BLOCK_TOKENS)


def enrich_contact(contact: dict, scoring_rules: dict, is_duplicate_org: bool = False) -> dict:
    enriched = dict(contact)
    discovery_blob = " ".join(
        [
            contact.get("organization", ""),
            contact.get("source_url", ""),
            contact.get("notes", ""),
            contact.get("subcategory", ""),
            contact.get("category", ""),
        ]
    )
    if not contact.get("category") or not contact.get("subcategory"):
        category, subcategory = infer_category_from_text(discovery_blob)
        enriched["category"] = category
        enriched["subcategory"] = subcategory
    else:
        enriched["subcategory"] = canonical_subcategory(contact.get("category", ""), contact.get("subcategory", ""))
    if not contact.get("domain") and contact.get("email"):
        enriched["domain"] = extract_domain(contact["email"])
    if not enriched.get("domain") and contact.get("source_url"):
        enriched["domain"] = extract_domain_from_url(contact["source_url"])
    enriched["missing_email"] = int(not bool(contact.get("email")))
    score, label = score_contact(enriched, scoring_rules, is_duplicate_org=is_duplicate_org)
    enriched["priority_score"] = score
    enriched["priority_label"] = label
    return enriched
