"""Tailscale card enable/waiting/firewall/dashboard/disable flow on the lab."""

from __future__ import annotations

import json

import pytest
from tests.browser.support import lab_router
from tests.browser.support.navigation import goto
from tests.browser.support.waits import wait_for_post_save


def _cleanup_tailscale() -> None:
    residue = lab_router.ssh_run(
        "uci -q get network.tailscale >/dev/null 2>&1 || "
        "uci -q get tailscale.settings.enabled >/dev/null 2>&1 || "
        "uci -q show firewall 2>/dev/null | grep -q tailscale || "
        "/etc/init.d/tailscale running >/dev/null 2>&1",
        check=False,
    )
    if residue.returncode != 0:
        return
    sections = lab_router.uci_sections("firewall")
    delete = []
    for section, body in sections.items():
        kind = body.get(".type")
        if kind == "zone" and body.get("name") == "tailscale":
            delete.append(section)
        elif kind == "forwarding" and (
            body.get("src") == "tailscale" or body.get("dest") == "tailscale"
        ):
            delete.append(section)
    commands = [
        "/etc/init.d/tailscale stop >/dev/null 2>&1 || true",
        "/etc/init.d/tailscale disable >/dev/null 2>&1 || true",
        *[f"uci -q delete firewall.{section}" for section in delete],
        "uci -q delete network.tailscale",
        "uci -q delete tailscale.settings.enabled",
        "uci commit network",
        "uci commit firewall",
        "uci commit tailscale",
        "/etc/init.d/network reload",
        "/etc/init.d/firewall reload",
        "rm -f /etc/tailscale/tailscaled.state",
        "rm -rf /etc/tailscale/dns-cache",
    ]
    lab_router.ssh_run("\n".join(commands))


@pytest.fixture
def tailscale_lab(ezui, sweep_lab_resources):
    del ezui
    _cleanup_tailscale()
    try:
        yield
    finally:
        _cleanup_tailscale()


@pytest.mark.browser
def test_tailscale_enable_waiting_firewall_dashboard_and_disable(ezui, tailscale_lab) -> None:
    del tailscale_lab
    page = ezui.page
    goto(page, ezui.config, "/network")

    card = page.locator("form#tailscale")
    assert card.count() == 1
    assert card.locator(".card-head h2").inner_text().startswith("Tailscale (VPN)")
    assert card.locator("[data-ts-status-section]").is_hidden()
    assert card.locator("[data-ts-status]").is_hidden()
    assert card.locator("[data-ts-control]").first.is_hidden()
    assert card.locator('[data-go="/firewall#tailscale"]').count() == 0
    assert card.locator("[data-tailscale-restart]").count() == 0
    assert card.locator("[data-net-edit]").is_visible()
    assert card.locator("[data-net-save]").is_hidden()

    goto(page, ezui.config, "/")
    assert page.locator(".ifaces .iface", has_text="Tailscale").count() == 0

    goto(page, ezui.config, "/network")
    card = page.locator("form#tailscale")
    card.locator("[data-net-edit]").click()
    assert "editing" in (card.get_attribute("class") or "")
    assert card.locator("[data-net-save]").is_visible()
    enable = card.locator('input[name="enabled"]')
    assert not enable.is_checked()
    enable.check()
    assert card.locator("[data-ts-control]").first.is_visible()
    assert card.locator('input[name="internet"]').is_checked()
    wait_for_post_save(page, card.locator("[data-net-save]"))

    card = page.locator("form#tailscale")
    assert card.locator("[data-ts-status-section]").is_visible()
    assert card.locator("[data-ts-status]").inner_text() == "Waiting for sign-in"
    assert card.locator('[data-go="/firewall#tailscale"]').count() == 1
    assert card.locator("[data-tailscale-restart]").count() == 1
    assert card.locator("[data-ts-waiting]").is_visible()
    href = card.locator("[data-ts-signin]").get_attribute("href") or ""
    assert href.startswith("https://login.tailscale.com/")
    assert card.locator("[data-ts-devices-block]").is_hidden()
    assert card.locator("[data-ts-warnings]").is_hidden()
    assert card.locator("[data-ts-admin-link]").is_hidden()
    assert card.locator("[data-ts-plug] .ts-plug-on .plug-icon.on").is_hidden()
    assert card.locator("[data-ts-plug] .ts-plug-off .plug-icon.off").is_visible()

    connected_pending = {
        "enabled": True,
        "internet": True,
        "state": "connected",
        "auth_url": "",
        "name": "OpenWrt",
        "dns_name": "openwrt.tail.ts.net",
        "ip": "100.64.0.1",
        "devices": [],
        "admin_url": "https://console.tailscale.com/admin/machines/100.64.0.1",
        "warnings": [
            {"kind": "exit_node"},
            {"kind": "subnet", "route": "10.99.0.0/24"},
            {"kind": "key_expired"},
            {"kind": "key_expiring", "days": 3},
            {"kind": "machine_approval"},
        ],
    }
    page.route(
        "**/network/tailscale/status.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(connected_pending),
        ),
    )
    goto(page, ezui.config, "/network")
    card = page.locator("form#tailscale")
    card.locator("[data-ts-warnings]").wait_for(state="visible")
    warnings = card.locator("[data-ts-warning]")
    assert warnings.count() == 5
    expected_text = [
        "Exit node",
        "10.99.0.0/24",
        "expired",
        "3 days",
        "admin approval",
    ]
    for index, text in enumerate(expected_text):
        assert text in warnings.nth(index).inner_text()
        assert warnings.nth(index).locator("svg").count() == 1
    admin_link = card.locator("[data-ts-admin-link]")
    assert admin_link.is_visible()
    assert admin_link.locator("a").inner_text() == "Open Tailscale admin console"
    assert (
        admin_link.locator("a").get_attribute("href")
        == "https://console.tailscale.com/admin/machines/100.64.0.1"
    )
    assert card.locator("[data-ts-plug] .ts-plug-on .plug-icon.on").is_visible()
    assert card.locator("[data-ts-plug] .ts-plug-off .plug-icon.off").is_hidden()
    page.unroute("**/network/tailscale/status.json")

    goto(page, ezui.config, "/firewall")
    fw_card = page.locator("form#tailscale")
    assert fw_card.count() == 1
    assert fw_card.locator(".card-head h2").inner_text() == "Tailscale (VPN)"
    zone_ids = page.locator("form.card[id]").evaluate_all("forms => forms.map(f => f.id)")
    assert zone_ids.index("tailscale") == zone_ids.index("wan") + 1
    assert fw_card.locator(".reach .toggle-label").all_inner_texts()[:2] == [
        "WAN (Internet)",
        "LAN (Your network)",
    ]
    assert (
        "Tailscale (VPN)"
        in page.locator("#global-rules select[data-f='src'] option").all_inner_texts()
    )

    goto(page, ezui.config, "/")
    ts_iface = page.locator(".ifaces .iface", has_text="Tailscale")
    assert ts_iface.count() == 1
    assert "tailscale0" in ts_iface.inner_text()
    assert "Automatic (Tailscale)" not in ts_iface.inner_text()
    address = ts_iface.locator("dt", has_text="IP address").first.locator(
        "xpath=following-sibling::dd[1]"
    )
    assert address.inner_text() == "Automatic"
    restart = ts_iface.locator("[data-tailscale-restart]")
    assert restart.count() == 1
    with page.expect_response(
        lambda response: (
            response.request.method == "POST"
            and response.url.endswith("/network/tailscale/restart")
        )
    ) as pending_restart:
        restart.click()
    assert pending_restart.value.status < 400
    page.wait_for_function(
        "() => { const b = document.querySelector('.ifaces .iface [data-tailscale-restart]');"
        " return b && !b.disabled; }"
    )

    goto(page, ezui.config, "/network")
    card = page.locator("form#tailscale")
    card.locator("[data-net-edit]").click()
    card.locator('input[name="internet"]').uncheck()
    wait_for_post_save(page, card.locator("[data-net-save]"))
    goto(page, ezui.config, "/firewall")
    fw_card = page.locator("form#tailscale")
    fw_card.locator("[data-net-edit]").click()
    wan_reach = fw_card.locator('.reach input[name="reach"][value="wan"]')
    assert not wan_reach.is_checked()
    fw_card.locator("[data-net-cancel]").click()

    goto(page, ezui.config, "/network")
    card = page.locator("form#tailscale")
    card.locator("[data-net-edit]").click()
    card.locator('input[name="enabled"]').uncheck()
    assert card.locator("[data-ts-control]").first.is_hidden()
    wait_for_post_save(page, card.locator("[data-net-save]"))

    card = page.locator("form#tailscale")
    assert card.locator("[data-ts-status-section]").is_hidden()
    assert card.locator("[data-ts-status]").is_hidden()
    assert card.locator("[data-ts-control]").first.is_hidden()
    assert card.locator("[data-tailscale-restart]").count() == 0
    goto(page, ezui.config, "/firewall")
    assert page.locator("form#tailscale").count() == 1
    goto(page, ezui.config, "/")
    assert page.locator(".ifaces .iface", has_text="Tailscale").count() == 0
