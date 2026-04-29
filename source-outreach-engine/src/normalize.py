from __future__ import annotations

import re
from email.utils import parseaddr
from urllib.parse import urlparse

COMMON_PREFIXES = {"info", "contact", "hello", "team", "admin", "mail", "support"}
ORG_NOISE = {"inc", "llc", "co", "company", "corp", "corporation", "ltd", "the"}
ORG_TOKEN_ALIASES = {
    "acad": "academy",
    "assoc": "association",
    "ctr": "center",
    "ctrs": "centers",
    "dept": "department",
    "dist": "district",
    "hist": "historical",
    "m": "museum",
    "mus": "museum",
    "sch": "school",
    "schl": "school",
    "univ": "university",
}


def parse_display_name(value: str | None) -> tuple[str, str]:
    name, email = parseaddr((value or "").strip())
    return " ".join(name.split()), email.strip()


def normalize_email_literal(email: str | None) -> str:
    return (email or "").strip().lower()


def normalize_email(email: str | None, plus_address_domains: set[str] | None = None) -> str:
    literal = normalize_email_literal(email)
    if "@" not in literal:
        return literal
    local, domain = literal.split("@", 1)
    plus_address_domains = plus_address_domains or set()
    if domain in plus_address_domains and "+" in local:
        local = local.split("+", 1)[0]
    return f"{local}@{domain}"


def extract_domain(email: str | None) -> str:
    literal = normalize_email_literal(email)
    if "@" not in literal:
        return ""
    return literal.split("@", 1)[1]


def extract_domain_from_url(url: str | None) -> str:
    value = (url or "").strip()
    if not value:
        return ""
    parsed = urlparse(value if "://" in value else f"https://{value}")
    netloc = parsed.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    return netloc


def infer_organization_from_domain(domain: str | None) -> str:
    domain = (domain or "").strip().lower()
    if not domain:
        return ""
    host = domain.split(".")[0]
    host = re.sub(r"[^a-z0-9]+", " ", host)
    if host in COMMON_PREFIXES and "." in domain:
        host = domain.split(".")[1]
    return " ".join(part.capitalize() for part in host.split() if part)


def _normalize_organization_tokens(value: str | None) -> list[str]:
    text = (value or "").strip().lower()
    text = re.sub(r"&", " and ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    tokens: list[str] = []
    for token in text.split():
        normalized = ORG_TOKEN_ALIASES.get(token, token)
        if normalized in ORG_NOISE:
            continue
        tokens.append(normalized)
    return tokens


def normalize_organization(value: str | None) -> str:
    return " ".join(_normalize_organization_tokens(value))


def organization_is_specific(value: str | None) -> bool:
    tokens = _normalize_organization_tokens(value)
    if len(tokens) >= 2:
        return True
    return len("".join(tokens)) >= 8
