from __future__ import annotations

from .normalize import normalize_organization


def canonical_subcategory(category: str, subcategory: str) -> str:
    raw = (subcategory or category or "").strip().lower().replace(" ", "_")
    if "oil" in raw and "museum" in raw:
        return "oil_museum"
    if "science" in raw and "museum" in raw:
        return "science_museum"
    if "children" in raw and "museum" in raw:
        return "childrens_museum"
    if "museum" in raw:
        return "museum"
    if "publication" in raw or "magazine" in raw:
        return "oil_gas_publication"
    if "advocacy" in raw or "petroleum_council" in raw or "energy_producers" in raw:
        return "oil_gas_advocacy"
    if "government" in raw or "energy_office" in raw or "oil_conservation" in raw:
        return "government_energy"
    if "influencer" in raw or "creator" in raw:
        return "stem_influencer"
    if "education" in raw:
        return "education"
    return "unknown"


def classify_campaign_type(category: str, subcategory: str) -> str:
    key = canonical_subcategory(category, subcategory)
    if "museum" in key:
        return "museum"
    if "publication" in key or "magazine" in key:
        return "magazine"
    if "advocacy" in key or "government" in key:
        return "magazine"
    return "influencer"


def score_contact(contact: dict, scoring_rules: dict, is_duplicate_org: bool = False) -> tuple[int, str]:
    key = canonical_subcategory(contact.get("category", ""), contact.get("subcategory", ""))
    score = int(scoring_rules.get(key, scoring_rules.get("unknown", 40)))
    boosts = scoring_rules.get("boosts", {})
    penalties = scoring_rules.get("penalties", {})

    if contact.get("email"):
        score += int(boosts.get("direct_email", 0))
    else:
        score += int(penalties.get("missing_email", 0))

    notes_blob = " ".join(
        value.lower()
        for value in (
            contact.get("notes", ""),
            contact.get("source_url", ""),
            contact.get("organization", ""),
            contact.get("subcategory", ""),
            contact.get("location", ""),
        )
    )
    if any(token in notes_blob for token in ("education", "school", "program", "curriculum")):
        score += int(boosts.get("education_page", 0))
    if any(token in notes_blob for token in ("media", "press", "editorial")):
        score += int(boosts.get("media_page", 0))
    if any(token in notes_blob for token in ("gift shop", "tour", "outreach", "family", "museum store")):
        score += int(boosts.get("outreach_page", 0))
    if any(token in notes_blob for token in ("texas", "gulf coast", "louisiana", "mississippi", "alabama")):
        score += int(boosts.get("texas_or_gulf", 0))

    if is_duplicate_org:
        score += int(penalties.get("duplicate_org", 0))
    if any(token in (contact.get("source", "") or "").lower() for token in ("directory", "aggregator", "listing")):
        score += int(penalties.get("aggregator_source", 0))

    if score >= 85:
        return max(score, 0), "high"
    if score >= 65:
        return max(score, 0), "medium"
    return max(score, 0), "low"


def duplicate_org_key(contact: dict) -> str:
    return normalize_organization(contact.get("organization", ""))
