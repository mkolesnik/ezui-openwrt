"""Dashboard layout and gauges."""

from __future__ import annotations

from pathlib import Path

import pytest
from pytest_bdd import scenario

FEATURE = Path(__file__).resolve().parent / "features" / "dashboard.feature"


@scenario(str(FEATURE), "Dashboard boxes follow the product layout")
@pytest.mark.browser
@pytest.mark.smoke
def test_dashboard_box_layout() -> None:
    pass


@scenario(str(FEATURE), "Dashboard layout choices persist")
@pytest.mark.browser
@pytest.mark.smoke
def test_dashboard_layout_persist() -> None:
    pass


@scenario(str(FEATURE), "Dashboard network shortcuts reach the matching card")
@pytest.mark.browser
@pytest.mark.smoke
def test_network_shortcut() -> None:
    pass


@scenario(str(FEATURE), "System gauges use real home-admin readings")
@pytest.mark.browser
@pytest.mark.smoke
def test_system_gauges() -> None:
    pass


@scenario(str(FEATURE), "Dashboard device pin stays in place")
@pytest.mark.browser
@pytest.mark.smoke
def test_dashboard_pin_stays_in_place() -> None:
    pass


@scenario(str(FEATURE), "Pinning two dashboard devices queues both actions")
@pytest.mark.browser
@pytest.mark.smoke
def test_dashboard_two_pins_queue() -> None:
    pass


@scenario(str(FEATURE), "Dashboard adblock switch changes UCI")
@pytest.mark.browser
@pytest.mark.smoke
def test_dashboard_adblock_switch() -> None:
    pass
