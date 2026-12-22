"""Parental controls cards."""

from __future__ import annotations

from pathlib import Path

import pytest
from pytest_bdd import scenario

FEATURE = Path(__file__).resolve().parent / "features" / "parental_cards.feature"


@scenario(str(FEATURE), "All-children controls are visible")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_all_children(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "Add child allows one blank card")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_one_blank_child(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "Editing a child reveals the schedule table")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_child_schedule_edit(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "A saved child persists after reload")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_child_persists(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "Empty schedule keeps the add row")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_empty_schedule_add_row() -> None:
    pass


@scenario(str(FEATURE), "Random MAC device returns to known devices")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_random_mac_device_known(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "Cancelling a child restores its device and schedule")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_cancel_restores() -> None:
    pass


@scenario(str(FEATURE), "Deleting a child returns its device without a reload")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_delete_child_returns_device(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "A child schedule saves and reloads")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_schedule_save_reload(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "Renaming a saved child keeps its device and schedule")
@pytest.mark.browser
@pytest.mark.slow
def test_parental_rename_keeps_policy(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "All-children and quick controls reflect mode changes")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_all_children_modes(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "A child override updates firewall policy")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_child_override(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "Quick controls change child and all-children policy")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_quick_controls(sweep_lab_resources) -> None:
    pass
