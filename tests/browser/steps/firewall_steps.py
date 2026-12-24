"""Live checks that firewall rules and fixed addresses persist, then get removed."""

from __future__ import annotations

import time

from pytest_bdd import then, when
from tests.browser.support import lab_router, network_env
from tests.browser.support.navigation import goto
from tests.browser.support.session import EzuiBrowser
from tests.lab_env import FIREWALL_TEST
from tests.timeouts import BROWSER_TIMEOUT_MS, E2E_NETWORK_TIMEOUT_MS, E2E_NETWORK_TIMEOUT_S

_STATE: dict[str, str] = {}

_NET = FIREWALL_TEST.name
_ZONE_RULE = "ezuibtestrule"
_DEVICE_RULE = "ezuibtestdevice"
_GLOBAL_RULE = "ezuibtestglobal"
_LAN_RULE = "ezuibtestlan"
_HOST_A = "btesthost"
_HOST_B = "btesthost2"
_LAN_HOST = "btestlan"
_WAN_RULE = "ezuibtestwan"
_KEEP = "ezuibtestkeep"
_MID = "ezuibtestmid"
_END = "ezuibtestend"
_NEW = "ezuibtestnew"
_G_KEEP = "ezuibtestgkeep"
_G_MID = "ezuibtestgmid"
_G_END = "ezuibtestgend"
_G_NEW = "ezuibtestgnew"
_MAC_A = "02:b7:e5:00:00:01"
_MAC_B = "02:b7:e5:00:00:02"
_MAC_LAN = "02:b7:e5:00:00:03"
_XDEV = "ezuibtestxdev"
_XONE = "ezuibtestxone"
_XTWO = "ezuibtestxtwo"
_XNEW = "ezuibtestxnew"
_XUNSET = "ezuibtestxunset"
_FWD = "ezuibtestfwd"
_RENAMED = "btestren"


def _open(ezui: EzuiBrowser, path: str) -> None:
    last: Exception | None = None
    for _ in range(6):
        try:
            goto(ezui.page, ezui.config, path)
            return
        except Exception as exc:
            last = exc
            time.sleep(2)
    if last:
        raise last


def _click_save(ezui: EzuiBrowser, button) -> None:
    page = ezui.page
    try:
        with page.expect_response(
            lambda response: response.request.method == "POST" and response.status < 500,
            timeout=E2E_NETWORK_TIMEOUT_MS,
        ):
            button.click()
        page.wait_for_load_state("load")
    except Exception:
        try:
            page.wait_for_load_state("load", timeout=BROWSER_TIMEOUT_MS)
        except Exception:
            pass
    try:
        page.wait_for_function(
            "() => !document.querySelector('form[data-submitting=\"1\"]')",
            timeout=E2E_NETWORK_TIMEOUT_MS,
        )
    except Exception as exc:
        raise AssertionError("save stayed on the card without refreshing") from exc


def _edit(form, kind: str = "net") -> None:
    form.locator(f"[data-{kind}-edit]").click()


def _set_target(scope, target: str) -> None:
    scope.locator('input[data-f="target"]').set_checked(target == "ACCEPT")


def _free_ip(form) -> str:
    used = {
        form.locator("table[data-fixed] tr[data-set]").nth(index).get_attribute("data-ip") or ""
        for index in range(form.locator("table[data-fixed] tr[data-set]").count())
    }
    options = form.locator("table[data-fixed] tr[data-draft] select[data-f=ip] option")
    for index in range(options.count() - 1, -1, -1):
        value = options.nth(index).get_attribute("value") or ""
        if value and value not in used:
            return value
    raise AssertionError("no free fixed-address choice")


def _add_host(form, name: str, mac: str) -> str:
    ip = _free_ip(form)
    draft = form.locator("table[data-fixed] tr[data-draft]")
    draft.locator("[data-f=name]").fill(name)
    draft.locator("[data-f=mac]").fill(mac)
    draft.locator("[data-f=ip]").select_option(ip)
    draft.locator(".icon-ok").click()
    row = form.locator("tr[data-set]", has_text=name)
    assert row.count() == 1
    return ip


def _add_zone_rule(
    form,
    name: str = _ZONE_RULE,
    dest_ip: str = "",
    target: str = "REJECT",
    start_edit: bool = True,
) -> None:
    if start_edit:
        _edit(form)
    draft = form.locator("table[data-rules=net] tr[data-draft]")
    draft.locator("[data-f=name]").fill(name)
    if dest_ip:
        select = draft.locator("select[data-role=to]")
        if select.count() == 0:
            select = draft.locator("select[data-ip][data-all='1']")
        select.locator(f"option[value='{dest_ip}']").wait_for(state="attached")
        select.select_option(dest_ip)
    _set_target(draft, target)
    draft.locator("[data-rule-submit]").click()
    assert form.locator("tr[data-set]", has_text=name).count() == 1


def _retarget(form, name: str, kind: str = "net") -> None:
    _edit(form, kind)
    row = form.locator("tr[data-set]", has_text=name)
    section = row.get_attribute("data-section") or ""
    row.locator("[data-row-edit]").click()
    editing = form.locator(f"tr[data-section='{section}']") if section else row
    _set_target(editing, "ACCEPT")


def _remove_rule(form, name: str, kind: str = "net") -> None:
    _edit(form, kind)
    row = form.locator("tr[data-set]", has_text=name)
    row.locator("[data-row-del]").click()
    assert form.locator("tr[data-set]", has_text=name).count() == 0


def _fw_section(section: str) -> dict:
    body = lab_router.uci_section("firewall", section)
    assert body, f"missing firewall.{section}"
    return body


def _named_section(config: str, name: str) -> tuple[str | None, dict | None]:
    for section, body in lab_router.uci_sections(config).items():
        if str(body.get("name") or "") == name:
            return section, body
    return None, None


def _assert_firewall_row(row, **want) -> dict:
    section = row.get_attribute("data-section") or ""
    body = _fw_section(section)
    for key, value in want.items():
        assert body.get(key) == value, f"firewall.{section}.{key}={body.get(key)!r}"
    return body


def _assert_dhcp_host(row, name: str, mac: str, ip: str) -> None:
    matches = [
        body
        for body in lab_router.uci_sections("dhcp").values()
        if body.get(".type") == "host" and body.get("ip") == ip
    ]
    assert len(matches) == 1, f"expected one reservation for {ip}"
    body = matches[0]
    assert body.get("name") == name
    assert body.get("mac") == mac


@when("I create the disposable VLAN network")
def create_disposable_vlan(ezui: EzuiBrowser) -> None:
    _open(ezui, "/network")
    network_env.ensure_network(ezui.page, FIREWALL_TEST)


@then("the disposable network is stored")
def disposable_network_stored(ezui: EzuiBrowser) -> None:
    network = lab_router.uci_section("network", _NET) or {}
    assert network.get("ipaddr") == FIREWALL_TEST.address
    assert lab_router.uci_section("network", f"ezui_bd_{_NET}")
    assert lab_router.uci_section_by_name("network", "eth0.77")[0] is None
    assert lab_router.uci_section_by_option("dhcp", "interface", _NET)[0]
    service = lab_router.uci_section("firewall", f"ezui_r_{_NET}_svc") or {}
    assert service.get("ezui_type") == "service"
    assert service.get("name") == f"EZUI {_NET} DNS and DHCP"
    _open(ezui, "/firewall")
    html = ezui.page.content()
    assert f"ezui_r_{_NET}" not in html
    assert f"EZUI {_NET} DNS and DHCP" not in html
    _open(ezui, "/network")
    assert ezui.page.locator(f"form#{_NET}").count() == 1


@then("empty lists on the disposable network show a message until edited")
def empty_lists_until_edited(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator(f"form#{_NET}")
    rules = form.locator("table[data-add][data-rules='net']")
    note = form.locator("p.list-empty", has_text="No rules yet...")
    assert note.count() == 1 and note.is_visible()
    assert not rules.is_visible()
    assert not rules.locator("th").first.is_visible()
    form.locator("[data-net-edit]").click()
    assert rules.is_visible()
    assert note.count() == 0
    assert rules.locator("tr[data-draft]").is_visible()
    form.locator("[data-net-cancel]").click()
    assert note.count() == 1 and note.is_visible()
    assert not rules.is_visible()

    _open(ezui, "/network")
    form = ezui.page.locator(f"form#{_NET}")
    fixed = form.locator("table[data-fixed]")
    note = form.locator("p.list-empty", has_text="No pinned IPs yet...")
    assert note.count() == 1 and note.is_visible()
    assert not fixed.is_visible()
    assert not fixed.locator("th").first.is_visible()
    form.locator("[data-net-edit]").click()
    assert fixed.is_visible()
    assert note.count() == 0
    assert fixed.locator("tr[data-draft]").is_visible()
    form.locator("[data-net-cancel]").click()
    assert note.count() == 1 and note.is_visible()
    assert not fixed.is_visible()


@when("I add a fake rule on the disposable network")
def add_zone_rule(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator(f"form#{_NET}")
    _add_zone_rule(form)
    _click_save(ezui, form.locator("[data-net-save]"))


@then("the disposable network rule is stored as REJECT")
def zone_rule_rejected(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    row = ezui.page.locator(f"form#{_NET} tr[data-set]", has_text=_ZONE_RULE)
    assert row.get_attribute("data-target") == "REJECT"
    assert not row.locator('input[data-f="target"]').is_checked()
    _assert_firewall_row(row, ezui_type="rule", name=_ZONE_RULE, target="REJECT", src=_NET)


@when("I change the disposable network rule to ACCEPT from the open row")
def retarget_zone_rule(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator(f"form#{_NET}")
    _retarget(form, _ZONE_RULE)
    _click_save(ezui, form.locator("[data-net-save]"))


@then("the disposable network rule is stored as ACCEPT")
def zone_rule_allowed(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    row = ezui.page.locator(f"form#{_NET} tr[data-set]", has_text=_ZONE_RULE)
    assert row.get_attribute("data-target") == "ACCEPT"
    assert row.locator('input[data-f="target"]').is_checked()
    _assert_firewall_row(row, ezui_type="rule", name=_ZONE_RULE, target="ACCEPT", src=_NET)


@when("I remove the disposable network rule")
def remove_zone_rule(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator(f"form#{_NET}")
    _remove_rule(form, _ZONE_RULE)
    _click_save(ezui, form.locator("[data-net-save]"))


@then("the disposable network rule is gone")
def zone_rule_gone(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    assert ezui.page.locator(f"form#{_NET} tr[data-set]", has_text=_ZONE_RULE).count() == 0
    assert _named_section("firewall", _ZONE_RULE)[0] is None


@when("I add two fake fixed addresses on the disposable network")
def add_net_hosts(ezui: EzuiBrowser) -> None:
    _open(ezui, "/network")
    form = ezui.page.locator(f"form#{_NET}")
    _edit(form)
    _STATE["ip_a"] = _add_host(form, _HOST_A, _MAC_A)
    _STATE["ip_b"] = _add_host(form, _HOST_B, _MAC_B)
    _click_save(ezui, form.locator("[data-net-save]"))


@then("both fake fixed addresses are stored")
def net_hosts_stored(ezui: EzuiBrowser) -> None:
    _open(ezui, "/network")
    form = ezui.page.locator(f"form#{_NET}")
    for name, mac, ip in (
        (_HOST_A, _MAC_A, _STATE["ip_a"]),
        (_HOST_B, _MAC_B, _STATE["ip_b"]),
    ):
        row = form.locator(f"tr[data-name='{name}']")
        assert row.count() == 1
        _assert_dhcp_host(row, name, mac, ip)


def _device_draft(
    form,
    name: str,
    src_net: str,
    src_ip: str,
    dest_net: str,
    dest_ip: str,
    port: str,
    target: str,
) -> None:
    draft = form.locator("tr[data-draft]")
    draft.locator("[data-f=name]").fill(name)
    if src_ip:
        src = draft.locator("select[data-ip][data-side=from]")
        src.locator(f"option[value='{src_ip}']").wait_for(state="attached")
        src.select_option(src_ip)
    if dest_ip:
        dest = draft.locator("select[data-ip][data-side=to]")
        dest.locator(f"option[value='{dest_ip}']").wait_for(state="attached")
        dest.select_option(dest_ip)
    draft.locator("[data-port]").fill(port)
    _set_target(draft, target)
    draft.locator("[data-form-submit]").click()
    assert form.locator("tr[data-set]", has_text=name).count() == 1


@when("I add a fake device rule between those addresses")
def add_device_rule(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator("form#device-rules")
    _edit(form, "set")
    _device_draft(form, _DEVICE_RULE, _NET, _STATE["ip_a"], _NET, _STATE["ip_b"], "", "REJECT")
    _click_save(ezui, form.locator("[data-set-save]"))


@then("the fake device rule is stored as REJECT")
def device_rule_rejected(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    row = ezui.page.locator("form#device-rules tr[data-set]", has_text=_DEVICE_RULE)
    assert row.get_attribute("data-target") == "REJECT"
    _assert_firewall_row(
        row,
        ezui_type="rule",
        name=_DEVICE_RULE,
        target="REJECT",
        src=_NET,
        src_ip=_STATE["ip_a"],
        dest_ip=_STATE["ip_b"],
    )


@when("I change the fake device rule to ACCEPT from the open row")
def retarget_device_rule(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator("form#device-rules")
    _retarget(form, _DEVICE_RULE, "set")
    _click_save(ezui, form.locator("[data-set-save]"))


@then("the fake device rule is stored as ACCEPT")
def device_rule_allowed(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    row = ezui.page.locator("form#device-rules tr[data-set]", has_text=_DEVICE_RULE)
    assert row.get_attribute("data-target") == "ACCEPT"
    _assert_firewall_row(
        row, ezui_type="rule", name=_DEVICE_RULE, target="ACCEPT", src=_NET, dest_ip=_STATE["ip_b"]
    )


@when("I remove the fake device rule")
def remove_device_rule(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator("form#device-rules")
    _remove_rule(form, _DEVICE_RULE, "set")
    _click_save(ezui, form.locator("[data-set-save]"))


@then("the fake device rule is gone")
def device_rule_gone(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    assert ezui.page.locator("form#device-rules tr[data-set]", has_text=_DEVICE_RULE).count() == 0
    assert _named_section("firewall", _DEVICE_RULE)[0] is None


@when("I remove the fake fixed addresses")
def remove_net_hosts(ezui: EzuiBrowser) -> None:
    _open(ezui, "/network")
    form = ezui.page.locator(f"form#{_NET}")
    _edit(form)
    for name in (_HOST_A, _HOST_B):
        form.locator(f"tr[data-name='{name}']").locator("[data-row-del]").click()
    _click_save(ezui, form.locator("[data-net-save]"))


@then("the fake fixed addresses are gone")
def net_hosts_gone(ezui: EzuiBrowser) -> None:
    _open(ezui, "/network")
    form = ezui.page.locator(f"form#{_NET}")
    assert form.locator(f"tr[data-name='{_HOST_A}']").count() == 0
    assert form.locator(f"tr[data-name='{_HOST_B}']").count() == 0
    assert _named_section("dhcp", _HOST_A)[0] is None
    assert _named_section("dhcp", _HOST_B)[0] is None


@when("I add a fake fixed address on LAN")
def add_lan_host(ezui: EzuiBrowser) -> None:
    _open(ezui, "/network")
    form = ezui.page.locator("form#lan")
    _edit(form)
    _STATE["lan_ip"] = _add_host(form, _LAN_HOST, _MAC_LAN)
    _click_save(ezui, form.locator("[data-net-save]"))


@then("the LAN fake fixed address is stored")
def lan_host_stored(ezui: EzuiBrowser) -> None:
    _open(ezui, "/network")
    row = ezui.page.locator("form#lan tr[data-name='%s']" % _LAN_HOST)
    assert row.count() == 1
    _assert_dhcp_host(row, _LAN_HOST, _MAC_LAN, _STATE["lan_ip"])


@when("I add a fake LAN rule aimed at that address")
def add_lan_rule(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator("form#lan")
    _add_zone_rule(form, _LAN_RULE, _STATE["lan_ip"])
    _click_save(ezui, form.locator("[data-net-save]"))


@then("the fake LAN rule is stored as REJECT")
def lan_rule_rejected(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    row = ezui.page.locator("form#lan tr[data-set]", has_text=_LAN_RULE)
    assert row.get_attribute("data-target") == "REJECT"
    _assert_firewall_row(
        row, ezui_type="rule", name=_LAN_RULE, target="REJECT", src="lan", dest_ip=_STATE["lan_ip"]
    )


@when("I change the fake LAN rule to ACCEPT from the open row")
def retarget_lan_rule(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator("form#lan")
    _retarget(form, _LAN_RULE)
    _click_save(ezui, form.locator("[data-net-save]"))


@then("the fake LAN rule is stored as ACCEPT")
def lan_rule_allowed(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    row = ezui.page.locator("form#lan tr[data-set]", has_text=_LAN_RULE)
    assert row.get_attribute("data-target") == "ACCEPT"
    _assert_firewall_row(
        row, ezui_type="rule", name=_LAN_RULE, target="ACCEPT", src="lan", dest_ip=_STATE["lan_ip"]
    )


@when("I remove the fake LAN rule and the LAN fixed address")
def remove_lan_objects(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator("form#lan")
    _remove_rule(form, _LAN_RULE)
    _click_save(ezui, form.locator("[data-net-save]"))
    _open(ezui, "/network")
    net = ezui.page.locator("form#lan")
    _edit(net)
    net.locator("tr[data-set]", has_text=_LAN_HOST).locator("[data-row-del]").click()
    _click_save(ezui, net.locator("[data-net-save]"))


@then("the fake LAN rule and fixed address are gone")
def lan_objects_gone(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    assert ezui.page.locator("form#lan tr[data-set]", has_text=_LAN_RULE).count() == 0
    assert _named_section("firewall", _LAN_RULE)[0] is None
    _open(ezui, "/network")
    assert ezui.page.locator(f"form#lan tr[data-name='{_LAN_HOST}']").count() == 0
    assert _named_section("dhcp", _LAN_HOST)[0] is None


@when("I delete the disposable network")
def delete_disposable_network(ezui: EzuiBrowser) -> None:
    _open(ezui, "/network")
    form = ezui.page.locator(f"form#{_NET}")
    _edit(form)
    button = form.locator("[data-confirm-del]")
    button.click()
    label = button.locator(".btn-label")
    assert label.inner_text().strip() == "Delete"
    assert "armed" in (button.get_attribute("class") or "")
    _click_save(ezui, button)


def _action(row) -> str:
    return (row.get_attribute("data-target") or "").strip()


def _from_text(row) -> str:
    return row.locator("td").nth(1).inner_text().strip()


def _to_text(row) -> str:
    return row.locator("td").nth(2).inner_text().strip()


def _fragment(page) -> str:
    return page.url.split("#", 1)[1] if "#" in page.url else ""


def _drop_search(page, fragment: str = "") -> None:
    """Leave a same-path URL so a save reload is not a query-string navigation."""
    target = page.url.split("?", 1)[0].split("#", 1)[0]
    if fragment:
        target = f"{target}#{fragment}"
    page.evaluate("(target) => history.replaceState(null, '', target)", target)


def _page_settled(page) -> None:
    assert page.locator("form[data-submitting='1']").count() == 0
    assert page.locator("form.card.editing").count() == 0


@when("I add a fake WAN rule and save")
def add_wan_rule(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    _drop_search(ezui.page)
    form = ezui.page.locator("form#wan")
    _edit(form)
    draft = form.locator("table[data-rules=net] tr[data-draft]")
    draft.locator("[data-f=name]").fill(_WAN_RULE)
    draft.locator("[data-port]").fill("59999")
    draft.locator("[data-rule-submit]").click()
    assert form.locator("tr[data-set]", has_text=_WAN_RULE).count() == 1
    _click_save(ezui, form.locator("[data-net-save]"))


@then("the fake WAN rule is on the page as REJECT")
def wan_rule_rejected_visible(ezui: EzuiBrowser) -> None:
    _page_settled(ezui.page)
    assert _fragment(ezui.page) == "wan"
    row = ezui.page.locator("form#wan tr[data-set]", has_text=_WAN_RULE)
    assert row.count() == 1
    assert _action(row) == "REJECT"
    assert row.locator("td").nth(1).inner_text().strip() == "<this router>"
    assert row.locator("td").nth(2).inner_text().strip() == "59999"
    assert row.get_attribute("data-rule-dest") == ""
    assert row.get_attribute("data-dest-port") == "59999"
    _assert_firewall_row(row, ezui_type="rule", name=_WAN_RULE, target="REJECT", dest_port="59999")
    form = ezui.page.locator("form#wan")
    assert form.locator("select[name=forward]").count() == 0
    assert form.locator("table[data-rules=net] th", has_text="From").count() == 0


@when("I change the fake WAN rule to ACCEPT and save")
def retarget_wan_rule(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator("form#wan")
    _retarget(form, _WAN_RULE)
    to = form.locator("table[data-rules=net] tr[data-editing] select[data-ip][data-all='1']")
    to.select_option("*")
    _click_save(ezui, form.locator("[data-net-save]"))


@then("the fake WAN rule is on the page as ACCEPT")
def wan_rule_allowed_visible(ezui: EzuiBrowser) -> None:
    _page_settled(ezui.page)
    assert _fragment(ezui.page) == "wan"
    row = ezui.page.locator("form#global-rules tr[data-set]", has_text=_WAN_RULE)
    assert row.count() == 1
    assert _action(row) == "ACCEPT"
    assert row.locator("td").nth(1).inner_text().strip() == "WAN (Internet)"
    assert row.locator("td").nth(2).inner_text().strip() == "<any network>"
    assert row.get_attribute("data-rule-dest") == "*"
    assert row.get_attribute("data-dest-port") == "59999"
    _assert_firewall_row(
        row, ezui_type="rule", name=_WAN_RULE, target="ACCEPT", dest="*", dest_port="59999"
    )


@when("I remove the fake WAN rule and save")
def remove_wan_rule(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator("form#global-rules")
    _remove_rule(form, _WAN_RULE)
    _click_save(ezui, form.locator("[data-net-save]"))


@then("the fake WAN rule is gone from the page")
def wan_rule_gone_visible(ezui: EzuiBrowser) -> None:
    _page_settled(ezui.page)
    assert ezui.page.locator("tr[data-set]", has_text=_WAN_RULE).count() == 0
    assert _named_section("firewall", _WAN_RULE)[0] is None


@when("I try a bad port on the internet card")
def try_bad_wan_port(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator("form#wan")
    _edit(form)
    draft = form.locator("table[data-rules=net] tr[data-draft]")
    port = draft.locator("[data-port]")
    for bad in ("0", "70000"):
        port.fill(bad)
        assert port.input_value() != bad
        port.fill("")
    draft.locator("[data-f=name]").fill("ezuibtestwanbad")
    port.fill("10-5")
    draft.locator("[data-rule-submit]").click()
    assert form.locator("tr[data-set]", has_text="ezuibtestwanbad").count() == 0
    _click_save(ezui, form.locator("[data-net-save]"))


@then("that port is not stored and the internet zone is unchanged")
def bad_wan_port_leaves_zone(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    assert ezui.page.get_by_text("ezuibtestwanbad", exact=True).count() == 0
    assert _named_section("firewall", "ezuibtestwanbad")[0] is None


@when("I save three fake rules on the disposable network")
def save_three_rules(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator(f"form#{_NET}")
    _add_zone_rule(form, _KEEP, target="REJECT")
    _add_zone_rule(form, _MID, target="ACCEPT", start_edit=False)
    _add_zone_rule(form, _END, target="REJECT", start_edit=False)
    _click_save(ezui, form.locator("[data-net-save]"))


@then("those three fake rules are on the page")
def three_rules_visible(ezui: EzuiBrowser) -> None:
    _page_settled(ezui.page)
    form = ezui.page.locator(f"form#{_NET}")
    keep = form.locator("tr[data-set]", has_text=_KEEP)
    assert _action(keep) == "REJECT"
    assert _from_text(keep) == "<any device>"
    assert _to_text(keep) == "<this router>"
    assert _action(form.locator("tr[data-set]", has_text=_MID)) == "ACCEPT"
    assert _action(form.locator("tr[data-set]", has_text=_END)) == "REJECT"
    for name, target in ((_KEEP, "REJECT"), (_MID, "ACCEPT"), (_END, "REJECT")):
        _assert_firewall_row(form.locator("tr[data-set]", has_text=name), name=name, target=target)


@when("I edit one rule, delete another, and add a third without saving")
def dirty_three_rules(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator(f"form#{_NET}")
    _edit(form)
    row = form.locator("tr[data-set]", has_text=_KEEP)
    section = row.get_attribute("data-section") or ""
    row.locator("[data-row-edit]").click()
    _set_target(form.locator(f"tr[data-section='{section}']"), "ACCEPT")
    form.locator("tr[data-set]", has_text=_MID).locator("[data-row-del]").click()
    _add_zone_rule(form, _NEW, target="REJECT", start_edit=False)


@when("I cancel the disposable network card")
def cancel_disposable_card(ezui: EzuiBrowser) -> None:
    ezui.page.locator(f"form#{_NET} [data-net-cancel]").click()


@then("the three fake rules are unchanged and the extra rule is gone")
def three_rules_restored(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator(f"form#{_NET}")
    assert "editing" not in (form.get_attribute("class") or "")
    assert form.locator("[data-row-cancel]").count() == 0
    keep = form.locator("tr[data-set]", has_text=_KEEP)
    assert _action(keep) == "REJECT"
    assert _from_text(keep) == "<any device>"
    assert _to_text(keep) == "<this router>"
    assert _action(form.locator("tr[data-set]", has_text=_MID)) == "ACCEPT"
    assert _action(form.locator("tr[data-set]", has_text=_END)) == "REJECT"
    assert form.locator("tr[data-set]", has_text=_NEW).count() == 0


@then("the disposable network is gone")
def disposable_network_gone(ezui: EzuiBrowser) -> None:
    _open(ezui, "/network")
    assert ezui.page.locator(f"form#{_NET}").count() == 0
    assert lab_router.uci_section_by_name("network", "eth0.77")[0] is None
    for config, prefix in (
        ("network", _NET),
        ("network", f"ezui_bd_{_NET}"),
        ("dhcp", _NET),
        ("firewall", f"ezui_z_{_NET}"),
        ("firewall", f"ezui_r_{_NET}_"),
        ("firewall", f"ezui_f_{_NET}_"),
    ):
        assert not any(
            section == prefix or section.startswith(prefix)
            for section in lab_router.uci_sections(config)
        ), f"{config} still has {prefix}"


def _global_draft(form, name: str, port: str, target: str) -> None:
    draft = form.locator("tr[data-draft]")
    draft.locator("[data-f=name]").fill(name)
    draft.locator("[data-f=src]").select_option(_NET)
    draft.locator("[data-f=dest]").select_option("wan")
    draft.locator("[data-port]").fill(port)
    _set_target(draft, target)
    draft.locator("[data-form-submit]").click()
    assert form.locator("tr[data-set]", has_text=name).count() == 1


def _global_action(row) -> str:
    return (row.get_attribute("data-target") or "").strip()


def _global_port(row) -> str:
    return row.locator("td").nth(3).inner_text().strip()


@when("I add a fake global rule and save")
def add_global_rule_visible(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    _drop_search(ezui.page, "wan")
    form = ezui.page.locator("form#global-rules")
    _edit(form)
    _global_draft(form, _GLOBAL_RULE, "59999", "REJECT")
    _click_save(ezui, form.locator("[data-net-save]"))


@then("the fake global rule is on the page as REJECT")
def global_rule_rejected_visible(ezui: EzuiBrowser) -> None:
    _page_settled(ezui.page)
    assert _fragment(ezui.page) == ""
    row = ezui.page.locator("form#global-rules tr[data-set]", has_text=_GLOBAL_RULE)
    assert row.count() == 1
    assert _global_action(row) == "REJECT"
    assert _global_port(row) == "59999"
    _assert_firewall_row(
        row,
        ezui_type="rule",
        name=_GLOBAL_RULE,
        target="REJECT",
        src=_NET,
        dest="wan",
        dest_port="59999",
    )


@when("I change the fake global rule to ACCEPT and save")
def retarget_global_rule_visible(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator("form#global-rules")
    _retarget(form, _GLOBAL_RULE)
    _click_save(ezui, form.locator("[data-net-save]"))


@then("the fake global rule is on the page as ACCEPT")
def global_rule_allowed_visible(ezui: EzuiBrowser) -> None:
    _page_settled(ezui.page)
    row = ezui.page.locator("form#global-rules tr[data-set]", has_text=_GLOBAL_RULE)
    assert _global_action(row) == "ACCEPT"
    assert _global_port(row) == "59999"
    _assert_firewall_row(
        row,
        ezui_type="rule",
        name=_GLOBAL_RULE,
        target="ACCEPT",
        src=_NET,
        dest="wan",
        dest_port="59999",
    )


@when("I remove the fake global rule and save")
def remove_global_rule_visible(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator("form#global-rules")
    _remove_rule(form, _GLOBAL_RULE)
    _click_save(ezui, form.locator("[data-net-save]"))


@then("the fake global rule is gone from the page")
def global_rule_gone_visible(ezui: EzuiBrowser) -> None:
    _page_settled(ezui.page)
    assert ezui.page.locator("form#global-rules tr[data-set]", has_text=_GLOBAL_RULE).count() == 0
    assert _named_section("firewall", _GLOBAL_RULE)[0] is None


@when("I save three fake global rules")
def save_three_global_rules(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator("form#global-rules")
    _edit(form)
    _global_draft(form, _G_KEEP, "59991", "REJECT")
    _global_draft(form, _G_MID, "59992", "ACCEPT")
    _global_draft(form, _G_END, "59993", "REJECT")
    _click_save(ezui, form.locator("[data-net-save]"))


@then("those three fake global rules are on the page")
def three_global_rules_visible(ezui: EzuiBrowser) -> None:
    _page_settled(ezui.page)
    form = ezui.page.locator("form#global-rules")
    keep = form.locator("tr[data-set]", has_text=_G_KEEP)
    mid = form.locator("tr[data-set]", has_text=_G_MID)
    end = form.locator("tr[data-set]", has_text=_G_END)
    assert _global_action(keep) == "REJECT" and _global_port(keep) == "59991"
    assert _global_action(mid) == "ACCEPT" and _global_port(mid) == "59992"
    assert _global_action(end) == "REJECT" and _global_port(end) == "59993"
    for row, name, target in (
        (keep, _G_KEEP, "REJECT"),
        (mid, _G_MID, "ACCEPT"),
        (end, _G_END, "REJECT"),
    ):
        _assert_firewall_row(row, name=name, target=target)


@when("I edit one global rule, delete another, and add a third without saving")
def dirty_global_rules(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator("form#global-rules")
    _edit(form)
    row = form.locator("tr[data-set]", has_text=_G_KEEP)
    section = row.get_attribute("data-section") or ""
    row.locator("[data-row-edit]").click()
    _set_target(form.locator(f"tr[data-section='{section}']"), "ACCEPT")
    form.locator("tr[data-set]", has_text=_G_MID).locator("[data-row-del]").click()
    _global_draft(form, _G_NEW, "59994", "REJECT")


@when("I cancel the global rules card")
def cancel_global_card(ezui: EzuiBrowser) -> None:
    ezui.page.locator("form#global-rules [data-net-cancel]").click()


@then("the three fake global rules are unchanged and the extra rule is gone")
def three_global_rules_restored(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator("form#global-rules")
    assert "editing" not in (form.get_attribute("class") or "")
    assert form.locator("[data-row-cancel]").count() == 0
    keep = form.locator("tr[data-set]", has_text=_G_KEEP)
    mid = form.locator("tr[data-set]", has_text=_G_MID)
    end = form.locator("tr[data-set]", has_text=_G_END)
    assert _global_action(keep) == "REJECT" and _global_port(keep) == "59991"
    assert _global_action(mid) == "ACCEPT" and _global_port(mid) == "59992"
    assert _global_action(end) == "REJECT" and _global_port(end) == "59993"
    assert form.locator("tr[data-set]", has_text=_G_NEW).count() == 0


@when("I add one fake fixed address on the disposable network")
def add_one_net_host(ezui: EzuiBrowser) -> None:
    _open(ezui, "/network")
    form = ezui.page.locator(f"form#{_NET}")
    _edit(form)
    _STATE["ip_a"] = _add_host(form, _HOST_A, _MAC_A)
    _click_save(ezui, form.locator("[data-net-save]"))


@when("I save a cross-network device rule")
def save_cross_device_rule(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator("form#device-rules")
    _edit(form, "set")
    draft = form.locator("tr[data-draft]")
    draft.locator("[data-f=name]").fill(_XUNSET)
    draft.locator("[data-form-submit]").click()
    assert form.locator("tr[data-set]", has_text=_XUNSET).count() == 0
    draft.locator("[data-f=name]").fill(_XUNSET)
    draft.locator("select[data-ip][data-side=from]").select_option(_STATE["ip_a"])
    draft.locator("select[data-ip][data-side=to]").select_option(_STATE["lan_ip"])
    draft.locator("[data-port]").fill("10-5")
    draft.locator("[data-form-submit]").click()
    assert form.locator("tr[data-set]", has_text=_XUNSET).count() == 0
    _device_draft(form, _XDEV, _NET, _STATE["ip_a"], "lan", _STATE["lan_ip"], "59998", "REJECT")
    _device_draft(form, _XONE, _NET, _STATE["ip_a"], "lan", _STATE["lan_ip"], "59981", "REJECT")
    _device_draft(form, _XTWO, _NET, _STATE["ip_a"], "lan", _STATE["lan_ip"], "59982", "ACCEPT")
    _click_save(ezui, form.locator("[data-set-save]"))


@then("that device rule rejects btestnet to LAN on port 59998")
def cross_device_rule_stored(ezui: EzuiBrowser) -> None:
    _page_settled(ezui.page)
    heading = ezui.page.locator("form#global-rules h2")
    assert "Rules between networks" in heading.inner_text()
    row = ezui.page.locator("form#device-rules tr[data-set]", has_text=_XDEV)
    assert row.count() == 1
    assert row.get_attribute("data-target") == "REJECT"
    assert row.get_attribute("data-rule-src") == _NET
    assert row.get_attribute("data-rule-dest") == "lan"
    assert row.get_attribute("data-dest-port") == "59998"
    _assert_firewall_row(
        row,
        ezui_type="rule",
        name=_XDEV,
        target="REJECT",
        src=_NET,
        dest="lan",
        src_ip=_STATE["ip_a"],
        dest_ip=_STATE["lan_ip"],
        dest_port="59998",
    )
    assert ezui.page.locator("form#device-rules tr[data-set]", has_text=_XUNSET).count() == 0


@when("I edit and cancel several device rules")
def dirty_device_rules(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator("form#device-rules")
    _edit(form, "set")
    row = form.locator("tr[data-set]", has_text=_XONE)
    section = row.get_attribute("data-section") or ""
    row.locator("[data-row-edit]").click()
    _set_target(form.locator(f"tr[data-section='{section}']"), "ACCEPT")
    form.locator("tr[data-set]", has_text=_XTWO).locator("[data-row-del]").click()
    _device_draft(form, _XNEW, _NET, _STATE["ip_a"], "lan", _STATE["lan_ip"], "59983", "REJECT")
    ezui.page.locator("form#device-rules [data-set-cancel]").click()


@then("the cross-network device rules are unchanged")
def cross_device_rules_restored(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator("form#device-rules")
    assert "editing" not in (form.get_attribute("class") or "")
    assert form.locator("[data-row-cancel]").count() == 0
    assert form.locator("tr[data-set]", has_text=_XDEV).get_attribute("data-target") == "REJECT"
    assert form.locator("tr[data-set]", has_text=_XONE).get_attribute("data-target") == "REJECT"
    assert form.locator("tr[data-set]", has_text=_XTWO).get_attribute("data-target") == "ACCEPT"
    assert form.locator("tr[data-set]", has_text=_XNEW).count() == 0
    assert form.locator("tr[data-set]", has_text=_XDEV).get_attribute("data-dest-port") == "59998"


@when("I remove the cross-network device rules and the fake addresses")
def remove_cross_device_rules(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator("form#device-rules")
    _edit(form, "set")
    for name in (_XDEV, _XONE, _XTWO):
        form.locator("tr[data-set]", has_text=name).locator("[data-row-del]").click()
    _click_save(ezui, form.locator("[data-set-save]"))
    _open(ezui, "/network")
    net = ezui.page.locator(f"form#{_NET}")
    _edit(net)
    net.locator(f"tr[data-name='{_HOST_A}']").locator("[data-row-del]").click()
    _click_save(ezui, net.locator("[data-net-save]"))
    lan = ezui.page.locator("form#lan")
    _edit(lan)
    lan.locator("tr[data-set]", has_text=_LAN_HOST).locator("[data-row-del]").click()
    _click_save(ezui, lan.locator("[data-net-save]"))


@then("the cross-network device rule is gone and stock is unchanged")
def cross_device_rule_gone(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    for name in (_XDEV, _XONE, _XTWO):
        assert ezui.page.locator("form#device-rules tr[data-set]", has_text=name).count() == 0
        assert _named_section("firewall", name)[0] is None


def _set_checked(box, on: bool) -> None:
    box.set_checked(on)


def _forward_row(form):
    return form.locator("#ports tr[data-set]", has_text=_FWD)


@when("I save a TCP port forward to that address")
def save_tcp_forward(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator("form#wan")
    _edit(form)
    draft = form.locator("#ports tr[data-more]")
    draft.locator("[data-redir-preset]").select_option("custom")
    draft.locator("[data-redir-name]").fill(_FWD)
    wanted = _STATE["ip_a"]
    device_select = draft.locator("select[data-f='device']")
    device_select.locator(f"option[value='{wanted}']").wait_for(state="attached")
    device_select.select_option(wanted)
    draft.locator("[data-out]").fill("59997")
    draft.locator("[data-in]").fill("59996")
    _set_checked(draft.locator("[data-tcp]"), True)
    _set_checked(draft.locator("[data-udp]"), False)
    draft.locator("[data-redirect-submit]").click()
    assert _forward_row(form).count() == 1
    _click_save(ezui, form.locator("[data-net-save]"))


@when("I open the WAN firewall card for editing")
def open_wan_firewall_edit(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator("form#wan")
    _edit(form)
    assert "editing" in (form.get_attribute("class") or "")


def _forward_draft(ezui: EzuiBrowser):
    return ezui.page.locator("form#wan #ports tr[data-more]")


@then("the forward name input should be hidden by default")
def forward_name_hidden_by_default(ezui: EzuiBrowser) -> None:
    draft = _forward_draft(ezui)
    name_input = draft.locator("[data-redir-name]")
    assert name_input.is_hidden()
    assert name_input.input_value() == ""


@then("the forward preset list should include the curated service presets")
def forward_presets_listed(ezui: EzuiBrowser) -> None:
    select = _forward_draft(ezui).locator("[data-redir-preset]")
    assert select.locator("option").count() == 23
    assert select.locator("option").first.get_attribute("value") == ""
    assert select.locator('option[value="custom"]').count() == 1
    labels = [text.strip() for text in select.locator("option").all_inner_texts()][1:-1]
    assert labels == sorted(labels, key=str.lower)
    expected = {
        "emby": ("Emby", "8096", "tcp"),
        "factorio": ("Factorio", "34197", "udp"),
        "home_assistant": ("Home Assistant", "8123", "tcp"),
        "immich": ("Immich", "2283", "tcp"),
        "jellyfin": ("Jellyfin", "8096", "tcp"),
        "minecraft": ("Minecraft", "25565", "tcp"),
        "minecraft_bedrock": ("Minecraft Bedrock", "19132", "udp"),
        "navidrome": ("Navidrome", "4533", "tcp"),
        "node_red": ("Node-RED", "1880", "tcp"),
        "octoprint": ("OctoPrint", "5000", "tcp"),
        "openvpn": ("OpenVPN", "1194", "udp"),
        "palworld": ("Palworld", "8211", "udp"),
        "plex": ("Plex Media Server", "32400", "tcp"),
        "qbittorrent": ("qBittorrent", "6881", "tcp udp"),
        "secure_web": ("Secure Web Server", "443", "tcp"),
        "storj": ("Storj Node", "28967", "tcp udp"),
        "terraria": ("Terraria", "7777", "tcp"),
        "transmission": ("Transmission", "51413", "tcp udp"),
        "valheim": ("Valheim", "2456-2458", "udp"),
        "web_server": ("Web Server", "80", "tcp"),
        "wireguard": ("WireGuard", "51820", "udp"),
    }
    for value, (name, port, proto) in expected.items():
        option = select.locator(f'option[value="{value}"]')
        assert option.count() == 1
        assert option.inner_text().strip() == name
        assert option.get_attribute("data-name") == name
        assert option.get_attribute("data-port") == port
        assert option.get_attribute("data-proto") == proto


@when("I choose the Storj forward preset")
def choose_storj_preset(ezui: EzuiBrowser) -> None:
    _forward_draft(ezui).locator("[data-redir-preset]").select_option("storj")


@then("the forward draft should use Storj Node on port 28967 with TCP and UDP")
def storj_preset_fields(ezui: EzuiBrowser) -> None:
    draft = _forward_draft(ezui)
    name_input = draft.locator("[data-redir-name]")
    assert name_input.is_hidden()
    assert name_input.input_value() == ""
    assert draft.locator("[data-out]").input_value() == "28967"
    assert draft.locator("[data-in]").input_value() == "28967"
    assert draft.locator("[data-tcp]").is_checked()
    assert draft.locator("[data-udp]").is_checked()
    assert "editing" in (ezui.page.locator("form#wan").get_attribute("class") or "")


@when("I choose the Custom forward preset")
def choose_custom_preset(ezui: EzuiBrowser) -> None:
    _forward_draft(ezui).locator("[data-redir-preset]").select_option("custom")


@then("the custom name input should be visible with a name placeholder")
def custom_name_input_visible(ezui: EzuiBrowser) -> None:
    draft = _forward_draft(ezui)
    name_input = draft.locator("[data-redir-name]")
    assert name_input.is_visible()
    assert name_input.get_attribute("placeholder") == "name"


@when("I choose the Plex forward preset")
def choose_plex_preset(ezui: EzuiBrowser) -> None:
    _forward_draft(ezui).locator("[data-redir-preset]").select_option("plex")


@then("the forward draft should use Plex Media Server on port 32400 with TCP only")
def plex_preset_fields(ezui: EzuiBrowser) -> None:
    draft = _forward_draft(ezui)
    name_input = draft.locator("[data-redir-name]")
    assert name_input.is_hidden()
    assert name_input.input_value() == ""
    assert draft.locator("[data-out]").input_value() == "32400"
    assert draft.locator("[data-in]").input_value() == "32400"
    assert draft.locator("[data-tcp]").is_checked()
    assert not draft.locator("[data-udp]").is_checked()


@when("I change the router port on the prefilled forward")
def change_prefilled_router_port(ezui: EzuiBrowser) -> None:
    _forward_draft(ezui).locator("[data-out]").fill("32401")


@then("the device port should follow the router port")
def device_port_follows_router_port(ezui: EzuiBrowser) -> None:
    draft = _forward_draft(ezui)
    assert draft.locator("[data-out]").input_value() == "32401"
    assert draft.locator("[data-in]").input_value() == "32401"


@when("I select the LAN device for the forward")
def select_lan_device_for_forward(ezui: EzuiBrowser) -> None:
    draft = _forward_draft(ezui)
    wanted = _STATE["lan_ip"]
    select = draft.locator("select[data-f='device']")
    select.locator(f"option[value='{wanted}']").wait_for(state="attached")
    select.select_option(wanted)


@when("I submit the forward add row")
def submit_forward_add_row(ezui: EzuiBrowser) -> None:
    _forward_draft(ezui).locator("[data-redirect-submit]").click()


@then("the added forward row should use the Storj preset name")
def added_forward_row_uses_storj_preset_name(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator("form#wan")
    row = form.locator("#ports tr[data-set]", has_text="Storj Node")
    assert row.count() == 1
    assert row.get_attribute("data-name") == "Storj Node"


@when("I turn off UDP on the prefilled forward")
def turn_off_udp_on_prefilled_forward(ezui: EzuiBrowser) -> None:
    _forward_draft(ezui).locator("[data-udp]").set_checked(False)


@then("the prefilled forward should keep TCP only")
def prefilled_forward_keeps_tcp_only(ezui: EzuiBrowser) -> None:
    draft = _forward_draft(ezui)
    assert draft.locator("[data-tcp]").is_checked()
    assert not draft.locator("[data-udp]").is_checked()


@when("I submit the forward add row with an empty custom name")
def submit_forward_add_row_empty_custom_name(ezui: EzuiBrowser) -> None:
    _forward_draft(ezui).locator("[data-redirect-submit]").click()


@then("the custom name input should be marked invalid")
def custom_name_input_marked_invalid(ezui: EzuiBrowser) -> None:
    name_input = _forward_draft(ezui).locator("[data-redir-name]")
    assert name_input.is_visible()
    assert "bad" in (name_input.get_attribute("class") or "")


@then("the locale-aware preset sorter should reorder options")
def locale_aware_preset_sorter_reorders(ezui: EzuiBrowser) -> None:
    labels = ezui.page.evaluate(
        """() => {
            const select = document.createElement('select');
            ['Zulu', 'Beta', 'alpha'].forEach((label) => {
                const option = document.createElement('option');
                option.value = label.toLowerCase();
                option.textContent = label;
                select.append(option);
            });
            const placeholder = document.createElement('option');
            placeholder.value = '';
            placeholder.textContent = 'placeholder';
            select.prepend(placeholder);
            const custom = document.createElement('option');
            custom.value = 'custom';
            custom.textContent = 'custom';
            select.append(custom);
            window.sortForwardPresets(select);
            return [...select.options].map((option) => option.textContent);
        }"""
    )
    assert labels == ["placeholder", "alpha", "Beta", "Zulu", "custom"]


@when("I remove the fake LAN fixed address")
def remove_fake_lan_fixed_address(ezui: EzuiBrowser) -> None:
    _open(ezui, "/network")
    form = ezui.page.locator("form#lan")
    _edit(form)
    form.locator("tr[data-set]", has_text=_LAN_HOST).locator("[data-row-del]").click()
    _click_save(ezui, form.locator("[data-net-save]"))


@when("I cancel the WAN firewall card")
def cancel_wan_firewall_card(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator("form#wan")
    form.locator("[data-net-cancel]").click()
    assert "editing" not in (form.get_attribute("class") or "")


@then("the forward draft should be reset")
def forward_draft_reset(ezui: EzuiBrowser) -> None:
    draft = _forward_draft(ezui)
    assert draft.locator("[data-redir-preset]").input_value() == ""
    name_input = draft.locator("[data-redir-name]")
    assert name_input.input_value() == ""
    assert "hidden" in (name_input.get_attribute("class") or "")
    assert draft.locator("[data-out]").input_value() == ""
    assert draft.locator("[data-in]").input_value() == ""
    assert draft.locator("[data-tcp]").is_checked()
    assert not draft.locator("[data-udp]").is_checked()


@then("that port forward is TCP to btestnet")
def tcp_forward_stored(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    row = ezui.page.locator("form#wan #ports tr[data-set]", has_text=_FWD)
    assert row.count() == 1
    assert row.get_attribute("data-proto") == "tcp"
    assert row.get_attribute("data-dest") == _active_net(ezui)
    assert row.get_attribute("data-src-dport") == "59997"
    assert row.get_attribute("data-dest-port") == "59996"
    assert row.get_attribute("data-dest-ip") == _STATE["ip_a"]
    _assert_firewall_row(
        row,
        ezui_type="forward",
        name=_FWD,
        proto="tcp",
        dest=_active_net(ezui),
        src_dport="59997",
        dest_port="59996",
        dest_ip=_STATE["ip_a"],
    )


def _retarget_forward(form, tcp: bool, udp: bool) -> None:
    _edit(form)
    row = _forward_row(form)
    row.locator("[data-row-edit]").click()
    editing = form.locator("#ports tr[data-editing]")
    _set_checked(editing.locator("[data-tcp]"), tcp)
    _set_checked(editing.locator("[data-udp]"), udp)


@when("I save that port forward as UDP only and then both")
def save_forward_protocols(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator("form#wan")
    _retarget_forward(form, False, True)
    _click_save(ezui, form.locator("[data-net-save]"))
    _open(ezui, "/firewall")
    assert (
        ezui.page.locator("form#wan #ports tr[data-set]", has_text=_FWD).get_attribute("data-proto")
        == "udp"
    )
    form = ezui.page.locator("form#wan")
    _retarget_forward(form, True, True)
    _click_save(ezui, form.locator("[data-net-save]"))


@then("that port forward allows TCP and UDP")
def forward_both_protocols(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    row = ezui.page.locator("form#wan #ports tr[data-set]", has_text=_FWD)
    assert row.get_attribute("data-proto") == "tcp udp"
    assert row.get_attribute("data-dest") == _active_net(ezui)
    _assert_firewall_row(
        row, ezui_type="forward", name=_FWD, proto="tcp udp", dest=_active_net(ezui)
    )


@when("I turn off both protocols on that port forward")
def clear_forward_protocols(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator("form#wan")
    _retarget_forward(form, False, False)
    form.locator("[data-net-save]").click()
    ezui.page.wait_for_timeout(400)
    assert form.locator("#ports tr[data-editing]").count() == 1
    form.locator("[data-net-cancel]").click()


@then("that port forward is still TCP and UDP")
def forward_proto_unchanged(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    row = ezui.page.locator("form#wan #ports tr[data-set]", has_text=_FWD)
    assert row.get_attribute("data-proto") == "tcp udp"
    assert row.get_attribute("data-dest") == _active_net(ezui)


def _active_net(ezui: EzuiBrowser) -> str:
    return getattr(ezui, "_active_net", _NET)


def _restore_network_identity(ezui: EzuiBrowser) -> None:
    if ezui.page.is_closed():
        return
    _open(ezui, "/network")
    for active in (_RENAMED, _NET):
        if ezui.page.locator(f"form#{active}").count():
            if active != _NET:
                network_env.rename_network(ezui.page, active, _NET)
            break
    ezui._active_net = _NET


@when("I rename the disposable network")
def rename_disposable_network(ezui: EzuiBrowser) -> None:
    _open(ezui, "/network")
    ezui.cleanup.append(lambda: _restore_network_identity(ezui))
    network_env.rename_network(ezui.page, _NET, _RENAMED)
    ezui._active_net = _RENAMED


@then("that port forward is TCP to the renamed network")
def tcp_forward_renamed(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    row = ezui.page.locator("form#wan #ports tr[data-set]", has_text=_FWD)
    assert row.count() == 1
    assert row.get_attribute("data-dest") == _active_net(ezui)
    _assert_firewall_row(row, ezui_type="forward", name=_FWD, dest=_active_net(ezui))


@then("that rule is editable on the renamed network")
def zone_rule_renamed_editable(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator(f"form#{_active_net(ezui)}")
    row = form.locator("tr[data-set]", has_text=_ZONE_RULE)
    assert row.count() == 1
    _assert_firewall_row(
        row, ezui_type="rule", name=_ZONE_RULE, target="REJECT", src=_active_net(ezui)
    )
    _retarget(form, _ZONE_RULE)
    _click_save(ezui, form.locator("[data-net-save]"))


@then("that rule is stored as ACCEPT on the renamed network")
def zone_rule_renamed_allowed(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator(f"form#{_active_net(ezui)}")
    row = form.locator("tr[data-set]", has_text=_ZONE_RULE)
    assert row.get_attribute("data-target") == "ACCEPT"
    _assert_firewall_row(
        row, ezui_type="rule", name=_ZONE_RULE, target="ACCEPT", src=_active_net(ezui)
    )


@when("I remove that rule")
def remove_renamed_rule(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator(f"form#{_active_net(ezui)}")
    _remove_rule(form, _ZONE_RULE)
    _click_save(ezui, form.locator("[data-net-save]"))


@then("that rule is gone")
def renamed_rule_gone(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator(f"form#{_active_net(ezui)}")
    assert form.locator("tr[data-set]", has_text=_ZONE_RULE).count() == 0
    assert _named_section("firewall", _ZONE_RULE)[0] is None


@when("I rename the disposable network back")
def rename_disposable_network_back(ezui: EzuiBrowser) -> None:
    _restore_network_identity(ezui)


@when("I remove that port forward and the fake address")
def remove_forward_and_host(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator("form#wan")
    _edit(form)
    _forward_row(form).locator("[data-row-del]").click()
    assert _forward_row(form).count() == 0
    _click_save(ezui, form.locator("[data-net-save]"))
    _open(ezui, "/network")
    net = ezui.page.locator(f"form#{_NET}")
    _edit(net)
    net.locator(f"tr[data-name='{_HOST_A}']").locator("[data-row-del]").click()
    _click_save(ezui, net.locator("[data-net-save]"))


@then("that port forward is gone and stock is unchanged")
def forward_gone(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    assert ezui.page.locator("form#wan #ports tr[data-set]", has_text=_FWD).count() == 0
    assert _named_section("firewall", _FWD)[0] is None


@when("I save the disposable network firewall policy")
def save_disposable_policy(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator(f"form#{_NET}")
    _edit(form)
    advanced = form.locator("input[data-mode]").first
    if not advanced.is_checked():
        advanced.click()
    form.locator(".toggle:has([data-policy-value][name='input']) [data-policy-toggle]").uncheck()
    form.locator(".toggle:has([data-policy-value][name='output']) [data-policy-toggle]").uncheck()
    form.locator("input[name='masq']").check()
    form.locator("input[name='reach'][value='lan']").check()
    _click_save(ezui, form.locator("[data-net-save]"))


@then("the disposable network firewall policy is stored")
def disposable_policy_stored(ezui: EzuiBrowser) -> None:
    zone = _fw_section(f"ezui_z_{_NET}")
    assert zone.get("input") == "REJECT"
    assert zone.get("output") == "REJECT"
    assert zone.get("masq") == "1"
    section, body = _named_section("firewall", f"EZUI {_NET} to lan")
    assert section and body
    assert body.get("src") == _NET and body.get("dest") == "lan"


@when("I remove the disposable network LAN reach")
def remove_disposable_reach(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    form = ezui.page.locator(f"form#{_NET}")
    _edit(form)
    advanced = form.locator("input[data-mode]").first
    if not advanced.is_checked():
        advanced.click()
    form.locator("input[name='reach'][value='lan']").uncheck()
    _click_save(ezui, form.locator("[data-net-save]"))


@then("the disposable network LAN reach is gone")
def disposable_reach_gone(ezui: EzuiBrowser) -> None:
    section, _body = _named_section("firewall", f"EZUI {_NET} to lan")
    assert section is None
    zone = _fw_section(f"ezui_z_{_NET}")
    assert zone.get("input") == "REJECT"


def _cast_discovery_rules() -> dict[str, dict]:
    return {
        section: body
        for section, body in lab_router.uci_sections("firewall").items()
        if body.get("ezui_type") == "discovery"
    }


def _cast_config_enabled() -> bool:
    text = lab_router.ssh_run("cat /etc/ezui/config.yaml").stdout
    return "cast_discovery: true" in text


def _restore_cast_discovery(ezui: EzuiBrowser) -> None:
    if ezui.page.is_closed():
        return
    _open(ezui, "/settings")
    form = ezui.page.locator("#general-form")
    box = form.locator("#cast-discovery")
    if not box.is_checked():
        return
    if "editing" not in (form.get_attribute("class") or ""):
        form.locator("[data-set-edit]").click()
    box.uncheck()
    _click_save(ezui, form.locator("[data-set-save]"))


@when("I create the tagged disposable VLAN network for cast discovery")
def create_cast_network(ezui: EzuiBrowser) -> None:
    _open(ezui, "/network")
    network_env.create_network(ezui.page, FIREWALL_TEST, tag_ports=True)
    deadline = time.monotonic() + E2E_NETWORK_TIMEOUT_S
    while time.monotonic() < deadline:
        if lab_router.ssh_run("ip link show br_btestnet", check=False).returncode == 0:
            return
        time.sleep(0.5)
    raise AssertionError("tagged disposable bridge did not appear")


@then("the disposable network cast discovery switch is off")
def cast_switch_default_off(ezui: EzuiBrowser) -> None:
    _open(ezui, "/firewall")
    for zone in ("wan", "lan", _NET):
        assert ezui.page.locator(f"form#{zone} input[name='cast']").count() == 0
    _open(ezui, "/settings")
    form = ezui.page.locator("#general-form")
    box = form.locator("#cast-discovery")
    assert box.count() == 1 and not box.is_checked()
    hint = form.locator("#cast-discovery-note")
    assert hint.is_hidden()
    text = hint.text_content()
    assert (
        "Enable cast & discovery between networks"
        in form.locator("label.mode:has(#cast-discovery) .toggle-label").inner_text()
    )
    assert "Lets devices on one local network discover cast" in text
    assert "Chromecast, smart TVs, speakers" in text
    assert "Leave it off if all your devices are on the same network" in text
    assert "network access" not in text
    assert "never for the internet" not in text
    form.locator('[data-note="cast-discovery-note"]').click()
    assert hint.is_visible()
    assert not _cast_config_enabled()
    assert not _cast_discovery_rules()
    mdns = lab_router.uci_sections("mdns_repeater")
    assert "interface" not in mdns.get("main", {})
    assert lab_router.ssh_run("/etc/init.d/mdns-repeater running", check=False).returncode != 0


@when("I turn on cast discovery for the disposable network")
def enable_cast_discovery(ezui: EzuiBrowser) -> None:
    _open(ezui, "/settings")
    form = ezui.page.locator("#general-form")
    if "editing" not in (form.get_attribute("class") or ""):
        form.locator("[data-set-edit]").click()
    box = form.locator("#cast-discovery")
    assert not box.is_checked()
    box.check()
    if not getattr(ezui, "_cast_cleanup", False):
        ezui.cleanup.append(lambda: _restore_cast_discovery(ezui))
        ezui._cast_cleanup = True
    _click_save(ezui, form.locator("[data-set-save]"))


@then("cast discovery is saved with all non-WAN networks")
def cast_discovery_saved(ezui: EzuiBrowser) -> None:
    assert _cast_config_enabled()
    _open(ezui, "/settings")
    form = ezui.page.locator("#general-form")
    assert form.locator("#cast-discovery").is_checked()
    rules = _cast_discovery_rules()
    assert {body.get("src") for body in rules.values()} == {"lan", _NET}
    for zone_name in ("lan", _NET):
        body = next(body for body in rules.values() if body.get("src") == zone_name)
        assert body.get("proto") == "udp"
        assert body.get("target") == "ACCEPT"
        assert body.get("dest_ip") == "224.0.0.0/4"
        assert body.get("dest_port") == "5353 1900"
        assert body.get("family") == "ipv4"
    mdns = lab_router.uci_sections("mdns_repeater").get("main", {})
    interfaces = mdns.get("interface")
    if isinstance(interfaces, str):
        interfaces = [interfaces]
    assert set(interfaces or []) == {"br-lan", f"br_{_NET}"}
    assert lab_router.ssh_run("/etc/init.d/mdns-repeater running", check=False).returncode == 0
    chain = lab_router.ssh_run(f"nft list chain inet fw4 input_{_NET}").stdout
    assert "224.0.0.0/4" in chain and "1900, 5353" in chain
    forwarding = [
        body
        for body in lab_router.uci_sections("firewall").values()
        if body.get(".type") == "forwarding"
        and {str(item) for item in (body.get("src"), body.get("dest"))} == {_NET, "lan"}
    ]
    assert not forwarding


@when("I turn off cast discovery for the disposable network")
def disable_cast_discovery(ezui: EzuiBrowser) -> None:
    _open(ezui, "/settings")
    form = ezui.page.locator("#general-form")
    if "editing" not in (form.get_attribute("class") or ""):
        form.locator("[data-set-edit]").click()
    box = form.locator("#cast-discovery")
    assert box.is_checked()
    box.uncheck()
    _click_save(ezui, form.locator("[data-set-save]"))


@then("cast discovery is stopped and its rules are gone")
def cast_discovery_stopped(ezui: EzuiBrowser) -> None:
    assert not _cast_config_enabled()
    assert not _cast_discovery_rules()
    mdns = lab_router.uci_sections("mdns_repeater").get("main", {})
    assert "interface" not in mdns
    assert lab_router.ssh_run("/etc/init.d/mdns-repeater running", check=False).returncode != 0
    assert lab_router.ssh_run("/etc/init.d/mdns-repeater enabled", check=False).returncode != 0
