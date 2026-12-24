"""Network card presentation and WAN/LAN field behavior."""

from __future__ import annotations

import shlex
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect
from pytest_bdd import scenario
from tests.browser.support import dummy_client, lab_router, network_env
from tests.browser.support.navigation import goto
from tests.browser.support.waits import wait_for_post_save
from tests.lab_env import DUMMY_CLIENT_HOSTNAME, DUMMY_CLIENT_MAC, DUMMY_CLIENT_NAME, EDIT_TEST
from tests.timeouts import BROWSER_TIMEOUT_S, E2E_NETWORK_TIMEOUT_MS, E2E_SERVICE_TIMEOUT_MS

FEATURE = Path(__file__).resolve().parent / "features" / "network_cards.feature"


@scenario(str(FEATURE), "Network cards follow the common field order and port ownership")
@pytest.mark.browser
@pytest.mark.smoke
def test_network_card_order_and_port_ownership() -> None:
    pass


@scenario(str(FEATURE), "WAN mode uses exact labels and field behavior")
@pytest.mark.browser
@pytest.mark.smoke
def test_wan_mode_labels() -> None:
    pass


@scenario(str(FEATURE), "LAN lease time offers the OpenWrt options")
@pytest.mark.browser
@pytest.mark.smoke
def test_lan_lease_options() -> None:
    pass


@scenario(str(FEATURE), "LAN lease time and fixed address save through the card")
@pytest.mark.browser
@pytest.mark.smoke
def test_lan_lease_and_fixed_address_save() -> None:
    pass


@scenario(str(FEATURE), "Cancel restores the LAN card after an edit")
@pytest.mark.browser
@pytest.mark.smoke
def test_lan_cancel_restores() -> None:
    pass


@scenario(str(FEATURE), "Cancel keeps presentation preferences")
@pytest.mark.browser
@pytest.mark.smoke
def test_network_cancel_keeps_preferences() -> None:
    pass


@scenario(str(FEATURE), "WAN port choice is submitted without changing it")
@pytest.mark.browser
@pytest.mark.smoke
def test_wan_port_submitted_unchanged() -> None:
    pass


@scenario(str(FEATURE), "WAN address mode saves as static and returns to DHCP")
@pytest.mark.browser
@pytest.mark.smoke
def test_wan_address_mode_save() -> None:
    pass


@pytest.mark.browser
def test_new_network_default_follows_lan(ezui, sweep_lab_resources) -> None:
    import ipaddress

    lan = lab_router.uci_section("network", "lan") or {}
    raw = str(lan.get("ipaddr") or "")
    if "/" in raw and not lan.get("netmask"):
        subnet = ipaddress.IPv4Network(raw, strict=False)
    else:
        subnet = ipaddress.IPv4Network(f"{raw}/{lan.get('netmask')}", strict=False)
    if not 16 <= subnet.prefixlen <= 24:
        pytest.skip("lab LAN prefix is outside the supported new-network range")
    expected = str(subnet.network_address + subnet.num_addresses + 1)
    goto(ezui.page, ezui.config, "/network")
    network_env.add_network(ezui.page)
    form = network_env.blank_form(ezui.page)
    expect(form.locator('input[name="ipaddr"]')).to_have_value(expected)
    assert form.locator("select[data-k='end']").input_value() == str(subnet.prefixlen)
    network_env.open_advanced(form)
    assert form.locator("[data-dhcp-toggle]").is_checked()
    expect(form.locator("[data-dhcp-fields]")).to_be_visible()
    ipv6 = form.locator('[data-dhcp-fields] input[name="ipv6"]')
    assert ipv6.count() == 1 and not ipv6.is_checked()
    assert network_env.ipv6_is_last(form)
    vlan = form.locator("[data-vlan]")
    assert not vlan.is_checked()
    expect(form.locator("[data-vlan-on]")).to_be_hidden()
    vlan.check()
    vlan_card = form.locator("[data-vlan-on]")
    expect(vlan_card).to_be_visible()
    assert vlan_card.evaluate("el => getComputedStyle(el).borderTopStyle") == "solid"
    assert "fold" in vlan_card.evaluate("el => el.parentElement?.className || ''")
    assert "max-height" in vlan_card.evaluate(
        "el => getComputedStyle(el.parentElement).transitionProperty"
    )
    vid = form.locator("[data-vlan-id]")
    assert not vid.is_disabled()
    measure = vid.evaluate(
        """el => {
          const cs = getComputedStyle(el);
          const ctx = document.createElement("canvas").getContext("2d");
          ctx.font = cs.font || `${cs.fontSize} ${cs.fontFamily}`;
          const box = el.getBoundingClientRect();
          const content = box.width - parseFloat(cs.paddingLeft)
            - parseFloat(cs.paddingRight) - parseFloat(cs.borderLeftWidth)
            - parseFloat(cs.borderRightWidth);
          return {content, placeholder: ctx.measureText(el.placeholder).width};
        }"""
    )
    assert measure["content"] >= measure["placeholder"]
    dhcp = form.locator("[data-dhcp-toggle]")
    dhcp.uncheck()
    expect(form.locator("[data-dhcp-fields]")).to_be_hidden()
    expect(ipv6).to_be_hidden()
    assert not form.locator("[data-k='lease']").is_disabled()
    assert not form.locator("[data-k='ds3']").is_disabled()
    assert not ipv6.is_disabled()
    dhcp.check()
    expect(form.locator("[data-dhcp-fields]")).to_be_visible()
    expect(ipv6).to_be_visible()
    form.locator("[data-net-cancel]").click()
    expect(form).to_have_count(0)


@pytest.mark.browser
@pytest.mark.slow
def test_cancel_returns_pinned_seen_device(ezui, sweep_lab_resources) -> None:
    goto(ezui.page, ezui.config, "/network")
    network_env.create_network(ezui.page, EDIT_TEST, tag_ports=True)
    ezui.cleanup.append(
        lambda: dummy_client.delete_dummy_client(DUMMY_CLIENT_NAME, DUMMY_CLIENT_MAC)
    )
    dummy_client.wait_for_bridge(f"br_{EDIT_TEST.name}")
    dummy_client.create_dummy_client(
        DUMMY_CLIENT_NAME,
        DUMMY_CLIENT_MAC,
        DUMMY_CLIENT_HOSTNAME,
        f"br_{EDIT_TEST.name}",
    )
    dummy_client.wait_for_lease(DUMMY_CLIENT_MAC)
    dummy_client.refresh_seen()
    goto(ezui.page, ezui.config, "/network")
    card = ezui.page.locator(f"form.card#{EDIT_TEST.name}")
    row = card.locator("table[data-seen] tr[data-ago]", has_text=DUMMY_CLIENT_HOSTNAME)
    row.first.wait_for(state="attached", timeout=E2E_NETWORK_TIMEOUT_MS)
    assert row.count() == 1, "dummy client did not appear in the custom network device list"

    card.locator("[data-net-edit]").click()
    row.locator("[data-fill-pin]").click()
    expect(row).to_be_hidden()
    card.locator("[data-net-cancel]").click()
    expect(
        card.locator("table[data-seen] tr[data-ago]", has_text=DUMMY_CLIENT_HOSTNAME)
    ).to_be_visible()
    assert not [
        body
        for body in lab_router.uci_sections("dhcp").values()
        if body.get(".type") == "host" and body.get("mac") == DUMMY_CLIENT_MAC
    ]


PIN_MAC = "00:22:33:44:55:66"
PIN_CLIENT = "ezui-pin"
PIN_HOST = "ezui-pin"


def _pin_service_stop() -> None:
    pid = lab_router.ssh_run(
        "cat /tmp/ezui-pin-service.pid 2>/dev/null || true", check=False
    ).stdout.strip()
    if pid.isdigit():
        lab_router.ssh_run(f"kill {pid}", check=False)
    lab_router.ssh_run("rm -f /tmp/ezui-pin-service.pid /tmp/ezui-pin-service.log", check=False)


def _pin_service_cleanup_host(mac: str) -> None:
    for section, body in lab_router.uci_sections("dhcp").items():
        if body.get(".type") == "host" and str(body.get("mac") or "").lower() == mac:
            lab_router.ssh_run(
                f"uci -q delete dhcp.{section}; uci commit dhcp; /etc/init.d/dnsmasq reload"
            )


@pytest.mark.browser
@pytest.mark.slow
def test_pin_services_adds_editable_drafts(ezui, sweep_lab_resources) -> None:
    ezui.cleanup.append(_pin_service_stop)
    ezui.cleanup.append(lambda: dummy_client.delete_dummy_client(PIN_CLIENT, PIN_MAC))
    ezui.cleanup.append(lambda: _pin_service_cleanup_host(PIN_MAC))
    dummy_client.create_dummy_client(PIN_CLIENT, PIN_MAC, PIN_HOST, "br-lan")
    dummy_client.wait_for_lease(PIN_MAC)
    service = (
        "import os, http.server, socketserver\n"
        "open('/tmp/ezui-pin-service.pid','w').write(str(os.getpid()))\n"
        "socketserver.TCPServer.allow_reuse_address = True\n"
        "srv = socketserver.TCPServer(('0.0.0.0', 80), http.server.SimpleHTTPRequestHandler)\n"
        "srv.serve_forever()\n"
    )
    command = (
        "setsid /sbin/ip netns exec "
        + PIN_CLIENT
        + " python3 -c "
        + shlex.quote(service)
        + " </dev/null >/tmp/ezui-pin-service.log 2>&1 &"
    )
    lab_router.ssh_run(command)
    dummy_client.refresh_seen()
    goto(ezui.page, ezui.config, "/network")
    card = ezui.page.locator("form.card#lan")
    row = card.locator(f"table[data-seen] tr[data-ago][data-mac='{PIN_MAC}']")
    row.first.wait_for(state="visible", timeout=E2E_NETWORK_TIMEOUT_MS)
    assert row.count() == 1 and row.first.is_visible(), "dummy service client not seen on LAN"
    lease_ip = (row.first.get_attribute("data-ip") or "").strip()
    assert lease_ip

    pin = card.locator("[data-pin-services]")
    assert pin.count() == 1
    assert not pin.is_visible()
    card.locator("[data-net-edit]").click()
    assert pin.is_visible()

    def scan() -> list[dict]:
        with ezui.page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and urlsplit(response.url).path == "/network/hosts/pin-services"
            ),
            timeout=E2E_SERVICE_TIMEOUT_MS,
        ) as response:
            pin.click()
        assert response.value.ok
        payload = response.value.json()
        assert payload.get("ok") is True
        return payload.get("candidates") or []

    held = []

    def hold_scan(route) -> None:
        held.append(route)

    ezui.page.route("**/network/hosts/pin-services", hold_scan)
    try:
        with ezui.page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and urlsplit(response.url).path == "/network/hosts/pin-services"
            ),
            timeout=E2E_SERVICE_TIMEOUT_MS,
        ) as response:
            pin.click()
            expect(pin).to_be_disabled()
            expect(pin.locator(".btn-label")).to_have_text("Pin services")
            expect(ezui.page.locator(".toast")).to_have_text("Scanning services...")
            deadline = time.monotonic() + BROWSER_TIMEOUT_S
            while not held and time.monotonic() < deadline:
                ezui.page.wait_for_timeout(50)
            assert held, "scan request did not start"
            held.pop(0).continue_()
        payload = response.value.json()
        assert payload.get("ok") is True
        first = payload.get("candidates") or []
    finally:
        ezui.page.unroute("**/network/hosts/pin-services", hold_scan)
    expect(pin).to_be_enabled()
    expect(pin.locator(".btn-label")).to_have_text("Pin services")
    candidate = next((item for item in first if item.get("mac") == PIN_MAC), None)
    assert candidate and candidate["ip"] == lease_ip
    assert "80" in [str(port) for port in candidate.get("ports") or []]
    draft_row = card.locator(f"table[data-fixed] tr[data-set][data-mac='{PIN_MAC}']")
    expect(draft_row).to_have_count(1)
    assert draft_row.get_attribute("data-name") == PIN_HOST
    assert not [
        body
        for body in lab_router.uci_sections("dhcp").values()
        if body.get(".type") == "host" and body.get("mac") == PIN_MAC
    ]

    card.locator("[data-net-cancel]").click()
    expect(draft_row).to_have_count(0)
    card.locator("[data-net-edit]").click()
    second = scan()
    assert any(item.get("mac") == PIN_MAC for item in second)
    expect(draft_row).to_have_count(1)
    wait_for_post_save(ezui.page, card.locator("[data-net-save]"))

    hosts = [
        body
        for body in lab_router.uci_sections("dhcp").values()
        if body.get(".type") == "host" and body.get("mac") == PIN_MAC
    ]
    assert len(hosts) == 1
    assert hosts[0].get("ip") == lease_ip
    assert hosts[0].get("name") == PIN_HOST
    assert hosts[0].get("dns") == "1"
    network_env.remove_fixed_host(ezui.page, "lan", PIN_HOST)
    assert not [
        body
        for body in lab_router.uci_sections("dhcp").values()
        if body.get(".type") == "host" and body.get("mac") == PIN_MAC
    ]
