from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from html import unescape
from binascii import unhexlify
from urllib.parse import parse_qs, quote_plus, urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from requests import exceptions as requests_exceptions

from .discovery_browser import browser_available, browser_fetch_url
from .utils import compact_whitespace

EMAIL_REGEX = re.compile(r"([A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,})", re.I)
CONTACT_PATH_HINTS = ("contact", "about", "media", "press", "staff", "team", "editor", "editorial", "masthead")
BAD_PAGE_TOKENS = (
    "subscribe to continue",
    "captcha",
    "access denied",
    "forbidden",
    "verify you are human",
    "temporarily unavailable",
)
SEARCH_RESULT_BLOCKED_DOMAINS = {
    "duckduckgo.com",
    "privacy.microsoft.com",
    "microsoft.com",
    "google.com",
    "bing.com",
    "yahoo.com",
}
GENERIC_NAME_TOKENS = {
    "navigation",
    "contact us",
    "about us",
    "about",
    "contact",
    "welcome",
    "about the museum",
    "buy tickets",
    "buy tickets now",
    "donate now",
    "host an event",
    "become a member",
    "board of directors",
    "follow us on social media",
    "privacy policy",
    "newsletter",
}
GENERIC_EMAIL_PREFIXES = {"info", "hello", "contact", "editor", "editorial", "media", "press", "team", "news", "enquiries", "inquiries"}
LOW_VALUE_EMAIL_PREFIXES = {
    "security",
    "privacy",
    "legal",
    "records",
    "foia",
    "subscriptions",
    "subscription",
    "orders",
    "tickets",
    "visitorservices",
    "visitorservice",
    "webmaster",
    "hotline",
    "complaint",
    "complaints",
}
EMAIL_BLOCKLIST_TOKENS = {"noreply", "no-reply", "donotreply", "do-not-reply", "example.com"}
SOCIAL_PLATFORM_PATTERNS = {
    "instagram": ("instagram.com",),
    "tiktok": ("tiktok.com",),
    "youtube": ("youtube.com", "youtu.be"),
}


def normalize_url(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(fragment="").geturl()


def base_domain(url: str) -> str:
    return urlparse(url).netloc.lower().replace("www.", "")


def is_allowed_url(url: str, allowed_domains: list[str], blocked_domains: list[str]) -> bool:
    domain = base_domain(url)
    if not domain:
        return False
    if any(domain.endswith(blocked) for blocked in blocked_domains):
        return False
    if allowed_domains:
        return any(domain.endswith(allowed) for allowed in allowed_domains)
    return True


def extract_emails(text: str) -> list[str]:
    return sorted({match.group(1).lower() for match in EMAIL_REGEX.finditer(unescape(text or ""))})


def parse_search_results(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    urls: list[str] = []
    for anchor in soup.select("a[href]"):
        href = anchor.get("href", "")
        if href.startswith("//"):
            href = f"https:{href}"
        if "duckduckgo.com/l/" in href:
            target = parse_qs(urlparse(href).query).get("uddg", [""])[0]
            if target:
                urls.append(target)
        elif href.startswith("http") and base_domain(href) not in SEARCH_RESULT_BLOCKED_DOMAINS:
            urls.append(href)
    deduped = []
    seen = set()
    for url in urls:
        clean = normalize_url(url)
        if clean not in seen:
            deduped.append(clean)
            seen.add(clean)
    return deduped


def parse_bing_rss_results(payload: str) -> list[str]:
    try:
        root = ET.fromstring(payload or "")
    except ET.ParseError:
        return []
    urls: list[str] = []
    for item in root.findall("./channel/item"):
        link = compact_whitespace(item.findtext("link") or "")
        if not link:
            continue
        if base_domain(link) in SEARCH_RESULT_BLOCKED_DOMAINS:
            continue
        urls.append(link)
    deduped = []
    seen = set()
    for url in urls:
        clean = normalize_url(url)
        if clean not in seen:
            deduped.append(clean)
            seen.add(clean)
    return deduped


def fetch_url(url: str, user_agent: str, timeout_seconds: int) -> str:
    headers = {
        "User-Agent": compact_whitespace(user_agent),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    try:
        response = requests.get(url, headers=headers, timeout=timeout_seconds)
    except requests_exceptions.SSLError:
        response = requests.get(url, headers=headers, timeout=timeout_seconds, verify=False)
    response.raise_for_status()
    return response.text


def fetch_url_with_fallback(url: str, user_agent: str, timeout_seconds: int) -> tuple[str, str]:
    try:
        html = fetch_url(url, user_agent, timeout_seconds)
    except requests_exceptions.HTTPError as exc:
        response = getattr(exc, "response", None)
        status_code = int(getattr(response, "status_code", 0) or 0)
        if status_code not in {401, 403, 429} or not browser_available():
            raise
        try:
            browser_html = browser_fetch_url(url, compact_whitespace(user_agent), timeout_seconds)
            if browser_html and not page_looks_blocked(browser_html):
                return browser_html, "browser"
        except Exception:
            pass
        raise
    if (_looks_incomplete(html) or page_looks_blocked(html)) and browser_available():
        try:
            browser_html = browser_fetch_url(url, compact_whitespace(user_agent), timeout_seconds)
            if not _looks_incomplete(browser_html) and not page_looks_blocked(browser_html):
                return browser_html, "browser"
        except Exception:
            pass
    return html, "http"


def _search_keyword_duckduckgo(
    keyword: str,
    user_agent: str,
    timeout_seconds: int,
    result_pages: int,
    fetcher,
) -> list[str]:
    deduped: list[str] = []
    seen = set()
    page_count = max(1, int(result_pages or 1))
    for page_index in range(page_count):
        offset = page_index * 30
        url = f"https://duckduckgo.com/html/?q={quote_plus(keyword)}&s={offset}"
        for result_url in parse_search_results(fetcher(url, user_agent, timeout_seconds)):
            if result_url not in seen:
                deduped.append(result_url)
                seen.add(result_url)
    return deduped


def _search_keyword_bing_rss(
    keyword: str,
    user_agent: str,
    timeout_seconds: int,
    result_pages: int,
    fetcher,
) -> list[str]:
    deduped: list[str] = []
    seen = set()
    page_count = max(1, int(result_pages or 1))
    for page_index in range(page_count):
        first = page_index * 10 + 1
        url = f"https://www.bing.com/search?q={quote_plus(keyword)}&format=rss&first={first}"
        for result_url in parse_bing_rss_results(fetcher(url, user_agent, timeout_seconds)):
            if result_url not in seen:
                deduped.append(result_url)
                seen.add(result_url)
    return deduped


def search_keyword(
    keyword: str,
    user_agent: str,
    timeout_seconds: int,
    result_pages: int = 1,
    fetcher=fetch_url,
) -> list[str]:
    try:
        results = _search_keyword_duckduckgo(keyword, user_agent, timeout_seconds, result_pages, fetcher)
    except requests_exceptions.RequestException:
        results = []
    if results:
        return results
    return _search_keyword_bing_rss(keyword, user_agent, timeout_seconds, result_pages, fetcher)


def _clean_name(value: str) -> str:
    return compact_whitespace(value)


def _name_variants(value: str) -> list[str]:
    text = _clean_name(value)
    variants = [text]
    for separator in (" | ", " - ", " :: ", " — "):
        if separator in text:
            variants.extend(part.strip() for part in text.split(separator) if part.strip())
    deduped: list[str] = []
    seen = set()
    for variant in variants:
        if variant not in seen:
            deduped.append(variant)
            seen.add(variant)
    return deduped


def _valid_name(value: str) -> bool:
    text = _clean_name(value)
    lower = text.lower()
    if not text or len(text) < 4:
        return False
    if len(text.split()) > 10:
        return False
    if lower in GENERIC_NAME_TOKENS:
        return False
    if any(lower.startswith(token) for token in GENERIC_NAME_TOKENS):
        return False
    if len(text.split()) == 1 and text.lower() == text:
        return False
    return True


def _pick_org_name(block: BeautifulSoup, source_url: str) -> str:
    candidates: list[str] = []
    for meta_name in ("og:site_name", "application-name"):
        meta = block.find("meta", attrs={"property": meta_name}) or block.find("meta", attrs={"name": meta_name})
        if meta and meta.get("content"):
            candidates.append(meta["content"])
    for tag in ("h1", "h2", "h3", "h4", "strong"):
        node = block.find(tag)
        if node:
            candidates.append(" ".join(node.stripped_strings))
    if hasattr(block, "title") and block.title:
        candidates.append(" ".join(block.title.stripped_strings))
    domain = base_domain(source_url)
    if domain:
        candidates.append(domain.replace(".com", "").replace(".org", "").replace(".net", "").replace("-", " "))
    for candidate in candidates:
        for variant in _name_variants(candidate):
            if _valid_name(variant):
                return variant
    return ""


def extract_page_organization(html: str, source_url: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    return _pick_org_name(soup, source_url)


def _contact_signal(block: BeautifulSoup, source_url: str) -> bool:
    if any(token in source_url.lower() for token in CONTACT_PATH_HINTS):
        return True
    if block.find("form") is not None:
        return True
    if getattr(block, "name", None) in (None, "[document]", "html", "body"):
        return False
    for anchor in block.select("a[href]"):
        href = urljoin(source_url, anchor.get("href", "")).lower()
        label = " ".join(anchor.stripped_strings).lower()
        if any(token in href or token in label for token in CONTACT_PATH_HINTS):
            return True
    return False


def page_has_contact_context(html: str, source_url: str) -> bool:
    soup = BeautifulSoup(html, "html.parser")
    if any(token in source_url.lower() for token in CONTACT_PATH_HINTS):
        return True
    return soup.find("form") is not None


def extract_page_date(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    candidates: list[str] = []
    for selector in ("meta[property='article:published_time']", "meta[name='article:published_time']", "meta[property='og:updated_time']", "meta[name='pubdate']"):
        node = soup.select_one(selector)
        if node and node.get("content"):
            candidates.append(node["content"])
    for node in soup.select("time[datetime]"):
        if node.get("datetime"):
            candidates.append(node["datetime"])
    text = soup.get_text(" ", strip=True)
    candidates.extend(match.group(1) for match in ISO_DATE_REGEX.finditer(text))
    candidates.extend(match.group(0) for match in LONG_MONTH_DATE_REGEX.finditer(text))

    parsed_dates: list[datetime] = []
    for candidate in candidates:
        raw = compact_whitespace(candidate).replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            try:
                parsed = datetime.strptime(raw, "%B %d, %Y")
            except ValueError:
                continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        parsed_dates.append(parsed.astimezone(UTC))
    if not parsed_dates:
        return ""
    return max(parsed_dates).date().isoformat()


def parse_contact_rows(html: str, source_url: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    candidates: list[dict] = []
    selectors = [".listing", ".result", ".directory-item", ".card"]
    blocks = []
    for selector in selectors:
        blocks.extend(soup.select(selector))
    if not blocks:
        blocks = [soup]

    seen = set()
    for block in blocks:
        text = " ".join(block.stripped_strings)
        emails = extract_emails(text)
        organization = _pick_org_name(block, source_url)
        has_contact_signal = _contact_signal(block, source_url)
        if not organization and not emails:
            continue
        if not emails and not has_contact_signal:
            continue
        for email in emails or [""]:
            key = (organization.lower(), email.lower(), source_url.lower())
            if key in seen:
                continue
            seen.add(key)
            candidates.append(
                {
                    "organization": organization.strip(),
                    "contact_name": "",
                    "email": email,
                    "source": "discovery",
                    "source_url": source_url,
                    "notes": text[:240],
                    "missing_email": int(not bool(email)),
                }
            )
    return candidates


def extract_contact_points(html: str, source_url: str, organization: str = "") -> list[dict[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    points: list[dict[str, str]] = []
    page_org = organization or extract_page_organization(html, source_url)
    seen = set()

    for anchor in soup.select("a[href^='mailto:']"):
        href = anchor.get("href", "")
        email = _clean_candidate_email(href.split("mailto:", 1)[-1].split("?", 1)[0])
        if not _valid_candidate_email(email):
            continue
        label = compact_whitespace(" ".join(anchor.stripped_strings))
        block = anchor.find_parent(["p", "li", "div", "section", "article"]) or anchor
        block_text = compact_whitespace(" ".join(block.stripped_strings))
        key = (email, label, block_text[:80])
        if key in seen:
            continue
        seen.add(key)
        points.append(
            {
                "organization": page_org,
                "contact_name": _extract_contact_name(label or block_text, email),
                "email": email,
                "evidence_snippet": block_text[:240],
                "source_url": source_url,
                }
            )

    for anchor in soup.select("a[href*='/cdn-cgi/l/email-protection#']"):
        href = anchor.get("href", "")
        email = _decode_cfemail(href.rsplit("#", 1)[-1])
        if not _valid_candidate_email(email):
            continue
        label = compact_whitespace(" ".join(anchor.stripped_strings))
        block = anchor.find_parent(["p", "li", "div", "section", "article"]) or anchor
        block_text = compact_whitespace(" ".join(block.stripped_strings))
        key = (email, label, block_text[:80])
        if key in seen:
            continue
        seen.add(key)
        points.append(
            {
                "organization": page_org,
                "contact_name": _extract_contact_name(label or block_text, email),
                "email": email,
                "evidence_snippet": block_text[:240],
                "source_url": source_url,
            }
        )

    for block in soup.find_all(["p", "li", "div", "section", "article"]):
        text = compact_whitespace(" ".join(block.stripped_strings))
        if not text:
            continue
        for email in extract_emails(text):
            email = _clean_candidate_email(email)
            if not _valid_candidate_email(email):
                continue
            key = (email, text[:80])
            if key in seen:
                continue
            seen.add(key)
            points.append(
                {
                    "organization": page_org,
                    "contact_name": _extract_contact_name(text, email),
                    "email": email,
                    "evidence_snippet": text[:240],
                    "source_url": source_url,
                }
            )
    return points


def page_has_protected_email_signal(html: str) -> bool:
    blob = (html or "").lower()
    return "/cdn-cgi/l/email-protection#" in blob or "data-cfemail" in blob


def extract_social_platforms(html: str) -> list[str]:
    blob = (html or "").lower()
    found: list[str] = []
    for platform, patterns in SOCIAL_PLATFORM_PATTERNS.items():
        if any(pattern in blob for pattern in patterns):
            found.append(platform)
    return found


def find_contact_pages(html: str, source_url: str, limit: int = 5, allow_external: bool = False) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    urls: list[str] = []
    source_domain = base_domain(source_url)
    for anchor in soup.select("a[href]"):
        href = anchor.get("href", "")
        label = " ".join(anchor.stripped_strings).lower()
        target = urljoin(source_url, href)
        if not allow_external and base_domain(target) != source_domain:
            continue
        if any(token in target.lower() or token in label for token in CONTACT_PATH_HINTS):
            urls.append(target)
    deduped = []
    seen = set()
    for url in urls:
        clean = normalize_url(url)
        if clean in seen:
            continue
        deduped.append(clean)
        seen.add(clean)
        if len(deduped) >= limit:
            break
    return deduped


def find_follow_links(html: str, source_url: str, limit: int = 3) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    urls: list[str] = []
    source_domain = base_domain(source_url)
    for anchor in soup.select("a[href]"):
        href = anchor.get("href", "")
        label = " ".join(anchor.stripped_strings).lower()
        target = urljoin(source_url, href)
        if base_domain(target) != source_domain:
            continue
        if any(token in target.lower() or token in label for token in CONTACT_PATH_HINTS):
            urls.append(target)
    deduped = []
    seen = set()
    for url in urls:
        clean = normalize_url(url)
        if clean not in seen:
            deduped.append(clean)
            seen.add(clean)
        if len(deduped) >= limit:
            break
    return deduped


def page_looks_blocked(html: str) -> bool:
    blob = (html or "").lower()
    text = compact_whitespace(BeautifulSoup(html or "", "html.parser").get_text(" ", strip=True))
    if len(text) < 180 and any(token in blob for token in BAD_PAGE_TOKENS):
        return True
    if len(text) < 1200 and any(token in blob for token in ("access denied", "forbidden", "verify you are human", "temporarily unavailable")):
        return True
    return False


def _extract_contact_name(text: str, email: str) -> str:
    cleaned = compact_whitespace(text.replace(email, " "))
    parts = re.split(r"[|:/,\-]+", cleaned)
    for part in parts:
        candidate = compact_whitespace(part)
        if not candidate or len(candidate) > 60:
            continue
        if any(char.isdigit() for char in candidate):
            continue
        words = candidate.split()
        if 1 < len(words) <= 4 and all(word[:1].isupper() for word in words if word[:1].isalpha()):
            if candidate.lower() not in GENERIC_NAME_TOKENS:
                return candidate
    local = email.split("@", 1)[0]
    if "." in local and all(piece.isalpha() for piece in local.split(".")):
        return " ".join(piece.capitalize() for piece in local.split("."))
    return ""


def _valid_candidate_email(email: str) -> bool:
    lower = _clean_candidate_email(email)
    if not lower or "@" not in lower:
        return False
    if any(token in lower for token in EMAIL_BLOCKLIST_TOKENS):
        return False
    return True


def _clean_candidate_email(email: str) -> str:
    value = unescape(email or "").strip().lower()
    value = value.split("?", 1)[0].split("#", 1)[0]
    if "subject=" in value:
        value = value.split("subject=", 1)[0]
    if "subject" in value:
        value = value.split("subject", 1)[0]
    value = value.replace("%20", "").replace(" ", "")
    value = value.strip(".,;:()[]<>\"'")
    match = EMAIL_REGEX.search(value)
    return match.group(1).lower() if match else value


def _decode_cfemail(encoded: str) -> str:
    payload = (encoded or "").strip()
    if len(payload) < 4 or len(payload) % 2 != 0:
        return ""
    try:
        raw = unhexlify(payload)
    except Exception:
        return ""
    key = raw[0]
    decoded = "".join(chr(byte ^ key) for byte in raw[1:])
    return _clean_candidate_email(decoded)


def email_specificity_score(email: str, contact_name: str = "") -> int:
    local = (email or "").split("@", 1)[0].lower()
    score = 20
    if contact_name:
        score += 10
    if local in GENERIC_EMAIL_PREFIXES:
        score -= 5
    if local in LOW_VALUE_EMAIL_PREFIXES:
        score -= 12
    if any(token in local for token in ("complaint", "complaints", "foia", "security", "privacy", "records")):
        score -= 8
    if any(sep in local for sep in (".", "_")):
        score += 3
    return score


def _looks_incomplete(html: str) -> bool:
    text = compact_whitespace(BeautifulSoup(html or "", "html.parser").get_text(" ", strip=True))
    return len(text) < 120 or page_looks_blocked(html)
ISO_DATE_REGEX = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
LONG_MONTH_DATE_REGEX = re.compile(
    r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s*(20\d{2})\b",
    re.I,
)
