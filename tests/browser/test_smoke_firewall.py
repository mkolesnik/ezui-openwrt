"""Firewall and fixed-address persistence on disposable lab data."""

from __future__ import annotations

from pathlib import Path

import pytest
from pytest_bdd import scenario
from tests.browser.steps import firewall_steps as steps
from tests.browser.support import lab_router, network_env
from tests.lab_env import FIREWALL_TEST

FEATURE = Path(__file__).resolve().parent / "features" / "firewall_cards.feature"


@scenario(str(FEATURE), "Disposable rules and fixed addresses can be saved, changed, and removed")
@pytest.mark.browser
@pytest.mark.slow
def test_disposable_firewall_and_addresses(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "Rule saves refresh the page and cancel restores the list")
@pytest.mark.browser
@pytest.mark.slow
def test_rule_save_refreshes_and_cancel_restores(sweep_lab_resources) -> None:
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


@scenario(str(FEATURE), "Port-forward presets pre-fill the editable add row")
@pytest.mark.browser
@pytest.mark.smoke
def test_port_forward_presets() -> None:
    pass


@scenario(str(FEATURE), "Renaming a network keeps its rule and port forward editable")
@pytest.mark.browser
@pytest.mark.slow
def test_rename_network_keeps_forward_editable(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "Zone policy and reach save to UCI")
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
        steps._edit(form, "set")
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
        steps._click_save(ezui, form.locator("[data-set-save]"))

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
