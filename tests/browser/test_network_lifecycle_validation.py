"""Network add validation (live lab; run after make install)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pytest_bdd import scenario

FEATURE = Path(__file__).resolve().parent / "features" / "network_lifecycle_validation.feature"


@scenario(str(FEATURE), "A blank network keeps its ports, Delete, and static internet label rules")
@pytest.mark.browser
def test_blank_network_validity_and_internet_label(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "A plain network allows no ports")
@pytest.mark.browser
def test_plain_network_allows_no_ports(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "A pool-less wide subnet keeps representable pool choices")
@pytest.mark.browser
@pytest.mark.slow
def test_pool_less_wide_subnet_keeps_pool_choices(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "A custom network can be edited and used by a client")
@pytest.mark.browser
@pytest.mark.slow
def test_custom_network_edit_and_client(sweep_lab_resources) -> None:
    pass
