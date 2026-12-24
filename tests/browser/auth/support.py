"""Real login and session helpers for the disposable auth E2E VM."""

from __future__ import annotations

from playwright.sync_api import Page
from tests.browser.support.config import BrowserConfig
from tests.browser.support.navigation import goto

PASSWORD = "Auth-Pass-1!"
NEXT_PASSWORD = "Auth-Pass-2!"


def set_password(page: Page, cfg: BrowserConfig, password: str = PASSWORD) -> None:
    """Complete first-run setup through the browser."""
    goto(page, cfg, "/setup")
    assert "/setup" in page.url
    page.fill("#setup-pass", password)
    page.fill("#setup-pass-2", password)
    with page.expect_navigation(wait_until="load"):
        page.locator("#setup-password button[type='submit']").click()
    assert "/setup" not in page.url
    assert page.locator("nav.nav-desktop").count() == 1


def submit_setup_natively(page: Page) -> None:
    """Bypass the live client rules so the server-side validation answers."""
    with page.expect_navigation(wait_until="load"):
        page.eval_on_selector("#setup-password", "form => form.submit()")


def login(
    page: Page,
    cfg: BrowserConfig,
    password: str,
    *,
    username: str = "root",
    expect_success: bool = True,
) -> None:
    goto(page, cfg, "/login")
    page.fill('input[name="username"]', username)
    page.fill('input[name="password"]', password)
    with page.expect_navigation(wait_until="load"):
        page.locator('form[action="/login"] button[type="submit"]').click()
    if expect_success:
        assert page.locator("nav.nav-desktop").count() == 1
    else:
        assert page.locator("nav.nav-desktop").count() == 0


def logout(page: Page) -> None:
    with page.expect_navigation(wait_until="load"):
        page.locator("nav.nav-desktop [data-nav-logout]").click()
    assert "/login" in page.url


def page_has_quick_controls(page: Page, cfg: BrowserConfig) -> bool:
    response = page.request.get(f"{cfg.base_url}/quick-toggle")
    return (
        response.status == 200
        and 'data-tri-action="/quick-toggle/mode"' in response.body().decode()
    )


def accept_http_error(ezui, *, status: int = 400, path: str = "other") -> None:
    """Assert the one expected failed-resource console event, then clear it."""
    expected = {"kind": "http_resource", "status": status, "path": path}
    assert ezui.console.metadata == [expected], ezui.console.metadata
    assert len(ezui.console.errors) == 1
    ezui.console._errors.clear()
    ezui.console._metadata.clear()
