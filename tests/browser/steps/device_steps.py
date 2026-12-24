"""Device list and seen-filter step definitions."""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import unquote

import pytest
from pytest_bdd import given, then, when
from tests.browser.support import lab_router, network_env
from tests.browser.support.navigation import goto
from tests.browser.support.session import EzuiBrowser
from tests.timeouts import BROWSER_TIMEOUT_MS, E2E_NETWORK_TIMEOUT_MS

_LAN = "form.card#lan"


@when("I set the seen-time filter to 15 minutes on the dashboard")
def set_seen_15_dashboard(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/")
    block = ezui.page.locator("#dash-devices")
    block.wait_for(state="visible")
    range_input = block.locator(".seen-range")
    range_input.fill("2")
    range_input.dispatch_event("input")


@when("I change the seen-time filter on the dashboard")
def change_seen_dashboard(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/")
    block = ezui.page.locator("#dash-devices")
    range_input = block.locator(".seen-range")
    ezui._seen_index = "4"
    range_input.fill(ezui._seen_index)
    range_input.dispatch_event("input")


@when("I open the Networks page")
def open_networks(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/network")


@given("I have a second private network for seen filters")
def ensure_second_private_network(ezui: EzuiBrowser) -> None:
    from tests.browser.steps.network_lifecycle_steps import _ensure_btestnet

    goto(ezui.page, ezui.config, "/network")
    _ensure_btestnet(ezui)


@when("I view Known devices on the dashboard")
def view_known_devices(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/")
    ezui.page.locator("#dash-devices").wait_for(state="visible")


def _network_cards(ezui: EzuiBrowser):
    return ezui.page.locator("form.card:has(.seen-block)")


@when("I set distinct seen-time filters on every network")
def set_distinct_network_seen_filters(ezui: EzuiBrowser) -> None:
    cards = _network_cards(ezui)
    count = cards.count()
    assert count >= 2, "the browser regression needs at least two private network cards"
    values = ["0", "6", "1", "5", "2", "4", "3"]
    entries = []
    for index in range(count):
        card = cards.nth(index)
        name = card.get_attribute("id")
        assert name, "every network card needs an id for its seen-filter cookie"
        value = values[index % len(values)]
        range_input = card.locator(".seen-range")
        range_input.wait_for(state="visible")
        range_input.fill(value)
        range_input.dispatch_event("input")
        entries.append((name, value))
    ezui._network_seen_values = entries


@then("each network seen-time filter should keep its own state")
def network_seen_filters_independent(ezui: EzuiBrowser) -> None:
    cards = _network_cards(ezui)
    count = cards.count()
    assert count >= 2, "the browser regression needs at least two private network cards"
    entries = getattr(ezui, "_network_seen_values", None)
    if entries is None:
        for index in range(count):
            assert cards.nth(index).locator(".seen-range").input_value() == "2"
        return
    assert len(entries) == count
    for index, (name, expected) in enumerate(entries):
        card = cards.nth(index)
        assert card.get_attribute("id") == name
        assert card.locator(".seen-range").input_value() == expected


@then("the dashboard seen-time filter should keep its own state")
def dashboard_seen_independent(ezui: EzuiBrowser) -> None:
    expected = getattr(ezui, "_seen_index", "4")
    dash_range = ezui.page.locator("#dash-devices .seen-range")
    dash_range.wait_for(state="visible")
    assert dash_range.input_value() == expected


@then("the seen filter cookies should be independent")
def seen_filter_cookies_independent(ezui: EzuiBrowser) -> None:
    cookies = {cookie["name"]: cookie["value"] for cookie in ezui.page.context.cookies()}
    assert "seen:4" in unquote(cookies.get("ezui_dash", ""))
    for name, expected in getattr(ezui, "_network_seen_values", []):
        cookie_name = f"ezui_seen_network_{name}"
        assert f"seen:{expected}" in unquote(cookies.get(cookie_name, ""))


@then("throughput cells should use down and up arrows when rows are present")
def dashboard_throughput_arrows(ezui: EzuiBrowser) -> None:
    rows = ezui.page.locator("#clients tr[data-ago]")
    assert rows.count() >= 1, "lab dashboard has no device rows"
    sample = rows.first.locator("td").nth(2).inner_text()
    assert "↓" in sample and "↑" in sample


@then("unnamed devices should show gray unknown labels when present")
def unknown_labels(ezui: EzuiBrowser) -> None:
    unknown = ezui.page.locator("#clients .unknown, #clients .marquee-inner.unknown")
    if unknown.count() == 0:
        pytest.skip("requires lab row with unknown hostname")
    color = unknown.first.evaluate("el => getComputedStyle(el).color")
    # Muted unknown label (lab currently rgb(92, 107, 122)).
    assert color.startswith("rgb(") and color != "rgb(0, 0, 0)"


@then("smart-home devices should show a Smart home badge when present")
def smart_home_badge(ezui: EzuiBrowser) -> None:
    iot = ezui.page.locator('#clients tr[data-iot="1"]')
    if iot.count() == 0:
        pytest.skip("requires lab smart-home device row")
    assert iot.first.locator(".kind-tag", has_text="Smart home").count() >= 1


@when("I view Devices seen on the LAN network card")
def view_lan_seen(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/network")
    card = ezui.page.locator(_LAN)
    wide = card.locator(".seen-block .seen-range")
    if wide.count():
        wide.fill("6")
        wide.dispatch_event("input")
    table = card.locator("table[data-seen]").first
    table.wait_for(state="attached", timeout=BROWSER_TIMEOUT_MS)
    assert not table.evaluate(
        "el => el.classList.contains('is-empty') || getComputedStyle(el).display === 'none'"
    ), "no devices seen on LAN in the current filter window"
    assert card.locator("table[data-seen] tr[data-ago]").count() >= 1, (
        "no seen device rows on LAN card"
    )


@then("the green Add action should be hidden until I edit that card")
def seen_add_hidden(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(_LAN)
    add = card.locator("table[data-seen] [data-fill-pin]").first
    assert add.count() >= 1, "expected Devices seen Add control on LAN"
    assert not add.is_visible()


@when("I edit the LAN network card for device rows")
def edit_lan_for_seen(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(_LAN)
    card.locator("[data-net-edit]").click()
    assert "editing" in (card.get_attribute("class") or "")


@then("the green Add action should be visible on Devices seen rows")
def seen_add_visible(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(_LAN)
    assert "editing" in (card.get_attribute("class") or "")
    row = card.locator("table[data-seen] tr[data-ago]").first
    act = row.locator("td.act")
    assert act.is_visible()
    add = act.locator("[data-fill-pin]")
    assert add.count() > 0
    assert add.is_visible()


@when("I add a seen device to the fixed-address list")
def add_seen_device_to_fixed(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(_LAN)
    table = card.locator("table[data-fixed]")
    rows = card.locator("table[data-seen] tr[data-ago]")
    for index in range(rows.count()):
        row = rows.nth(index)
        mac = (row.get_attribute("data-mac") or "").strip()
        ip = (row.get_attribute("data-ip") or "").strip()
        name = (row.get_attribute("data-name") or ip).strip()
        if not mac or not ip:
            continue
        if table.locator(f"tr[data-set][data-ip='{ip}']").count():
            continue
        row.locator("[data-fill-pin]").click()
        ezui._seen_fixed = (name, mac.lower(), ip)
        ezui.cleanup.append(lambda: _remove_seen_fixed(ezui))
        return
    pytest.skip("requires an unpinned seen LAN device")


def _remove_seen_fixed(ezui: EzuiBrowser) -> None:
    if ezui.page.is_closed() or not hasattr(ezui, "_seen_fixed"):
        return
    _name, _mac, ip = ezui._seen_fixed
    goto(ezui.page, ezui.config, "/network")
    card = ezui.page.locator("#lan")
    if "editing" not in (card.get_attribute("class") or ""):
        card.locator("[data-net-edit]").click()
    row = card.locator(f"table[data-fixed] tr[data-set][data-ip='{ip}']")
    if row.count() == 0:
        return
    row.locator("[data-row-del]").click()
    network_env.save_form(ezui.page, card)


@when("I save the LAN network card")
def save_lan_network_card(ezui: EzuiBrowser) -> None:
    network_env.save_form(ezui.page, ezui.page.locator(_LAN))


@then("that seen device should be a fixed address")
def seen_device_is_fixed(ezui: EzuiBrowser) -> None:
    _name, mac, ip = ezui._seen_fixed
    matches = [
        body
        for body in lab_router.uci_sections("dhcp").values()
        if body.get(".type") == "host" and str(body.get("ip") or "").split("/", 1)[0] == ip
    ]
    assert len(matches) == 1
    assert str(matches[0].get("mac") or "").lower() == mac


@when("I reload the dashboard")
def reload_dashboard(ezui: EzuiBrowser) -> None:
    ezui.page.reload()
    ezui.page.locator("#dash-devices").wait_for(state="visible")


@then("the seen-time filter should still be 15 minutes")
def seen_still_15(ezui: EzuiBrowser) -> None:
    range_input = ezui.page.locator("#dash-devices .seen-range")
    assert range_input.input_value() == "2"
    phrase = ezui.page.locator("#dash-devices .seen-phrase").inner_text()
    assert "15 minutes" in phrase


@when("I wait for a dashboard poll cycle")
def wait_dashboard_poll(ezui: EzuiBrowser) -> None:
    with ezui.page.expect_response(
        lambda response: (
            response.url.split("?")[0].endswith("/dashboard.json") and "devices=1" in response.url
        ),
        timeout=E2E_NETWORK_TIMEOUT_MS,
    ) as response:
        pass
    assert response.value.status == 200
    assert response.value.finished() is None
    payload = response.value.json()
    assert isinstance(payload["seen"], list)
    observation = payload["observation"]
    wan = observation["wan"] or "none"
    ezui.page.wait_for_function(
        """want => document.querySelector('[data-overview]')?.textContent.includes(want)""",
        arg=f"WAN (Internet) IP: {wan}",
    )


@then("the seen-time filter should still match my last change")
def seen_filter_unchanged(ezui: EzuiBrowser) -> None:
    expected = getattr(ezui, "_seen_index", "2")
    value = ezui.page.locator("#dash-devices .seen-range").input_value()
    assert value == expected


def _device_rows(ezui: EzuiBrowser, table: str) -> list[dict]:
    return ezui.page.locator(f"{table} tr[data-ago]").evaluate_all(
        """els => els.map(el => ({
          name: (el.dataset.name || '').trim(),
          mac: (el.dataset.mac || '').trim().toLowerCase(),
          ip: (el.dataset.ip || '').trim(),
          down: Number(el.querySelector('[data-device-speed]')?.dataset?.downBps || 0),
          up: Number(el.querySelector('[data-device-speed]')?.dataset?.upBps || 0),
        }))"""
    )


def _natural_name(value: str) -> tuple:
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part.casefold())
        for part in re.split(r"(\d+)", value)
        if part
    )


def _sort_keys(rows: list[dict], column: str) -> list:
    keys = []
    for row in rows:
        raw = row[column]
        if column == "name":
            key = _natural_name(raw) if raw else None
        elif column == "mac":
            key = raw or None
        elif column == "ip":
            try:
                key = ipaddress.IPv4Address(raw) if raw else None
            except ValueError:
                key = None
        else:
            key = row[column]
        keys.append(key)
    return keys


def _assert_order(ezui: EzuiBrowser, table: str, column: str, descending: bool) -> None:
    keys = _sort_keys(_device_rows(ezui, table), column)
    present = [key for key in keys if key is not None]
    missing = [key for key in keys if key is None]
    assert keys == sorted(present, reverse=descending) + missing


def _click_sort(ezui: EzuiBrowser, table: str, key: str, direction: str) -> None:
    buttons = ezui.page.locator(f"{table} button[data-sort]")
    button = ezui.page.locator(f'{table} button[data-sort="{key}"]')
    button.click()
    assert button.get_attribute("data-sort-dir") == direction
    assert button.locator("xpath=ancestor::th").get_attribute("aria-sort") == direction
    for index in range(buttons.count()):
        item = buttons.nth(index)
        if item.get_attribute("data-sort") == key:
            continue
        assert item.get_attribute("data-sort-dir") is None


def _toggle_sort_columns(ezui: EzuiBrowser, table: str, columns: list[tuple[str, str]]) -> None:
    assert len(_device_rows(ezui, table)) >= 2
    for key, column in columns:
        _click_sort(ezui, table, key, "ascending")
        _assert_order(ezui, table, column, descending=False)
        _click_sort(ezui, table, key, "descending")
        _assert_order(ezui, table, column, descending=True)


@then("dashboard device sorting should order and toggle device, address, down, and up")
def dashboard_device_sort_controls(ezui: EzuiBrowser) -> None:
    _toggle_sort_columns(
        ezui,
        "#clients",
        [("name", "name"), ("ip", "ip"), ("down", "down"), ("up", "up")],
    )


@when("I sort dashboard devices by address")
def sort_dashboard_devices_by_address(ezui: EzuiBrowser) -> None:
    _click_sort(ezui, "#clients", "ip", "ascending")


@then("dashboard device sorting should be preserved after the poll")
def dashboard_sort_preserved(ezui: EzuiBrowser) -> None:
    button = ezui.page.locator('#clients button[data-sort="ip"]')
    assert button.get_attribute("data-sort-dir") == "ascending"
    assert button.locator("xpath=ancestor::th").get_attribute("aria-sort") == "ascending"
    _assert_order(ezui, "#clients", "ip", descending=False)


@then("seen device sorting should order and toggle name, MAC, and address")
def network_seen_sort_controls(ezui: EzuiBrowser) -> None:
    table = f"{_LAN} table[data-seen]"
    _toggle_sort_columns(
        ezui,
        table,
        [("name", "name"), ("mac", "mac"), ("ip", "ip")],
    )
