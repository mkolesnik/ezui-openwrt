"""First-run password setup page (opens /setup directly)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pytest_bdd import scenario

FEATURE = Path(__file__).resolve().parent / "features" / "setup_password.feature"


@scenario(str(FEATURE), "Setup page shows password controls and live rules")
@pytest.mark.browser
@pytest.mark.smoke
def test_setup_password_page() -> None:
    pass


@scenario(str(FEATURE), "Setup password applies and closes first run")
@pytest.mark.browser
@pytest.mark.smoke
def test_setup_password_applies() -> None:
    pass
