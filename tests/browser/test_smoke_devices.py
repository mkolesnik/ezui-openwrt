"""Device filter and Devices seen behaviors."""

from __future__ import annotations

from pathlib import Path

import pytest
from pytest_bdd import scenario

FEATURE = Path(__file__).resolve().parent / "features" / "shared_devices.feature"


@scenario(str(FEATURE), "Seen filters keep independent dashboard and network state")
@pytest.mark.browser
@pytest.mark.slow
@pytest.mark.requires_vlan_lab
def test_seen_filter_independent(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "Seen Add creates one fixed address")
@pytest.mark.browser
@pytest.mark.slow
def test_seen_add_fixed_address(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "Seen filter persists in ezui_dash after reload")
@pytest.mark.browser
@pytest.mark.smoke
def test_seen_filter_persists() -> None:
    pass


@scenario(str(FEATURE), "Device polling preserves local interaction state")
@pytest.mark.browser
@pytest.mark.smoke
def test_poll_preserves_filter() -> None:
    pass


@scenario(str(FEATURE), "Dashboard device rows show live chrome")
@pytest.mark.browser
@pytest.mark.smoke
def test_dashboard_device_chrome() -> None:
    pass


@scenario(str(FEATURE), "Dashboard known devices sort by column controls")
@pytest.mark.browser
@pytest.mark.smoke
def test_dashboard_device_sort() -> None:
    pass


@scenario(str(FEATURE), "Network seen devices sort by column controls")
@pytest.mark.browser
@pytest.mark.smoke
def test_network_device_sort() -> None:
    pass


@scenario(str(FEATURE), "Devices seen Add is edit-only on LAN")
@pytest.mark.browser
@pytest.mark.smoke
def test_lan_seen_add_edit_only() -> None:
    pass
