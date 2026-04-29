from __future__ import annotations

import json
import hashlib
import re
import sqlite3
import time

from .db import dedupe_active_drafts, ensure_default_campaign, has_same_domain_reply, log_ai_call, log_contact_event, sync_outreach_threads
from .models import DraftContent
from .scoring import classify_campaign_type
from .utils import compact_whitespace, utc_now_iso
from .llm import LLMConfigurationError, LLMCooldownError, LLMError, generate_text_with_metadata

PROMPT_VERSION = "2026-04-23-a"

GENERIC_CONTACT_TOKENS = {
    "general",
    "education",
    "press",
    "membership",
    "editorial",
    "media",
    "organization",
    "executive",
    "development",
    "news",
    "customer",
    "team",
    "staff",
    "info",
    "hello",
    "contact",
    "admin",
    "group",
    "groups",
    "visit",
    "visits",
    "guest",
    "guests",
    "visitor",
    "visitors",
    "reservation",
    "reservations",
    "school",
    "schools",
    "trip",
    "trips",
    "field",
    "museum",
    "science",
    "center",
    "centre",
    "program",
    "programs",
    "coordinator",
    "director",
    "manager",
    "services",
    "inquiries",
    "inquiry",
    "learning",
    "outreach",
}

SUSPICIOUS_CONTACT_TOKENS = {
    "event",
    "events",
    "email",
    "sensitive",
    "refund",
    "learning",
    "summer",
    "new",
    "llc",
    "inc",
    "corp",
    "company",
    "department",
    "marketing",
    "communications",
    "community",
    "customer",
    "service",
    "sales",
    "world",
    "top",
    "icon",
    "envelope",
    "hours",
    "office",
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
    "map",
    "site",
    "support",
    "houston",
    "tx",
    "beauregard",
    "palo",
    "navigable",
    "waters",
}

GENERIC_EMAIL_LOCALPARTS = {
    "info",
    "hello",
    "contact",
    "admin",
    "team",
    "staff",
    "support",
    "editor",
    "editorial",
    "media",
    "press",
    "membership",
    "education",
    "programs",
    "program",
    "events",
    "news",
}

GENERIC_LLM_PATTERNS = (
    r"\bi am writing because i am currently developing\b",
    r"\balign with your educational mission\b",
    r"\bevaluates new educational tools\b",
    r"\bnarrative storytelling\b",
    r"\binteractive game mechanics\b",
    r"\bclear visuals for complex systems\b",
)


def _verified_note(notes: str) -> str:
    note = (notes or "").strip()
    lower = note.lower()
    if lower.startswith("[verified]"):
        return note[len("[verified]") :].strip()
    if lower.startswith("verified:"):
        return note.split(":", 1)[1].strip()
    return ""


def _email_localpart(email: str) -> str:
    return (email or "").split("@", 1)[0].strip().lower()


def _clean_name_fragment(fragment: str) -> str:
    cleaned = re.sub(r"\([^)]*\)", "", fragment or "").strip(" ,-– - /\t")
    return " ".join(cleaned.split())


def _looks_like_person_name(fragment: str) -> bool:
    if not fragment:
        return False
    if any(char.isdigit() for char in fragment):
        return False
    words = [word.strip(",.").lower() for word in fragment.split() if word.strip(",.")]
    if not words:
        return False
    if any(word in GENERIC_CONTACT_TOKENS or word in SUSPICIOUS_CONTACT_TOKENS for word in words):
        return False
    if len(words) == 1:
        token = fragment.strip().strip(",.")
        if token.isupper():
            return False
        if not token[:1].isupper():
            return False
        if len(token) < 4:
            return False
        return False
    return all(any(char.isalpha() for char in word) for word in words)


def _extract_individual_name(contact_name: str) -> str | None:
    name = (contact_name or "").strip()
    if not name:
        return None
    normalized = name.replace("–", "-").replace(" - ", "-")
    direct = _clean_name_fragment(normalized)
    words = [word.rstrip(",").lower() for word in direct.split()]
    if direct and _looks_like_person_name(direct) and not any(word in GENERIC_CONTACT_TOKENS for word in words):
        return direct
    segments = [_clean_name_fragment(part) for part in re.split(r"\s*[-/|:]\s*", normalized) if _clean_name_fragment(part)]
    for segment in reversed(segments):
        if _looks_like_person_name(segment):
            return segment
    return None


def _is_safe_person_name(person_name: str, email: str) -> bool:
    if not person_name:
        return False
    cleaned = _clean_name_fragment(person_name)
    words = [word.strip(",.").lower() for word in cleaned.split() if word.strip(",.")]
    if not words:
        return False
    if any(word in GENERIC_CONTACT_TOKENS or word in SUSPICIOUS_CONTACT_TOKENS for word in words):
        return False
    if len(words) == 1:
        localpart_tokens = {
            token
            for token in re.split(r"[^a-z]+", _email_localpart(email))
            if token
        }
        return words[0] in localpart_tokens
    return True


def _salutation(contact_name: str, email: str, organization: str) -> str:
    person_name = _extract_individual_name(contact_name)
    if person_name and _is_safe_person_name(person_name, email):
        first = person_name.split()[0].rstrip(",")
        return f"Hi {first},"
    if organization:
        return f"Hello {organization} team,"
    return "Hello,"


def _museum_fit_line(organization: str) -> str:
    lowered = (organization or "").lower()
    if "children" in lowered:
        return (
            f"I thought it might be worth sharing with {organization} as a possible fit for hands-on family STEM, "
            "educator resources, or take-home museum-store review."
        )
    if any(token in lowered for token in ("aquarium", "marine", "maritime", "sea")):
        return (
            f"I thought it might be worth sharing with {organization} as a possible fit for engineering, systems-thinking, "
            "or real-world materials and energy interpretation."
        )
    if any(token in lowered for token in ("natural history", "natural and cultural", "desert")):
        return (
            f"I thought it might be worth sharing with {organization} as a possible fit for earth science, natural resources, "
            "or industry-history programming."
        )
    if any(token in lowered for token in ("space", "rocket", "aviation", "air")):
        return (
            f"I thought it might be worth sharing with {organization} as a possible fit for engineering education, "
            "industry pathways, or family STEM programming."
        )
    return (
        f"I thought it might be worth sharing with {organization} as a possible fit for family programming, "
        "educator resources, or museum-store review."
    )


def compact_whitespace_preserving_paragraphs(text: str) -> str:
    paragraphs = []
    for paragraph in text.split("\n\n"):
        if "\n" in paragraph and paragraph.strip().startswith("Best,"):
            paragraphs.append(paragraph.strip())
        else:
            paragraphs.append(compact_whitespace(paragraph))
    return "\n\n".join(paragraphs)


def _signature() -> str:
    return (
        "Best,\n"
        "Taylor Bloomquist\n"
        "Corpus Christi, TX\n"
        "Fueling Curiosity\n"
        "https://fuelingcuriosity.com\n"
        "Game demo: https://fuelingcuriosity.com/game"
    )


def _fallback_playbook(contact: dict) -> str:
    blob = " ".join(
        str(contact.get(key) or "").strip().lower()
        for key in ("organization", "category", "subcategory", "notes", "source_url")
    )
    if any(token in blob for token in ("school district", "curriculum", "teacher", "instructional", "isd", "education service center")):
        return "district_education"
    if any(token in blob for token in ("university", "college", "engineering", "k-12 outreach", "stem outreach")):
        return "university_outreach"
    if any(token in blob for token in ("homeschool", "teachers pay teachers", "lesson plan", "curriculum creator")):
        return "curriculum_partner"
    if any(token in blob for token in ("government", "department", "commission", "energy office", ".gov")):
        return "public_sector"
    if any(token in blob for token in ("museum", "science center", "planetarium", "aquarium", "discovery")):
        return "museum_direct"
    return "general_outreach"


def draft_generation_cache_key(contact: dict, campaign_type: str) -> str:
    payload = {
        "prompt_version": PROMPT_VERSION,
        "campaign_type": campaign_type,
        "organization": contact.get("organization") or "",
        "contact_name": contact.get("contact_name") or "",
        "email": contact.get("email") or "",
        "category": contact.get("category") or "",
        "subcategory": contact.get("subcategory") or "",
        "source_url": contact.get("source_url") or "",
        "note": _verified_note(contact.get("notes", "")),
    }
    digest = hashlib.sha1(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    return digest


def lint_draft_content(contact: dict, campaign_type: str, subject: str, body: str) -> list[dict]:
    warnings: list[dict] = []
    plain_body = body.split("Best,\n", 1)[0]
    lowered = body.lower()
    if body.lstrip().startswith("Hello,"):
        warnings.append({"level": "warn", "code": "generic_salutation", "message": "The email opens with a generic salutation instead of a person or organization team."})
    if re.search(r"\b(transformative|revolutionary|game[- ]changer|cutting[- ]edge|thrilled|excited to share|amazing opportunity)\b", lowered):
        warnings.append({"level": "warn", "code": "salesy_language", "message": "The draft uses sales-heavy language that may hurt trust or deliverability."})
    if "corpus christi" not in lowered or not ("refinery engineer" in lowered or "chemical engineer" in lowered):
        warnings.append({"level": "warn", "code": "missing_credibility_line", "message": "The draft is missing the concrete personal credibility line about refinery/engineering work in Corpus Christi."})
    word_count = len(re.findall(r"\b\w+\b", plain_body))
    if word_count > 190:
        warnings.append({"level": "warn", "code": "overlong_body", "message": f"The body before the signature is {word_count} words, which is longer than the current target."})
    if not subject.strip():
        warnings.append({"level": "warn", "code": "missing_subject", "message": "The draft is missing a subject line."})
    return warnings


def _finalize_draft_content(contact: dict, campaign_type: str, content: DraftContent) -> DraftContent:
    content.prompt_version = PROMPT_VERSION
    content.generation_cache_key = draft_generation_cache_key(contact, campaign_type)
    content.lint = lint_draft_content(contact, campaign_type, content.subject, content.body)
    return content


def _bullet_block(items: list[str]) -> str:
    return "\n".join(f"• {item}" for item in items if item.strip())


def _campaign_angle(organization: str, campaign_type: str) -> str:
    if campaign_type == "magazine":
        return (
            f"I thought it might be a fit for {organization} as a concise education, workforce, "
            "or human-interest angle tied to downstream energy and public understanding."
        )
    if campaign_type == "influencer":
        return (
            f"I'm reaching out because this project often pairs well with the kind of hands-on STEM and family learning content you share at {organization}."
        )
    return (
        f"I thought it might be worth sharing with {organization} as a possible fit for family programming, "
        "educator resources, or museum-store review."
    )


def _llm_fact_brief(contact: dict, campaign_type: str) -> str:
    organization = contact.get("organization") or "the organization"
    role_line = (
        "Taylor Bloomquist is a full-time refinery engineer and logistics manager in Corpus Christi."
        if campaign_type == "magazine"
        else "Taylor Bloomquist is a full-time refinery engineer working in logistics in Corpus Christi."
    )
    return "\n".join(
        [
            f"- {role_line}",
            "- Fueling Curiosity started because he was trying to explain his job to his kids.",
            "- The project grew from a household passion project into something he believes could help more families and educators.",
            "- The resource has two parts: a kids' STEM book about refining and a browser game about the crude-to-consumer path.",
            f"- The email should make a specific, plausible connection to {organization}.",
            "- The call to action should be light: offer a review copy or short overview, not a meeting request or process question.",
            "- The signature already contains the website and game link, so do not say you can send links later.",
        ]
    )


def _llm_structure_brief(contact: dict, campaign_type: str) -> str:
    organization = contact.get("organization") or "the organization"
    return "\n".join(
        [
            "Use this structure:",
            f"1. Start with the exact salutation: {_salutation(contact.get('contact_name', ''), contact.get('email', ''), organization)}",
            "2. One short paragraph on Taylor's real background and why he built Fueling Curiosity for his kids.",
            "3. One short paragraph that names the two parts of the project: the book and the browser game.",
            f"4. One short paragraph explaining why it could fit {organization}.",
            "5. One light CTA offering a review copy or short overview.",
            "6. End with the signature exactly as provided.",
        ]
    )


def _validate_llm_output(contact: dict, campaign_type: str, subject: str, body: str) -> None:
    lowered = body.lower()
    salutation = _salutation(contact.get("contact_name", ""), contact.get("email", ""), contact.get("organization", ""))
    if not body.lstrip().startswith(salutation):
        raise LLMError("Draft generation missed the required personal salutation. Please try again after cooldown reopens.")

    required_checks = [
        (lambda text: "corpus christi" in text, "Corpus Christi"),
        (lambda text: "refinery engineer" in text or "chemical engineer" in text, "engineering background"),
        (lambda text: "kids" in text, "why the project started"),
        (lambda text: "fueling curiosity" in text, "project name"),
        (lambda text: "browser game" in text or "free browser game" in text, "browser game"),
        (lambda text: "book" in text or "picture book" in text, "book"),
    ]
    for predicate, label in required_checks:
        if not predicate(lowered):
            raise LLMError(f"Draft generation missed a required fact: {label}. Please try again after cooldown reopens.")

    if campaign_type == "museum" and "museum" not in lowered:
        raise LLMError("Draft generation did not make the museum fit explicit. Please try again after cooldown reopens.")

    for pattern in GENERIC_LLM_PATTERNS:
        if re.search(pattern, lowered):
            raise LLMError("Draft generation fell back to generic pitch language. Please try again after cooldown reopens.")

    if "send links" in lowered or "share links" in lowered:
        raise LLMError("Draft generation duplicated the signature CTA by mentioning links. Please try again after cooldown reopens.")

    if "best," not in lowered or "fueling curiosity" not in lowered.split("best,", 1)[-1]:
        raise LLMError("Draft generation did not preserve the required signature. Please try again after cooldown reopens.")


def _parse_llm_json_response(response: str) -> tuple[str, str]:
    match = re.search(r'\{.*\}', response, re.DOTALL)
    if match:
        response = match.group(0)
    try:
        data = json.loads(response)
        subject = compact_whitespace(str(data.get("subject") or ""))
        body = compact_whitespace_preserving_paragraphs(str(data.get("body") or ""))
        if not subject or not body:
            raise LLMError("Draft generation returned incomplete content. Please try again after cooldown reopens.")
        if "Draft Generation Error" in subject or "Raw LLM output" in body:
            raise LLMError("Draft generation returned unusable content. Please try again after cooldown reopens.")
        return subject, body
    except (LLMCooldownError, LLMConfigurationError, LLMError):
        raise
    except Exception as exc:
        raise LLMError("Draft generation returned unusable content. Please try again after cooldown reopens.") from exc


def _repair_llm_output(
    contact: dict,
    campaign_type: str,
    config,
    subject: str,
    body: str,
    failure_message: str,
    *,
    conn: sqlite3.Connection | None = None,
    thread_id: int | None = None,
    draft_id: int | None = None,
) -> DraftContent:
    organization = contact.get("organization") or "the organization"
    contact_name = contact.get("contact_name") or ""
    repair_prompt = f"""
You previously wrote outreach JSON that missed one or more required constraints.
Rewrite it as valid JSON only with keys "subject" and "body".

Failure to fix:
- {failure_message}

Target organization: {organization}
Target contact name: {contact_name}

Required facts:
{_llm_fact_brief(contact, campaign_type)}

Required structure:
{_llm_structure_brief(contact, campaign_type)}

Original subject:
{subject}

Original body:
{body}

Keep what already works, but fix only what is missing or too generic.
Do not mention sending links later.
Use the exact signature:
{_signature()}
"""
    started = time.perf_counter()
    repaired, metadata = generate_text_with_metadata(
        repair_prompt,
        system_instruction="You are a JSON-only API. Return only valid JSON.",
        model=getattr(config, "llm_models", None),
    )
    if conn is not None:
        log_ai_call(
            conn,
            task_type="draft_generation",
            status="success",
            model=str(metadata.get("model") or ""),
            prompt_version=PROMPT_VERSION,
            contact_id=int(contact.get("id") or contact.get("contact_id") or 0) or None,
            thread_id=thread_id,
            draft_id=draft_id,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
    repaired_subject, repaired_body = _parse_llm_json_response(repaired)
    _validate_llm_output(contact, campaign_type, repaired_subject, repaired_body)
    return DraftContent(subject=repaired_subject, body=repaired_body, campaign_type=campaign_type)


def _museum_template(contact: dict) -> DraftContent:
    organization = contact.get("organization") or "your team"
    salutation = _salutation(contact.get("contact_name", ""), contact.get("email", ""), organization)
    fit_line = _museum_fit_line(organization)
    body = (
        f"{salutation}\n\n"
        "I’m a full-time refinery engineer working in logistics in Corpus Christi. I originally built Fueling Curiosity because I was trying to explain my day-to-day work to my kids, and it grew into a project I think could help more families understand energy and refining in a practical way.\n\n"
        "The project has two parts:\n"
        f"{_bullet_block(['Fueling Curiosity: The ABCs of Refining - a visual STEM picture book for kids and families', 'The Great Refinery Run - a browser game that gives a short crude-to-consumer view of how refining works'])}\n\n"
        f"{fit_line} If this looks relevant, I’d be glad to send a review copy.\n\n"
        f"{_signature()}\n\n"
        '(If you are not the right person to contact, please let me know or simply reply "No thanks" to opt out of future emails.)'
    )
    return DraftContent(
        subject=f"Possible STEM fit for {organization}: refining book and browser game",
        body=compact_whitespace_preserving_paragraphs(body),
        campaign_type="museum",
    )


def _education_partner_template(contact: dict) -> DraftContent:
    organization = contact.get("organization") or "your team"
    salutation = _salutation(contact.get("contact_name", ""), contact.get("email", ""), organization)
    body = (
        f"{salutation}\n\n"
        "I’m a full-time refinery engineer in Corpus Christi, and I built Fueling Curiosity after trying to explain refining and energy systems to my own kids in a way that felt concrete and understandable.\n\n"
        "The project has two parts:\n"
        f"{_bullet_block(['a visual STEM picture book about refining', 'a browser game that gives kids a quick crude-to-consumer view of the process'])}\n\n"
        f"I thought it might be worth sharing with {organization} as a classroom, curriculum-support, or take-home STEM resource. If it looks useful, I’d be glad to send a review copy.\n\n"
        f"{_signature()}\n\n"
        '(If you are not the right person to contact, please let me know or simply reply "No thanks" to opt out of future emails.)'
    )
    return DraftContent(
        subject=f"Possible STEM resource for {organization}: refining book and browser game",
        body=compact_whitespace_preserving_paragraphs(body),
        campaign_type="influencer",
    )


def _university_outreach_template(contact: dict) -> DraftContent:
    organization = contact.get("organization") or "your outreach team"
    salutation = _salutation(contact.get("contact_name", ""), contact.get("email", ""), organization)
    body = (
        f"{salutation}\n\n"
        "I’m a full-time refinery engineer working in logistics in Corpus Christi, and I created Fueling Curiosity while trying to explain my work to my own kids in a way that felt practical and visual.\n\n"
        "The project combines a kids' STEM picture book about refining with a browser game that walks through the crude-to-consumer path.\n\n"
        f"I thought it might be relevant to {organization} as a K-12 outreach, engineering pathways, or community STEM engagement resource. If helpful, I’d be glad to send a review copy.\n\n"
        f"{_signature()}\n\n"
        '(If you are not the right person to contact, please let me know or simply reply "No thanks" to opt out of future emails.)'
    )
    return DraftContent(
        subject="Possible K-12 outreach fit: refining STEM book and browser game",
        body=compact_whitespace_preserving_paragraphs(body),
        campaign_type="influencer",
    )


def _public_sector_template(contact: dict) -> DraftContent:
    organization = contact.get("organization") or "your office"
    salutation = _salutation(contact.get("contact_name", ""), contact.get("email", ""), organization)
    body = (
        f"{salutation}\n\n"
        "I’m a full-time refinery engineer in Corpus Christi, and I built Fueling Curiosity to help kids and families understand refining, energy, and industrial processes in a clear, age-appropriate way.\n\n"
        "Fueling Curiosity includes a visual STEM picture book about refining and a browser game that gives a simple crude-to-consumer view of the process.\n\n"
        f"I thought it might be worth sharing with {organization} as a public STEM, energy-awareness, or workforce-pipeline resource. If it looks relevant, I’d be glad to send a review copy.\n\n"
        f"{_signature()}\n\n"
        '(If you are not the right person to contact, please let me know or simply reply "No thanks" to opt out of future emails.)'
    )
    return DraftContent(
        subject=f"Possible STEM resource for {organization}",
        body=compact_whitespace_preserving_paragraphs(body),
        campaign_type="magazine",
    )


def _magazine_template(contact: dict) -> DraftContent:
    organization = contact.get("organization") or "your editorial team"
    salutation = _salutation(contact.get("contact_name", ""), contact.get("email", ""), organization)
    body = (
        f"{salutation}\n\n"
        "I’m a full-time refinery engineer and logistics manager in Corpus Christi. I built Fueling Curiosity after realizing I did not have a simple way to explain my work to my kids, and it grew into a practical energy-literacy project that may be relevant beyond my own household.\n\n"
        "Fueling Curiosity combines:\n"
        f"{_bullet_block(['a family-facing STEM picture book about refining', 'a browser game that gives a quick crude-to-consumer view of the process'])}\n\n"
        f"I thought it might be a fit for {organization} as a concise education, workforce, or human-interest angle tied to downstream energy and public understanding. If useful, I can send a review copy.\n\n"
        f"{_signature()}\n\n"
        '(If you are not the right person to contact about editorial pitches, please let me know or simply reply "No thanks" to opt out of future emails.)'
    )
    return DraftContent(
        subject="Story idea: refinery engineer built a kids' refining book and browser game",
        body=compact_whitespace_preserving_paragraphs(body),
        campaign_type="magazine",
    )


def _influencer_template(contact: dict) -> DraftContent:
    organization = contact.get("organization") or "your platform"
    salutation = _salutation(contact.get("contact_name", ""), contact.get("email", ""), organization)
    body = (
        f"{salutation}\n\n"
        "I’m a chemical engineer and logistics manager at a Texas refinery. I created Fueling Curiosity when I was trying to explain my job to my kids in a way that felt concrete and visual, and it has turned into a resource other families and educators may find useful.\n\n"
        "Fueling Curiosity includes:\n"
        f"{_bullet_block(['a visual STEM picture book about refining', 'a browser game that lets kids follow a short crude-to-consumer path'])}\n\n"
        f"I'm reaching out because this project often pairs well with the kind of hands-on STEM and family learning content you share at {organization}. If it looks like a fit, I’d be glad to send a review copy.\n\n"
        f"{_signature()}\n\n"
        '(If you are not the right person to contact, please let me know or simply reply "No thanks" to opt out of future emails.)'
    )
    return DraftContent(
        subject="STEM review idea: kids' refining book plus browser game",
        body=compact_whitespace_preserving_paragraphs(body),
        campaign_type="influencer",
    )


def _fallback_draft(contact: dict, campaign_type: str) -> DraftContent:
    playbook = _fallback_playbook(contact)
    if playbook in {"district_education", "curriculum_partner"}:
        return _education_partner_template(contact)
    if playbook == "university_outreach":
        return _university_outreach_template(contact)
    if playbook == "public_sector":
        return _public_sector_template(contact)
    if campaign_type == "magazine":
        return _magazine_template(contact)
    if campaign_type == "influencer":
        return _influencer_template(contact)
    return _museum_template(contact)


def _should_use_deterministic_fallback(exc: Exception) -> bool:
    if isinstance(exc, (LLMCooldownError, LLMConfigurationError)):
        return True
    if not isinstance(exc, LLMError):
        return False
    message = str(exc or "").strip().lower()
    if not message:
        return False
    return any(
        token in message
        for token in (
            "failed unexpectedly",
            "try again after a short pause",
            "cooldown reopens",
            "currently in cooldown",
            "llm is not configured",
        )
    )


def _deterministic_fallback_content(
    contact: dict,
    campaign_type: str,
    *,
    conn: sqlite3.Connection | None = None,
    thread_id: int | None = None,
    draft_id: int | None = None,
    error_message: str = "",
) -> DraftContent:
    content = _finalize_draft_content(contact, campaign_type, _fallback_draft(contact, campaign_type))
    content.deterministic_fallback = True
    if conn is not None:
        log_ai_call(
            conn,
            task_type="draft_generation",
            status="success",
            model="deterministic_fallback",
            prompt_version=PROMPT_VERSION,
            contact_id=int(contact.get("id") or contact.get("contact_id") or 0) or None,
            thread_id=thread_id,
            draft_id=draft_id,
            deterministic_fallback=True,
            error_message=error_message,
        )
    return content


def _generate_via_llm(
    contact: dict,
    campaign_type: str,
    config,
    *,
    conn: sqlite3.Connection | None = None,
    thread_id: int | None = None,
    draft_id: int | None = None,
) -> DraftContent:
    organization = contact.get("organization") or "the organization"
    contact_name = contact.get("contact_name") or ""
    note = _verified_note(contact.get("notes", ""))

    fallback = _fallback_draft(contact, campaign_type)
    prompt = f"""
You are writing a real first-touch outreach email from Taylor Bloomquist.
Return ONLY valid JSON with keys "subject" and "body".
Keep the email personal, plainspoken, and low-hype.
Use simple paragraphs and optionally one short bullet list.
Do not use em dashes.
Do not claim prior familiarity with the recipient.
Do not mention attached images, embedded media, or social proof.
Do not mention sending links because the signature already contains the website and game URL.
Keep the total body under 190 words before the signature.
Do not write like a generic edtech startup pitch.
Do not ask how the organization evaluates new tools.
Do not use vague abstraction like "narrative storytelling" or "interactive mechanics" without the concrete project context.

Target Organization: {organization}
Target Contact Name: {contact_name}
Verified Context/Notes: {note}
Required facts to preserve:
{_llm_fact_brief(contact, campaign_type)}

Structure to follow:
{_llm_structure_brief(contact, campaign_type)}

Organization-specific fit line to adapt:
{_campaign_angle(organization, campaign_type)}

Subject guidance:
- Keep it specific and grounded.
- Good subject style example: {fallback.subject}
- Avoid generic startup or curriculum language.
- Do not ask for a meeting, process explanation, or tool-evaluation workflow.
- Keep the CTA to one sentence.

Signature to use exactly at the end:
{_signature()}

"""
    started = time.perf_counter()
    try:
        response, metadata = generate_text_with_metadata(
            prompt,
            system_instruction="You are a JSON-only API. Return only valid JSON.",
            model=getattr(config, "llm_models", None),
        )
    except (LLMCooldownError, LLMConfigurationError, LLMError) as exc:
        if conn is not None:
            log_ai_call(
                conn,
                task_type="draft_generation",
                status="failed",
                prompt_version=PROMPT_VERSION,
                contact_id=int(contact.get("id") or contact.get("contact_id") or 0) or None,
                thread_id=thread_id,
                draft_id=draft_id,
                latency_ms=int((time.perf_counter() - started) * 1000),
                retry_state="cooldown" if isinstance(exc, LLMCooldownError) else "",
                error_message=str(exc),
            )
        raise
    if conn is not None:
        log_ai_call(
            conn,
            task_type="draft_generation",
            status="success",
            model=str(metadata.get("model") or ""),
            prompt_version=PROMPT_VERSION,
            contact_id=int(contact.get("id") or contact.get("contact_id") or 0) or None,
            thread_id=thread_id,
            draft_id=draft_id,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
    subject, body = _parse_llm_json_response(response)
    try:
        _validate_llm_output(contact, campaign_type, subject, body)
        return DraftContent(subject=subject, body=body, campaign_type=campaign_type)
    except (LLMCooldownError, LLMConfigurationError):
        raise
    except LLMError as exc:
        return _repair_llm_output(
            contact,
            campaign_type,
            config,
            subject,
            body,
            str(exc),
            conn=conn,
            thread_id=thread_id,
            draft_id=draft_id,
        )

def _followup_draft(contact: dict, thread: dict, config) -> DraftContent:
    organization = contact.get("organization") or "your team"
    contact_name = _extract_individual_name(contact.get("contact_name", ""))
    if contact_name and _is_safe_person_name(contact_name, contact.get("email", "")):
        salutation = f"Hi {contact_name.split()[0].rstrip(',')},"
    else:
        salutation = f"Hello {organization} team,"
    body = (
        f"{salutation}\n\n"
        "I wanted to follow up once on the note I sent over in case it got buried.\n\n"
        "I’m a full-time refinery engineer and logistics manager in Corpus Christi, and I built Fueling Curiosity as a way to explain refining to my kids in a more approachable way. "
        "Fueling Curiosity includes a STEM alphabet picture book and a free browser game that walks through a short crude-to-consumer refinery path.\n\n"
        f"If this looks relevant for {organization}, I’d be glad to send a review copy.\n\n"
        f"{_signature()}\n\n"
        "(If you are not the right person to contact, please let me know or simply reply \"No thanks\" to opt out of future emails.)"
    )
    return DraftContent(
        subject=thread.get("last_subject") or "Following up on Fueling Curiosity",
        body=compact_whitespace_preserving_paragraphs(body),
        campaign_type=classify_campaign_type(contact.get("category", ""), contact.get("subcategory", "")),
    )

def generate_draft_content(
    contact: dict,
    config,
    category_override: str | None = None,
    *,
    conn: sqlite3.Connection | None = None,
    thread_id: int | None = None,
    draft_id: int | None = None,
) -> DraftContent:
    campaign_type = category_override or classify_campaign_type(contact.get("category", ""), contact.get("subcategory", ""))
    try:
        return _finalize_draft_content(
            contact,
            campaign_type,
            _generate_via_llm(contact, campaign_type, config, conn=conn, thread_id=thread_id, draft_id=draft_id),
        )
    except Exception as exc:
        if not _should_use_deterministic_fallback(exc):
            raise
        return _deterministic_fallback_content(
            contact,
            campaign_type,
            conn=conn,
            thread_id=thread_id,
            draft_id=draft_id,
            error_message=str(exc),
        )


def _archive_ineligible_drafts(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        """
        SELECT d.id, d.contact_id
        FROM drafts d
        LEFT JOIN outreach_threads ot ON ot.id = d.thread_id
        LEFT JOIN review_results rr ON rr.contact_id = d.contact_id
        LEFT JOIN decision_overrides do ON do.contact_id = d.contact_id
        WHERE (
            ot.id IS NULL
            OR ot.thread_status NOT IN ('new', 'followup_due', 'followup_queued')
            OR COALESCE(do.decision, rr.decision, 'SEND') != 'SEND'
        ) AND d.status NOT IN ('archived', 'staged', 'sent_external', 'cancelled')
        """
    ).fetchall()
    archived = 0
    for row in rows:
        conn.execute(
            """
            UPDATE drafts
            SET status = 'archived', updated_at = ?, imap_draft_saved = 0, imap_draft_folder = NULL
            WHERE id = ?
            """,
            (utc_now_iso(), row["id"]),
        )
        log_contact_event(conn, row["contact_id"], "draft_archived", {"summary": "Draft archived because contact is no longer draftable", "draft_id": row["id"]})
        archived += 1
    return archived


def _normalize_target_ids(values: list[int] | tuple[int, ...] | None) -> list[int]:
    normalized: list[int] = []
    for value in values or []:
        try:
            item = int(value)
        except (TypeError, ValueError):
            continue
        if item > 0:
            normalized.append(item)
    return normalized


def _draft_generation_rows(
    conn: sqlite3.Connection,
    *,
    contact_ids: list[int] | None = None,
    thread_ids: list[int] | None = None,
    only_missing_drafts: bool = False,
) -> list[sqlite3.Row]:
    contact_ids = _normalize_target_ids(contact_ids)
    thread_ids = _normalize_target_ids(thread_ids)
    params: list[object] = []
    query = """
        SELECT
            ot.id AS thread_id,
            ot.thread_status,
            ot.success_state,
            ot.last_message_id,
            ot.last_outbound_at,
            c.*,
            COALESCE(do.decision, rr.decision, 'SEND') AS decision,
            COALESCE(do.reason, rr.reason, '') AS reason,
            os.last_subject
        FROM outreach_threads ot
        JOIN contacts c ON c.id = ot.contact_id
        LEFT JOIN review_results rr ON rr.contact_id = c.id
        LEFT JOIN decision_overrides do ON do.contact_id = c.id
        LEFT JOIN outreach_status os ON os.contact_id = c.id
        WHERE ot.thread_status IN ('new', 'followup_due')
          AND COALESCE(do.decision, rr.decision, 'SEND') != 'HOLD'
          AND (
              (ot.thread_status = 'new' AND c.missing_email = 0)
              OR ot.thread_status = 'followup_due'
          )
    """
    if contact_ids:
        placeholders = ",".join("?" for _ in contact_ids)
        query += f" AND c.id IN ({placeholders})"
        params.extend(contact_ids)
    if thread_ids:
        placeholders = ",".join("?" for _ in thread_ids)
        query += f" AND ot.id IN ({placeholders})"
        params.extend(thread_ids)
    if only_missing_drafts:
        query += """
          AND NOT EXISTS (
              SELECT 1
              FROM drafts existing_drafts
              WHERE existing_drafts.thread_id = ot.id
                AND existing_drafts.status NOT IN ('archived', 'sent_external', 'cancelled')
          )
        """
    query += """
        ORDER BY
            CASE ot.thread_status WHEN 'followup_due' THEN 0 ELSE 1 END,
            c.priority_score DESC,
            c.organization ASC
    """
    return conn.execute(query, params).fetchall()


def generate_drafts(
    conn: sqlite3.Connection,
    config,
    category: str | None = None,
    dry_run: bool = False,
    *,
    contact_ids: list[int] | None = None,
    thread_ids: list[int] | None = None,
    only_missing_drafts: bool = False,
    archive_ineligible: bool = True,
) -> dict:
    campaign_id = ensure_default_campaign(conn)
    archived = _archive_ineligible_drafts(conn) if (archive_ineligible and not dry_run) else 0
    rows = _draft_generation_rows(
        conn,
        contact_ids=contact_ids,
        thread_ids=thread_ids,
        only_missing_drafts=only_missing_drafts,
    )
    created = 0
    updated_existing = 0
    failures: list[dict[str, str]] = []
    for row in rows:
        contact = dict(row)
        touch_type = "followup_1" if contact["thread_status"] == "followup_due" else "first_touch"
        if touch_type == "followup_1" and has_same_domain_reply(
            conn,
            int(contact["id"]),
            getattr(config, "same_domain_review_excluded_domains", set()),
        ):
            log_contact_event(
                conn,
                int(contact["id"]),
                "followup_skipped_same_domain_reply",
                {
                    "summary": "Skipped follow-up because another contact on the same domain already replied.",
                    "thread_id": int(contact["thread_id"]),
                },
            )
            continue
        try:
            if touch_type == "followup_1":
                followup_campaign_type = classify_campaign_type(contact.get("category", ""), contact.get("subcategory", ""))
                content = _finalize_draft_content(contact, followup_campaign_type, _followup_draft(contact, contact, config))
                content.campaign_type = followup_campaign_type
            else:
                content = generate_draft_content(
                    contact,
                    config,
                    category_override=category,
                    conn=conn,
                    thread_id=int(contact["thread_id"]),
                )
        except (LLMCooldownError, LLMConfigurationError, LLMError) as exc:
            failures.append(
                {
                    "contact_id": str(contact["id"]),
                    "thread_id": str(contact["thread_id"]),
                    "organization": str(contact.get("organization") or ""),
                    "error": str(exc),
                }
            )
            continue
        existing = conn.execute(
            """
            SELECT id, generation_cache_key, prompt_version, status
            FROM drafts
            WHERE thread_id = ? AND touch_type = ? AND status != 'archived'
            LIMIT 1
            """,
            (contact["thread_id"], touch_type),
        ).fetchone()
        if existing:
            if (
                existing["generation_cache_key"] == content.generation_cache_key
                and existing["prompt_version"] == content.prompt_version
                and str(existing["status"] or "") not in {"edited"}
            ):
                updated_existing += 1
                continue
            if not dry_run:
                conn.execute(
                    """
                    UPDATE drafts
                    SET created_at = ?,
                        updated_at = ?,
                        thread_id = ?,
                        campaign_id = ?,
                        campaign_type = ?,
                        touch_type = ?,
                        reply_target_message_id = ?,
                        subject = ?,
                        body = ?,
                        decision = ?,
                        reason = ?,
                        status = 'queued',
                        imap_draft_saved = 0,
                        imap_draft_folder = NULL,
                        prompt_version = ?,
                        generation_cache_key = ?,
                        lint_json = ?
                    WHERE id = ?
                    """,
                    (
                        utc_now_iso(),
                        utc_now_iso(),
                        contact["thread_id"],
                        campaign_id,
                        content.campaign_type,
                        touch_type,
                        contact.get("last_message_id"),
                        content.subject,
                        content.body,
                        contact["decision"],
                        contact["reason"],
                        content.prompt_version,
                        content.generation_cache_key,
                        json.dumps(content.lint, ensure_ascii=False),
                        existing["id"],
                    ),
                )
                log_contact_event(conn, contact["id"], "draft_generated", {"summary": "Draft regenerated", "draft_id": existing["id"]})
            updated_existing += 1
            continue
        if not dry_run:
            conn.execute(
                """
                INSERT INTO drafts (
                    contact_id, thread_id, campaign_id, created_at, updated_at, campaign_type, touch_type, reply_target_message_id,
                    subject, body, decision, reason, status, imap_draft_saved, imap_draft_folder, prompt_version, generation_cache_key, lint_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    contact["id"],
                    contact["thread_id"],
                    campaign_id,
                    utc_now_iso(),
                    utc_now_iso(),
                    content.campaign_type,
                    touch_type,
                    contact.get("last_message_id"),
                    content.subject,
                    content.body,
                    contact["decision"],
                    contact["reason"],
                    "queued",
                    0,
                    None,
                    content.prompt_version,
                    content.generation_cache_key,
                    json.dumps(content.lint, ensure_ascii=False),
                ),
            )
            log_contact_event(conn, contact["id"], "draft_generated", {"summary": "Draft created", "campaign_id": campaign_id})
        created += 1
    if not dry_run:
        sync_outreach_threads(conn)
        dedupe_active_drafts(conn)
        conn.commit()
    return {
        "created": created,
        "updated_existing": updated_existing,
        "archived": archived,
        "dry_run": dry_run,
        "only_missing_drafts": only_missing_drafts,
        "target_contact_ids": _normalize_target_ids(contact_ids),
        "target_thread_ids": _normalize_target_ids(thread_ids),
        "failures": failures,
        "failure_count": len(failures),
    }
