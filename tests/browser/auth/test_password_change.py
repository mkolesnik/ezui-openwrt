"""Settings password change against a real-login E2E VM."""

from __future__ import annotations

from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect
from tests.browser.auth import support
from tests.browser.support import lab_router
from tests.browser.support.navigation import goto


def _assert_same_hash(expected: str) -> None:
    if lab_router.root_password_hash() != expected:
        raise AssertionError("root shadow hash changed unexpectedly")


def _assert_changed_hash(before: str) -> None:
    after = lab_router.root_password_hash()
    if not after or after == before:
        raise AssertionError("root shadow hash did not change")


def _record_password_posts(page) -> tuple[list[str], object]:
    posted: list[str] = []

    def record(request) -> None:
        if request.method == "POST" and urlsplit(request.url).path == "/settings/password":
            posted.append(request.url)

    page.on("request", record)
    return posted, record


@pytest.mark.browser
def test_settings_password_change_rejects_invalid_and_replaces_login(ezui) -> None:
    page = ezui.page
    cfg = ezui.config
    support.set_password(page, cfg)
    goto(page, cfg, "/settings")
    form = page.locator("#password-form")
    page.evaluate("() => { window.__ezuiPasswordMarker = 'keep'; }")
    original = lab_router.root_password_hash()
    if not original:
        raise AssertionError("expected an existing root password hash")

    form.locator("[data-field-edit]").click()
    expect(form.locator("[data-password-edit-card]")).to_be_visible()

    # Wrong current password reaches the server and is refused there.
    form.locator('input[name="current"]').fill("Wrong-Pass-9!")
    form.locator("#new-pass").fill(support.NEXT_PASSWORD)
    form.locator("#new-pass-2").fill(support.NEXT_PASSWORD)
    with page.expect_response(
        lambda response: (
            response.request.method == "POST"
            and urlsplit(response.url).path == "/settings/password"
        )
    ) as pending:
        form.locator("[data-field-save]").click()
    assert pending.value.status == 400
    page.wait_for_function(
        """() => !document.documentElement.dataset.ezuiBusy &&
          !document.querySelector('form[data-submitting="1"]')"""
    )
    expect(page.locator(".toast")).to_contain_text("current password is wrong")
    assert page.evaluate("() => window.__ezuiPasswordMarker") == "keep"
    support.accept_http_error(ezui)
    _assert_same_hash(original)

    # Weak new password is stopped by the live card rules before any request.
    form.locator('input[name="current"]').fill(support.PASSWORD)
    form.locator("#new-pass").fill("weakpass")
    form.locator("#new-pass-2").fill("weakpass")
    posted, record = _record_password_posts(page)
    try:
        form.locator("[data-field-save]").click()
    finally:
        page.remove_listener("request", record)
    assert not posted
    assert "bad" in (form.locator("#new-pass").get_attribute("class") or "")
    _assert_same_hash(original)

    # Mismatched repeat is also stopped before any request.
    form.locator("#new-pass").fill(support.NEXT_PASSWORD)
    form.locator("#new-pass-2").fill(support.NEXT_PASSWORD + "-other")
    posted, record = _record_password_posts(page)
    try:
        form.locator("[data-field-save]").click()
    finally:
        page.remove_listener("request", record)
    assert not posted
    assert "bad" in (form.locator("#new-pass-2").get_attribute("class") or "")
    _assert_same_hash(original)

    # Valid change updates the real shadow hash and current row in place.
    form.locator("#new-pass-2").fill(support.NEXT_PASSWORD)
    with page.expect_response(
        lambda response: (
            response.request.method == "POST"
            and urlsplit(response.url).path == "/settings/password"
        )
    ) as pending:
        form.locator("[data-field-save]").click()
    assert pending.value.status == 200
    page.wait_for_function(
        """() => !document.documentElement.dataset.ezuiBusy &&
          !document.querySelector('form[data-submitting="1"]')"""
    )
    expect(page.locator("#password-form")).to_be_visible()
    expect(form.locator('input[name="current"]')).to_be_visible()
    expect(form.locator("#new-pass")).to_have_value("")
    expect(form.locator("#new-pass")).to_be_hidden()
    expect(form.locator("[data-password-edit-card]")).to_be_hidden()
    assert page.evaluate("() => window.__ezuiPasswordMarker") == "keep"
    _assert_changed_hash(original)

    support.logout(page)
    support.login(page, cfg, support.PASSWORD, expect_success=False)
    expect(page.locator("main .err")).to_contain_text("login failed")
    support.accept_http_error(ezui)
    support.login(page, cfg, support.NEXT_PASSWORD)
