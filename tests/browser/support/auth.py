"""Authenticate against the live router when login is required."""

from __future__ import annotations

from urllib.parse import urljoin

from playwright.sync_api import Page
from tests.browser.support.config import BrowserConfig


def ensure_admin_session(page: Page, cfg: BrowserConfig) -> None:
    """Land on an authenticated page with main navigation visible."""
    page.goto(_url(cfg, "/"), wait_until="networkidle")
    if _has_app_nav(page):
        return
    path = page.url.rstrip("/").split("/")[-1] or ""
    if "setup" in page.url:
        raise RuntimeError(
            "router has no admin password; configure it or use a lab image with login disabled"
        )
    if "login" in page.url or path == "login":
        _login(page, cfg)
        return
    page.wait_for_selector("nav.nav-desktop", timeout=cfg.timeout_ms)


def _has_app_nav(page: Page) -> bool:
    return page.locator("nav.nav-desktop").count() > 0


def _login(page: Page, cfg: BrowserConfig) -> None:
    if not cfg.admin_password:
        raise RuntimeError("EZUI_ADMIN_PASSWORD is required when /login is shown")
    page.fill('input[name="username"]', cfg.admin_user)
    page.fill('input[name="password"]', cfg.admin_password)
    page.locator('form[action="/login"] button[type="submit"]').click()
    page.wait_for_load_state("networkidle")
    if not _has_app_nav(page):
        raise RuntimeError("login failed: main navigation not visible")


def _url(cfg: BrowserConfig, path: str) -> str:
    return urljoin(cfg.base_url + "/", path.lstrip("/"))
