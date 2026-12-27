"""Firewall and fixed-address persistence on disposable lab data."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect
from pytest_bdd import scenario
from tests.browser.steps import firewall_steps as steps
from tests.browser.support import lab_router, network_env
from tests.browser.support.navigation import goto
from tests.lab_env import FIREWALL_TEST

FEATURE = Path(__file__).resolve().parent / "features" / "firewall_cards.feature"


@scenario(str(FEATURE), "Disposable rules and fixed addresses apply and remove")
@pytest.mark.browser
@pytest.mark.slow
def test_disposable_firewall_and_addresses(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "Rule rows apply immediately without refreshing the page")
@pytest.mark.browser
@pytest.mark.slow
def test_rule_rows_apply_immediately_without_refreshing_page(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "A device rule names both networks")
@pytest.mark.browser
@pytest.mark.slow
def test_device_rule_names_both_networks(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "A port forward uses the device network and a protocol")
@pytest.mark.browser
@pytest.mark.slow
def test_port_forward_uses_device_network(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "Port-forward presets pre-fill the add row")
@pytest.mark.browser
@pytest.mark.smoke
def test_port_forward_presets() -> None:
    pass


@scenario(str(FEATURE), "Renaming a network keeps its rule and port forward")
@pytest.mark.browser
@pytest.mark.slow
def test_rename_network_keeps_forward_editable(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "Zone policy and reach apply immediately")
@pytest.mark.browser
@pytest.mark.smoke
def test_firewall_zone_policy_reach() -> None:
    pass


@scenario(str(FEATURE), "Cast and discovery switches reflect discovery across networks")
@pytest.mark.browser
@pytest.mark.slow
def test_firewall_cast_discovery() -> None:
    pass


@pytest.mark.browser
@pytest.mark.smoke
def test_firewall_policy_toggles_wan_help_and_rule_allow_column(ezui) -> None:
    goto(ezui.page, ezui.config, "/firewall")
    wan = ezui.page.locator("form#wan")
    intro = wan.locator("#wan-intro")
    expect(intro).to_be_hidden()
    wan.locator('h2 [data-note="wan-intro"]').click()
    expect(intro).to_be_visible()
    assert "keeps devices on your network private" in intro.inner_text()

    assert wan.locator(".draft-actions, [data-draft-save]").count() == 0
    assert wan.locator("select[name='input'], select[name='output']").count() == 0
    expect(wan.locator("table[data-rules='net'] th", has_text="Allow?")).to_have_count(1)
    advanced = wan.locator("input[data-mode]").first
    if not advanced.is_checked():
        advanced.click()
    toggle = wan.locator(".toggle:has([data-policy-value][name='input']) [data-policy-toggle]")
    value = wan.locator("[data-policy-value][name='input']")
    expect(toggle).to_be_enabled()
    assert value.input_value() == ("ACCEPT" if toggle.is_checked() else "REJECT")
    rules = wan.locator("table[data-rules='net']")
    rules.locator("xpath=..").locator(".table-add-bar [data-add-open]").click()
    target = wan.locator("table[data-rules='net'] tr[data-draft] input[data-f='target']")
    expect(target).to_be_visible()
    assert not target.is_checked()
    assert target.locator("xpath=ancestor::label").inner_text().strip() == "Allow"
    target.locator("xpath=ancestor::tr").locator("[data-draft-cancel]").click()


@pytest.mark.browser
@pytest.mark.smoke
def test_immediate_rule_unsaved_failure_reloads_saved_rows(ezui) -> None:
    goto(ezui.page, ezui.config, "/firewall")
    name = "Failed immediate rule"
    pattern = "**/firewall/zones/wan/action"

    def fail(route):
        if route.request.method == "POST":
            route.fulfill(
                status=503,
                content_type="application/json",
                body=json.dumps({"ok": False, "error": "Could not save the rule."}),
            )
        else:
            route.continue_()

    ezui.page.route(pattern, fail)
    try:
        table = ezui.page.locator("form#wan table[data-rules]")
        table.locator("xpath=..").locator(".table-add-bar [data-add-open]").click()
        draft = table.locator("tr[data-draft]")
        draft.locator('input[data-f="name"]').fill(name)
        draft.locator("input[data-port]").fill("8081")
        with ezui.page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and response.url.endswith("/firewall/zones/wan/action")
            )
        ) as response:
            draft.locator("[data-rule-submit]").click()
        assert response.value.status == 503
        ezui.page.wait_for_function(
            """() => !document.documentElement.dataset.ezuiBusy &&
              !document.querySelector('form[data-submitting="1"]')"""
        )
        expect(ezui.page.locator(".toast")).to_contain_text("Could not save the rule.")
        expect(
            ezui.page.locator("form#wan table[data-rules] tr[data-set]", has_text=name)
        ).to_have_count(0)
        expect(ezui.page.locator("form#wan table[data-rules] tr[data-draft]")).to_be_hidden()
        assert not any(
            body.get("name") == name for body in lab_router.uci_sections("firewall").values()
        )
        assert ezui.console.metadata == [{"kind": "http_resource", "status": 503, "path": "other"}]
        assert len(ezui.console.errors) == 1
        ezui.console._errors.clear()
        ezui.console._metadata.clear()
    finally:
        ezui.page.unroute(pattern, fail)


@pytest.mark.browser
@pytest.mark.smoke
def test_firewall_rule_rows_crossfade_draft_and_wipe_remove(ezui, sweep_lab_resources) -> None:
    name = "ezuibtestrowanim"
    goto(ezui.page, ezui.config, "/firewall")
    form = ezui.page.locator("form#global-rules")
    table = form.locator("table[data-add]")
    block = table.locator("xpath=..")
    draft = table.locator("tr[data-draft]")
    if draft.is_hidden():
        block.locator(".table-add-bar [data-add-open]").click()
    draft.locator('input[data-f="name"]').fill(name)
    with ezui.page.expect_response(
        lambda response: (
            response.request.method == "POST"
            and urlsplit(response.url).path == "/firewall/rules/action"
        )
    ) as response:
        added = draft.evaluate(
            """draft => {
              const table = draft.closest("table");
              draft.querySelector("[data-form-submit]").click();
              const row = [...table.querySelectorAll("tr[data-set]")].find(
                item => item.textContent.includes("ezuibtestrowanim"),
              );
              const ghost = document.querySelector("table.row-ghost");
              return {
                animations: row ? row.getAnimations({ subtree: true }).length : 0,
                clip: row ? getComputedStyle(row).clipPath : "",
                ghost: !!ghost,
                ghostAnimations: ghost ? ghost.getAnimations({ subtree: true }).length : 0,
                draftHidden: draft.hidden,
              };
            }"""
        )
    assert response.value.ok
    assert added["animations"] > 0
    assert added["clip"] == "none"
    assert added["ghost"] is True
    assert added["ghostAnimations"] > 0
    assert added["draftHidden"] is True
    ezui.page.wait_for_function(
        """() => !document.documentElement.dataset.ezuiBusy &&
          !document.querySelector('form[data-submitting="1"]')"""
    )
    row = ezui.page.locator("form#global-rules tr[data-set]", has_text=name)
    expect(row).to_have_count(1)
    was_last = table.locator("tr[data-set]").count() == 1

    def reject_delete(route):
        if route.request.method != "POST":
            route.continue_()
            return
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": False, "error": "Rule rejected."}),
        )

    ezui.page.route("**/firewall/rules/action", reject_delete)
    try:
        button = row.locator("[data-row-del]")
        button.click()
        assert "armed" in (button.get_attribute("class") or "")
        with ezui.page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and urlsplit(response.url).path == "/firewall/rules/action"
            )
        ) as response:
            pending = row.evaluate(
                """row => {
                  row.querySelector("[data-row-del]").click();
                  return {
                    pending: row.classList.contains("row-pending"),
                    semantic: row.hasAttribute("data-set"),
                    leaving: row.classList.contains("row-leaving"),
                    visible: row.getBoundingClientRect().height > 0,
                  };
                }"""
            )
        assert response.value.status == 200
        assert pending == {
            "pending": True,
            "semantic": True,
            "leaving": False,
            "visible": True,
        }
        ezui.page.wait_for_function(
            """() => !document.documentElement.dataset.ezuiBusy &&
              !document.querySelector('form[data-submitting="1"]')"""
        )
        row = ezui.page.locator("form#global-rules tr[data-set]", has_text=name)
        expect(row).to_have_count(1)
        expect(row).to_be_visible()
        assert row.evaluate(
            """row => ({
              pending: row.classList.contains("row-pending"),
              leaving: row.classList.contains("row-leaving"),
            })"""
        ) == {"pending": False, "leaving": False}
        expect(ezui.page.locator(".toast")).to_contain_text("Rule rejected.")
    finally:
        ezui.page.unroute("**/firewall/rules/action", reject_delete)

    button = row.locator("[data-row-del]")
    button.click()
    assert "armed" in (button.get_attribute("class") or "")
    with ezui.page.expect_response(
        lambda response: (
            response.request.method == "POST"
            and urlsplit(response.url).path == "/firewall/rules/action"
        )
    ) as response:
        pending = row.evaluate(
            """row => {
              row.querySelector("[data-row-del]").click();
              return {
                pending: row.classList.contains("row-pending"),
                semantic: row.hasAttribute("data-set"),
                leaving: row.classList.contains("row-leaving"),
                visible: row.getBoundingClientRect().height > 0,
              };
            }"""
        )
    assert response.value.ok
    assert pending == {
        "pending": True,
        "semantic": True,
        "leaving": False,
        "visible": True,
    }
    if was_last:
        ezui.page.wait_for_function(
            """() => {
              const table = document.querySelector("form#global-rules table[data-add]");
              return !!table && table.classList.contains("row-leaving") &&
                table.getAnimations({ subtree: true }).length > 0;
            }"""
        )
        wiping = ezui.page.locator("form#global-rules table[data-add]").evaluate(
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
    else:
        ezui.page.wait_for_function(
            """name => {
              const row = [...document.querySelectorAll("form#global-rules tr.row-leaving")]
                .find(item => item.textContent.includes(name));
              return !!row && row.getAnimations({ subtree: true }).length > 0;
            }""",
            arg=name,
        )
        removed = ezui.page.locator("form#global-rules tr.row-leaving", has_text=name).evaluate(
            """row => ({
              leaving: row.classList.contains("row-leaving"),
              animations: row.getAnimations({ subtree: true }).length,
              clip: getComputedStyle(row).clipPath,
            })"""
        )
        assert removed["leaving"] is True
        assert removed["animations"] > 0
        assert removed["clip"] != "none"
    ezui.page.wait_for_function(
        """() => !document.documentElement.dataset.ezuiBusy &&
          !document.querySelector('form[data-submitting="1"]')"""
    )
    expect(ezui.page.locator("form#global-rules tr[data-set]", has_text=name)).to_have_count(0)
    if was_last:
        expect(ezui.page.locator("form#global-rules table[data-add]")).to_be_hidden()
        expect(ezui.page.locator("form#global-rules p.list-empty")).to_be_visible()


@pytest.mark.browser
@pytest.mark.slow
def test_selector_uses_luci_reservation(sweep_lab_resources, ezui) -> None:
    steps._open(ezui, "/network")
    network_env.ensure_network(ezui.page, FIREWALL_TEST)
    host_a = "10.77.7.250"
    host_b = "10.77.7.251"
    lab_router.ssh_run(
        "uci set dhcp.luci_ezui_a=host; "
        "uci set dhcp.luci_ezui_a.mac='02:00:00:00:00:0a'; "
        f"uci set dhcp.luci_ezui_a.ip='{host_a}'; "
        "uci set dhcp.luci_ezui_a.name='luci-a'; "
        "uci set dhcp.luci_ezui_b=host; "
        "uci set dhcp.luci_ezui_b.mac='02:00:00:00:00:0b'; "
        f"uci set dhcp.luci_ezui_b.ip='{host_b}'; "
        "uci set dhcp.luci_ezui_b.name='luci-b'; "
        "uci commit dhcp"
    )
    try:
        steps._open(ezui, "/firewall")
        pinned = ezui.page.locator("#firewall-pinned").text_content() or ""
        assert host_a in pinned and host_b in pinned, pinned
        form = ezui.page.locator("form#device-rules")
        steps._device_draft(
            form,
            "ezuibtestluci",
            FIREWALL_TEST.name,
            host_a,
            FIREWALL_TEST.name,
            host_b,
            "",
            "REJECT",
        )

        steps._open(ezui, "/firewall")
        row = ezui.page.locator("form#device-rules tr[data-set]", has_text="ezuibtestluci")
        assert row.count() == 1
        steps._assert_firewall_row(
            row,
            ezui_type="rule",
            name="ezuibtestluci",
            src=FIREWALL_TEST.name,
            src_ip=host_a,
            dest_ip=host_b,
        )
    finally:
        sections = [
            section
            for section, body in lab_router.uci_sections("firewall").items()
            if body.get("name") == "ezuibtestluci"
        ]
        commands = [f"uci -q delete firewall.{section}" for section in sections]
        commands.extend(
            [
                "uci -q delete dhcp.luci_ezui_a",
                "uci -q delete dhcp.luci_ezui_b",
                "uci commit dhcp",
            ]
        )
        lab_router.ssh_run("; ".join(commands), check=False)
