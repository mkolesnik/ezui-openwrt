"""Network delete confirm (live lab; needs an extra network card)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pytest_bdd import scenario

FEATURE = Path(__file__).resolve().parent / "features" / "network_lifecycle_delete.feature"


@scenario(str(FEATURE), "Whole-network Delete uses the five-second confirm pattern")
@pytest.mark.browser
@pytest.mark.slow
@pytest.mark.requires_vlan_lab
def test_network_delete_confirm(sweep_lab_resources) -> None:
    pass
