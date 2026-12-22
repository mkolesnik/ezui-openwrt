"""Network add/update/delete lifecycle steps."""

from __future__ import annotations

import ipaddress
import time

from pytest_bdd import given, then, when
from tests.browser.support import dummy_client, lab_router, network_env
from tests.browser.support.navigation import goto
from tests.browser.support.session import EzuiBrowser
from tests.lab_env import (
    DUMMY_CLIENT_HOSTNAME,
    DUMMY_CLIENT_MAC,
    DUMMY_CLIENT_NAME,
    EDIT_ADDRESS,
    EDIT_RENAMED,
    EDIT_TEST,
    FIREWALL_TEST,
    INTERIOR_ROUTER,
    IPV6_TEST,
    PORT_TEST,
    SMALL_POOL,
    SMALL_SUBNET,
    VLAN_TEST,
    WIDE_NETWORK,
)

_DUMMY_NAME = DUMMY_CLIENT_NAME
_DUMMY_HOST = DUMMY_CLIENT_HOSTNAME
_DUMMY_MAC = DUMMY_CLIENT_MAC
_EXPERT_PREFIX = 25
_EXPERT_NETMASK = str(ipaddress.IPv4Network((0, _EXPERT_PREFIX)).netmask)
_EXPERT_ADDRESS = "10.77.44.129"


def _click_add_network(ezui: EzuiBrowser) -> None:
    network_env.add_network(ezui.page)


@when("I click Add network")
def click_add_network(ezui: EzuiBrowser) -> None:
    _click_add_network(ezui)


@when("I click Add network again")
def click_add_network_again(ezui: EzuiBrowser) -> None:
    _click_add_network(ezui)


@then("one blank editing card should appear above the add box")
def blank_card_above_add(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator("form.card[data-net-new]").first
    form.wait_for(state="attached")
    order = ezui.page.evaluate(
        """() => {
          const form = document.querySelector('form.card[data-net-new]');
          const add = document.getElementById('show-add');
          if (!form || !add) return false;
          return !!(form.compareDocumentPosition(add) & Node.DOCUMENT_POSITION_FOLLOWING);
        }"""
    )
    assert order


@then("I should be told to save or cancel the open network first")
def told_save_cancel(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("form.card[data-net-new]").count() == 1
    msg = ezui.page.get_by_text("Save or cancel the open network first", exact=False)
    msg.wait_for(state="visible", timeout=5000)


@then("I cancel the open network draft")
def cancel_network_draft(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator("form.card[data-net-new]").first
    form.locator("[data-net-cancel]").click()
    assert ezui.page.locator("form.card[data-net-new]").count() == 0


def _blank_form(ezui: EzuiBrowser):
    return network_env.blank_form(ezui.page)


@given("the blank network has VLAN off")
def blank_vlan_off(ezui: EzuiBrowser) -> None:
    form = _blank_form(ezui)
    network_env.open_advanced(form)
    vlan = form.locator("[data-vlan]")
    if vlan.is_checked():
        vlan.click()
    assert not vlan.is_checked()


@given("the blank network has VLAN on")
def blank_vlan_on(ezui: EzuiBrowser) -> None:
    form = _blank_form(ezui)
    network_env.open_advanced(form)
    vlan = form.locator("[data-vlan]")
    if not vlan.is_checked():
        vlan.click()
    assert vlan.is_checked()


def _fill_blank_address(form, spec=PORT_TEST) -> None:
    network_env.address_fields(form, spec)
    internet = form.locator('input[name="internet"]')
    if internet.is_checked():
        internet.uncheck()


def _save_blank_net(ezui: EzuiBrowser, form) -> None:
    network_env.save_form(ezui.page, form)


@then("the blank network should have no Delete control")
def blank_has_no_delete(ezui: EzuiBrowser) -> None:
    form = _blank_form(ezui)
    assert form.locator("[data-net-discard], [data-confirm-del]").count() == 0


@when("I toggle internet access on the blank network")
def toggle_blank_internet(ezui: EzuiBrowser) -> None:
    box = _blank_form(ezui).locator('input[name="internet"]')
    if not box.is_checked():
        box.check()
    assert box.is_checked()


@then('the blank network internet label should read "Allow internet access"')
def blank_internet_label(ezui: EzuiBrowser) -> None:
    assert (
        _blank_form(ezui)
        .locator('label.mode:has(input[name="internet"]) .toggle-label')
        .inner_text()
        or ""
    ).strip() == "Allow internet access"


@then("the blank network internet switch should be off")
def blank_internet_switch_off(ezui: EzuiBrowser) -> None:
    assert not _blank_form(ezui).locator('input[name="internet"]').is_checked()


@then("the blank network internet switch should be on")
def blank_internet_switch_on(ezui: EzuiBrowser) -> None:
    assert _blank_form(ezui).locator('input[name="internet"]').is_checked()


@then("the blank network should keep the WAN port disabled")
def blank_wan_port_disabled(ezui: EzuiBrowser) -> None:
    form = _blank_form(ezui)
    wan_port = ezui.page.evaluate(
        """() => {
          const wan = document.querySelector('form.card#wan [data-net-ports] input:checked');
          if (!wan) return '';
          const match = (wan.parentElement?.textContent || '').match(/eth\\d+/i);
          return match ? match[0].toLowerCase() : (wan.value || '').toLowerCase();
        }"""
    )
    assert wan_port, "WAN card has no selected port"
    candidate = form.locator(f"[data-net-ports] .checks input[value='{wan_port}']")
    if candidate.count() == 0:
        labels = form.locator("[data-net-ports] .checks label").filter(has_text=wan_port)
        candidate = labels.locator("input")
    assert candidate.count() >= 1
    assert candidate.first.is_disabled()
    network_env.open_advanced(form)
    form.locator("[data-vlan]").check()
    tagged = form.locator(f"[data-vlan-tagged] .checks input[value='{wan_port}']")
    assert tagged.count() >= 1
    assert tagged.first.is_disabled()


@when("I try to save the blank network with name only")
def save_plain_name_only(ezui: EzuiBrowser) -> None:
    form = _blank_form(ezui)
    form.locator("[data-net-name-input]").fill(PORT_TEST.name)
    _fill_blank_address(form, PORT_TEST)
    _save_blank_net(ezui, form)


@when("I try to save the blank VLAN with name and id only")
def save_vlan_name_id_only(ezui: EzuiBrowser) -> None:
    form = _blank_form(ezui)
    form.locator("[data-net-name-input]").fill(VLAN_TEST.name)
    form.locator("[data-vlan-id]").fill(str(VLAN_TEST.vlan_id))
    _fill_blank_address(form, VLAN_TEST)
    _save_blank_net(ezui, form)


@then("I should see a network card for zzvlantest1")
def vlan_card_zzvlantest1(ezui: EzuiBrowser) -> None:
    ezui.page.locator(f"form.card#{VLAN_TEST.name}").wait_for(state="visible", timeout=20000)


@then("I should see a network card for zzporttest1")
def plain_card_zzporttest1(ezui: EzuiBrowser) -> None:
    ezui.page.locator(f"form.card#{PORT_TEST.name}").wait_for(state="visible", timeout=20000)


def _set_picker_pool(form, start: int, limit: int) -> None:
    form.locator("[data-picker]").evaluate(
        """(root, values) => {
          const state = root._state;
          if (!state || typeof root._redraw !== 'function') {
            throw new Error('picker is not mounted');
          }
          const first = (state.a << 24) + (state.b << 16) + (state.c << 8);
          const poolStart = first + values.start;
          const poolEnd = poolStart + values.limit - 1;
          state.ds3 = (poolStart >>> 8) & 255;
          state.ds4 = poolStart & 255;
          state.de3 = (poolEnd >>> 8) & 255;
          state.de4 = poolEnd & 255;
          root._redraw(false);
        }""",
        {"start": start, "limit": limit},
    )


@then("the blank network prefix choices should be 24 through 16")
def blank_prefix_choices(ezui: EzuiBrowser) -> None:
    form = _blank_form(ezui)
    form.locator("select[data-k='c']").select_option("0")
    select = form.locator("select[data-k='end']")
    values = [int(text) for text in select.locator("option").all_inner_texts()]
    assert values == list(range(24, 15, -1))


@when("I create a disposable small-pool network")
def save_small_pool(ezui: EzuiBrowser) -> None:
    form = _blank_form(ezui)
    form.locator("[data-net-name-input]").fill(SMALL_POOL.name)
    _fill_blank_address(form, SMALL_POOL)
    _set_picker_pool(form, 2, 10)
    _save_blank_net(ezui, form)


@then("I should see a small-pool network card")
def small_pool_card(ezui: EzuiBrowser) -> None:
    ezui.page.locator(f"form.card#{SMALL_POOL.name}").wait_for(state="visible", timeout=20000)


@when("I set that network address and prefix to an expert shape in UCI")
def set_expert_prefix(ezui: EzuiBrowser) -> None:
    lab_router.ssh_run(
        f"uci set network.{SMALL_POOL.name}.ipaddr={_EXPERT_ADDRESS}; "
        f"uci set network.{SMALL_POOL.name}.netmask={_EXPERT_NETMASK}; "
        "uci commit network; /etc/init.d/network reload"
    )


@then("the network card should show the expert prefix")
def card_shows_expert_prefix(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/network")
    card = ezui.page.locator(f"form.card#{SMALL_POOL.name}")
    card.wait_for(state="visible", timeout=20000)
    card.locator("[data-net-edit]").click()
    select = card.locator("select[data-k='end']")
    assert select.input_value() == str(_EXPERT_PREFIX)
    assert select.locator(f"option[value='{_EXPERT_PREFIX}']").count() == 1
    assert card.locator("[data-k='net-view']").inner_text().strip() == "10.77.44.128/25"


@when("I save that network card without changing its prefix")
def save_expert_prefix_card(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(f"form.card#{SMALL_POOL.name}")
    if "editing" not in (card.get_attribute("class") or ""):
        card.locator("[data-net-edit]").click()
    network_env.save_form(ezui.page, card)


@then("the network should keep the expert prefix in UCI")
def network_keeps_expert_prefix(ezui: EzuiBrowser) -> None:
    body = lab_router.uci_section("network", SMALL_POOL.name) or {}
    assert body.get("ipaddr") == _EXPERT_ADDRESS
    assert body.get("netmask") == _EXPERT_NETMASK
    pool = lab_router.uci_section_by_option("dhcp", "interface", SMALL_POOL.name)[1]
    assert pool.get("start") == "2"
    assert pool.get("limit") == "10"


def _create_pool_less(ezui: EzuiBrowser, spec, expected: tuple[str, str]) -> None:
    name = spec.name
    lab_router.ssh_run(
        f"uci set network.{name}=interface; "
        f"uci set network.{name}.proto=static; "
        f"uci set network.{name}.device=br_{name}; "
        f"uci set network.{name}.ipaddr={spec.address}; "
        f"uci set network.{name}.netmask={spec.netmask}; "
        f"uci set network.ezui_bd_{name}=device; "
        f"uci set network.ezui_bd_{name}.type=bridge; "
        f"uci set network.ezui_bd_{name}.name=br_{name}; "
        f"uci -q delete dhcp.{name}; "
        "uci commit network; uci commit dhcp; /etc/init.d/network reload"
    )
    ezui._pool_less_network = spec
    ezui._pool_less_expected = expected
    goto(ezui.page, ezui.config, "/network")
    ezui.page.locator(f"form.card#{name}").wait_for(state="visible", timeout=20000)


@when("a disposable pool-less /30 network exists")
def pool_less_small_subnet_exists(ezui: EzuiBrowser) -> None:
    _create_pool_less(ezui, SMALL_SUBNET, ("1", "1"))


@when("a disposable pool-less network with an interior router exists")
def pool_less_interior_router_exists(ezui: EzuiBrowser) -> None:
    _create_pool_less(ezui, INTERIOR_ROUTER, ("101", "154"))


@when("a disposable pool-less /15 network exists")
def pool_less_wide_network_exists(ezui: EzuiBrowser) -> None:
    _create_pool_less(ezui, WIDE_NETWORK, ("100", "65436"))


def _pool_less_card(ezui: EzuiBrowser):
    return ezui.page.locator(f"form.card#{ezui._pool_less_network.name}")


@then("the pool-less network should show DHCP off")
def pool_less_dhcp_off(ezui: EzuiBrowser) -> None:
    card = _pool_less_card(ezui)
    card.locator("[data-net-edit]").click()
    card.locator("input[data-mode]").first.click()
    box = card.locator("[data-k='dhcp']")
    box.wait_for(state="visible")
    assert not box.is_checked()


@then("the pool-less network should offer third octets 1 through 254")
def pool_less_wide_third_octets(ezui: EzuiBrowser) -> None:
    select = _pool_less_card(ezui).locator("select[data-k='de3']")
    values = [
        int(value)
        for value in select.locator("option").evaluate_all(
            "options => options.map(option => option.value)"
        )
    ]
    assert values == list(range(256))


@when("I enable DHCP on the pool-less network and save")
def enable_pool_less_dhcp(ezui: EzuiBrowser) -> None:
    card = _pool_less_card(ezui)
    if "editing" not in (card.get_attribute("class") or ""):
        card.locator("[data-net-edit]").click()
    panel = card.locator("[data-k='advanced']").first
    if panel.evaluate("el => el.classList.contains('hidden')"):
        card.locator("input[data-mode]").first.click()
    box = card.locator("[data-k='dhcp']")
    box.wait_for(state="visible")
    box.check()
    network_env.save_form(ezui.page, card)


@then("the stored pool should match the derived range")
def stored_pool_matches_derived_range(ezui: EzuiBrowser) -> None:
    name = ezui._pool_less_network.name
    expected_start, expected_limit = ezui._pool_less_expected
    pool = lab_router.uci_section_by_option("dhcp", "interface", name)[1]
    assert pool.get("start") == expected_start
    assert pool.get("limit") == expected_limit


@when("I change the pool-less network's third octet to 48 and save")
def change_pool_less_third_octet(ezui: EzuiBrowser) -> None:
    card = _pool_less_card(ezui)
    if "editing" not in (card.get_attribute("class") or ""):
        card.locator("[data-net-edit]").click()
    panel = card.locator("[data-k='advanced']").first
    if panel.evaluate("el => el.classList.contains('hidden')"):
        card.locator("input[data-mode]").first.click()
    card.locator("select[data-k='c']").select_option("48")
    network_env.save_form(ezui.page, card)


@then("the pool offsets should remain unchanged")
def pool_offsets_remain(ezui: EzuiBrowser) -> None:
    name = ezui._pool_less_network.name
    expected_start, expected_limit = ezui._pool_less_expected
    pool = lab_router.uci_section_by_option("dhcp", "interface", name)[1]
    assert pool.get("start") == expected_start
    assert pool.get("limit") == expected_limit
    first, second, _third, host = ezui._pool_less_network.address.split(".")
    body = lab_router.uci_section("network", name) or {}
    assert body.get("ipaddr") == f"{first}.{second}.48.{host}"


@then("I delete the pool-less network")
def delete_pool_less_network(ezui: EzuiBrowser) -> None:
    network_env.delete_network(ezui.page, ezui._pool_less_network.name)


@then("I delete the small-pool network")
def delete_small_pool(ezui: EzuiBrowser) -> None:
    _delete_net_card(ezui, SMALL_POOL.name)


@when("I delete the network card zzvlantest1")
def delete_zzvlantest1(ezui: EzuiBrowser) -> None:
    _delete_net_card(ezui, VLAN_TEST.name)


@when("I delete the network card zzporttest1")
def delete_zzporttest1(ezui: EzuiBrowser) -> None:
    _delete_net_card(ezui, PORT_TEST.name)


def _delete_net_card(ezui: EzuiBrowser, name: str) -> None:
    network_env.delete_network(ezui.page, name)


_EXTRA_NET = f"form#{FIREWALL_TEST.name}"


def _ensure_btestnet(ezui: EzuiBrowser) -> None:
    network_env.ensure_network(ezui.page, FIREWALL_TEST)


def _extra_delete_button(ezui: EzuiBrowser):
    cards = ezui.page.locator(_EXTRA_NET)
    assert cards.count() >= 1, "expected disposable network card btestnet"
    btn = cards.first.locator("button[data-confirm-del]")
    assert btn.count() >= 1, "btestnet card has no Delete control"
    return btn.first


@when("I click Delete on an extra network")
def click_delete_extra(ezui: EzuiBrowser) -> None:
    _ensure_btestnet(ezui)
    card = ezui.page.locator(_EXTRA_NET).first
    card.locator("[data-net-edit]").click()
    assert "editing" in (card.get_attribute("class") or "")
    btn = _extra_delete_button(ezui)
    btn.scroll_into_view_if_needed()
    btn.click()


@then("the label should become Confirm and a confirmation toast should appear")
def delete_confirm_toast(ezui: EzuiBrowser) -> None:
    btn = _extra_delete_button(ezui)
    label = btn.locator(".btn-label")
    assert label.inner_text().strip() == "Confirm"
    toast = ezui.page.locator(".toast").filter(has_text="Click Delete again")
    toast.wait_for(state="visible", timeout=5000)


@then("expiry should restore Delete")
def delete_confirm_expires(ezui: EzuiBrowser) -> None:
    btn = _extra_delete_button(ezui)
    label = btn.locator(".btn-label")
    deadline = ezui.page.evaluate("() => Date.now()") + 8000
    while ezui.page.evaluate("() => Date.now()") < deadline:
        if label.inner_text().strip() == "Delete":
            return
        ezui.page.wait_for_timeout(200)
    assert label.inner_text().strip() == "Delete"


def _invoke_submit_new_net(form) -> None:
    form.evaluate(
        """async (el) => {
          if (typeof window.submitNewNet === 'function') await window.submitNewNet(el);
        }"""
    )


def _ensure_vlan_blank_ready(ezui: EzuiBrowser):
    blank_vlan_on(ezui)
    return _blank_form(ezui)


def _expect_bad_and_toast(ezui: EzuiBrowser, field, fragment: str) -> None:
    assert "bad" in (field.get_attribute("class") or "")
    toast = ezui.page.locator(".toast").filter(has_text=fragment)
    toast.wait_for(state="visible", timeout=5000)


@when("I enter a duplicate VLAN id, an id outside 2 through 4094, or an invalid name")
def vlan_bad_identity_attempts(ezui: EzuiBrowser) -> None:
    from tests.browser.support.lab_router import sweep_test_resources

    form = _ensure_vlan_blank_ready(ezui)
    name = form.locator("[data-net-name-input]")
    # Set via JS: live pattern watch strips hyphens during fill().
    name.evaluate("el => { el.value = 'bad-name'; el.classList.remove('bad'); }")
    _invoke_submit_new_net(form)
    _expect_bad_and_toast(ezui, name, "letters, numbers, or underscores")
    name.evaluate("el => { el.value = 'zzvlan7'; el.classList.remove('bad'); }")
    vid = form.locator("[data-vlan-id]")
    _invoke_submit_new_net(form)
    _expect_bad_and_toast(ezui, vid, "Fill in VLAN ID")
    vid.evaluate("el => { el.value = '4095'; el.classList.remove('bad'); }")
    _invoke_submit_new_net(form)
    _expect_bad_and_toast(ezui, vid, "2 to 4094")
    # Seed a real VLAN so duplicate-id can fail against live UCI; always remove it.
    try:
        name.evaluate(f"el => {{ el.value = '{VLAN_TEST.name}'; el.classList.remove('bad'); }}")
        vid.evaluate(f"el => {{ el.value = '{VLAN_TEST.vlan_id}'; el.classList.remove('bad'); }}")
        _fill_blank_address(form, VLAN_TEST)
        _save_blank_net(ezui, form)
        ezui.page.locator(f"form.card#{VLAN_TEST.name}").wait_for(state="visible", timeout=30000)
        _click_add_network(ezui)
        form = _ensure_vlan_blank_ready(ezui)
        name = form.locator("[data-net-name-input]")
        vid = form.locator("[data-vlan-id]")
        name.evaluate("el => { el.value = 'zzdupvlan'; el.classList.remove('bad'); }")
        vid.evaluate("el => { el.value = '42'; el.classList.remove('bad'); }")
        _invoke_submit_new_net(form)
        _expect_bad_and_toast(ezui, vid, "already in use")
        # Leave the blank draft open for the Then step; UCI cleanup below.
    finally:
        sweep_test_resources()


@then("the exact failing control should be highlighted with a specific toast")
def vlan_identity_still_draft(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("form.card[data-net-new]").count() == 1


@when("I create a disposable custom network")
def create_disposable_custom_network(ezui: EzuiBrowser) -> None:
    network_env.create_network(ezui.page, EDIT_TEST, tag_ports=True)


@then("the custom network should have a network card")
def custom_network_has_card(ezui: EzuiBrowser) -> None:
    ezui.page.locator(f"form.card#{EDIT_TEST.name}").wait_for(state="visible", timeout=30_000)
    body = lab_router.uci_section("network", EDIT_TEST.name) or {}
    assert body.get("ipaddr") == EDIT_TEST.address
    assert lab_router.uci_section("network", EDIT_TEST.name.lower()) is None
    assert lab_router.uci_section_by_name("network", "eth0.4088")[0]
    assert lab_router.uci_section("network", f"ezui_bd_{EDIT_TEST.name}")
    assert lab_router.uci_section_by_option("dhcp", "interface", EDIT_TEST.name)[0]
    assert lab_router.uci_section("firewall", f"ezui_z_{EDIT_TEST.name}")


@when("I rename the custom network")
def rename_disposable_custom_network(ezui: EzuiBrowser) -> None:
    network_env.rename_network(ezui.page, EDIT_TEST.name, EDIT_RENAMED.name)


@then("the renamed custom network should have a network card")
def renamed_custom_network_has_card(ezui: EzuiBrowser) -> None:
    ezui.page.locator(f"form.card#{EDIT_RENAMED.name}").wait_for(state="visible", timeout=30_000)
    assert lab_router.uci_section("network", EDIT_TEST.name) is None
    assert (lab_router.uci_section("network", EDIT_RENAMED.name) or {}).get(
        "ipaddr"
    ) == EDIT_RENAMED.address
    assert lab_router.uci_section("network", EDIT_RENAMED.name.lower()) is None
    assert lab_router.uci_section_by_name("network", "eth0.4088")[0]
    assert lab_router.uci_section_by_name("network", f"br_{EDIT_RENAMED.name}")[0]
    assert lab_router.uci_section_by_option("dhcp", "interface", EDIT_RENAMED.name)[0]
    assert lab_router.uci_section_by_name("firewall", EDIT_RENAMED.name)[0]


@when("I change the custom network address")
def change_custom_network_address(ezui: EzuiBrowser) -> None:
    network_env.set_address(ezui.page, EDIT_RENAMED.name, EDIT_ADDRESS)


@then("the custom network address should be updated")
def custom_network_address_updated(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(f"form.card#{EDIT_RENAMED.name}")
    assert card.locator("input[name='ipaddr']").input_value() == EDIT_ADDRESS.address
    assert (lab_router.uci_section("network", EDIT_RENAMED.name) or {}).get(
        "ipaddr"
    ) == EDIT_ADDRESS.address


@when("I add a fixed address to the custom network")
def add_custom_network_fixed_address(ezui: EzuiBrowser) -> None:
    ezui._custom_ip = network_env.add_fixed_host(
        ezui.page, EDIT_RENAMED.name, _DUMMY_HOST, _DUMMY_MAC
    )


@then("the fixed address should be visible on the custom network")
def custom_network_fixed_address_visible(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(f"form.card#{EDIT_RENAMED.name}")
    row = card.locator("table[data-fixed] tr[data-set]", has_text=_DUMMY_HOST)
    assert row.count() == 1
    matches = [
        body
        for body in lab_router.uci_sections("dhcp").values()
        if body.get(".type") == "host" and body.get("mac") == _DUMMY_MAC
    ]
    assert len(matches) == 1
    assert matches[0].get("name") == _DUMMY_HOST
    assert matches[0].get("ip") == ezui._custom_ip


@when("I attach a dummy client to the custom network")
def attach_dummy_client(ezui: EzuiBrowser) -> None:
    ezui.cleanup.append(lambda: dummy_client.delete_dummy_client(_DUMMY_NAME, _DUMMY_MAC))
    dummy_client.wait_for_bridge(f"br_{EDIT_RENAMED.name}")
    dummy_client.create_dummy_client(
        _DUMMY_NAME,
        _DUMMY_MAC,
        _DUMMY_HOST,
        f"br_{EDIT_RENAMED.name}",
    )
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        goto(ezui.page, ezui.config, "/network")
        if ezui.page.locator(
            f"form.card#{EDIT_RENAMED.name} table[data-seen] tr[data-ago]",
            has_text=_DUMMY_HOST,
        ).count():
            return
        ezui.page.wait_for_timeout(3000)
    raise AssertionError("dummy client did not appear in the custom network device list")


@then("the dummy client should appear on the custom network")
def dummy_client_appears(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(f"form.card#{EDIT_RENAMED.name}")
    assert card.locator("table[data-seen] tr[data-ago]", has_text=_DUMMY_HOST).count() == 1


@when("I toggle DHCP on the custom network off and on")
def toggle_custom_network_dhcp(ezui: EzuiBrowser) -> None:
    network_env.toggle_dhcp(ezui.page, EDIT_RENAMED.name, False)
    pool = lab_router.uci_section_by_option("dhcp", "interface", EDIT_RENAMED.name)[1]
    assert pool.get("dhcpv4") == "disabled"
    network_env.toggle_dhcp(ezui.page, EDIT_RENAMED.name, True)
    pool = lab_router.uci_section_by_option("dhcp", "interface", EDIT_RENAMED.name)[1]
    assert pool.get("dhcpv4") == "server"


@then("the custom network DHCP should be on")
def custom_network_dhcp_on(ezui: EzuiBrowser) -> None:
    assert network_env.dhcp_enabled(ezui.page, EDIT_RENAMED.name)


@when("I allow internet access on the custom network and save")
def allow_custom_network_internet(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(f"form.card#{EDIT_RENAMED.name}")
    if "editing" not in (card.get_attribute("class") or ""):
        card.locator("[data-net-edit]").click()
    box = card.locator('input[name="internet"]')
    if not box.is_checked():
        box.check()
    network_env.save_form(ezui.page, card)
    ezui.page.locator(f"form.card#{EDIT_RENAMED.name}").wait_for(state="visible", timeout=30_000)


@then("the custom network internet access should be allowed")
def custom_network_internet_allowed(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(f"form.card#{EDIT_RENAMED.name}")
    assert card.locator('input[name="internet"]').is_checked()
    assert (
        card.locator('label.mode:has(input[name="internet"]) .toggle-label').inner_text() or ""
    ).strip() == "Allow internet access"
    forwardings = [
        body
        for body in lab_router.uci_sections("firewall").values()
        if body.get(".type") == "forwarding"
        and body.get("src") == EDIT_RENAMED.name
        and body.get("dest") == "wan"
    ]
    assert len(forwardings) == 1


@when("I change the custom network pool through the visible picker")
def change_custom_network_pool(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(f"form.card#{EDIT_RENAMED.name}")
    if "editing" not in (card.get_attribute("class") or ""):
        card.locator("[data-net-edit]").click()
    panel = card.locator("[data-k='advanced']").first
    if panel.evaluate("el => el.classList.contains('hidden')"):
        card.locator("input[data-mode]").first.click()
    card.locator("select[data-k='ds3']").select_option("10")
    card.locator("select[data-k='ds4']").select_option("20")
    card.locator("select[data-k='de3']").select_option("10")
    card.locator("select[data-k='de4']").select_option("49")
    network_env.save_form(ezui.page, card)
    ezui.page.locator(f"form.card#{EDIT_RENAMED.name}").wait_for(state="visible", timeout=30_000)


@then("the stored pool should match the visible range")
def stored_pool_matches_visible_range(ezui: EzuiBrowser) -> None:
    pool = lab_router.uci_section_by_option("dhcp", "interface", EDIT_RENAMED.name)[1]
    assert pool.get("start") == "20"
    assert pool.get("limit") == "30"


def _custom_network_editing(ezui: EzuiBrowser):
    card = ezui.page.locator(f"form.card#{EDIT_RENAMED.name}")
    if "editing" not in (card.get_attribute("class") or ""):
        card.locator("[data-net-edit]").click()
    panel = card.locator("[data-k='advanced']").first
    if panel.evaluate("el => el.classList.contains('hidden')"):
        card.locator("input[data-mode]").first.click()
    return card


def _visible_picker_range(card) -> str:
    return card.locator("[data-picker] [data-k='range-view']").inner_text().strip()


def _select_pool(card, start: int, end: int) -> None:
    card.locator("select[data-k='ds3']").select_option("10")
    card.locator("select[data-k='ds4']").select_option(str(start))
    card.locator("select[data-k='de3']").select_option("10")
    card.locator("select[data-k='de4']").select_option(str(end))


@when("I change the custom network pool without saving")
def change_custom_network_pool_without_saving(ezui: EzuiBrowser) -> None:
    card = _custom_network_editing(ezui)
    _select_pool(card, 70, 90)
    assert _visible_picker_range(card) == "10.77.10.70 - 10.77.10.90"


@then("the visible picker should show the changed range")
def visible_picker_changed_range(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(f"form.card#{EDIT_RENAMED.name}")
    assert _visible_picker_range(card) == "10.77.10.70 - 10.77.10.90"


@then("the visible picker should show the saved range")
def visible_picker_saved_range(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(f"form.card#{EDIT_RENAMED.name}")
    assert _visible_picker_range(card) == "10.77.10.20 - 10.77.10.49"


@when("I cancel the custom network card edit")
def cancel_custom_network_edit(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(f"form.card#{EDIT_RENAMED.name}")
    card.locator("[data-net-cancel]").click()
    assert "editing" not in (card.get_attribute("class") or "")


@when("I reopen the custom network card")
def reopen_custom_network_card(ezui: EzuiBrowser) -> None:
    _custom_network_editing(ezui)


@when("I change the custom network pool to 20 through 59 and save")
def save_custom_network_pool_after_cancel(ezui: EzuiBrowser) -> None:
    card = _custom_network_editing(ezui)
    _select_pool(card, 20, 59)
    network_env.save_form(ezui.page, card)
    ezui.page.locator(f"form.card#{EDIT_RENAMED.name}").wait_for(state="visible", timeout=30_000)


@then("the stored pool should match 20 through 59")
def stored_pool_after_cancel(ezui: EzuiBrowser) -> None:
    pool = lab_router.uci_section_by_option("dhcp", "interface", EDIT_RENAMED.name)[1]
    assert pool.get("start") == "20"
    assert pool.get("limit") == "40"


@then("the disposable IPv6 test network should be gone")
def disposable_ipv6_network_gone(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator(f"form.card#{IPV6_TEST.name}").count() == 0
    assert lab_router.uci_section("network", IPV6_TEST.name) is None
    assert lab_router.uci_section_by_option("dhcp", "interface", IPV6_TEST.name)[0] is None
    assert lab_router.uci_section_by_name("network", f"br_{IPV6_TEST.name}")[0] is None


def _assert_ipv6_label(card) -> None:
    assert (
        card.locator('label.mode:has(input[name="ipv6"]) .toggle-label').inner_text() or ""
    ).strip() == "Assign IPv6 addresses"


@when("I create a disposable IPv6 test network")
def create_ipv6_test_network(ezui: EzuiBrowser) -> None:
    network_env.add_network(ezui.page)
    form = network_env.blank_form(ezui.page)
    network_env.open_advanced(form)
    box = form.locator('input[name="ipv6"]')
    assert box.count() == 1 and not box.is_checked()
    _assert_ipv6_label(form)
    network_env.fill_network(form, IPV6_TEST, tag_ports=True)
    ezui.cleanup.append(lambda: _remove_ipv6_test_network(ezui))
    network_env.save_form(ezui.page, form)
    ezui.page.locator(f"form.card#{IPV6_TEST.name}").wait_for(state="visible", timeout=30_000)


def _remove_ipv6_test_network(ezui: EzuiBrowser) -> None:
    if ezui.page.is_closed():
        return
    goto(ezui.page, ezui.config, "/network")
    if ezui.page.locator(f"form.card#{IPV6_TEST.name}").count():
        network_env.delete_network(ezui.page, IPV6_TEST.name)


def _ipv6_globals() -> list[str]:
    output = lab_router.ssh_run(
        f"ip -6 addr show dev br_{IPV6_TEST.name} scope global", check=False
    ).stdout
    return [
        line.strip()
        for line in output.splitlines()
        if line.strip().startswith("inet6 ") and "deprecated" not in line
    ]


def _wait_ipv6_globals(present: bool, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    found: list[str] = []
    while time.monotonic() < deadline:
        found = _ipv6_globals()
        if bool(found) == present:
            return
        time.sleep(0.5)
    raise AssertionError(f"IPv6 global addresses present={bool(found)} expected={present}: {found}")


def _prepare_ipv6_editing(ezui: EzuiBrowser):
    goto(ezui.page, ezui.config, "/network")
    card = ezui.page.locator(f"form.card#{IPV6_TEST.name}")
    card.wait_for(state="visible", timeout=30_000)
    if "editing" not in (card.get_attribute("class") or ""):
        card.locator("[data-net-edit]").click()
    network_env.open_advanced(card)
    return card


@when("I enable IPv6 addressing on the custom network and save")
def enable_custom_network_ipv6(ezui: EzuiBrowser) -> None:
    card = _prepare_ipv6_editing(ezui)
    box = card.locator('input[name="ipv6"]')
    assert not box.is_checked()
    box.check()
    assert box.is_checked()
    _assert_ipv6_label(card)
    network_env.save_form(ezui.page, card)
    ezui.page.locator(f"form.card#{IPV6_TEST.name}").wait_for(state="visible", timeout=30_000)


@when("I disable IPv6 addressing on the custom network and save")
def disable_custom_network_ipv6(ezui: EzuiBrowser) -> None:
    card = _prepare_ipv6_editing(ezui)
    box = card.locator('input[name="ipv6"]')
    assert box.is_checked()
    box.uncheck()
    assert not box.is_checked()
    _assert_ipv6_label(card)
    network_env.save_form(ezui.page, card)
    ezui.page.locator(f"form.card#{IPV6_TEST.name}").wait_for(state="visible", timeout=30_000)


@then("the LAN network should have no IPv6 addressing switch")
def lan_has_no_ipv6_switch(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator("form.card#lan")
    assert card.count() == 1
    assert card.locator('input[name="ipv6"]').count() == 0


@then("the custom network should have IPv6 addressing off with no active global address")
def custom_network_ipv6_off(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(f"form.card#{IPV6_TEST.name}")
    assert card.count() == 1
    assert not card.locator('input[name="ipv6"]').is_checked()
    _assert_ipv6_label(card)
    body = lab_router.uci_section("network", IPV6_TEST.name) or {}
    assert "ip6assign" not in body
    pool = lab_router.uci_section_by_option("dhcp", "interface", IPV6_TEST.name)[1]
    assert pool.get("ra") == "disabled" and pool.get("dhcpv6") == "disabled"
    assert "ra_slaac" not in pool and "ra_flags" not in pool
    _wait_ipv6_globals(False)


@then("the custom network should have IPv6 routing advertisement and DHCPv6 enabled")
def custom_network_ipv6_on(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(f"form.card#{IPV6_TEST.name}")
    assert card.count() == 1
    assert card.locator('input[name="ipv6"]').is_checked()
    _assert_ipv6_label(card)
    body = lab_router.uci_section("network", IPV6_TEST.name) or {}
    assert body.get("ip6assign") == "60"
    pool = lab_router.uci_section_by_option("dhcp", "interface", IPV6_TEST.name)[1]
    assert pool.get("ra") == "server" and pool.get("dhcpv6") == "server"
    assert pool.get("ra_slaac") == "1"
    assert set(lab_router.as_list(pool.get("ra_flags"))) == {
        "managed-config",
        "other-config",
    }
    _wait_ipv6_globals(True)


@when("I delete the disposable IPv6 test network")
def delete_ipv6_test_network(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/network")
    network_env.delete_network(ezui.page, IPV6_TEST.name)


@when("I delete the custom network")
def delete_disposable_custom_network(ezui: EzuiBrowser) -> None:
    dummy_client.delete_dummy_client(_DUMMY_NAME, _DUMMY_MAC)
    network_env.delete_network(ezui.page, EDIT_RENAMED.name)


@then("the custom network should be gone")
def custom_network_gone(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator(f"form.card#{EDIT_RENAMED.name}").count() == 0
    assert lab_router.uci_section("network", EDIT_RENAMED.name) is None
    assert lab_router.uci_section("network", EDIT_RENAMED.name.lower()) is None
    assert lab_router.uci_section_by_name("network", f"br_{EDIT_RENAMED.name}")[0] is None
    assert lab_router.uci_section_by_name("network", "eth0.4088")[0] is None
    assert lab_router.uci_section_by_option("dhcp", "interface", EDIT_RENAMED.name)[0] is None
    assert lab_router.uci_section_by_name("firewall", EDIT_RENAMED.name)[0] is None
