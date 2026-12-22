"""Network lifecycle smoke scenarios."""

from __future__ import annotations

from pathlib import Path

import pytest
from pytest_bdd import scenario

FEATURE = Path(__file__).resolve().parent / "features" / "network_lifecycle.feature"


@scenario(str(FEATURE), "Only one blank network can be open")
@pytest.mark.browser
@pytest.mark.smoke
def test_one_blank_network() -> None:
    pass


@scenario(str(FEATURE), "Custom networks default IPv6 off and can enable IPv6 addressing")
@pytest.mark.browser
@pytest.mark.slow
def test_custom_network_ipv6_toggle(sweep_lab_resources) -> None:
    pass
