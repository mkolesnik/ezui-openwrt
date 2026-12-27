"""Ad blocking page status, globals, and feeds."""

from __future__ import annotations

import json
import shlex
import uuid
from pathlib import Path

import pytest
from playwright.sync_api import expect
from pytest_bdd import scenario
from tests.browser.steps.adblock_steps import _wait_adblock_settled, open_adblock_page
from tests.browser.support import lab_router
from tests.browser.support.navigation import goto
from tests.browser.support.waits import wait_for_action
from tests.timeouts import E2E_SERVICE_TIMEOUT_MS

FEATURE = Path(__file__).resolve().parent / "features" / "adblock_status.feature"


@scenario(
    str(FEATURE),
    "Adblock status card reports and global toggles save immediately",
)
@pytest.mark.browser
@pytest.mark.smoke
@pytest.mark.requires_adblock
def test_adblock_status_and_global_order() -> None:
    pass


@pytest.mark.browser
@pytest.mark.smoke
@pytest.mark.requires_adblock
def test_advanced_views_persist_in_cookie(ezui):
    open_adblock_page(ezui)
    feeds_form = ezui.page.locator("form[action='/adblock/feeds']")
    global_form = ezui.page.locator("form[action='/adblock/global/action']")
    feeds_toggle = feeds_form.locator("#show-advanced")
    global_toggle = global_form.locator("input[data-mode]")
    if feeds_toggle.is_checked():
        feeds_toggle.uncheck()
    if global_toggle.is_checked():
        global_toggle.uncheck()
    feeds_toggle.check()
    expect(feeds_toggle).to_be_checked()
    expect(global_toggle).not_to_be_checked()

    ezui.page.reload()
    expect(feeds_toggle).to_be_checked()
    expect(feeds_form.locator("[data-feed-catalog]")).to_be_visible()
    expect(global_toggle).not_to_be_checked()
    expect(global_form.locator(".ai-key")).to_be_hidden()

    global_toggle.check()
    expect(global_toggle).to_be_checked()
    ezui.page.reload()
    expect(feeds_toggle).to_be_checked()
    expect(global_toggle).to_be_checked()
    ai_card = global_form.locator("[data-ai-key-card]")
    if global_form.locator("#ai-descriptions").is_checked():
        expect(ai_card).to_be_visible()
    else:
        expect(ai_card).to_be_hidden()


@scenario(str(FEATURE), "Feed groups come from the installed package")
@pytest.mark.browser
@pytest.mark.smoke
@pytest.mark.requires_adblock
def test_adblock_feed_groups() -> None:
    pass


@scenario(str(FEATURE), "Block list selection persists after immediate changes")
@pytest.mark.browser
@pytest.mark.smoke
@pytest.mark.requires_adblock
def test_adblock_feed_selection() -> None:
    pass


@scenario(str(FEATURE), "Pausing adblock locks actions until settled")
@pytest.mark.browser
@pytest.mark.smoke
@pytest.mark.requires_adblock
def test_adblock_pause_locks_controls() -> None:
    pass


@scenario(str(FEATURE), "Ad blocking enable toggle locks and persists")
@pytest.mark.browser
@pytest.mark.smoke
@pytest.mark.requires_adblock
def test_adblock_enable_toggle() -> None:
    pass


@scenario(str(FEATURE), "Restarting ad blocking locks actions until settled")
@pytest.mark.browser
@pytest.mark.smoke
@pytest.mark.requires_adblock
def test_adblock_restart_locks_controls() -> None:
    pass


@scenario(str(FEATURE), "Adblock allow and block lists persist")
@pytest.mark.browser
@pytest.mark.smoke
@pytest.mark.requires_adblock
def test_adblock_name_lists() -> None:
    pass


@pytest.mark.browser
@pytest.mark.requires_adblock
def test_adblock_page_does_not_poll_dashboard(ezui, sweep_lab_resources) -> None:
    requests = []
    ezui.page.on(
        "request",
        lambda request: requests.append(request.url) if "/dashboard.json" in request.url else None,
    )
    open_adblock_page(ezui)
    ezui.page.wait_for_timeout(2500)
    assert requests == []


@pytest.mark.browser
def test_dashboard_still_polls_live_status(ezui) -> None:
    requests = []
    ezui.page.on(
        "request",
        lambda request: requests.append(request.url) if "/dashboard.json" in request.url else None,
    )
    goto(ezui.page, ezui.config, "/")
    ezui.page.wait_for_timeout(2500)
    assert requests


@pytest.mark.browser
@pytest.mark.requires_adblock
def test_pause_failure_reports_recovery_distinction_and_restores_control(ezui) -> None:
    open_adblock_page(ezui)
    _wait_adblock_settled(ezui)
    button = ezui.page.locator("[data-adblock-pause-btn]")
    was_paused = button.get_attribute("data-adblock-paused")
    cases = (
        (
            {"saved": True, "recovery_incomplete": True},
            "could not be fully applied",
            True,
            True,
        ),
        (
            {"saved": True, "recovery_uncertain": True},
            "may have been saved",
            True,
            True,
        ),
        (
            {"saved": False, "error": "Action failed: adblock pause."},
            "could not be paused" if was_paused != "1" else "could not be resumed",
            False,
            False,
        ),
    )
    for body, expected, no_restart, check_metadata in cases:
        payload = json.dumps({"ok": False, "error": "internal detail", **body})

        def make_fail(value):
            def fail(route):
                route.fulfill(status=503, content_type="application/json", body=value)

            return fail

        fail = make_fail(payload)
        ezui.page.route("**/adblock/pause", fail)
        try:
            button.click()
            toast = ezui.page.locator(".toast")
            expect(toast).to_contain_text(expected)
            if no_restart:
                assert "Restart" not in toast.inner_text()
            assert button.get_attribute("data-adblock-paused") == was_paused
            expect(button).to_be_enabled()
            rows = list(ezui.console.metadata)
            if check_metadata:
                assert rows == [{"kind": "http_resource", "status": 503, "path": "other"}]
            assert len(ezui.console.errors) == len(rows)
            ezui.console._errors.clear()
            ezui.console._metadata.clear()
        finally:
            ezui.page.unroute("**/adblock/pause", fail)


def _remote_text(path: str) -> str | None:
    result = lab_router.ssh_run(f"cat {shlex.quote(path)}", check=False)
    return result.stdout if result.returncode == 0 else None


def _snapshot_ezui_files(ezui, names: list[str], *, restart: bool = False):
    backup = f"/tmp/ezui-browser-ai-{uuid.uuid4().hex}"
    quoted = " ".join(shlex.quote(name) for name in names)
    lab_router.ssh_run(
        f"umask 077; mkdir {shlex.quote(backup)}; "
        f"for f in {quoted}; do "
        f"if [ -e /etc/ezui/$f ]; then cp -p /etc/ezui/$f {shlex.quote(backup)}/$f; "
        f"else : > {shlex.quote(backup)}/$f.absent; fi; done"
    )

    def restore() -> None:
        try:
            ezui.page.goto("about:blank")
        except Exception:
            pass
        commands = ["/etc/init.d/ezui stop"] if restart else []
        for name in names:
            source = shlex.quote(f"{backup}/{name}")
            target = shlex.quote(f"/etc/ezui/{name}")
            commands.append(
                f"if [ -e {source} ]; then cp -p {source} {target}; else rm -f {target}; fi"
            )
        commands.append(f"rm -rf {shlex.quote(backup)}")
        if restart:
            commands.append("/etc/init.d/ezui start && sleep 2")
        lab_router.ssh_run("; ".join(commands))

    ezui.cleanup.append(restore)
    return restore


@pytest.mark.browser
@pytest.mark.requires_adblock
def test_adblock_ai_key_settings_validation_and_refresh_error(ezui):
    key_path = "/etc/ezui/pollinations.key"
    original_key_raw = _remote_text(key_path)
    saved_key = original_key_raw.strip() if original_key_raw else None
    if not saved_key:
        pytest.skip("E2E Pollinations API key is required for live key validation")
    _snapshot_ezui_files(ezui, ["config.yaml", "pollinations.key"], restart=True)

    open_adblock_page(ezui)
    form = ezui.page.locator("form[action='/adblock/global/action']")
    advanced = form.locator("input[data-mode]")
    if advanced.is_checked():
        advanced.uncheck()
    ai_card = form.locator("[data-ai-key-card]")
    expect(ai_card).to_be_hidden()
    advanced.check()
    ai_field = form.locator('[data-edit-field="ai"]')
    ai_box = form.locator('input[name="ai_descriptions"][type="checkbox"]')
    key_input = form.locator("#pollinations-key")
    key_readout = form.locator(".ai-key .readout")
    initial_ai = ai_box.is_checked()
    expected_preview = f"{saved_key[:4]}…" if len(saved_key) > 4 else "…"
    expect(ai_field.locator("[data-field-edit]")).to_be_visible()
    expect(ai_field.locator("[data-field-save]")).to_be_hidden()
    expect(ai_box).to_be_disabled()
    expect(key_input).to_be_hidden()
    if initial_ai:
        expect(ai_card).to_be_visible()
        expect(key_readout).to_be_visible()
        expect(key_readout).to_have_text(expected_preview)
    else:
        expect(ai_card).to_be_hidden()
    expect(form.locator("[data-k='advanced']")).to_have_css("border-top-style", "none")
    assert form.locator("[data-k='advanced']").evaluate(
        "el => getComputedStyle(el).backgroundColor"
    ) in {"rgba(0, 0, 0, 0)", "transparent"}

    ai_field.locator("[data-field-edit]").click()
    expect(ai_field.locator("[data-field-save]")).to_be_visible()
    expect(ai_field.locator("[data-field-cancel]")).to_be_visible()
    expect(ai_box).to_be_enabled()
    if ai_box.is_checked():
        ai_box.uncheck()
        expect(ai_card).to_be_hidden()
    ai_box.check()
    expect(ai_card).to_be_visible()
    expect(ai_card).to_have_css("border-top-style", "solid")
    assert "fold" in (ai_card.evaluate("el => el.parentElement?.className || ''"))
    assert "max-height" in ai_card.evaluate(
        "el => getComputedStyle(el.parentElement).transitionProperty"
    )
    expect(key_input).to_be_visible()
    expect(key_input).to_be_enabled()
    expect(key_readout).to_be_hidden()
    metrics = ai_card.evaluate(
        """el => {
          const label = el.querySelector(".ai-key");
          const input = el.querySelector("#pollinations-key");
          const l = label.getBoundingClientRect();
          const i = input.getBoundingClientRect();
          return {labelWidth: l.width, inputWidth: i.width,
            labelRight: l.right, inputRight: i.right};
        }"""
    )
    assert metrics["inputWidth"] > metrics["labelWidth"] / 2
    assert abs(metrics["inputRight"] - metrics["labelRight"]) <= 2

    toggle_help = form.locator('button[data-note="ai-descriptions-note"]')
    key_help = form.locator('button[data-note="ai-key-note"]')
    expect(toggle_help).to_be_visible()
    expect(key_help).to_be_visible()
    toggle_help.click()
    toggle_note = ezui.page.locator("#ai-descriptions-note")
    expect(toggle_note).to_be_visible()
    expect(toggle_note).to_contain_text("internet connection")
    expect(toggle_note).to_contain_text("Existing names, descriptions, and tags are kept.")
    expect(toggle_note).not_to_contain_text("deletes the saved key")
    key_help.click()
    key_note = ezui.page.locator("#ai-key-note")
    expect(key_note).to_be_visible()
    assert key_note.evaluate("el => !!el.closest('[data-ai-key-card]')")
    link = key_note.locator("a")
    expect(link).to_have_text("Pollinations API key")
    expect(link).to_have_attribute("href", "https://enter.pollinations.ai/keys")
    expect(link).to_have_attribute("target", "_blank")
    expect(link).to_have_attribute("rel", "noopener")
    expect(key_note).to_contain_text("The key is stored only on this router.")

    expect(key_input).to_have_attribute("type", "text")
    expect(key_readout).to_be_visible()
    assert key_input.input_value() == ""
    assert key_input.get_attribute("placeholder") == "************"
    assert saved_key not in ezui.page.content()

    # Cancel restores the saved AI state and closes the field editor.
    ai_field.locator("[data-field-cancel]").click()
    expect(ai_field.locator("[data-field-edit]")).to_be_visible()
    expect(ai_box).to_be_disabled()
    assert ai_box.is_checked() == initial_ai
    expect(key_input).to_be_hidden()
    if initial_ai:
        expect(ai_card).to_be_visible()
        expect(key_readout).to_be_visible()
    else:
        expect(ai_card).to_be_hidden()

    ai_field.locator("[data-field-edit]").click()
    if not ai_box.is_checked():
        ai_box.check()
    expect(ai_card).to_be_visible()
    key_input.fill("****")
    with ezui.page.expect_response(
        lambda response: (
            response.request.method == "POST" and response.url.endswith("/adblock/global/action")
        )
    ) as rejected:
        ai_field.locator("[data-field-save]").click()
    assert rejected.value.status == 400
    expect(ezui.page.locator(".toast")).to_contain_text("Enter a valid API key")
    assert _remote_text(key_path) == original_key_raw
    assert "editing" in (ai_field.get_attribute("class") or "")
    assert key_input.input_value() == "****"
    ezui.console._errors.clear()
    ezui.console._metadata.clear()
    _wait_adblock_settled(ezui)

    # Saving AI descriptions off must delete the stored key.
    ai_box = form.locator('input[name="ai_descriptions"][type="checkbox"]')
    if ai_box.is_checked():
        ai_box.uncheck()
    expect(ai_card).to_be_hidden()
    wait_for_action(
        ezui.page, ai_field.locator("[data-field-save]").click, "/adblock/global/action"
    )
    _wait_adblock_settled(ezui)
    assert _remote_text(key_path) is None
    open_adblock_page(ezui)
    _wait_adblock_settled(ezui)
    form = ezui.page.locator("form[action='/adblock/global/action']")
    form.locator("input[data-mode]").check()
    expect(form.locator('input[name="ai_descriptions"][type="checkbox"]')).not_to_be_checked()
    expect(form.locator("[data-ai-key-card]")).to_be_hidden()
    expect(form.locator(".ai-key .readout")).to_have_text("<not set>")
    assert form.locator('[data-edit-field="ai"] [data-field-edit]').is_visible()

    feeds_form = ezui.page.locator("form[action='/adblock/feeds']")
    feeds_advanced = feeds_form.locator("#show-advanced")
    if feeds_advanced.is_checked():
        feeds_advanced.uncheck()
    refresh = feeds_form.locator("[data-feed-refresh]")
    expect(refresh).to_be_hidden()
    feeds_advanced.check()
    expect(refresh).to_be_visible()
    expect(refresh.locator("svg")).to_have_count(1)
    tool_order = feeds_form.locator(".card-tools > *").evaluate_all(
        """els => els.map(el => el.matches("[data-feed-refresh]")
          ? "refresh"
          : el.querySelector("#show-advanced")
            ? "advanced"
            : "other")"""
    )
    assert tool_order.index("refresh") < tool_order.index("advanced")
    with ezui.page.expect_response(
        lambda response: (
            response.request.method == "POST" and response.url.endswith("/adblock/feeds/refresh")
        )
    ) as refused:
        refresh.click()
    assert refused.value.status == 400
    expect(ezui.page.locator(".toast")).to_contain_text(
        "Turn on AI to describe block lists and add an API key first."
    )
    ezui.console._errors.clear()
    ezui.console._metadata.clear()

    # Turning AI on without a key must fail without saving anything.
    ai_field = form.locator('[data-edit-field="ai"]')
    ai_field.locator("[data-field-edit]").click()
    ai_box = form.locator('input[name="ai_descriptions"][type="checkbox"]')
    ai_box.check()
    key_input = form.locator("#pollinations-key")
    expect(form.locator("[data-ai-key-card]")).to_be_visible()
    expect(key_input).to_be_visible()
    expect(key_input).to_be_enabled()
    assert key_input.input_value() == ""
    with ezui.page.expect_response(
        lambda response: (
            response.request.method == "POST" and response.url.endswith("/adblock/global/action")
        )
    ) as required:
        ai_field.locator("[data-field-save]").click()
    assert required.value.status == 400
    expect(ezui.page.locator(".toast")).to_contain_text("AI API key is required")
    assert _remote_text(key_path) is None
    assert "editing" in (ai_field.get_attribute("class") or "")
    ezui.console._errors.clear()
    ezui.console._metadata.clear()
    _wait_adblock_settled(ezui)

    # A key rejected by the provider must toast an error and save nothing.
    key_input.fill("sk_browser_temp_key")
    with ezui.page.expect_response(
        lambda response: (
            response.request.method == "POST" and response.url.endswith("/adblock/global/action")
        )
    ) as denied:
        ai_field.locator("[data-field-save]").click()
    assert denied.value.status == 400
    expect(ezui.page.locator(".toast")).to_contain_text("The AI API key was rejected.")
    assert _remote_text(key_path) is None
    assert "editing" in (ai_field.get_attribute("class") or "")
    ezui.console._errors.clear()
    ezui.console._metadata.clear()
    _wait_adblock_settled(ezui)

    # Entering a valid key and turning AI on saves both.
    key_input.fill(saved_key)
    wait_for_action(
        ezui.page, ai_field.locator("[data-field-save]").click, "/adblock/global/action"
    )
    _wait_adblock_settled(ezui)
    assert (_remote_text(key_path) or "").strip() == saved_key
    open_adblock_page(ezui)
    _wait_adblock_settled(ezui)
    form = ezui.page.locator("form[action='/adblock/global/action']")
    form.locator("input[data-mode]").check()
    expect(form.locator('input[name="ai_descriptions"][type="checkbox"]')).to_be_checked()
    expect(form.locator('input[name="ai_descriptions"][type="checkbox"]')).to_be_disabled()
    expect(form.locator("[data-ai-key-card]")).to_be_visible()
    expect(form.locator(".ai-key .readout")).to_have_text(expected_preview)
    assert saved_key not in ezui.page.content()


@pytest.mark.browser
@pytest.mark.smoke
@pytest.mark.requires_adblock
def test_adblock_ai_edit_control_cancel_and_invalid_key(ezui):
    open_adblock_page(ezui)
    _wait_adblock_settled(ezui)
    form = ezui.page.locator("form[action='/adblock/global/action']")
    advanced = form.locator("input[data-mode]")
    if not advanced.is_checked():
        advanced.check()
    field = form.locator('[data-edit-field="ai"]')
    ai_box = field.locator('input[name="ai_descriptions"]')
    key_card = form.locator("[data-ai-key-card]")
    key_input = form.locator("#pollinations-key")
    initial = ai_box.is_checked()
    expect(field.locator("[data-field-edit]")).to_be_visible()
    expect(field.locator("[data-field-save]")).to_be_hidden()
    expect(ai_box).to_be_disabled()
    expect(key_input).to_be_hidden()
    if initial:
        expect(key_card).to_be_visible()
    else:
        expect(key_card).to_be_hidden()

    field.locator("[data-field-edit]").click()
    expect(field.locator("[data-field-save]")).to_be_visible()
    expect(field.locator("[data-field-cancel]")).to_be_visible()
    expect(ai_box).to_be_enabled()
    if initial:
        ai_box.uncheck()
        expect(key_card).to_be_hidden()
    ai_box.check()
    expect(key_card).to_be_visible()
    expect(key_input).to_be_visible()
    expect(key_input).to_be_enabled()
    expect(form.locator(".ai-key .readout")).to_be_hidden()
    key_input.fill("****")
    with ezui.page.expect_response(
        lambda response: (
            response.request.method == "POST" and response.url.endswith("/adblock/global/action")
        )
    ) as rejected:
        field.locator("[data-field-save]").click()
    assert rejected.value.status == 400
    expect(ezui.page.locator(".toast")).to_contain_text("Enter a valid API key")
    assert "editing" in (field.get_attribute("class") or "")
    assert key_input.input_value() == "****"
    ezui.console._errors.clear()
    ezui.console._metadata.clear()
    _wait_adblock_settled(ezui)

    field.locator("[data-field-cancel]").click()
    expect(field.locator("[data-field-edit]")).to_be_visible()
    expect(field.locator("[data-field-save]")).to_be_hidden()
    expect(ai_box).to_be_disabled()
    assert ai_box.is_checked() == initial
    expect(key_input).to_be_hidden()
    if initial:
        expect(key_card).to_be_visible()
        expect(form.locator(".ai-key .readout")).to_be_visible()
    else:
        expect(key_card).to_be_hidden()


@pytest.mark.browser
@pytest.mark.requires_adblock
@pytest.mark.slow
def test_adblock_refresh_descriptions_rebuilds_feed_metadata(ezui):
    if not (_remote_text("/etc/ezui/pollinations.key") or "").strip():
        pytest.skip("E2E Pollinations API key is required for live refresh")
    _snapshot_ezui_files(
        ezui, ["config.yaml", "pollinations.key", "feed_catalog.json"], restart=True
    )
    open_adblock_page(ezui)
    assert ezui.page.locator("[data-adblock-enabled]").is_checked()

    form = ezui.page.locator("form[action='/adblock/global/action']")
    form.locator("input[data-mode]").check()
    ai_box = form.locator('input[name="ai_descriptions"][type="checkbox"]')
    if not ai_box.is_checked():
        ai_field = form.locator('[data-edit-field="ai"]')
        ai_field.locator("[data-field-edit]").click()
        ai_box.check()
        wait_for_action(
            ezui.page, ai_field.locator("[data-field-save]").click, "/adblock/global/action"
        )
        _wait_adblock_settled(ezui)
        open_adblock_page(ezui)

    feeds_form = ezui.page.locator("form[action='/adblock/feeds']")
    feeds_advanced = feeds_form.locator("#show-advanced")
    if not feeds_advanced.is_checked():
        feeds_advanced.check()
    refresh = feeds_form.locator("[data-feed-refresh]")
    expect(refresh).to_be_visible()
    expect(refresh).to_be_enabled(timeout=E2E_SERVICE_TIMEOUT_MS)

    with ezui.page.expect_response(
        lambda response: (
            response.request.method == "POST" and response.url.endswith("/adblock/feeds/refresh")
        ),
        timeout=E2E_SERVICE_TIMEOUT_MS,
    ) as started:
        refresh.click()
    assert started.value.status == 200
    ezui.page.wait_for_selector("[data-feed-init]", timeout=E2E_SERVICE_TIMEOUT_MS)
    progress = ezui.page.locator("[data-feed-init] [role='progressbar']")
    expect(progress).to_be_visible()
    assert int(progress.get_attribute("aria-valuenow") or "100") < 100
    assert ezui.page.locator(".feed-help").evaluate_all(
        "els => els.some((el) => {"
        " const text = el.textContent.trim().toLowerCase();"
        ' return text && !text.includes("fetching the description");'
        " })"
    )
