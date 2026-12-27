"""VLAN identity validation (live lab; run after make install)."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import expect
from pytest_bdd import scenario
from tests.browser.support import lab_router, network_env
from tests.browser.support.navigation import goto
from tests.lab_env import VLAN_TEST

FEATURE = Path(__file__).resolve().parent / "features" / "network_lifecycle_vlan.feature"


@scenario(str(FEATURE), "VLAN creation validates its permanent identity")
@pytest.mark.browser
@pytest.mark.slow
@pytest.mark.requires_vlan_lab
def test_vlan_identity_validation(sweep_lab_resources) -> None:
    pass


@pytest.mark.browser
@pytest.mark.slow
@pytest.mark.requires_vlan_lab
def test_vlan_id_edit_and_off_on_round_trip(ezui, sweep_lab_resources) -> None:
    goto(ezui.page, ezui.config, "/network")
    network_env.create_network(ezui.page, VLAN_TEST, tag_ports=True)
    card = ezui.page.locator(f"form.card#{VLAN_TEST.name}")
    network_env.open_advanced(card)
    field = network_env.edit_field(card, "vlan")
    help_button = card.locator("[data-note^='vlan-note-']")
    assert help_button.is_visible()
    help_button.click()
    expect(card.locator("p[id^='vlan-note-']")).to_be_visible()
    card.locator("[data-vlan-id]").fill("43")
    network_env.save_field(ezui.page, field)

    assert lab_router.uci_section_by_name("network", "eth0.42")[0] is None
    assert lab_router.uci_section_by_name("network", "eth0.43")[0]
    assert (lab_router.uci_section("network", VLAN_TEST.name) or {}).get("ezui_vid") == "43"
    bridge = lab_router.uci_section("network", f"ezui_bd_{VLAN_TEST.name}") or {}
    assert "eth0.43" in (bridge.get("ports") or [])
    assert "eth0.42" not in (bridge.get("ports") or [])
    ezui.page.reload(wait_until="domcontentloaded")
    assert ezui.page.locator(f"form.card#{VLAN_TEST.name} [data-vlan-id]").input_value() == "43"

    card = ezui.page.locator(f"form.card#{VLAN_TEST.name}")
    tagged = card.locator("[data-vlan-tagged] input[value='eth0']")
    assert tagged.is_checked()
    network_env.open_advanced(card)
    ports_field = network_env.edit_field(card, "ports")
    untagged = ports_field.locator("input[name='port'][value='eth0']")
    assert not untagged.is_checked()
    assert tagged.is_disabled()
    untagged.evaluate(
        """el => {
          el.checked = true;
          el.dispatchEvent(new Event("change", { bubbles: true }));
        }"""
    )
    assert tagged.is_checked()
    assert tagged.is_disabled()
    network_env.cancel_field(ports_field)
    assert not untagged.is_checked()
    assert tagged.is_checked()
    assert tagged.is_disabled()
    field = network_env.edit_field(card, "vlan")
    tagged.uncheck()
    field.locator("[data-field-save]").click()
    expect(ezui.page.locator(".toast")).to_contain_text(
        "Click Save again to remove connected ports"
    )
    assert "editing" in (field.get_attribute("class") or "")
    assert lab_router.uci_section_by_name("network", "eth0.43")[0]
    network_env.cancel_field(field)
    assert tagged.is_checked()
    card = ezui.page.locator(f"form.card#{VLAN_TEST.name}")
    network_env.open_advanced(card)
    field = network_env.edit_field(card, "vlan")
    card.locator("[data-vlan]").uncheck()
    expect(card.locator("[data-vlan-on]")).to_be_hidden()
    assert not card.locator("[data-vlan-id]").is_disabled()
    field.locator("[data-field-save]").click()
    expect(ezui.page.locator(".toast")).to_contain_text(
        "Click Save again to remove connected ports"
    )
    assert "editing" in (field.get_attribute("class") or "")
    assert lab_router.uci_section_by_name("network", "eth0.43")[0]
    network_env.save_field(ezui.page, field)

    assert lab_router.uci_section_by_name("network", "eth0.43")[0] is None
    assert "ezui_vid" not in (lab_router.uci_section("network", VLAN_TEST.name) or {})
    bridge = lab_router.uci_section("network", f"ezui_bd_{VLAN_TEST.name}") or {}
    assert "eth0.43" not in (bridge.get("ports") or [])

    card = ezui.page.locator(f"form.card#{VLAN_TEST.name}")
    assert card.locator("[data-vlan-id]").input_value() == ""
    expect(card.locator("[data-vlan-on]")).to_be_hidden()
    tagged = card.locator("[data-vlan-tagged] input[value='eth0']")
    assert not tagged.is_checked()
    field = network_env.edit_field(card, "vlan")
    assert not card.locator("[data-vlan]").is_checked()
    network_env.save_field(ezui.page, field)
    network_env.open_advanced(card)
    field = network_env.edit_field(card, "vlan")
    card.locator("[data-vlan]").check()
    network_env.wait_fold(ezui.page, f"form.card#{VLAN_TEST.name} [data-vlan-on]")
    card.locator("[data-vlan-id]").fill("44")
    card.locator("[data-vlan-tagged] input[value='eth0']").check()
    network_env.save_field(ezui.page, field)
    assert lab_router.uci_section_by_name("network", "eth0.44")[0]
    assert (lab_router.uci_section("network", VLAN_TEST.name) or {}).get("ezui_vid") == "44"
