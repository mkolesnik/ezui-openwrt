"""VLAN identity validation (live lab; run after make install)."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import expect
from pytest_bdd import scenario
from tests.browser.support import lab_router, network_env
from tests.browser.support.navigation import goto
from tests.browser.support.waits import wait_for_post_save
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
def test_vlan_id_edit_replaces_owned_devices(ezui, sweep_lab_resources) -> None:
    goto(ezui.page, ezui.config, "/network")
    network_env.create_network(ezui.page, VLAN_TEST, tag_ports=True)
    card = ezui.page.locator(f"form.card#{VLAN_TEST.name}")
    card.locator("[data-net-edit]").click()
    network_env.open_advanced(card)
    help_button = card.locator("[data-note^='vlan-note-']")
    assert help_button.is_visible()
    help_button.click()
    expect(card.locator("p[id^='vlan-note-']")).to_be_visible()
    card.locator("[data-vlan-id]").fill("43")
    wait_for_post_save(ezui.page, card.locator("[data-net-save]"))
    ezui.page.locator(f"form.card#{VLAN_TEST.name}").wait_for(state="visible", timeout=30_000)

    assert lab_router.uci_section_by_name("network", "eth0.42")[0] is None
    assert lab_router.uci_section_by_name("network", "eth0.43")[0]
    assert (lab_router.uci_section("network", VLAN_TEST.name) or {}).get("ezui_vid") == "43"
    bridge = lab_router.uci_section("network", f"ezui_bd_{VLAN_TEST.name}") or {}
    assert "eth0.43" in (bridge.get("ports") or [])
    assert "eth0.42" not in (bridge.get("ports") or [])
    ezui.page.reload(wait_until="domcontentloaded")
    assert ezui.page.locator(f"form.card#{VLAN_TEST.name} [data-vlan-id]").input_value() == "43"


@pytest.mark.browser
@pytest.mark.slow
@pytest.mark.requires_vlan_lab
def test_vlan_off_and_on_round_trip(ezui, sweep_lab_resources) -> None:
    goto(ezui.page, ezui.config, "/network")
    network_env.create_network(ezui.page, VLAN_TEST, tag_ports=True)
    card = ezui.page.locator(f"form.card#{VLAN_TEST.name}")
    card.locator("[data-net-edit]").click()
    network_env.open_advanced(card)
    card.locator("[data-vlan]").uncheck()
    expect(card.locator("[data-vlan-id]")).to_be_disabled()
    wait_for_post_save(ezui.page, card.locator("[data-net-save]"))

    assert lab_router.uci_section_by_name("network", "eth0.42")[0] is None
    assert "ezui_vid" not in (lab_router.uci_section("network", VLAN_TEST.name) or {})
    bridge = lab_router.uci_section("network", f"ezui_bd_{VLAN_TEST.name}") or {}
    assert "eth0.42" not in (bridge.get("ports") or [])

    card = ezui.page.locator(f"form.card#{VLAN_TEST.name}")
    assert card.locator("[data-vlan-id]").input_value() == ""
    assert card.locator("[data-vlan-id]").is_disabled()
    card.locator("[data-net-edit]").click()
    network_env.open_advanced(card)
    card.locator("[data-vlan]").check()
    card.locator("[data-vlan-id]").fill("44")
    card.locator("[data-vlan-tagged] input[value='eth0']").check()
    wait_for_post_save(ezui.page, card.locator("[data-net-save]"))
    assert lab_router.uci_section_by_name("network", "eth0.44")[0]
    assert (lab_router.uci_section("network", VLAN_TEST.name) or {}).get("ezui_vid") == "44"
