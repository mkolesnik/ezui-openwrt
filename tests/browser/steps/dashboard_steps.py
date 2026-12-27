"""Dashboard layout and summary step definitions."""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

from playwright.sync_api import expect
from pytest_bdd import given, then, when
from tests.browser.support import lab_router
from tests.browser.support.navigation import goto
from tests.browser.support.session import EzuiBrowser
from tests.browser.support.waits import wait_for_action
from tests.timeouts import E2E_NETWORK_TIMEOUT_MS


@when("I open the dashboard")
@given("I open the dashboard")
def open_dashboard(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/")


@when("I reload the dashboard layout")
def reload_dashboard_layout(ezui: EzuiBrowser) -> None:
    ezui.page.reload()


@when("I hide the Overview dashboard box")
def hide_overview(ezui: EzuiBrowser) -> None:
    box = ezui.page.locator('section[data-box="overview"]')
    box.locator("[data-fold]").click()
    assert box.evaluate("el => el.classList.contains('collapsed')")


def _pin_button(ezui: EzuiBrowser, pinned: str):
    return ezui.page.locator(
        f"#clients tr:has([data-pin][data-pinned='{pinned}']) [data-pin]"
    ).first


def _dhcp_host_for_ip(ip: str) -> dict | None:
    for body in lab_router.uci_sections("dhcp").values():
        if body.get(".type") == "host" and str(body.get("ip") or "").split("/")[0] == ip:
            return body
    return None


def _remove_pinned_host(ip: str) -> None:
    for section, body in lab_router.uci_sections("dhcp").items():
        if body.get(".type") == "host" and str(body.get("ip") or "").split("/")[0] == ip:
            lab_router.ssh_run(
                f"uci -q delete dhcp.{section}; uci commit dhcp; /etc/init.d/dnsmasq reload"
            )
            return


def _assert_pinned(
    ezui: EzuiBrowser,
    ip: str,
    present: bool,
    mac: str | None = None,
    name: str | None = None,
) -> None:
    host = _dhcp_host_for_ip(ip)
    if not present:
        assert host is None, f"dhcp host for {ip} should be gone"
        return
    assert host is not None, f"missing dhcp host for {ip}"
    assert host.get("mac") == (mac if mac is not None else getattr(ezui, "_pin_mac", ""))
    assert host.get("name") == (name if name is not None else getattr(ezui, "_pin_name", "device"))


def _arm_unpin(button) -> None:
    if button.is_visible():
        button.click()
    else:
        button.evaluate("el => el.click()")
    assert "armed" in (button.get_attribute("class") or "")


def _confirm_unpin(button) -> None:
    wait_for_action(button.page, button.click, "/network/hosts/unpin")


def _unpin(ezui: EzuiBrowser) -> None:
    ip = getattr(ezui, "_pin_ip", "")
    if ezui.page.is_closed():
        _remove_pinned_host(ip)
        return
    button = getattr(ezui, "_pin_button", None)
    if button is None or button.count() == 0:
        button = ezui.page.locator(f"#clients [data-pin='{ip}']").first
    if button.count() == 0 or button.get_attribute("data-pinned") != "1":
        _remove_pinned_host(ip)
        return
    _arm_unpin(button)
    if button.is_visible():
        _confirm_unpin(button)
    else:
        wait_for_action(
            ezui.page, lambda: button.evaluate("el => el.click()"), "/network/hosts/unpin"
        )
    expect(button).to_have_attribute("data-pinned", "0", timeout=E2E_NETWORK_TIMEOUT_MS)
    expect(button.locator("svg use")).to_have_attribute("href", re.compile(r"#pin$"))
    _assert_pinned(ezui, ezui._pin_ip, False)


@when("I pin an available device on the dashboard")
def pin_dashboard_device(ezui: EzuiBrowser) -> None:
    button = _pin_button(ezui, "0")
    assert button.count() == 1, "lab has no unpinned dashboard device"
    ip = button.get_attribute("data-pin") or ""
    row = button.locator("xpath=ancestor::tr")
    ezui._pin_mac = (row.get_attribute("data-mac") or "").lower()
    ezui._pin_name = row.get_attribute("data-name") or "device"
    button = ezui.page.locator(f"#clients [data-pin='{ip}']").first
    ezui._pin_button = button
    ezui._pin_ip = ip
    ezui.cleanup.append(lambda: _unpin(ezui))
    button.click()
    expect(button).to_be_disabled()
    assert float(button.evaluate("el => getComputedStyle(el).opacity")) < 1
    other = ezui.page.locator(f"#clients [data-pin]:not([data-pin='{ip}'])").first
    if other.count():
        expect(other).to_be_enabled()
    expect(button).to_have_attribute("data-pinned", "1", timeout=E2E_NETWORK_TIMEOUT_MS)
    expect(button.locator("svg use")).to_have_attribute("href", re.compile(r"#pin-off$"))
    _assert_pinned(ezui, ip, True)


def _pin_ip(ezui: EzuiBrowser, ip: str):
    return ezui.page.locator(f"#clients [data-pin='{ip}']").first


def _unpin_ips(ezui: EzuiBrowser, ips: list[str]) -> None:
    if ezui.page.is_closed():
        for ip in ips:
            _remove_pinned_host(ip)
        return
    for ip in ips:
        button = _pin_ip(ezui, ip)
        if button.count() == 0 or button.get_attribute("data-pinned") != "1":
            _remove_pinned_host(ip)
            continue
        _arm_unpin(button)
        if button.is_visible():
            _confirm_unpin(button)
        else:
            wait_for_action(
                ezui.page, lambda: button.evaluate("el => el.click()"), "/network/hosts/unpin"
            )
        expect(button).to_have_attribute("data-pinned", "0", timeout=E2E_NETWORK_TIMEOUT_MS)
        _assert_pinned(ezui, ip, False)


@when("I pin two available devices on the dashboard")
def pin_two_dashboard_devices(ezui: EzuiBrowser) -> None:
    candidates = ezui.page.locator("#clients [data-pin][data-pinned='0']")
    visible = [
        candidates.nth(index)
        for index in range(candidates.count())
        if candidates.nth(index).is_visible()
    ]
    assert len(visible) >= 2, "lab needs two visible unpinned dashboard devices"
    ips = [visible[0].get_attribute("data-pin") or "", visible[1].get_attribute("data-pin") or ""]
    ezui._pin_hosts = []
    for ip in ips:
        row = _pin_ip(ezui, ip).locator("xpath=ancestor::tr")
        ezui._pin_hosts.append(
            (
                ip,
                (row.get_attribute("data-mac") or "").lower(),
                row.get_attribute("data-name") or "device",
            )
        )
    assert all(ips)
    ezui._pin_ips = ips
    ezui.cleanup.append(lambda: _unpin_ips(ezui, ips))
    for ip in ips:
        button = _pin_ip(ezui, ip)
        if button.is_visible():
            button.scroll_into_view_if_needed()
            button.click()
        else:
            button.evaluate("el => el.click()")
    expect(_pin_ip(ezui, ips[0])).to_be_disabled()
    expect(_pin_ip(ezui, ips[1])).to_be_disabled()


@then("both dashboard pins should become active")
def both_dashboard_pins_active(ezui: EzuiBrowser) -> None:
    for ip in ezui._pin_ips:
        expect(_pin_ip(ezui, ip)).to_have_attribute(
            "data-pinned", "1", timeout=E2E_NETWORK_TIMEOUT_MS
        )
    for ip, mac, name in ezui._pin_hosts:
        _assert_pinned(ezui, ip, True, mac, name)


@when("I unpin both dashboard devices")
def unpin_both_dashboard_devices(ezui: EzuiBrowser) -> None:
    _unpin_ips(ezui, ezui._pin_ips)


@then("both dashboard pins should become inactive")
def both_dashboard_pins_inactive(ezui: EzuiBrowser) -> None:
    for ip in ezui._pin_ips:
        expect(_pin_ip(ezui, ip)).to_have_attribute("data-pinned", "0")


@then("the dashboard should stay open with the pin active")
def pin_stays_on_dashboard(ezui: EzuiBrowser) -> None:
    assert urlsplit(ezui.page.url).path == "/"
    expect(ezui._pin_button).to_have_attribute("data-pinned", "1")


@when("I unpin the pinned dashboard device")
def unpin_dashboard_device(ezui: EzuiBrowser) -> None:
    button = getattr(ezui, "_pin_button", None)
    assert button is not None and button.count() == 1
    assert button.locator(".btn-label").inner_text().strip() == "Unpin IP"
    _arm_unpin(button)
    assert button.locator(".btn-label").inner_text().strip() == "Unpin IP"
    toast = ezui.page.locator(".toast")
    name = button.locator("xpath=ancestor::tr").get_attribute("data-name") or ezui._pin_ip
    expect(toast).to_contain_text("Click Unpin IP again to unpin")
    expect(toast).to_contain_text(name)
    _confirm_unpin(button)
    expect(button).to_have_attribute("data-pinned", "0", timeout=E2E_NETWORK_TIMEOUT_MS)
    expect(button.locator("svg use")).to_have_attribute("href", re.compile(r"#pin$"))
    _assert_pinned(ezui, ezui._pin_ip, False)


@then("the dashboard pin should be inactive")
def pin_inactive(ezui: EzuiBrowser) -> None:
    expect(ezui._pin_button).to_have_attribute("data-pinned", "0")


@when("I view the Networks box")
def view_networks_box(ezui: EzuiBrowser) -> None:
    ezui.page.locator('section[data-box="networks"]').scroll_into_view_if_needed()


@when("I view System status")
def view_system_status(ezui: EzuiBrowser) -> None:
    ezui.page.locator('section[data-box="status"]').scroll_into_view_if_needed()


@when("I use the first network Settings shortcut")
def network_settings_shortcut(ezui: EzuiBrowser) -> None:
    sel = 'section[data-box="networks"] .iface-tools [data-go^="/network#"]'
    btn = ezui.page.locator(sel).first
    href = btn.get_attribute("data-go") or ""
    ezui._network_target = href.split("#", 1)[-1] if "#" in href else ""
    btn.click()
    ezui.page.wait_for_load_state("load")


@then("dashboard boxes should follow the specified order")
def box_order(ezui: EzuiBrowser) -> None:
    boxes = ezui.page.locator("section.panel.box[data-box]")
    keys = [boxes.nth(i).get_attribute("data-box") or "" for i in range(boxes.count())]
    want = ["overview", "networks", "status"]
    if "adblock" in keys:
        want.append("adblock")
    want.append("devices")
    assert [k for k in keys if k in want] == want


@then("dashboard network actions should be icon-only")
def network_actions_icon_only(ezui: EzuiBrowser) -> None:
    tools = ezui.page.locator('section[data-box="networks"] .iface-tools button')
    assert tools.count() > 0
    for i in range(tools.count()):
        label = tools.nth(i).locator(".btn-label")
        assert label.count() == 0 or not label.is_visible()
    heights = tools.evaluate_all("els => els.map(el => el.getBoundingClientRect().height)")
    assert max(heights) - min(heights) <= 1


@then("boxes with settings should show Settings before Hide")
def settings_before_hide(ezui: EzuiBrowser) -> None:
    for selector in (
        'section[data-box="overview"] .box-tools',
        'section[data-box="networks"] .box-tools',
    ):
        tools = ezui.page.locator(selector)
        order = tools.evaluate(
            """el => [...el.querySelectorAll('button')].map((b) => {
              if (b.getAttribute('data-go')) return 'settings';
              if (b.hasAttribute('data-fold')) return 'hide';
              return 'other';
            })"""
        )
        settings_at = next((i for i, v in enumerate(order) if v == "settings"), -1)
        hide_at = next((i for i, v in enumerate(order) if v == "hide"), -1)
        assert settings_at >= 0 and hide_at >= 0 and settings_at < hide_at


@then("the Overview box should stay hidden")
def overview_stays_hidden(ezui: EzuiBrowser) -> None:
    box = ezui.page.locator('section[data-box="overview"]')
    assert box.evaluate("el => el.classList.contains('collapsed')")


@then("each network summary should list Ports, Up for, IP address, IP, MAC, Rcvd, and Sent")
def network_summary_fields(ezui: EzuiBrowser) -> None:
    iface = ezui.page.locator('section[data-box="networks"] article.iface').first
    labels = iface.locator("dt").all_inner_texts()
    want = ["Ports", "Up for", "IP address", "IP", "MAC", "Rcvd", "Sent"]
    assert labels == want


@then("network summary IPs should not include a CIDR suffix")
def network_ip_no_cidr(ezui: EzuiBrowser) -> None:
    ifaces = ezui.page.locator('section[data-box="networks"] article.iface')
    for i in range(ifaces.count()):
        ip = ifaces.nth(i).locator("dd").nth(3).inner_text()
        if ip and ip != "none":
            assert "/" not in ip


@then("dashboard network port chips should show the plug icon")
def dashboard_port_chips(ezui: EzuiBrowser) -> None:
    chips = ezui.page.locator('section[data-box="networks"] article.iface .port-chip')
    assert chips.count() >= 1
    for index in range(chips.count()):
        chip = chips.nth(index)
        assert chip.locator(".port-link svg.plug-icon").count() == 1
        assert " · " in (chip.text_content() or "")


@then("the Networks box should not contain network edit forms")
def no_network_forms(ezui: EzuiBrowser) -> None:
    box = ezui.page.locator('section[data-box="networks"]')
    assert box.locator("form.card").count() == 0


@then("I should land on the matching network card")
def on_network_card(ezui: EzuiBrowser) -> None:
    target = getattr(ezui, "_network_target", "")
    assert target
    assert "#" in ezui.page.url or target in ezui.page.url
    card = ezui.page.locator(f"form.card#{target}")
    card.wait_for(state="visible")


@then("I should see CPU, Memory, Disk, and Connections gauges")
def gauge_names(ezui: EzuiBrowser) -> None:
    labels = ezui.page.locator('section[data-box="status"] .gauge-label').all_inner_texts()
    for name in ("CPU", "Memory", "Disk", "Connections"):
        assert name in labels


@then("gauge labels should match the server JSON data")
def gauges_match_json(ezui: EzuiBrowser) -> None:
    raw = ezui.page.locator("#dashboard-observation").text_content()
    assert raw
    observation = json.loads(raw)["observation"]
    assert set(observation) >= {"cpu", "memory", "disk", "connections"}
    rendered = ezui.page.locator('section[data-box="status"] .gauge-label').all_inner_texts()
    assert rendered == ["CPU", "Memory", "Disk", "Connections"]


@then("gauge values should be non-empty readings")
def gauge_values_nonempty(ezui: EzuiBrowser) -> None:
    # The next live response is the sample the UI must render. A later SSH
    # memory reading can legitimately differ from this sample.
    with ezui.page.expect_response(
        lambda response: (
            response.url.split("?")[0].endswith("/dashboard.json") and response.status == 200
        )
    ) as response:
        pass
    observation = response.value.json()["observation"]
    cpu = observation["cpu"]["pct"]
    connections = observation["connections"]["count"]
    cpu_text = "-" if cpu is None else f"{cpu}%"
    connection_text = "-" if connections is None else str(connections)
    ezui.page.wait_for_function(
        """expected => {
          const values = [...document.querySelectorAll(
            'section[data-box="status"] .gauge-value'
          )].map(el => el.textContent);
          return values.length === 4 && values[0] === expected.cpu &&
            values[3] === expected.connections;
        }""",
        arg={"cpu": cpu_text, "connections": connection_text},
    )
    labels = ezui.page.locator('section[data-box="status"] .gauge-label').all_inner_texts()
    assert labels == ["CPU", "Memory", "Disk", "Connections"]
    if connections is not None:
        assert int(connection_text) >= 0


def _adblock_uci() -> dict:
    from tests.browser.support import lab_router

    return lab_router.uci_section("adblock", "global") or {}


@when("I toggle ad blocking off from the dashboard")
def dashboard_adblock_off(ezui: EzuiBrowser) -> None:
    from tests.browser.steps import adblock_steps

    open_dashboard(ezui)
    adblock_steps._wait_adblock_settled(ezui)
    adblock_steps._remember_adblock_original(ezui)
    box = adblock_steps._enabled_box(ezui)
    if not box.is_checked():
        with ezui.page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and urlsplit(response.url).path == "/adblock/enabled"
            )
        ):
            box.click()
        adblock_steps._wait_adblock_state(ezui, True)
        box = adblock_steps._enabled_box(ezui)
    with ezui.page.expect_response(
        lambda response: (
            response.request.method == "POST" and urlsplit(response.url).path == "/adblock/enabled"
        )
    ):
        box.click()
    assert not box.is_checked()


@then("adblock UCI should be disabled")
def dashboard_adblock_uci_off(ezui: EzuiBrowser) -> None:
    assert _adblock_uci().get("adb_enabled") == "0"


@when("I toggle ad blocking on from the dashboard")
def dashboard_adblock_on(ezui: EzuiBrowser) -> None:
    from tests.browser.steps import adblock_steps

    open_dashboard(ezui)
    adblock_steps._wait_adblock_settled(ezui)
    adblock_steps._remember_adblock_original(ezui)
    box = adblock_steps._enabled_box(ezui)
    if not box.is_checked():
        with ezui.page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and urlsplit(response.url).path == "/adblock/enabled"
            )
        ):
            box.click()
    assert box.is_checked()


@then("adblock UCI should be enabled")
def dashboard_adblock_uci_on(ezui: EzuiBrowser) -> None:
    assert _adblock_uci().get("adb_enabled") == "1"


@then("dashboard adblock controls should be ready again")
def dashboard_adblock_ready(ezui: EzuiBrowser) -> None:
    from tests.browser.steps import adblock_steps

    adblock_steps._wait_adblock_state(ezui, True)
    expect(ezui.page.locator("[data-adblock-restart]").first).to_be_enabled()


@then("the dashboard should show an adblock switch")
def dashboard_adblock_switch(ezui: EzuiBrowser) -> None:
    box = ezui.page.locator('section[data-box="adblock"] [data-adblock-enabled]')
    assert box.count() == 1 and box.is_visible()
