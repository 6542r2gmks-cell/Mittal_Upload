from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse


CAPTCHA_MARKERS = (
    "recaptcha",
    "g-recaptcha",
    "hcaptcha",
    "cf-turnstile",
    "turnstile",
    "captcha",
    "i'm not a robot",
    "verify you are human",
    "cloudflare challenge",
)

SUCCESS_MARKERS = (
    "thank you",
    "thanks for contacting",
    "message has been sent",
    "message sent",
    "successfully submitted",
    "form submitted",
    "we received your message",
    "your submission has been received",
)

SUBMIT_LABELS = ("submit", "send", "contact", "send message", "send inquiry")
FIELD_WAIT_MS = 3000
NAV_WAIT_MS = 20000


@dataclass(slots=True)
class FormSubmitResult:
    status: str
    reason: str
    contact_url: str
    fields_filled: list[str] = field(default_factory=list)
    audit: dict[str, Any] = field(default_factory=dict)
    requires_user_assistance: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "contact_url": self.contact_url,
            "fields_filled": self.fields_filled,
            "audit": self.audit,
            "requires_user_assistance": self.requires_user_assistance,
        }


def _visible_text(page) -> str:
    try:
        return page.locator("body").inner_text(timeout=FIELD_WAIT_MS)
    except Exception:
        return ""


def _page_markup(page) -> str:
    try:
        return page.content()
    except Exception:
        return ""


def _captcha_marker(text: str, markup: str) -> str:
    haystack = f"{text}\n{markup}".lower()
    return next((marker for marker in CAPTCHA_MARKERS if marker in haystack), "")


def _hard_captcha_marker(page, text: str, markup_marker: str) -> str:
    visible_text = text.lower()
    hard_text = (
        "i'm not a robot",
        "verify you are human",
        "complete the captcha",
        "captcha verification",
        "cloudflare challenge",
    )
    for marker in hard_text:
        if marker in visible_text:
            return marker
    iframe_selectors = (
        "iframe[src*='recaptcha']:visible",
        "iframe[src*='hcaptcha']:visible",
        "iframe[src*='turnstile']:visible",
        "iframe[title*='captcha' i]:visible",
        "iframe[title*='challenge' i]:visible",
    )
    for selector in iframe_selectors:
        try:
            if page.locator(selector).count() > 0:
                return markup_marker or selector
        except Exception:
            continue
    # Many modern forms include passive reCAPTCHA scripts. Treat those as audit
    # evidence, not an automatic blocker, unless a visible challenge exists.
    return ""


def _field_signature(field) -> str:
    pieces: list[str] = []
    for attr in ("name", "id", "placeholder", "aria-label", "type"):
        try:
            value = field.get_attribute(attr)
        except Exception:
            value = ""
        if value:
            pieces.append(value)
    try:
        parent_label = field.locator("xpath=ancestor::label[1]").inner_text(timeout=1000)
        if parent_label:
            pieces.append(parent_label)
    except Exception:
        pass
    return " ".join(pieces).strip().lower()


def _fill_with_typing(field, value: str) -> bool:
    if not value:
        return False
    try:
        field.scroll_into_view_if_needed(timeout=FIELD_WAIT_MS)
        field.click(timeout=FIELD_WAIT_MS)
        field.fill("", timeout=FIELD_WAIT_MS)
        field.type(value, delay=12, timeout=15000)
        return True
    except Exception:
        try:
            field.fill(value, timeout=FIELD_WAIT_MS)
            return True
        except Exception:
            return False


def _is_required(field) -> bool:
    try:
        return field.get_attribute("required") is not None or field.get_attribute("aria-required") == "true"
    except Exception:
        return False


def _field_kind(signature: str, input_type: str) -> str:
    if input_type == "email" or "email" in signature:
        return "email"
    if "subject" in signature:
        return "subject"
    if any(token in signature for token in ("message", "comment", "question", "inquiry", "request", "details", "how can we help")):
        return "message"
    if any(token in signature for token in ("full name", "your name", "name")):
        return "name"
    if any(token in signature for token in ("organization", "organisation", "company", "school")):
        return "organization"
    if "phone" in signature or "telephone" in signature:
        return "phone"
    return ""


def _safe_select_option(field, signature: str) -> str:
    if any(token in signature for token in ("state", "province", "country")):
        return ""
    try:
        options = field.locator("option").all()
    except Exception:
        return ""
    preferred = ("general", "other", "education", "educator", "program", "outreach", "inquiry", "information")
    fallback = ""
    for option in options:
        try:
            value = option.get_attribute("value") or ""
            label = (option.inner_text(timeout=1000) or value).strip()
        except Exception:
            continue
        if not value or value.strip().lower() in {"", "select", "choose"}:
            continue
        option_text = f"{value} {label}".lower()
        if not fallback:
            fallback = value
        if any(token in option_text for token in preferred):
            try:
                field.select_option(value, timeout=FIELD_WAIT_MS)
                return label or value
            except Exception:
                return ""
    return ""


def _fill_form_fields(page, *, contact: dict[str, Any], draft: dict[str, Any], config) -> tuple[list[str], list[str]]:
    required_unfilled: list[str] = []
    fields_filled: list[str] = []
    values = {
        "name": getattr(config, "default_from_name", "") or "Taylor Bloomquist",
        "email": getattr(config, "default_from_email", ""),
        "subject": str(draft.get("subject") or "").strip(),
        "message": str(draft.get("body") or "").strip(),
        "organization": "Fueling Curiosity",
    }
    controls: list[tuple[Any, str]] = []
    controls.extend((field, "input") for field in page.locator("input:visible").all())
    controls.extend((field, "textarea") for field in page.locator("textarea:visible").all())
    controls.extend((field, "select") for field in page.locator("select:visible").all())
    for field, tag in controls:
        input_type = ""
        if tag == "input":
            try:
                input_type = (field.get_attribute("type") or "").strip().lower()
            except Exception:
                continue
        if input_type in {"hidden", "submit", "button", "reset", "file", "password"}:
            if input_type in {"file", "password"} and _is_required(field):
                required_unfilled.append(input_type)
            continue
        signature = _field_signature(field)
        if tag == "select":
            selected = _safe_select_option(field, signature)
            if selected:
                fields_filled.append(f"select:{selected}")
            elif _is_required(field):
                required_unfilled.append(signature or "required select")
            continue
        kind = _field_kind(signature, input_type)
        if kind == "phone":
            if _is_required(field):
                required_unfilled.append(signature or "phone")
            continue
        value = values.get(kind, "")
        if value and _fill_with_typing(field, value):
            fields_filled.append(kind)
        elif _is_required(field):
            required_unfilled.append(signature or kind or "required field")
    return fields_filled, required_unfilled


def _check_required_checkboxes(page) -> list[str]:
    blocked: list[str] = []
    for field in page.locator("input[type='checkbox']:visible").all():
        try:
            signature = _field_signature(field)
            required = _is_required(field)
            checked = bool(field.is_checked(timeout=1000))
        except Exception:
            continue
        if checked or not required:
            continue
        if any(token in signature for token in ("privacy", "terms", "agree", "consent")) and not any(
            token in signature for token in ("newsletter", "marketing", "subscribe")
        ):
            try:
                field.check(timeout=FIELD_WAIT_MS)
                continue
            except Exception:
                pass
        blocked.append(signature or "required checkbox")
    return blocked


def _find_submit_control(page):
    for label in SUBMIT_LABELS:
        try:
            button = page.get_by_role("button", name=label, exact=False).first
            if button.count() and button.is_visible(timeout=1000):
                return button
        except Exception:
            pass
    for selector in ("button[type='submit']:visible", "input[type='submit']:visible", "button:visible"):
        try:
            candidates = page.locator(selector).all()
        except Exception:
            continue
        for candidate in candidates:
            try:
                text = (candidate.inner_text(timeout=1000) or candidate.get_attribute("value") or "").strip().lower()
                if any(label in text for label in SUBMIT_LABELS) or selector.startswith("button[type"):
                    return candidate
            except Exception:
                continue
    return None


def _success_confirmed(text: str) -> bool:
    lower = text.lower()
    return any(marker in lower for marker in SUCCESS_MARKERS)


def submit_contact_form_with_browser(
    contact: dict[str, Any],
    draft: dict[str, Any],
    config,
    *,
    contact_url: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    url = (contact_url or "").strip()
    if not url:
        return FormSubmitResult("blocked", "No contact form URL is available.", url, requires_user_assistance=True).to_dict()
    if urlparse(url).scheme not in {"http", "https"}:
        return FormSubmitResult("blocked", "Contact form URL must be http or https.", url, requires_user_assistance=True).to_dict()
    if not str(draft.get("body") or "").strip():
        return FormSubmitResult("blocked", "Draft body is empty, so the form cannot be submitted safely.", url, requires_user_assistance=True).to_dict()
    try:
        default_email = str(getattr(config, "default_from_email", "") or "").strip()
    except Exception as exc:
        return FormSubmitResult(
            "needs_user_assistance",
            f"Sender email is not configured for autonomous submission: {exc}",
            url,
            requires_user_assistance=True,
        ).to_dict()
    if not default_email:
        return FormSubmitResult("needs_user_assistance", "Sender email is not configured.", url, requires_user_assistance=True).to_dict()
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        return FormSubmitResult(
            "needs_user_assistance",
            f"Playwright is not available for autonomous submission: {exc}",
            url,
            requires_user_assistance=True,
        ).to_dict()

    audit: dict[str, Any] = {"url": url, "dry_run": dry_run, "browser_mode": "locator_typing"}
    fields_filled: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, slow_mo=45)
        context = browser.new_context(
            viewport={"width": 1366, "height": 900},
            user_agent=str(getattr(config, "discovery_user_agent", "") or "Mozilla/5.0"),
        )
        page = context.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=NAV_WAIT_MS)
            try:
                page.wait_for_load_state("networkidle", timeout=7000)
            except Exception:
                pass
            text = _visible_text(page)
            markup = _page_markup(page)
            captcha = _captcha_marker(text, markup)
            hard_captcha = _hard_captcha_marker(page, text, captcha)
            audit["captcha_marker"] = hard_captcha
            audit["passive_captcha_marker"] = captcha if captcha and not hard_captcha else ""
            if hard_captcha:
                return FormSubmitResult(
                    "needs_user_assistance",
                    f"Human assistance required: captcha or bot challenge detected ({hard_captcha}).",
                    url,
                    audit=audit,
                    requires_user_assistance=True,
                ).to_dict()
            form_count = page.locator("form").count()
            textareas = page.locator("textarea:visible").count()
            email_fields = page.locator("input[type='email']:visible").count()
            audit.update({"form_count": form_count, "textarea_count": textareas, "email_field_count": email_fields})
            if form_count == 0 and textareas == 0:
                return FormSubmitResult(
                    "needs_user_assistance",
                    "No usable contact form was found on the validation page.",
                    url,
                    audit=audit,
                    requires_user_assistance=True,
                ).to_dict()
            fields_filled, required_unfilled = _fill_form_fields(page, contact=contact, draft=draft, config=config)
            required_unfilled.extend(_check_required_checkboxes(page))
            audit["required_unfilled"] = required_unfilled
            if "email" not in fields_filled or "message" not in fields_filled:
                return FormSubmitResult(
                    "needs_user_assistance",
                    "Could not confidently fill both sender email and message fields.",
                    url,
                    fields_filled=fields_filled,
                    audit=audit,
                    requires_user_assistance=True,
                ).to_dict()
            if required_unfilled:
                return FormSubmitResult(
                    "needs_user_assistance",
                    f"Required fields need human judgment: {', '.join(required_unfilled[:4])}.",
                    url,
                    fields_filled=fields_filled,
                    audit=audit,
                    requires_user_assistance=True,
                ).to_dict()
            submit = _find_submit_control(page)
            if submit is None:
                return FormSubmitResult(
                    "needs_user_assistance",
                    "Could not find a clear submit button.",
                    url,
                    fields_filled=fields_filled,
                    audit=audit,
                    requires_user_assistance=True,
                ).to_dict()
            if dry_run:
                return FormSubmitResult(
                    "dry_run_passed",
                    "Form passed autonomous-submit audit, but dry run did not submit.",
                    url,
                    fields_filled=fields_filled,
                    audit=audit,
                ).to_dict()
            submit.scroll_into_view_if_needed(timeout=FIELD_WAIT_MS)
            submit.click(timeout=FIELD_WAIT_MS)
            try:
                page.wait_for_load_state("networkidle", timeout=9000)
            except Exception:
                page.wait_for_timeout(2000)
            after_text = _visible_text(page)
            audit["success_confirmed"] = _success_confirmed(after_text)
            audit["post_submit_excerpt"] = after_text[:500]
            if not audit["success_confirmed"]:
                return FormSubmitResult(
                    "needs_user_assistance",
                    "Submitted click was attempted, but success could not be confirmed. Please verify before logging.",
                    url,
                    fields_filled=fields_filled,
                    audit=audit,
                    requires_user_assistance=True,
                ).to_dict()
            return FormSubmitResult(
                "submitted",
                "Contact form submitted and success confirmation was detected.",
                url,
                fields_filled=fields_filled,
                audit=audit,
            ).to_dict()
        except Exception as exc:
            return FormSubmitResult(
                "needs_user_assistance",
                f"Browser submission stalled or failed: {exc}",
                url,
                fields_filled=fields_filled,
                audit=audit,
                requires_user_assistance=True,
            ).to_dict()
        finally:
            context.close()
            browser.close()
