"""Playwright browser lifecycle for EZUI tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from playwright.sync_api import Browser, Page, Playwright, sync_playwright
from tests.browser.support.config import BrowserConfig
from tests.browser.support.console import ConsoleErrorCollector


@dataclass
class EzuiBrowser:
    playwright: Playwright
    browser: Browser
    page: Page
    config: BrowserConfig
    console: ConsoleErrorCollector
    paths_visited: list[str] = field(default_factory=list)
    cleanup: list[Callable[[], None]] = field(default_factory=list)


def open_browser(cfg: BrowserConfig) -> EzuiBrowser:
    pw = sync_playwright().start()
    try:
        browser = pw.chromium.launch(headless=cfg.headless)
        try:
            context = browser.new_context(
                viewport={"width": cfg.viewport_width, "height": cfg.viewport_height},
                extra_http_headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
            )
            page = context.new_page()
            page.set_default_timeout(cfg.timeout_ms)
            console = ConsoleErrorCollector()
            console.attach(page)
            return EzuiBrowser(
                playwright=pw, browser=browser, page=page, config=cfg, console=console
            )
        except BaseException:
            browser.close()
            raise
    except BaseException:
        pw.stop()
        raise


def close_browser(session: EzuiBrowser) -> None:
    from tests.browser.support import lab_router

    if lab_router.inspection_required():
        try:
            session.browser.close()
        finally:
            session.playwright.stop()
        raise RuntimeError("lab inspection required; browser mutation cleanup refused")
    errors = []
    for cleanup in reversed(session.cleanup):
        try:
            cleanup()
        except Exception as exc:
            errors.append(exc)
    session.cleanup.clear()
    from tests.browser.support.lab_router import sweep_test_resources, verify_protected_state

    for cleanup in (sweep_test_resources, verify_protected_state):
        try:
            cleanup()
        except Exception as exc:
            errors.append(exc)
    try:
        session.console.assert_clean()
    except AssertionError as exc:
        errors.append(exc)
    try:
        session.browser.close()
    finally:
        session.playwright.stop()
    if errors:
        raise ExceptionGroup("browser cleanup or console failed", errors)
