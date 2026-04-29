from __future__ import annotations

from html import unescape
from typing import Any

try:
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
    from playwright.sync_api import sync_playwright
except Exception:  # pragma: no cover - optional dependency
    PlaywrightTimeoutError = RuntimeError
    sync_playwright = None


def _sanitize_user_agent(user_agent: str) -> str:
    return " ".join((user_agent or "").split())


def browser_fetch_url(url: str, user_agent: str, timeout_seconds: int) -> str:
    if sync_playwright is None:
        raise RuntimeError("playwright_not_installed")
    timeout_ms = max(int(timeout_seconds), 1) * 1000
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            context = browser.new_context(user_agent=_sanitize_user_agent(user_agent))
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            try:
                page.wait_for_load_state("networkidle", timeout=timeout_ms)
            except PlaywrightTimeoutError:
                pass
            return unescape(page.content())
        finally:
            browser.close()


def browser_available() -> bool:
    return sync_playwright is not None
