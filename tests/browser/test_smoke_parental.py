"""Parental controls cards."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from playwright.sync_api import expect
from pytest_bdd import scenario
from tests.browser.support.navigation import goto

FEATURE = Path(__file__).resolve().parent / "features" / "parental_cards.feature"


@scenario(str(FEATURE), "All-children controls are visible and Add child allows one blank card")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_controls_and_one_blank_child(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "Saved child controls are always visible")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_child_schedule_edit(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "A saved child persists after reload")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_child_persists(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "Empty schedule offers an add time button")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_empty_schedule_add_row() -> None:
    pass


@scenario(str(FEATURE), "Random MAC device returns to known devices")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_random_mac_device_known(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "Deleting a child returns its device without a reload")
@pytest.mark.browser
@pytest.mark.smoke
def test_parental_delete_child_returns_device(sweep_lab_resources) -> None:
    pass


@scenario(str(FEATURE), "A child schedule applies immediately and reloads")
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


@pytest.mark.browser
@pytest.mark.smoke
def test_parental_row_edit_transitions_animate(ezui) -> None:
    goto(ezui.page, ezui.config, "/parental")
    ezui.page.locator("#add-child").click()
    card = ezui.page.locator('article[data-draft-card="child"]').first
    expect(card).to_be_visible()
    table = card.locator("table.time-table")
    block = table.locator("xpath=..")
    draft = table.locator("tr[data-draft]")

    opened = block.evaluate(
        """block => {
          block.querySelector('.table-add-bar [data-add-open]').click();
          return {
            transition: block.classList.contains("edit-transition"),
            animations: block.getAnimations({ subtree: true }).length,
            draftHidden: block.querySelector("tr[data-draft]").hidden,
          };
        }"""
    )
    assert opened["transition"] is True
    assert opened["animations"] > 0
    assert opened["draftHidden"] is False
    expect(draft).to_be_visible()
    expect(block).not_to_have_class(re.compile(r"\bedit-transition\b"))

    draft.locator("button[data-day]").first.click()
    draft.locator("[data-t='sh']").select_option("08")
    draft.locator("[data-t='sm']").select_option("00")
    draft.locator("[data-t='eh']").select_option("09")
    draft.locator("[data-t='em']").select_option("00")
    added = block.evaluate(
        """block => {
          block.querySelector("tr[data-draft] [data-row-add]").click();
          const row = block.querySelector("tr[data-set]");
          const ghost = document.querySelector("table.row-ghost");
          return {
            rowTransition: block.classList.contains("edit-transition"),
            rowAnimations: row?.getAnimations({ subtree: true }).length || 0,
            rowClip: row ? getComputedStyle(row).clipPath : "",
            ghost: !!ghost,
            rows: block.querySelectorAll("tr[data-set]").length,
            draftHidden: block.querySelector("tr[data-draft]").hidden,
          };
        }"""
    )
    assert added["rowTransition"] is False
    assert added["rowAnimations"] > 0
    assert added["rowClip"] == "none"
    assert added["ghost"] is True
    assert added["rows"] == 1
    assert added["draftHidden"] is True

    row = table.locator("tr[data-set]").first
    entered = row.evaluate(
        """row => {
          row.querySelector("[data-row-edit]").click();
          return {
            editing: row.dataset.editing !== undefined,
            transition: row.classList.contains("edit-transition"),
            animations: row.getAnimations({ subtree: true }).length,
          };
        }"""
    )
    assert entered["editing"] is True
    assert entered["transition"] is True
    assert entered["animations"] > 0
    exited = row.evaluate(
        """row => {
          row.querySelector("[data-row-cancel]").click();
          return {
            editing: row.dataset.editing !== undefined,
            transition: row.classList.contains("edit-transition"),
            animations: row.getAnimations({ subtree: true }).length,
          };
        }"""
    )
    assert exited["editing"] is False
    assert exited["transition"] is True
    assert exited["animations"] > 0
    removed = row.evaluate(
        """row => {
          row.querySelector("[data-row-del]").click();
          return {
            leaving: row.classList.contains("row-leaving"),
            animations: row.getAnimations({ subtree: true }).length,
          };
        }"""
    )
    assert removed["leaving"] is True
    assert removed["animations"] > 0
    expect(table.locator("tr[data-set]")).to_have_count(0)
    card.locator(".draft-actions [data-draft-cancel]").click()
    expect(ezui.page.locator('article[data-draft-card="child"]')).to_have_count(0)
