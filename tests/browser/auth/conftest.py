"""Real-auth browser suite: only the disposable auth E2E VM may run it."""

from __future__ import annotations

import os
from pathlib import Path

import pytest


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    auth_root = Path(__file__).resolve().parent
    auth_items = [
        item for item in items if Path(str(item.path)).resolve().is_relative_to(auth_root)
    ]
    if not auth_items:
        return
    if os.environ.get("EZUI_E2E_MODE") != "auth":
        raise pytest.UsageError(
            "tests/browser/auth requires the disposable E2E auth VM; "
            "run make test-browser and never point it at staging or hardware"
        )


@pytest.fixture(autouse=True)
def auth_vm_baseline(ezui):
    """Each test starts from an empty root password, no sessions, no rate limits."""
    from tests.browser.support import lab_router

    lab_router.reset_auth_baseline()
    lab_router.wait_health(ezui.config)
    yield
