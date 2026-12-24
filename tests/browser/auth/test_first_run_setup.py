"""First-run setup against a real-login E2E VM."""

from __future__ import annotations

import pytest
from playwright.sync_api import expect
from tests.browser.auth import support
from tests.browser.support import lab_router
from tests.browser.support.navigation import goto


@pytest.mark.browser
def test_first_run_setup_validates_then_opens_real_session(ezui) -> None:
    page = ezui.page
    cfg = ezui.config
    assert not lab_router.root_password_set()

    goto(page, cfg, "/")
    assert "/setup" in page.url
    form = page.locator("#setup-password")
    assert form.locator("#setup-pass").is_visible()
    assert form.locator("#setup-pass-2").is_visible()
    assert form.locator("button.icon.eye").count() >= 2
    rules = form.locator('[data-pw-rules="setup-pass"] li')
    assert rules.count() == 3

    page.fill("#setup-pass", "weakpass")
    assert form.locator('[data-pw-rules="setup-pass"] li.met').count() == 1
    page.fill("#setup-pass", support.PASSWORD)
    assert form.locator('[data-pw-rules="setup-pass"] li.met').count() == 3

    # Server-side mismatch: native submit bypasses the live client check.
    page.fill("#setup-pass", support.PASSWORD)
    page.fill("#setup-pass-2", support.NEXT_PASSWORD)
    support.submit_setup_natively(page)
    assert "/setup" in page.url
    expect(page.locator("main .err").first).to_contain_text("match")
    support.accept_http_error(ezui, path="/setup")
    assert not lab_router.root_password_set()

    # Server-side weak password, also bypassing the live client check.
    page.fill("#setup-pass", "weakpass")
    page.fill("#setup-pass-2", "weakpass")
    support.submit_setup_natively(page)
    assert "/setup" in page.url
    expect(page.locator("main .err").first).to_contain_text("rules")
    support.accept_http_error(ezui, path="/setup")
    assert not lab_router.root_password_set()

    page.fill("#setup-pass", support.PASSWORD)
    page.fill("#setup-pass-2", support.PASSWORD)
    with page.expect_navigation(wait_until="load"):
        page.locator("#setup-password button[type='submit']").click()
    assert "/setup" not in page.url
    assert page.locator("nav.nav-desktop").count() == 1
    cookie = next(item for item in page.context.cookies() if item["name"] == "ezui_session")
    assert cookie["httpOnly"] is True
    assert lab_router.root_password_set()
    assert page.request.get(f"{cfg.base_url}/setup").status == 404

    page.reload(wait_until="load")
    assert page.locator("nav.nav-desktop").count() == 1
