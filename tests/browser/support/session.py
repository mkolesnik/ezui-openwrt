"""Playwright browser lifecycle for EZUI tests."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field

from playwright.sync_api import Browser, BrowserContext, Page, Playwright, expect, sync_playwright
from tests.browser.support.config import BrowserConfig
from tests.browser.support.console import ConsoleErrorCollector
from tests.e2e.vm import (
    browser_marker_arg,
    browser_process_groups,
    new_browser_marker,
    terminate_browser_groups,
    terminate_browser_processes,
)


@dataclass
class BrowserRuntime:
    playwright: Playwright
    browser: Browser
    context: BrowserContext
    marker: str = ""
    process_group: int | None = None
    closed: bool = False

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        groups = set(browser_process_groups((self.marker,))) if self.marker else set()
        if self.process_group is not None:
            groups.add(self.process_group)
        try:
            self.browser.close()
        finally:
            try:
                terminate_browser_groups(sorted(groups))
                if self.marker:
                    terminate_browser_processes((self.marker,))
            finally:
                self.playwright.stop()


@dataclass
class EzuiBrowser:
    runtime: BrowserRuntime
    page: Page
    config: BrowserConfig
    console: ConsoleErrorCollector
    paths_visited: list[str] = field(default_factory=list)
    path_titles: dict[str, str] = field(default_factory=dict)
    cleanup: list[Callable[[], None]] = field(default_factory=list)


def start_browser(cfg: BrowserConfig) -> BrowserRuntime:
    tag = os.environ.get("EZUI_E2E_BROWSER_TAG", "").strip() or f"pid-{os.getpid()}"
    marker = new_browser_marker(tag)
    expect.set_options(timeout=cfg.timeout_ms)
    pw = sync_playwright().start()
    browser: Browser | None = None
    try:
        browser = pw.chromium.launch(
            headless=cfg.headless,
            args=[browser_marker_arg(marker)],
        )
        try:
            context = browser.new_context(
                viewport={"width": cfg.viewport_width, "height": cfg.viewport_height},
            )
            groups = browser_process_groups((marker,))
            return BrowserRuntime(
                playwright=pw,
                browser=browser,
                context=context,
                marker=marker,
                process_group=groups[0] if groups else None,
            )
        except BaseException:
            try:
                browser.close()
            finally:
                terminate_browser_processes((marker,))
            raise
    except BaseException:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        terminate_browser_processes((marker,))
        pw.stop()
        raise


def open_browser(runtime: BrowserRuntime, cfg: BrowserConfig) -> EzuiBrowser:
    context = runtime.context
    for stale in list(context.pages):
        stale.close()
    context.clear_cookies()
    page = context.new_page()
    page.set_default_timeout(cfg.timeout_ms)
    console = ConsoleErrorCollector()
    console.attach(page)
    return EzuiBrowser(runtime=runtime, page=page, config=cfg, console=console)


def close_browser(session: EzuiBrowser) -> None:
    from tests.browser.support import lab_router

    if lab_router.inspection_required():
        session.runtime.close()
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
    for page in list(session.runtime.context.pages):
        try:
            page.close()
        except Exception as exc:
            errors.append(exc)
    try:
        session.runtime.context.clear_cookies()
    except Exception as exc:
        errors.append(exc)
    if errors:
        raise ExceptionGroup("browser cleanup or console failed", errors)
