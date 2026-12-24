"""Settings cards and restart confirm."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest
from playwright.sync_api import expect
from pytest_bdd import scenario
from tests.browser.steps import settings_steps
from tests.browser.support.navigation import goto
from tests.timeouts import BROWSER_TIMEOUT_MS, E2E_SERVICE_TIMEOUT_MS

FEATURE = Path(__file__).resolve().parent / "features" / "settings_cards.feature"


@scenario(
    str(FEATURE), "Settings cards follow the product order and General enforces hostname and SSH UX"
)
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_card_order_and_general_ux() -> None:
    pass


@scenario(str(FEATURE), "Settings Advanced open states persist independently")
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_advanced_cookie_persistence() -> None:
    pass


@scenario(str(FEATURE), "Trusted local DNS domains toggle saves dnsmasq and adblock entries")
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_trusted_rebind_domains() -> None:
    pass


@scenario(
    str(FEATURE), "SSH password login switch confirms disabling and saves both Dropbear options"
)
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_ssh_password_toggle() -> None:
    pass


@scenario(str(FEATURE), "General hostname and key save together")
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_general_save_together() -> None:
    pass


@scenario(str(FEATURE), "Hostname save with Advanced closed preserves SSH settings")
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_hostname_save_preserves_ssh() -> None:
    pass


@scenario(str(FEATURE), "General settings cancel restores the edit-start values")
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_general_cancel() -> None:
    pass


@scenario(str(FEATURE), "Password card uses live rules and cancel resets")
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_password_card() -> None:
    pass


@scenario(str(FEATURE), "Week start persists after save")
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_week_start_persists() -> None:
    pass


@scenario(str(FEATURE), "Restart requires deliberate confirmation")
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_restart_confirm() -> None:
    pass


@pytest.mark.browser
@pytest.mark.smoke
@pytest.mark.slow
def test_real_service_restart_then_settings_save(ezui) -> None:
    goto(ezui.page, ezui.config, "/settings")
    settings_steps._open_operations_advanced(ezui)
    button = ezui.page.locator("#restart-services")
    button.click()
    expect(button.locator(".btn-label")).to_have_text("Confirm")
    ezui.console.begin_service_restart(ezui.config.base_url)
    button.click()
    expect(ezui.page.locator(".toast")).to_have_text(
        "OpenWrt services restarted successfully.", timeout=E2E_SERVICE_TIMEOUT_MS
    )
    ezui.console.end_service_restart()

    settings_steps.flip_week_start_and_save(ezui)
    settings_steps.week_start_matches_flipped(ezui)
    settings_steps.restore_week_start(ezui)
    settings_steps.week_start_matches_original(ezui)


@pytest.mark.browser
@pytest.mark.smoke
def test_reboot_waits_for_new_ready_boot_and_shows_one_toast(ezui) -> None:
    """A reboot response is acceptance, not proof that the old router returned."""
    goto(ezui.page, ezui.config, "/settings")
    health_calls = 0

    def health(route):
        nonlocal health_calls
        health_calls += 1
        if health_calls == 3:
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {"ok": True, "ready": False, "service": "ezui", "boot": "old-boot"}
                ),
            )
            return
        boot = "old-boot" if health_calls < 4 else "new-boot"
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True, "ready": True, "service": "ezui", "boot": boot}),
        )

    def reboot(route):
        route.fulfill(
            status=202,
            content_type="application/json",
            body=json.dumps(
                {
                    "ok": True,
                    "pending": True,
                    "boot": "old-boot",
                    "message": "Router restart accepted; waiting for the new boot.",
                    "redirect": "/settings",
                }
            ),
        )

    ezui.page.route("**/healthz", health)
    ezui.page.route("**/settings/reboot", reboot)
    try:
        button = ezui.page.locator("#reboot")
        button.click()
        expect(button.locator(".btn-label")).to_have_text("Confirm")
        button.click()
        expect(button.locator(".btn-label")).to_have_text(
            "Router restart accepted. Waiting for the new boot..."
        )
        expect(ezui.page.get_by_text("Router restarted successfully.", exact=True)).to_have_count(0)
        expect(ezui.page.locator(".toast")).to_have_text(
            "Router restarted successfully.", timeout=BROWSER_TIMEOUT_MS
        )
        expect(ezui.page.locator(".toast")).to_have_count(1)
        ezui.page.reload()
        expect(ezui.page.get_by_text("Router restarted successfully.", exact=True)).to_have_count(0)
    finally:
        ezui.page.unroute("**/healthz", health)
        ezui.page.unroute("**/settings/reboot", reboot)


@pytest.mark.browser
@pytest.mark.smoke
def test_reboot_rejected_response_restores_restart_control(ezui) -> None:
    goto(ezui.page, ezui.config, "/settings")

    def health(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True, "ready": True, "service": "ezui", "boot": "old-boot"}),
        )

    def reboot(route):
        route.fulfill(
            status=202,
            content_type="application/json",
            body=json.dumps({"ok": True, "pending": True, "boot": "other-boot"}),
        )

    ezui.page.route("**/healthz", health)
    ezui.page.route("**/settings/reboot", reboot)
    try:
        button = ezui.page.locator("#reboot")
        button.click()
        button.click()
        expect(ezui.page.locator(".toast")).to_have_text(
            "Could not verify the intended router. Check the router and retry."
        )
        expect(button).to_be_enabled()
        expect(button.locator(".btn-label")).to_have_text("Restart")
    finally:
        ezui.page.unroute("**/healthz", health)
        ezui.page.unroute("**/settings/reboot", reboot)


@pytest.mark.browser
@pytest.mark.smoke
def test_service_restart_uses_distinct_control_and_waits_for_stack(ezui) -> None:
    goto(ezui.page, ezui.config, "/settings")
    settings_steps._open_operations_advanced(ezui)
    service_button = ezui.page.locator("#restart-services")
    expect(service_button.locator(".btn-label")).to_have_text("Restart services")
    expect(ezui.page.locator("#reboot")).to_be_enabled()
    health_calls = 0
    status_calls = 0
    operation = "a" * 32
    services = ["network", "firewall", "dnsmasq", "dropbear", "uhttpd", "ezui"]

    def health(route):
        nonlocal health_calls
        health_calls += 1
        if health_calls == 3:
            route.fulfill(status=503, body="down")
            return
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True, "ready": True, "service": "ezui", "boot": "old-boot"}),
        )

    def status(route):
        nonlocal status_calls
        status_calls += 1
        query = route.request.url.split("?", 1)[1] if "?" in route.request.url else ""
        requested = dict(item.split("=", 1) for item in query.split("&") if "=" in item).get(
            "operation", operation
        )
        if status_calls == 1:
            value = {
                "ok": True,
                "id": "",
                "state": "idle",
                "boot": "",
                "services": [],
                "completed": [],
                "current": "",
                "readiness": {},
                "evidence": {},
                "error": "",
            }
        else:
            value = {
                "ok": True,
                "id": requested,
                "state": "complete",
                "boot": "old-boot",
                "services": services,
                "completed": services,
                "current": "",
                "readiness": {
                    "network": True,
                    "firewall": True,
                    "dnsmasq": True,
                    "ssh": True,
                    "uhttpd": True,
                    "ezui": True,
                },
                "evidence": {"ezui_pid_changed": True},
                "error": "",
            }
        route.fulfill(status=200, content_type="application/json", body=json.dumps(value))

    def restart(route):
        posted = route.request.post_data or ""
        fields = dict(item.split("=", 1) for item in posted.split("&") if "=" in item)
        route.fulfill(
            status=202,
            content_type="application/json",
            body=json.dumps(
                {
                    "ok": True,
                    "pending": True,
                    "operation": fields.get("operation", operation),
                    "boot": "old-boot",
                    "capability": fields.get("capability", "capability"),
                }
            ),
        )

    ezui.page.route("**/healthz", health)
    ezui.page.route("**/settings/services/status.json**", status)
    ezui.page.route("**/settings/services/restart", restart)
    try:
        service_button.click()
        expect(service_button.locator(".btn-label")).to_have_text("Confirm")
        service_button.click()
        expect(service_button.locator(".btn-label")).to_have_text(
            "Service restart accepted. Waiting for services to recover..."
        )
        expect(
            ezui.page.get_by_text("OpenWrt services restarted successfully.", exact=True)
        ).to_have_count(0)
        expect(ezui.page.locator(".toast")).to_have_text(
            "OpenWrt services restarted successfully.", timeout=BROWSER_TIMEOUT_MS
        )
        expect(ezui.page.locator(".toast")).to_have_count(1)
        expect(ezui.page.locator("#reboot")).to_be_enabled()
    finally:
        ezui.page.unroute("**/healthz", health)
        ezui.page.unroute("**/settings/services/status.json**", status)
        ezui.page.unroute("**/settings/services/restart", restart)
    expected = {"kind": "http_resource", "status": 503, "path": "other"}
    assert ezui.console.metadata == [expected]
    ezui.console._errors.clear()
    ezui.console._metadata.clear()


@scenario(str(FEATURE), "Sync then cancel restores time settings")
@pytest.mark.browser
@pytest.mark.smoke
def test_sync_cancel_restores_time_settings() -> None:
    pass


@scenario(str(FEATURE), "Settings cards edit independently")
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_cards_edit_independently() -> None:
    pass


@scenario(str(FEATURE), "SSH key temporary access and enable switches save with General")
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_ssh_key_timer_and_switch() -> None:
    pass


@scenario(str(FEATURE), "SSH key enable and timer controls work from view mode")
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_ssh_key_view_actions() -> None:
    pass


@scenario(str(FEATURE), "SSH key last-key guard warns and Cancel restores draft switches")
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_ssh_key_last_key_guard() -> None:
    pass


@scenario(str(FEATURE), "Quoted special draft SSH keys are excluded from login guard")
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_ssh_key_special_draft() -> None:
    pass


@scenario(str(FEATURE), "General settings SSH key add and remove")
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_ssh_key_round_trip() -> None:
    pass


@scenario(str(FEATURE), "Password change shows a mask after reload")
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_password_change() -> None:
    pass


@scenario(str(FEATURE), "Hostname saves and reloads")
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_hostname_save() -> None:
    pass


@scenario(str(FEATURE), "Timezone saves and reloads")
@pytest.mark.browser
@pytest.mark.smoke
def test_settings_timezone_save() -> None:
    pass


def _multipart_value(body: str, name: str) -> str | None:
    match = re.search(rf'name="{re.escape(name)}"\r\n\r\n([^\r\n]*)', body)
    return match.group(1) if match else None


def _capture_time_save(ezui) -> dict:
    captured: dict = {}

    def handler(route):
        if route.request.method != "POST":
            route.continue_()
            return
        captured["body"] = route.request.post_data or ""
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True, "redirect": "/settings"}),
        )

    ezui.page.route("**/settings/time", handler)
    return captured


@pytest.mark.browser
def test_time_save_without_sync_leaves_the_clock_alone(ezui) -> None:
    settings_steps.open_settings_page(ezui)
    form = ezui.page.locator("#time-settings")
    form.locator("[data-set-edit]").click()
    week = form.locator("#week-start")
    week.select_option("sun" if week.input_value() == "mon" else "mon")
    captured = _capture_time_save(ezui)
    try:
        with ezui.page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and response.url.split("?")[0].endswith("/settings/time")
            )
        ):
            form.locator("[data-set-save]").click()
    finally:
        ezui.page.unroute("**/settings/time")

    assert not _multipart_value(captured["body"], "client_ms")


@pytest.mark.browser
def test_sync_then_save_sends_current_clock(ezui) -> None:
    settings_steps.open_settings_page(ezui)
    form = ezui.page.locator("#time-settings")
    form.locator("[data-set-edit]").click()
    form.locator("#sync-time").click()
    captured = _capture_time_save(ezui)
    try:
        with ezui.page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and response.url.split("?")[0].endswith("/settings/time")
            )
        ):
            form.locator("[data-set-save]").click()
    finally:
        ezui.page.unroute("**/settings/time")

    value = _multipart_value(captured["body"], "client_ms")
    assert value and value.isdigit()
    assert abs(int(value) - int(time.time() * 1000)) < 60_000


@pytest.mark.browser
def test_cancel_discards_sync_intent(ezui) -> None:
    settings_steps.open_settings_page(ezui)
    form = ezui.page.locator("#time-settings")
    form.locator("[data-set-edit]").click()
    form.locator("#sync-time").click()
    form.locator("[data-set-cancel]").click()
    form.locator("[data-set-edit]").click()
    captured = _capture_time_save(ezui)
    try:
        with ezui.page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and response.url.split("?")[0].endswith("/settings/time")
            )
        ):
            form.locator("[data-set-save]").click()
    finally:
        ezui.page.unroute("**/settings/time")

    assert not _multipart_value(captured["body"], "client_ms")


@pytest.mark.browser
@pytest.mark.smoke
def test_settings_clock_uses_embedded_server_time_without_clock_sample(ezui):
    ezui.page.add_init_script(
        """
        const RealDate = Date;
        const fake = new RealDate("2000-01-01T00:00:00Z");
        class FakeDate extends RealDate {
          constructor(...args) {
            if (args.length === 0) super(fake.getTime());
            else super(...args);
          }
          static now() { return fake.getTime(); }
        }
        window.Date = FakeDate;
        """
    )
    ezui.page.route(
        "**/settings/clock.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body="{}",
        ),
    )
    try:
        goto(ezui.page, ezui.config, "/settings")
        clock = ezui.page.locator("#clock-now")
        expect(clock).not_to_have_text("")
        server_now = int(ezui.page.locator("html").get_attribute("data-server-now"))
        assert abs(server_now - int(time.time() * 1000)) < 60_000
        zone = ezui.page.locator("#timezone").input_value() or "UTC"
        expected = ezui.page.evaluate(
            """([ms, timeZone]) => {
              const fmt = new Intl.DateTimeFormat("en-US", {
                timeZone,
                weekday: "short",
                month: "short",
                day: "2-digit",
                hour: "2-digit",
                minute: "2-digit",
                second: "2-digit",
                hour12: false,
              });
              const parts = fmt.formatToParts(new Date(ms));
              const map = Object.fromEntries(parts.map((part) => [part.type, part.value]));
              return (
                `${map.weekday} ${map.month} ${map.day} ` +
                `${map.hour}:${map.minute}:${map.second}`
              );
            }""",
            [server_now, zone],
        )
        assert clock.inner_text().strip()[:-3] == expected[:-3]
    finally:
        ezui.page.unroute("**/settings/clock.json")
