"""Login, logout, and session persistence against a real-login E2E VM."""

from __future__ import annotations

from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect
from tests.browser.auth import support
from tests.browser.support.navigation import goto


@pytest.mark.browser
def test_login_logout_and_session_persistence(ezui) -> None:
    page = ezui.page
    cfg = ezui.config
    support.set_password(page, cfg)

    support.logout(page)
    assert "/login" in page.url

    goto(page, cfg, "/settings")
    assert "/login" in page.url

    support.login(page, cfg, "Wrong-Pass-9!", expect_success=False)
    support.accept_http_error(ezui)
    form = page.locator("form.login-form")
    warning = page.locator(".login-warning")
    expect(warning).to_be_visible()
    expect(warning.locator("svg")).to_be_visible()
    form_box = form.bounding_box()
    warning_box = warning.bounding_box()
    assert form_box and warning_box
    assert warning_box["y"] >= form_box["y"] + form_box["height"] - 1
    assert float(warning.evaluate("el => parseFloat(getComputedStyle(el).rowGap)")) > 0
    content_right = form.evaluate(
        """el => {
          const r = el.getBoundingClientRect();
          const cs = getComputedStyle(el);
          return r.right - parseFloat(cs.borderRightWidth) - parseFloat(cs.paddingRight);
        }"""
    )
    submit = form.locator('button[type="submit"]')
    submit_box = submit.bounding_box()
    assert submit_box
    assert abs((submit_box["x"] + submit_box["width"]) - content_right) <= 2

    def assert_eye_inside_password() -> None:
        password = form.locator('input[name="password"]')
        eye = form.locator("button.icon.eye")
        pbox = password.bounding_box()
        ebox = eye.bounding_box()
        assert pbox and ebox
        assert ebox["x"] >= pbox["x"]
        assert ebox["y"] >= pbox["y"]
        assert ebox["x"] + ebox["width"] <= pbox["x"] + pbox["width"] + 1
        assert ebox["y"] + ebox["height"] <= pbox["y"] + pbox["height"] + 1
        assert pbox["x"] + pbox["width"] - (ebox["x"] + ebox["width"]) <= 8

    assert_eye_inside_password()
    width_before = form.locator('input[name="password"]').bounding_box()["width"]

    form.locator('input[name="username"]').fill("")
    form.locator('input[name="password"]').fill("")
    with page.expect_navigation(wait_until="load"):
        submit.click()
    support.accept_http_error(ezui)
    warning = page.locator(".login-warning")
    expect(warning).to_contain_text("String should have at least 1 character")
    assert page.locator(".login-warning").count() == 1
    assert page.locator(".login-warning svg").is_visible()
    form = page.locator("form.login-form")
    width_after = form.locator('input[name="password"]').bounding_box()["width"]
    assert abs(width_after - width_before) <= 1
    assert (
        form.locator('button[type="submit"]').bounding_box()["x"]
        > form.bounding_box()["x"] + form.bounding_box()["width"] / 2
    )
    assert_eye_inside_password()
    goto(page, cfg, "/")
    assert "/login" in page.url

    support.login(page, cfg, support.PASSWORD)
    assert page.locator("nav.nav-desktop").count() == 1
    goto(page, cfg, "/settings")
    assert "/login" not in page.url
    assert page.locator("#password-form").count() == 1

    page.reload(wait_until="load")
    assert page.locator("nav.nav-desktop").count() == 1


@pytest.mark.browser
def test_all_pages_and_protected_endpoints_require_login(ezui) -> None:
    page = ezui.page
    cfg = ezui.config
    support.set_password(page, cfg)
    support.logout(page)
    page.context.clear_cookies()

    for path in ("/", "/network", "/firewall", "/adblock", "/parental", "/settings"):
        page.goto(f"{cfg.base_url}{path}", wait_until="load")
        assert urlsplit(page.url).path == "/login", (path, page.url)
        assert page.locator("nav.nav-desktop").count() == 0

    for path in (
        "/dashboard.json",
        "/dashboard/update.json",
        "/settings/clock.json",
        "/settings/services/status.json",
        "/adblock/status.json",
        "/adblock/feeds/progress.json",
        "/network/tailscale/status.json",
    ):
        response = page.request.get(f"{cfg.base_url}{path}", max_redirects=0)
        assert response.status == 303, (path, response.status)
        assert response.headers.get("location", "").endswith("/login"), path

    for path, form in (
        ("/network/lan/action", {"csrf": "pre-login"}),
        ("/network/add", {"csrf": "pre-login"}),
        ("/firewall/rules/action", {"csrf": "pre-login"}),
        ("/adblock/enabled", {"csrf": "pre-login"}),
        ("/adblock/pause", {"csrf": "pre-login"}),
        ("/parental", {"csrf": "pre-login"}),
        ("/parental/mode", {"csrf": "pre-login"}),
        ("/settings/general/action", {"csrf": "pre-login"}),
        ("/settings/password", {"csrf": "pre-login"}),
        ("/settings/reboot", {"csrf": "pre-login"}),
    ):
        response = page.request.post(f"{cfg.base_url}{path}", form=form, max_redirects=0)
        assert response.status == 303, (path, response.status)
        assert response.headers.get("location", "").endswith("/login"), path

    # Deliberate open LAN surfaces from DESIGN.md, plus auth/health/static.
    health = page.request.get(f"{cfg.base_url}/healthz")
    assert health.status == 200
    login = page.request.get(f"{cfg.base_url}/login")
    assert login.status == 200
    setup = page.request.get(f"{cfg.base_url}/setup")
    assert setup.status == 404
    assert support.page_has_quick_controls(page, cfg)
    api = page.request.get(f"{cfg.base_url}/api/parental/status")
    assert api.status == 200
    payload = api.json()
    assert "block_all" in payload and isinstance(payload["children"], list)
