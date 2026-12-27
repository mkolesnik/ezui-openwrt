"""Network page step definitions."""

from __future__ import annotations

import ipaddress
import secrets
import shlex
from urllib.parse import urlsplit

from playwright.sync_api import expect
from pytest_bdd import given, then, when
from tests.browser.support import lab_router, network_env
from tests.browser.support.navigation import goto
from tests.browser.support.session import EzuiBrowser
from tests.browser.support.waits import wait_for_action
from tests.timeouts import BROWSER_TIMEOUT_MS

_WAN = "form.card#wan"
_LAN = "form.card#lan"


def _lan_lease() -> str:
    pool = lab_router.uci_section_by_option("dhcp", "interface", "lan")[1]
    return str(pool.get("leasetime") or "")


def _lan_dhcp_field(ezui: EzuiBrowser):
    card = ezui.page.locator(_LAN)
    network_env.open_advanced(card)
    return network_env.edit_field(card, "dhcp")


def _set_lan_lease(ezui: EzuiBrowser, value: str) -> None:
    open_network_page(ezui)
    field = _lan_dhcp_field(ezui)
    field.locator("select[data-k='lease'], select[name='leasetime']").first.select_option(value)
    network_env.save_field(ezui.page, field)


def _restore_lan_lease(ezui: EzuiBrowser) -> None:
    original = getattr(ezui, "_lan_lease_original", None)
    if not original or _lan_lease() == original:
        return
    if not ezui.page.is_closed():
        try:
            _set_lan_lease(ezui, original)
            assert _lan_lease() == original
            return
        except Exception:
            pass
    lab_router.ssh_run(
        f"uci set dhcp.lan.leasetime={shlex.quote(original)}; "
        "uci commit dhcp; /etc/init.d/dnsmasq reload"
    )


def _fixed_hosts_for_ip(ip: str) -> list[tuple[str, dict]]:
    return [
        (section, body)
        for section, body in lab_router.uci_sections("dhcp").items()
        if body.get(".type") == "host" and str(body.get("ip") or "").split("/")[0] == ip
    ]


def _delete_fixed_host(ip: str, hostname: str | None) -> None:
    for section, body in lab_router.uci_sections("dhcp").items():
        if (
            body.get(".type") == "host"
            and str(body.get("ip") or "").split("/")[0] == ip
            and (hostname is None or body.get("name") == hostname)
        ):
            lab_router.ssh_run(
                f"uci -q delete {shlex.quote('dhcp.' + section)}; "
                "uci commit dhcp; /etc/init.d/dnsmasq reload"
            )
            return


@when("I open the network page")
def open_network_page(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/network")


@given("WAN is displayed in DHCP mode")
@when("WAN is displayed in DHCP mode")
def wan_dhcp_mode(ezui: EzuiBrowser) -> None:
    open_network_page(ezui)
    box = ezui.page.locator(_WAN).locator("#wan-proto")
    assert box.is_checked(), "lab WAN is not in DHCP mode"


@then("the WAN static field card should be hidden while DHCP is on")
def wan_static_hidden(ezui: EzuiBrowser) -> None:
    wan = ezui.page.locator(_WAN)
    assert wan.locator("#wan-proto").is_checked()
    network_env.open_advanced(wan)
    expect(wan.locator("[data-wan-static]")).to_be_hidden()


def _ensure_wan_dhcp_edit(wan):
    active = wan.locator(".edit-field.editing")
    if active.count() and not wan.locator('[data-edit-field="wan-dhcp"].editing').count():
        active.first.locator("[data-field-cancel]").click()
    network_env.open_advanced(wan)
    field = wan.locator('[data-edit-field="wan-dhcp"]')
    if "editing" not in (field.get_attribute("class") or ""):
        field.locator("[data-field-edit]").click()
    assert "editing" in (field.get_attribute("class") or "")
    return field


@when("I edit the WAN port field")
def edit_wan_port(ezui: EzuiBrowser) -> None:
    open_network_page(ezui)
    network_env.edit_field(ezui.page.locator(_WAN), "wan-port")


@when("I edit the WAN address settings")
def edit_wan_address(ezui: EzuiBrowser) -> None:
    open_network_page(ezui)
    _ensure_wan_dhcp_edit(ezui.page.locator(_WAN))


@when("I save WAN without changing its port")
def save_wan_port(ezui: EzuiBrowser) -> None:
    wan = ezui.page.locator(_WAN)
    port = wan.locator("input[name='wan-port']:checked").get_attribute("value")
    assert port
    with ezui.page.expect_request(
        lambda request: (
            request.method == "POST" and urlsplit(request.url).path == "/network/wan/action"
        )
    ) as request:
        wait_for_action(
            ezui.page, wan.locator('[data-edit-field="wan-port"] [data-field-save]').click
        )
    body = request.value.post_data or ""
    assert 'name="action"\r\n\r\nport' in body
    assert f'name="value"\r\n\r\n{port}' in body
    ezui._wan_port = port


@then("that WAN port should remain selected")
def wan_port_selected(ezui: EzuiBrowser) -> None:
    port = ezui.page.locator(f"{_WAN} input[name='wan-port']:checked").get_attribute("value")
    assert port == ezui._wan_port


@when("I edit the LAN DHCP settings")
def edit_lan_dhcp(ezui: EzuiBrowser) -> None:
    _lan_dhcp_field(ezui)


@then("the LAN card should show read-only fields with edit controls")
def lan_fields_read_only(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(_LAN)
    network_env.open_advanced(card)
    for kind in ("ports", "network", "dhcp"):
        field = card.locator(f'[data-edit-field="{kind}"]')
        assert field.count() == 1, f"LAN field {kind} missing"
        assert "editing" not in (field.get_attribute("class") or ""), kind
        expect(field.locator("[data-field-edit]")).to_be_visible()
        expect(field.locator("[data-field-save]")).to_be_hidden()
        expect(field.locator("[data-field-cancel]")).to_be_hidden()
    assert card.locator('[data-edit-field="internet"]').count() == 0
    internet = card.locator('.toggle:has(input[name="internet"])')
    assert internet.count() == 1
    assert internet.locator("[data-field-edit]").count() == 0
    assert not internet.locator('input[name="internet"]').is_disabled()
    ports = card.locator('[data-edit-field="ports"]')
    expect(ports.locator(".checks")).to_be_visible()
    expect(ports.locator(".checks input").first).to_be_disabled()
    expect(ports.locator(".port-chip")).to_have_count(0)
    network = card.locator('[data-edit-field="network"]')
    expect(network.locator(".addr > .readout")).to_be_visible()
    expect(network.locator("select").first).to_be_hidden()
    value_box = network.locator(".addr > .readout").bounding_box()
    edit_box = network.locator("[data-field-edit]").bounding_box()
    assert value_box and edit_box
    assert edit_box["x"] >= value_box["x"] + value_box["width"] - 1
    assert (
        abs((edit_box["y"] + edit_box["height"] / 2) - (value_box["y"] + value_box["height"] / 2))
        <= 2
    )
    dhcp = card.locator('[data-edit-field="dhcp"]')
    expect(dhcp.locator("[data-k='range-view']")).to_be_visible()
    expect(dhcp.locator("select").first).to_be_hidden()


@when("I try to edit the LAN network field")
def try_edit_lan_network(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(_LAN)
    card.locator('[data-edit-field="network"] [data-field-edit]').click()


@then("only the LAN network field should be editing")
def only_lan_network_editing(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(_LAN)
    active = card.locator(".edit-field.editing")
    assert active.count() == 1
    assert active.first.get_attribute("data-edit-field") == "network"
    network = card.locator('[data-edit-field="network"]')
    addr_box = network.locator(".edit-body .addr").bounding_box()
    actions_box = network.locator(".field-edit-actions").bounding_box()
    last_select_box = network.locator(".edit-body .addr select").last.bounding_box()
    assert addr_box and actions_box and last_select_box
    assert actions_box["x"] >= addr_box["x"] + addr_box["width"] - 1
    assert actions_box["x"] >= last_select_box["x"] + last_select_box["width"] - 1
    expect(card.locator('[data-edit-field="dhcp"]')).not_to_have_class("editing")
    expect(card.locator('[data-edit-field="dhcp"] [data-dhcp-fields]')).to_be_visible()


@then("no toast should be shown")
def no_toast_shown(ezui: EzuiBrowser) -> None:
    expect(ezui.page.locator(".toast")).to_have_count(0)


@when("I turn off the LAN DHCP switch")
def turn_off_lan_dhcp(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(_LAN)
    field = card.locator('[data-edit-field="dhcp"]')
    box = field.locator("[data-dhcp-toggle]")
    ezui._lan_dhcp_before = box.is_checked()
    if box.is_checked():
        box.uncheck()
    assert box.is_checked() is False
    expect(field.locator("[data-dhcp-fields]")).to_be_hidden()


@when("I open Advanced on the LAN card")
def open_lan_advanced(ezui: EzuiBrowser) -> None:
    lan = ezui.page.locator(_LAN)
    network_env.open_advanced(lan)
    expect(lan.locator("[data-k='advanced']").first).to_be_visible()
    lease = lan.locator("select[data-k='lease'], select[name='leasetime']").first
    lease.wait_for(state="attached", timeout=BROWSER_TIMEOUT_MS)


@when("I set the LAN seen filter to 6")
def set_lan_seen_filter(ezui: EzuiBrowser) -> None:
    lan = ezui.page.locator(_LAN)
    range_input = lan.locator(".seen-range").first
    range_input.wait_for(state="visible")
    range_input.fill("6")
    range_input.dispatch_event("input")


@then("Advanced should stay open on the LAN card")
def lan_advanced_stays_open(ezui: EzuiBrowser) -> None:
    panel = ezui.page.locator(_LAN).locator("[data-k='advanced']").first
    assert not panel.evaluate("el => el.classList.contains('hidden')")


@then("the LAN seen filter should stay at 6")
def lan_seen_filter_stays(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator(_LAN).locator(".seen-range").first.input_value() == "6"


@when("I set WAN to static address mode")
def wan_static_mode(ezui: EzuiBrowser) -> None:
    wan = ezui.page.locator(_WAN)
    _ensure_wan_dhcp_edit(wan)
    proto = wan.locator("#wan-proto")
    if proto.is_checked():
        proto.click()
    assert not proto.is_checked()
    card = wan.locator("[data-wan-static]")
    expect(card).to_be_visible()
    assert "fold" in (card.evaluate("el => el.parentElement?.className || ''"))
    assert "max-height" in card.evaluate(
        "el => getComputedStyle(el.parentElement).transitionProperty"
    )


@then("WAN should appear before LAN")
def wan_before_lan(ezui: EzuiBrowser) -> None:
    order = ezui.page.evaluate(
        """() => [...document.querySelectorAll('form.card')].map(f => f.id)"""
    )
    wan_at = order.index("wan") if "wan" in order else -1
    lan_at = order.index("lan") if "lan" in order else -1
    assert wan_at >= 0 and lan_at >= 0 and wan_at < lan_at


@then("Devices seen should not appear on WAN")
def no_seen_on_wan(ezui: EzuiBrowser) -> None:
    wan = ezui.page.locator(_WAN)
    assert wan.locator("table[data-seen]").count() == 0


@then("the LAN card should include Devices seen")
def lan_has_seen(ezui: EzuiBrowser) -> None:
    lan = ezui.page.locator(_LAN)
    assert lan.locator("table[data-seen]").count() >= 1


@then('its mode should read "Get settings from ISP automatically (DHCP)"')
def wan_dhcp_label(ezui: EzuiBrowser) -> None:
    wan = ezui.page.locator(_WAN)
    assert wan.locator("#wan-proto").is_checked()
    text = wan.locator("label.mode:has(#wan-proto) .toggle-label").inner_text()
    assert text == "Get settings from ISP automatically (DHCP)"


@then('its mode should still read "Get settings from ISP automatically (DHCP)"')
def wan_static_label(ezui: EzuiBrowser) -> None:
    wan = ezui.page.locator(_WAN)
    assert not wan.locator("#wan-proto").is_checked()
    text = wan.locator("label.mode:has(#wan-proto) .toggle-label").inner_text()
    assert text == "Get settings from ISP automatically (DHCP)"


@then('blank WAN DNS readouts should say "Default"')
def wan_dns_default(ezui: EzuiBrowser) -> None:
    wan = ezui.page.locator(_WAN)
    network_env.open_advanced(wan)
    card = wan.locator("[data-wan-static]")
    expect(card).to_be_visible()
    readouts = card.locator("label:has(input[data-wan-dns]) .readout")
    assert readouts.count() >= 2
    for i in range(readouts.count()):
        assert readouts.nth(i).inner_text().strip() == "Default"


@then("the WAN DNS help should live inside the static field card")
def wan_dns_help_inside_card(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(_WAN).locator("[data-wan-static]")
    assert card.locator('[data-note="wan-dns-note"]').count() == 1
    assert card.locator("#wan-dns-note").count() == 1
    assert card.locator("#wan-dns-note-2").count() == 1


def _wan_uci() -> dict:
    return lab_router.uci_section("network", "wan") or {}


def _wan_prefix(mask: str) -> str:
    return str(ipaddress.IPv4Network(f"0.0.0.0/{mask}").prefixlen)


def _set_wan_proto(form, static: bool) -> None:
    _ensure_wan_dhcp_edit(form)
    box = form.locator("#wan-proto")
    wanted = not static
    if box.is_checked() != wanted:
        box.click()
    assert box.is_checked() == wanted


def _fill_wan_static(form, values: dict) -> None:
    _set_wan_proto(form, static=True)
    card = form.locator("[data-wan-static]")
    expect(card).to_be_visible()
    network_env.wait_fold(form.page, "#wan [data-wan-static]")
    form.locator("input[name='ipaddr']").fill(values["ipaddr"])
    form.locator("select[name='prefix']").select_option(values["prefix"])
    form.locator("input[name='gateway']").fill(values["gateway"])
    form.locator("input[name='dns']").fill(values["dns"][0] if values["dns"] else "")
    form.locator("input[name='dns2']").fill(values["dns"][1] if len(values["dns"]) > 1 else "")


def _restore_wan(ezui: EzuiBrowser) -> None:
    if ezui.page.is_closed():
        return
    original = getattr(ezui, "_wan_original", None)
    if original is None:
        return
    current = _wan_uci()
    if original.get("proto") == "dhcp" and current.get("proto") == "dhcp":
        return
    if (
        original.get("proto") == "static"
        and current.get("proto") == "static"
        and all(
            current.get(key) == original.get(key) for key in ("ipaddr", "netmask", "gateway", "dns")
        )
    ):
        return
    open_network_page(ezui)
    form = ezui.page.locator(_WAN)
    if original.get("proto") == "static":
        _fill_wan_static(
            form,
            {
                "ipaddr": str(original.get("ipaddr") or ""),
                "prefix": _wan_prefix(str(original.get("netmask") or "255.255.255.0")),
                "gateway": str(original.get("gateway") or ""),
                "dns": original.get("dns")
                if isinstance(original.get("dns"), list)
                else ([str(original["dns"])] if original.get("dns") else []),
            },
        )
    else:
        _set_wan_proto(form, static=False)
    field = form.locator('[data-edit-field="wan-dhcp"]')
    network_env.save_field(ezui.page, field)


@when("I save WAN with its current address as static")
def save_wan_static(ezui: EzuiBrowser) -> None:
    open_network_page(ezui)
    status = lab_router.wait_interface("wan", "dhcp")
    address = status["ipv4-address"][0]
    route = next(item for item in status["route"] if item.get("target") == "0.0.0.0")
    values = {
        "ipaddr": address["address"],
        "prefix": str(address["mask"]),
        "gateway": route["nexthop"],
        "dns": list(status.get("dns-server") or []),
    }
    ezui._wan_original = dict(_wan_uci())
    ezui.cleanup.append(lambda: _restore_wan(ezui))
    form = ezui.page.locator(_WAN)
    _ensure_wan_dhcp_edit(form)
    _fill_wan_static(form, values)
    network_env.save_field(ezui.page, form.locator('[data-edit-field="wan-dhcp"]'))
    ezui._wan_static = values


@then("WAN should be stored as static with that address")
def wan_stored_static(ezui: EzuiBrowser) -> None:
    body = _wan_uci()
    values = ezui._wan_static
    assert body.get("proto") == "static"
    assert body.get("ipaddr") == values["ipaddr"]
    assert body.get("netmask") == str(ipaddress.IPv4Network(f"0.0.0.0/{values['prefix']}").netmask)
    assert body.get("gateway") == values["gateway"]
    dns = body.get("dns")
    assert (dns if isinstance(dns, list) else [dns] if dns else []) == values["dns"]


@when("I restore WAN to DHCP")
def restore_wan_dhcp(ezui: EzuiBrowser) -> None:
    _restore_wan(ezui)


@then("WAN should be stored as DHCP and get its address back")
def wan_stored_dhcp(ezui: EzuiBrowser) -> None:
    body = _wan_uci()
    assert body.get("proto") == "dhcp"
    for option in ("ipaddr", "netmask", "gateway", "dns"):
        assert option not in body
    lab_router.wait_interface("wan", "dhcp")


@then("WAN IP gateway and DNS fields should be editable")
def wan_fields_editable(ezui: EzuiBrowser) -> None:
    wan = ezui.page.locator(_WAN)
    _ensure_wan_dhcp_edit(wan)
    card = wan.locator("[data-wan-static]")
    expect(card).to_be_visible()
    assert card.locator("label:has(input[name='ipaddr']) .readout").count() == 1
    for sel in ("input[name='ipaddr']", "input[name='gateway']", "input[data-wan-dns]"):
        field = card.locator(sel).first
        assert field.count() > 0
        assert field.is_visible()
        assert not field.is_disabled()


@then("network port labels should show plug icons")
def network_port_labels_show_plug_icons(ezui: EzuiBrowser) -> None:
    labels = ezui.page.locator(
        "form.card.field-edited fieldset.net-fields [data-net-ports] .checks label:visible"
    )
    assert labels.count() >= 1
    for index in range(labels.count()):
        label = labels.nth(index)
        assert label.locator("input").is_disabled()
        link = label.locator(".port-link")
        assert link.locator("svg.plug-icon").count() == 1
        assert link.get_attribute("aria-label") in {"Connected", "No cable"}
    assert ezui.page.locator("form.card fieldset.net-fields .port-chips").count() == 0


@then('physical port labels should not include bridge names such as "br-lan"')
def no_bridge_port_labels(ezui: EzuiBrowser) -> None:
    labels = ezui.page.locator("form.card .checks label").all_inner_texts()
    joined = " ".join(labels).lower()
    assert "br-lan" not in joined


@then("the LAN port should be selectable on the WAN card")
def lan_port_selectable_on_wan(ezui: EzuiBrowser) -> None:
    wan = ezui.page.locator(_WAN)
    port_field = wan.locator('[data-edit-field="wan-port"]')
    if "editing" not in (port_field.get_attribute("class") or ""):
        port_field.locator("[data-field-edit]").click()
    lan_port = ezui.page.evaluate(
        """() => {
          const input = document.querySelector('#lan [data-net-ports] input:checked');
          if (!input) return '';
          const match = (input.parentElement?.textContent || '').match(/eth\\d+/i);
          return match ? match[0].toLowerCase() : '';
        }"""
    )
    assert lan_port
    radio = ezui.page.locator(f"{_WAN} input[name='wan-port'][value='{lan_port}']")
    assert radio.count() == 1
    assert radio.is_visible()
    assert not radio.is_disabled()
    assert f"{lan_port} · LAN" in (radio.locator("..").text_content() or "")
    assert ezui.page.locator(f"{_WAN} fieldset.net-fields .checks").is_visible()
    assert ezui.page.locator(f"{_WAN} fieldset.net-fields .port-chips").count() == 0


@then("Lease time should offer 1h, 2h, 4h, 8h, 12h, 1d, 3d, 1w, 2w, and 1m")
def lease_time_options(ezui: EzuiBrowser) -> None:
    want = ["1h", "2h", "4h", "8h", "12h", "1d", "3d", "1w", "2w", "1m"]
    lease = ezui.page.locator(
        f"{_LAN} select[data-k='lease'], {_LAN} select[name='leasetime']"
    ).first
    opts = [t.strip() for t in lease.locator("option").all_inner_texts()]
    assert opts == want


@then("the LAN IPv6 switch should be last in the DHCP card")
def lan_ipv6_last_in_dhcp_card(ezui: EzuiBrowser) -> None:
    panel = ezui.page.locator(_LAN).locator("[data-k='advanced']").first
    card = panel.locator("[data-dhcp-fields]")
    expect(card).to_be_visible()
    assert card.evaluate("el => getComputedStyle(el).borderTopStyle") == "solid"
    ipv6 = card.locator('input[name="ipv6"]')
    assert ipv6.count() == 1 and ipv6.is_checked()
    assert network_env.ipv6_is_last(panel)


@then("the LAN Advanced section should not include VLAN controls")
def lan_advanced_no_vlan(ezui: EzuiBrowser) -> None:
    panel = ezui.page.locator(_LAN).locator("[data-k='advanced']").first
    assert panel.locator("h2", has_text="VLAN").count() == 0
    assert panel.locator("[data-vlan], [data-vlan-id]").count() == 0


@when("I cancel the LAN field edit")
def cancel_lan_edit(ezui: EzuiBrowser) -> None:
    lan = ezui.page.locator(_LAN)
    field = lan.locator(".edit-field.editing").first
    assert field.count() == 1
    ezui._lan_cancel_state = field.locator("[data-field-cancel]").evaluate(
        """el => {
          el.click();
          const field = el.closest('[data-edit-field]');
          const card = field.querySelector('[data-dhcp-fields]');
          const wrap = card?.parentElement;
          return card ? {
            fold: !!wrap?.classList.contains('fold'),
            open: !!wrap?.classList.contains('open'),
            maxHeight: wrap?.style.maxHeight || '',
          } : null;
        }"""
    )


@then("the LAN field should leave edit mode")
def lan_leaves_edit(ezui: EzuiBrowser) -> None:
    lan = ezui.page.locator(_LAN)
    assert lan.locator(".edit-field.editing").count() == 0


@then("the LAN DHCP switch should match its value before the edit")
def lan_dhcp_restored(ezui: EzuiBrowser) -> None:
    before = getattr(ezui, "_lan_dhcp_before", None)
    assert before is not None
    box = ezui.page.locator(f"{_LAN} [data-edit-field='dhcp'] [data-dhcp-toggle]")
    assert box.is_checked() == before


@then("the LAN DHCP card should animate open again")
def lan_dhcp_card_animated_open(ezui: EzuiBrowser) -> None:
    state = getattr(ezui, "_lan_cancel_state", None)
    assert state and state["fold"] and state["open"]
    assert state["maxHeight"].endswith("px") and state["maxHeight"] != "0px"
    expect(ezui.page.locator(f"{_LAN} [data-edit-field='dhcp'] [data-dhcp-fields]")).to_be_visible()


@when("I change the LAN lease time and save")
def change_lan_lease(ezui: EzuiBrowser) -> None:
    open_network_page(ezui)
    field = _lan_dhcp_field(ezui)
    lease = field.locator("select[data-k='lease'], select[name='leasetime']").first
    original = _lan_lease()
    assert original, "LAN DHCP lease time is missing"
    assert lease.input_value() == original
    value = "1w" if original != "1w" else "2w"
    ezui._lan_lease_original = original
    ezui._lan_lease_value = value
    ezui.cleanup.append(lambda: _restore_lan_lease(ezui))
    lease.select_option(value)
    network_env.save_field(ezui.page, field)


@then("the LAN lease time should be stored in UCI")
def lan_lease_stored(ezui: EzuiBrowser) -> None:
    assert _lan_lease() == ezui._lan_lease_value


@then("the LAN lease time should show the saved value")
def lan_lease_shows_saved(ezui: EzuiBrowser) -> None:
    field = _lan_dhcp_field(ezui)
    lease = field.locator("select[data-k='lease'], select[name='leasetime']").first
    assert lease.input_value() == ezui._lan_lease_value
    network_env.cancel_field(field)


@when("I add a fixed address on the LAN card")
def add_lan_fixed_address(ezui: EzuiBrowser) -> None:
    open_network_page(ezui)
    token = secrets.token_hex(3)
    hostname = f"ezui-{token}"
    mac = f"02:00:00:{token[:2]}:{token[2:4]}:{token[4:]}"
    ip = network_env.add_fixed_host(ezui.page, "lan", hostname, mac)
    ezui._lan_host = (hostname, mac, ip)
    ezui.cleanup.append(lambda: _delete_fixed_host(ip, None))


@then("that fixed address should be stored in UCI")
def lan_fixed_address_stored(ezui: EzuiBrowser) -> None:
    hostname, mac, ip = ezui._lan_host
    rows = _fixed_hosts_for_ip(ip)
    assert len(rows) == 1, f"expected one fixed address for {ip}, found {len(rows)}"
    section, body = rows[0]
    assert section.startswith("ezui_h_")
    assert body.get("name") == hostname
    assert body.get("mac") == mac
    assert body.get("ip") == ip
    assert body.get("dns") == "1"


@then("the fixed address name should resolve in local DNS")
def fixed_address_resolves_in_dns(ezui: EzuiBrowser) -> None:
    hostname, _mac, ip = ezui._lan_host
    assert lab_router.resolve_ipv4(hostname + ".lan") == ip


@when("I edit that fixed address on the LAN card")
def edit_lan_fixed_address(ezui: EzuiBrowser) -> None:
    hostname, mac, ip = ezui._lan_host
    new_hostname = f"{hostname}-edited"
    open_network_page(ezui)
    network_env.edit_fixed_host(ezui.page, "lan", hostname, new_hostname)
    ezui._lan_host = (new_hostname, mac, ip)


@then("the edited fixed address should be stored in UCI")
def edited_lan_fixed_address_stored(ezui: EzuiBrowser) -> None:
    hostname, mac, ip = ezui._lan_host
    rows = _fixed_hosts_for_ip(ip)
    assert len(rows) == 1, f"expected one fixed address for {ip}, found {len(rows)}"
    _section, body = rows[0]
    assert body.get("name") == hostname
    assert body.get("mac") == mac
    assert body.get("ip") == ip
    assert body.get("dns") == "1"


@when("I remove that fixed address from the LAN card")
def remove_lan_fixed_address(ezui: EzuiBrowser) -> None:
    hostname = ezui._lan_host[0]
    open_network_page(ezui)
    network_env.remove_fixed_host(ezui.page, "lan", hostname)


@then("that fixed address should be gone from UCI")
def lan_fixed_address_gone(ezui: EzuiBrowser) -> None:
    assert not _fixed_hosts_for_ip(ezui._lan_host[2])


@when("I restore the LAN lease time")
def restore_lan_lease(ezui: EzuiBrowser) -> None:
    original = getattr(ezui, "_lan_lease_original", None)
    if original is not None:
        _set_lan_lease(ezui, original)


@then("the LAN lease time should match the original UCI state")
def lan_lease_original(ezui: EzuiBrowser) -> None:
    assert _lan_lease() == ezui._lan_lease_original
