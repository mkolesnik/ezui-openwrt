"""Network card presentation and WAN/LAN field behavior."""

from __future__ import annotations

import json
import re
import shlex
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect
from pytest_bdd import scenario
from tests.browser.support import dummy_client, lab_router, network_env
from tests.browser.support.navigation import goto
from tests.browser.support.waits import wait_for_action
from tests.lab_env import (
    DUMMY_CLIENT_HOSTNAME,
    DUMMY_CLIENT_MAC,
    DUMMY_CLIENT_NAME,
    EDIT_TEST,
    CustomNetwork,
)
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


@scenario(str(FEATURE), "Cancel restores the LAN field after an edit and animates cards back")
@pytest.mark.browser
@pytest.mark.smoke
def test_lan_cancel_restores() -> None:
    pass


@scenario(str(FEATURE), "Opening another network field cancels the open field edit")
@pytest.mark.browser
@pytest.mark.smoke
def test_network_fields_edit_one_at_a_time() -> None:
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
    table = form.locator("table[data-fixed]")
    draft = table.locator("tr[data-draft]")
    expect(draft).to_be_visible()
    ip = draft.locator("select[data-f='ip'] option").first.get_attribute("value")
    assert ip
    draft.locator("[data-f=name]").fill("draftpin")
    draft.locator("[data-f=mac]").fill("02:00:00:00:7b:01")
    draft.locator("select[data-f='ip']").select_option(ip)
    draft.locator(".icon-ok").click()
    row = table.locator("tr[data-set]", has_text="draftpin")
    expect(row).to_have_count(1)
    row.locator("[data-row-del]").click()
    expect(row).to_have_count(0)
    expect(ezui.page.locator(".toast")).to_have_count(0)
    form.locator("[data-draft-cancel]").click()
    expect(form).to_have_count(0)


@pytest.mark.browser
@pytest.mark.slow
def test_seen_pin_is_immediate(ezui, sweep_lab_resources) -> None:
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

    wait_for_action(ezui.page, row.locator("[data-fill-pin]").click, "/network/hosts")
    expect(row).to_be_hidden()
    fixed = card.locator(f"table[data-fixed] tr[data-set][data-mac='{DUMMY_CLIENT_MAC.lower()}']")
    expect(fixed).to_have_count(1)
    hosts = [
        body
        for body in lab_router.uci_sections("dhcp").values()
        if body.get(".type") == "host" and body.get("mac") == DUMMY_CLIENT_MAC
    ]
    assert len(hosts) == 1
    fixed.locator("[data-row-edit]").click()
    expect(fixed.locator("[data-row-save]")).to_be_visible()
    fixed.locator("[data-row-cancel]").click()
    expect(fixed.locator("[data-row-edit]")).to_be_visible()
    unpin = fixed.locator("[data-row-del]")
    expect(unpin).to_have_attribute("aria-label", "Unpin IP")
    expect(unpin.locator("svg use")).to_have_attribute("href", re.compile(r"#pin-off$"))
    unpin.click()
    expect(ezui.page.locator(".toast")).to_contain_text("Click Unpin IP again to unpin")
    assert "armed" in (unpin.get_attribute("class") or "")
    wait_for_action(ezui.page, unpin.click, "/network/hosts/unpin")
    expect(
        card.locator(f"table[data-fixed] tr[data-set][data-mac='{DUMMY_CLIENT_MAC.lower()}']")
    ).to_have_count(0)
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
def test_custom_network_without_vlan_field_edits(ezui, sweep_lab_resources) -> None:
    spec = CustomNetwork("zzvlanoff", "10.77.55.1", 24)
    updated = CustomNetwork(spec.name, "10.77.56.1", 24)
    goto(ezui.page, ezui.config, "/network")
    network_env.create_network(ezui.page, spec)
    ezui.cleanup.append(lambda: network_env.delete_network(ezui.page, spec.name))
    card = ezui.page.locator(f"form.card#{spec.name}")
    expect(card.locator("[data-vlan]")).not_to_be_checked()
    network_env.set_address(ezui.page, spec.name, updated)
    card = ezui.page.locator(f"form.card#{spec.name}")
    assert card.locator('input[name="ipaddr"]').input_value() == updated.address
    assert (lab_router.uci_section("network", spec.name) or {}).get("ipaddr") == updated.address

    network_env.open_advanced(card)
    field = network_env.edit_field(card, "vlan")
    assert not card.locator("[data-vlan]").is_checked()
    pattern = f"**/network/{spec.name}/action"

    def reject_save(route):
        if route.request.method != "POST":
            route.continue_()
            return
        route.fulfill(
            status=400,
            content_type="application/json",
            body=json.dumps({"ok": False, "error": "test failure"}),
        )

    ezui.page.route(pattern, reject_save)
    try:
        with ezui.page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and urlsplit(response.url).path == f"/network/{spec.name}/action"
            )
        ) as response:
            field.locator("[data-field-save]").click()
        assert response.value.status == 400
        expect(ezui.page.locator(".toast")).to_contain_text("test failure")
        expect(field.locator("[data-field-save]")).to_be_enabled()
    finally:
        ezui.page.unroute(pattern, reject_save)
    assert len(ezui.console.errors) == len(ezui.console.metadata) == 1
    assert ezui.console.metadata == [{"kind": "http_resource", "status": 400, "path": "other"}]
    ezui.console._errors.clear()
    ezui.console._metadata.clear()
    assert "editing" in (field.get_attribute("class") or "")
    card.locator("[data-vlan]").check()
    expect(card.locator("[data-vlan-id]")).to_be_enabled()
    expect(card.locator("[data-vlan-tagged] input[value='eth0']")).to_be_enabled()
    network_env.cancel_field(field)


@pytest.mark.browser
def test_network_field_edit_cancels_before_other_card_actions(ezui, sweep_lab_resources) -> None:
    spec = CustomNetwork("zzfieldact", "10.77.57.1", 24)
    goto(ezui.page, ezui.config, "/network")
    network_env.create_network(ezui.page, spec)
    ezui.cleanup.append(lambda: network_env.delete_network(ezui.page, spec.name))
    card = ezui.page.locator(f"form.card#{spec.name}")
    stored_pool = lab_router.uci_section_by_option("dhcp", "interface", spec.name)[1]

    network_env.open_advanced(card)
    field = network_env.edit_field(card, "dhcp")
    original_range = field.locator("[data-k='range-view']").inner_text()
    field.locator("select[data-k='ds4']").select_option("120")
    expect(field.locator("[data-k='range-view']")).not_to_have_text(original_range)

    internet = card.locator('input[name="internet"]')
    assert not internet.is_checked()
    wait_for_action(ezui.page, internet.check, f"/network/{spec.name}/action")
    expect(internet).to_be_checked()
    expect(card.locator(".edit-field.editing")).to_have_count(0)
    expect(field.locator("[data-k='range-view']")).to_have_text(original_range)
    forwards = [
        body
        for body in lab_router.uci_sections("firewall").values()
        if body.get(".type") == "forwarding"
        and body.get("src") == spec.name
        and body.get("dest") == "wan"
    ]
    assert len(forwards) == 1

    field = network_env.edit_field(card, "dhcp")
    field.locator("select[data-k='ds4']").select_option("130")
    card.locator("[data-fixed-add-open]").click()
    draft = card.locator("table[data-fixed] tr[data-draft]")
    expect(draft).to_be_visible()
    expect(card.locator(".edit-field.editing")).to_have_count(0)
    expect(field.locator("[data-k='range-view']")).to_have_text(original_range)
    draft.locator("[data-fixed-draft-cancel]").click()
    expect(draft).to_be_hidden()
    assert lab_router.uci_section_by_option("dhcp", "interface", spec.name)[1] == stored_pool


@pytest.mark.browser
@pytest.mark.smoke
def test_lan_connected_port_removal_requires_second_save(ezui) -> None:
    goto(ezui.page, ezui.config, "/network")
    card = ezui.page.locator("form#lan")
    field = network_env.edit_field(card, "ports")
    linked = field.locator('label:has(.port-link.on) input[name="port"]:checked').first
    assert linked.count() == 1, "expected a connected LAN port"
    value = linked.get_attribute("value")

    def bridge_ports():
        return next(
            (
                body.get("ports")
                for body in lab_router.uci_sections("network").values()
                if body.get(".type") == "device"
                and body.get("type") == "bridge"
                and body.get("name") == "br-lan"
            ),
            None,
        )

    before = bridge_ports()
    linked.uncheck()
    field.locator("[data-field-save]").click()
    expect(ezui.page.locator(".toast")).to_contain_text(
        "Click Save again to remove connected ports"
    )
    assert "editing" in (field.get_attribute("class") or "")
    assert bridge_ports() == before
    field.locator("[data-field-cancel]").click()
    expect(field).not_to_have_class(re.compile(r"\bediting\b"))
    assert field.locator(f'input[name="port"][value="{value}"]').is_checked()


@pytest.mark.browser
@pytest.mark.smoke
def test_network_field_edit_transitions_animate(ezui) -> None:
    goto(ezui.page, ezui.config, "/network")
    field = ezui.page.locator("#lan [data-edit-field='network']")
    expect(field).to_be_visible()

    def toggle(button: str) -> dict:
        return field.evaluate(
            """(el, selector) => {
              el.querySelector(selector).click();
              return {
                editing: el.classList.contains("editing"),
                transition: el.classList.contains("edit-transition"),
                animations: el.getAnimations({ subtree: true }).length,
              };
            }""",
            button,
        )

    entered = toggle("[data-field-edit]")
    assert entered["editing"] is True
    assert entered["transition"] is True
    assert entered["animations"] > 0
    expect(field).not_to_have_class(re.compile(r"\bedit-transition\b"))
    exited = toggle("[data-field-cancel]")
    assert exited["editing"] is False
    assert exited["transition"] is True
    assert exited["animations"] > 0
    expect(field).not_to_have_class(re.compile(r"\bedit-transition\b"))

    ezui.page.emulate_media(reduced_motion="reduce")
    try:
        instant = toggle("[data-field-edit]")
        assert instant == {"editing": True, "transition": False, "animations": 0}
        instant = toggle("[data-field-cancel]")
        assert instant == {"editing": False, "transition": False, "animations": 0}
    finally:
        ezui.page.emulate_media(reduced_motion="no-preference")

    lan = ezui.page.locator("form#lan")
    advanced = lan.locator("input[data-mode]").first
    if not advanced.is_checked():
        advanced.click()
    ezui.page.wait_for_function(
        """selector => {
          const panel = document.querySelector(selector);
          const fold = panel?.parentElement;
          return !!panel && (!fold?.classList.contains("fold") || fold.style.maxHeight === "none");
        }""",
        arg="#lan [data-k='advanced']",
    )
    dhcp = lan.locator("[data-edit-field='dhcp']")
    expect(dhcp).to_be_visible()
    dhcp.scroll_into_view_if_needed()
    measured = dhcp.evaluate(
        """async el => {
          const head = el.querySelector(".toggle-head");
          const beforeHeight = el.getBoundingClientRect().height;
          const top = head.getBoundingClientRect().top;
          let min = top;
          let max = top;
          el.querySelector("[data-field-edit]").click();
          const start = performance.now();
          await new Promise((resolve) => {
            const tick = () => {
              const current = head.getBoundingClientRect().top;
              min = Math.min(min, current);
              max = Math.max(max, current);
              if (performance.now() - start < 240) requestAnimationFrame(tick);
              else resolve();
            };
            requestAnimationFrame(tick);
          });
          return {
            shift: max - min,
            heightChanged: Math.abs(el.getBoundingClientRect().height - beforeHeight) > 0.5,
            editing: el.classList.contains("editing"),
          };
        }"""
    )
    assert measured["editing"] is True
    assert measured["heightChanged"] is True
    assert measured["shift"] <= 0.5
    dhcp.locator("[data-field-cancel]").click()


@pytest.mark.browser
@pytest.mark.smoke
def test_fixed_host_rows_crossfade_draft_and_wipe_remove(ezui, sweep_lab_resources) -> None:
    name = "btestrowanim"
    mac = "02:00:00:00:7a:11"
    goto(ezui.page, ezui.config, "/network")
    card = ezui.page.locator("form#lan")
    table = card.locator("table[data-fixed]")
    draft = table.locator("tr[data-draft]")
    if draft.is_hidden():
        card.locator("[data-fixed-add-open]").click()
    used = set(
        table.locator("tr[data-set]").evaluate_all("rows => rows.map(row => row.dataset.ip)")
    )
    options = draft.locator("select[data-f=ip] option").evaluate_all(
        "options => options.map(option => option.value)"
    )
    ip = next(value for value in options if value and value not in used)
    draft.locator("[data-f=name]").fill(name)
    draft.locator("[data-f=mac]").fill(mac)
    draft.locator("[data-f=ip]").select_option(ip)
    with ezui.page.expect_response(
        lambda response: (
            response.request.method == "POST" and urlsplit(response.url).path == "/network/hosts"
        )
    ) as response:
        draft.locator(".icon-ok").click()
    assert response.value.ok
    ezui.page.wait_for_function(
        """name => {
          const row = [...document.querySelectorAll("form#lan table[data-fixed] tr[data-set]")]
            .find(item => item.dataset.name === name);
          const ghost = document.querySelector("table.row-ghost");
          return !!row && !!ghost && !row.classList.contains("row-leaving") &&
            row.getAnimations({ subtree: true }).length > 0;
        }""",
        arg=name,
    )
    row = table.locator(f"tr[data-set][data-name='{name}']")
    added = row.evaluate(
        """row => ({
          animations: row.getAnimations({ subtree: true }).length,
          clip: getComputedStyle(row).clipPath,
          draftHidden: row.parentElement.querySelector("tr[data-draft]").hidden,
          ghostAnimations:
            document.querySelector("table.row-ghost")?.getAnimations({ subtree: true }).length || 0,
        })"""
    )
    assert added["animations"] > 0
    assert added["clip"] == "none"
    assert added["draftHidden"] is True
    assert added["ghostAnimations"] > 0
    ezui.page.wait_for_function(
        """name => {
          const row = [...document.querySelectorAll("form#lan table[data-fixed] tr[data-set]")]
            .find(item => item.dataset.name === name);
          return !!row && row.getAnimations({ subtree: true }).length === 0 &&
            !document.querySelector("table.row-ghost");
        }""",
        arg=name,
    )
    was_last = table.locator("tr[data-set]").count() == 1

    button = row.locator("[data-row-del]")
    button.click()
    assert "armed" in (button.get_attribute("class") or "")
    with ezui.page.expect_response(
        lambda response: (
            response.request.method == "POST"
            and urlsplit(response.url).path == "/network/hosts/unpin"
        )
    ) as response:
        button.click()
    assert response.value.ok
    if was_last:
        ezui.page.wait_for_function(
            """() => {
              const table = document.querySelector("form#lan table[data-fixed]");
              return !!table && table.classList.contains("row-leaving") &&
                table.getAnimations({ subtree: true }).length > 0;
            }"""
        )
        wiping = table.evaluate(
            """table => ({
              leaving: table.classList.contains("row-leaving"),
              animations: table.getAnimations({ subtree: true }).length,
              rowGone: !table.querySelector("tr[data-set]"),
              headerPresent: !!table.querySelector("th"),
            })"""
        )
        assert wiping["leaving"] is True
        assert wiping["animations"] > 0
        assert wiping["rowGone"] is True
        assert wiping["headerPresent"] is True
        row.wait_for(state="detached", timeout=E2E_NETWORK_TIMEOUT_MS)
        expect(table).to_be_hidden()
        expect(card.locator(".table-block p.list-empty")).to_be_visible()
    else:
        ezui.page.wait_for_function(
            """name => {
              const row = [...document.querySelectorAll("form#lan table[data-fixed] tr")]
                .find(item => item.dataset.name === name && item.classList.contains("row-leaving"));
              return !!row && row.getAnimations({ subtree: true }).length > 0;
            }""",
            arg=name,
        )
        leaving = table.locator(f"tr[data-set][data-name='{name}']")
        removed = leaving.evaluate(
            """row => ({
              leaving: row.classList.contains("row-leaving"),
              animations: row.getAnimations({ subtree: true }).length,
              clip: getComputedStyle(row).clipPath,
            })"""
        )
        assert removed["leaving"] is True
        assert removed["animations"] > 0
        assert removed["clip"] != "none"
        row.wait_for(state="detached", timeout=E2E_NETWORK_TIMEOUT_MS)
    expect(table.locator(f"tr[data-set][data-name='{name}']")).to_have_count(0)


@pytest.mark.browser
@pytest.mark.slow
def test_pin_services_pins_directly(ezui, sweep_lab_resources) -> None:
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
    expect(pin).to_be_visible()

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
        assert payload.get("pinned") == 1
        candidates = payload.get("candidates") or []
    finally:
        ezui.page.unroute("**/network/hosts/pin-services", hold_scan)
    expect(pin).to_be_enabled()
    expect(pin.locator(".btn-label")).to_have_text("Pin services")
    candidate = next((item for item in candidates if item.get("mac") == PIN_MAC), None)
    assert candidate and candidate["ip"] == lease_ip
    assert "80" in [str(port) for port in candidate.get("ports") or []]
    fixed_row = card.locator(f"table[data-fixed] tr[data-set][data-mac='{PIN_MAC}']")
    expect(fixed_row).to_have_count(1)
    assert fixed_row.get_attribute("data-name") == PIN_HOST
    hosts = [
        body
        for body in lab_router.uci_sections("dhcp").values()
        if body.get(".type") == "host" and body.get("mac") == PIN_MAC
    ]
    assert len(hosts) == 1
    assert hosts[0].get("ip") == lease_ip
    assert hosts[0].get("name") == PIN_HOST
    assert hosts[0].get("dns") == "1"
    ezui.page.unroute("**/network/hosts/pin-services")
    with ezui.page.expect_response(
        lambda response: (
            response.request.method == "POST"
            and urlsplit(response.url).path == "/network/hosts/pin-services"
        ),
        timeout=E2E_SERVICE_TIMEOUT_MS,
    ) as second:
        pin.click()
    assert second.value.ok
    assert second.value.json().get("pinned") == 0
    network_env.remove_fixed_host(ezui.page, "lan", PIN_HOST)
    assert not [
        body
        for body in lab_router.uci_sections("dhcp").values()
        if body.get(".type") == "host" and body.get("mac") == PIN_MAC
    ]
