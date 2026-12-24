"""Global chrome: titles, nav, Expert mode."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import expect
from pytest_bdd import scenario
from tests.browser.support.navigation import goto

FEATURE = Path(__file__).resolve().parent / "features" / "global_navigation.feature"


@scenario(
    str(FEATURE),
    "Main pages use EZUI titles and desktop navigation lists every destination",
)
@pytest.mark.browser
@pytest.mark.smoke
def test_main_page_titles_and_desktop_nav() -> None:
    pass


@scenario(str(FEATURE), "Expert mode opens the backup UI")
@pytest.mark.browser
@pytest.mark.smoke
def test_expert_mode() -> None:
    pass


@scenario(str(FEATURE), "Language picker switches to Russian and persists")
@pytest.mark.browser
@pytest.mark.smoke
def test_language_switch() -> None:
    pass


@pytest.mark.browser
@pytest.mark.smoke
def test_language_picker_header_layout(ezui) -> None:
    goto(ezui.page, ezui.config, "/")
    picker = ezui.page.locator("nav.nav-desktop [data-lang-picker]")
    toggle = picker.locator("[data-lang-toggle]")
    expect(toggle).to_be_visible()
    expect(toggle.locator(".lang-flag")).to_be_visible()
    expect(toggle.locator(".lang-name")).to_have_text("English")
    toggle.click()
    panel = picker.locator("[data-lang-panel]")
    expect(panel).to_be_visible()
    options = panel.locator("[data-lang-option]")
    expect(options).to_have_count(2)
    expect(options.nth(0).locator(".lang-name")).to_have_text("English")
    expect(options.nth(1).locator(".lang-name")).to_have_text("Русский")
    for index in range(2):
        expect(options.nth(index).locator(".lang-flag")).to_be_visible()
    ezui.page.keyboard.press("Escape")
    expect(panel).to_be_hidden()

    settings_link = ezui.page.locator("nav.nav-desktop a[href='/settings']")
    expert_link = ezui.page.locator("nav.nav-desktop a", has_text="Expert mode")
    logout = ezui.page.locator("nav.nav-desktop [data-nav-logout]")
    boxes = [item.bounding_box() for item in (settings_link, toggle, expert_link, logout)]
    assert all(boxes), boxes
    assert boxes[0]["x"] < boxes[1]["x"] < boxes[2]["x"] < boxes[3]["x"]
    assert boxes[1]["x"] > 640
    network_link = ezui.page.locator("nav.nav-desktop a[href='/network']")
    network_link.hover()
    assert "rgba(11, 110, 79, 0.4)" in network_link.evaluate("el => getComputedStyle(el).boxShadow")
    toggle.hover()
    assert "rgba(11, 110, 79, 0.4)" in toggle.evaluate("el => getComputedStyle(el).boxShadow")
    assert toggle.evaluate("el => getComputedStyle(el).borderTopLeftRadius") == "0px"
    logout.hover()
    assert "rgba(11, 110, 79, 0.4)" in logout.evaluate("el => getComputedStyle(el).boxShadow")
    assert logout.evaluate("el => getComputedStyle(el).borderTopLeftRadius") == "0px"

    ezui.page.set_viewport_size({"width": 390, "height": 844})
    goto(ezui.page, ezui.config, "/")
    expect(ezui.page.locator("button.hamburger")).to_be_visible()
    mobile_toggle = ezui.page.locator("[data-lang-picker] [data-lang-toggle]")
    expect(mobile_toggle).to_be_visible()
    assert ezui.page.locator(".nav-overlay [data-lang-picker]").count() == 0
    box = mobile_toggle.bounding_box()
    assert box and box["x"] > 195 and box["x"] + box["width"] <= 390
    overlay = ezui.page.locator(".nav-overlay")
    expect(overlay).to_be_hidden()
    ezui.page.locator("button.hamburger").click()
    expect(overlay).to_be_visible()
    selected = overlay.locator("a.here")
    expect(selected).to_have_text("Dashboard")
    assert "rgb(11, 110, 79)" in selected.evaluate("el => getComputedStyle(el).boxShadow")
    overlay_other = overlay.locator("a[href='/network']")
    overlay_other.hover()
    assert "rgba(11, 110, 79, 0.4)" in overlay_other.evaluate(
        "el => getComputedStyle(el).boxShadow"
    )
    assert overlay_other.evaluate("el => getComputedStyle(el).borderTopLeftRadius") == "0px"
    expect(mobile_toggle).to_be_visible()
    mobile_toggle.click()
    expect(ezui.page.locator("[data-lang-panel]")).to_be_visible()
    ezui.page.keyboard.press("Escape")
    expect(ezui.page.locator("[data-lang-panel]")).to_be_hidden()


@pytest.mark.browser
@pytest.mark.smoke
def test_toggle_labels_and_help_are_consistent(ezui) -> None:
    checks = (
        (
            "/network",
            '[data-note="lan-inet"]',
            "#lan-inet",
            'form#lan label.mode:has(input[name="internet"]) .switch',
        ),
        (
            "/settings",
            '[data-note="cast-discovery-note"]',
            "#cast-discovery-note",
            "form#general-form label.mode:has(#cast-discovery) .switch",
        ),
        (
            "/settings",
            '[data-note="auto-update-note"]',
            "#auto-update-note",
            "form#general-form label.mode:has(#auto-update) .switch",
        ),
        (
            "/settings",
            '[data-note="rebind-domains-note"]',
            "#rebind-domains-note",
            "form#general-form label.mode:has(#trusted-rebind-domains) .switch",
        ),
        (
            "/adblock",
            '[data-note="force-dns-note"]',
            "#force-dns-note",
            'form#global-settings label.mode:has(input[name="nftforce"]) .switch',
        ),
    )
    for path, help_selector, hint_selector, switch_selector in checks:
        goto(ezui.page, ezui.config, path)
        bad = ezui.page.evaluate(
            """() => [...document.querySelectorAll(
                    ".toggle-label, .toggle-label .feed-name, .toggle-label .marquee-inner"
                )]
                .map((el) => {
                    const cs = getComputedStyle(el);
                    return {
                        text: el.textContent.trim(),
                        size: cs.fontSize,
                        color: cs.color,
                        wrap: el.matches(".toggle-label") ? cs.whiteSpace : "normal",
                    };
                })
                .filter(
                    (item) =>
                        item.size !== "16px" ||
                        item.color !== "rgb(28, 36, 48)" ||
                        item.wrap !== "normal"
                )"""
        )
        assert bad == [], f"{path}: {bad}"
        assert ezui.page.locator("label.mode:has(.switch) button.help").count() == 0
        help_button = ezui.page.locator(help_selector)
        hint = ezui.page.locator(hint_selector)
        help_button.click()
        expect(hint).to_be_visible()
        switch_box = ezui.page.locator(switch_selector).bounding_box()
        hint_box = hint.bounding_box()
        assert switch_box and hint_box
        assert abs(hint_box["x"] - switch_box["x"]) <= 1
        assert hint_box["y"] >= switch_box["y"] + switch_box["height"] - 2
