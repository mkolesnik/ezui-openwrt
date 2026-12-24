"""Updater settings and unified software status/actions."""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import expect
from tests.browser.support.navigation import goto
from tests.browser.support.waits import wait_for_post_save

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _schedule_values(page) -> dict:
    return page.evaluate(
        """() => {
          const form = document.querySelector('#general-form');
          return {
            checked: form.querySelector('#auto-update').checked,
            cadence: form.querySelector('#auto-update-cadence').value,
            time: form.querySelector('#auto-update-time').value,
            weekday: form.querySelector('#auto-update-weekday').value,
            month_day: form.querySelector('#auto-update-month-day').value,
            unit: form.querySelector('#auto-update-unit').value,
            interval: form.querySelector('#auto-update-interval').value,
          };
        }"""
    )


def _set_control(page, selector: str, value, *, checked: bool = False) -> None:
    page.locator(selector).evaluate(
        """(el, data) => {
          if (data.checked) el.checked = data.value;
          else el.value = data.value;
          el.dispatchEvent(new Event('input', {bubbles: true}));
          el.dispatchEvent(new Event('change', {bubbles: true}));
        }""",
        {"value": value, "checked": checked},
    )


@pytest.mark.browser
@pytest.mark.smoke
def test_auto_update_schedule_ui_and_restore(ezui) -> None:
    goto(ezui.page, ezui.config, "/settings")
    form = ezui.page.locator("#general-form")
    toggle = form.locator("#auto-update")
    schedule = form.locator("[data-auto-update-schedule]")
    weekly = form.locator("[data-auto-update-weekly]")
    monthly = form.locator("[data-auto-update-monthly]")
    custom = form.locator("[data-auto-update-custom]")
    cadence = form.locator("#auto-update-cadence")
    month_day = form.locator("#auto-update-month-day")
    interval = form.locator("#auto-update-interval")
    unit = form.locator("#auto-update-unit")
    update_time = form.locator("#auto-update-time")

    help_button = form.locator('[data-note="auto-update-note"]')
    expect(help_button).to_be_visible()
    help_button.click()
    note = form.locator("#auto-update-note")
    expect(note).to_contain_text("quiet time")
    expect(note).to_contain_text("When the router OS updates")
    expect(note).to_contain_text("EZUI will restart")
    help_button.click()
    expect(ezui.page.locator("#operations-advanced button", has_text="Check")).to_have_count(0)

    original = _schedule_values(ezui.page)
    expect(toggle).to_be_disabled()
    if original["checked"]:
        expect(toggle).to_be_checked()
        expect(schedule).to_be_visible()
    else:
        expect(toggle).not_to_be_checked()
        expect(schedule).to_be_hidden()
    form.locator("[data-set-edit]").click()
    expect(toggle).to_be_enabled()

    def restore_schedule() -> None:
        if ezui.page.is_closed():
            return
        goto(ezui.page, ezui.config, "/settings")
        current = ezui.page.locator("#general-form")
        if "editing" not in (current.get_attribute("class") or ""):
            current.locator("[data-set-edit]").click()
        _set_control(
            ezui.page,
            "#auto-update",
            original["checked"],
            checked=True,
        )
        _set_control(ezui.page, "#auto-update-cadence", original["cadence"])
        _set_control(ezui.page, "#auto-update-weekday", original["weekday"])
        _set_control(ezui.page, "#auto-update-month-day", original["month_day"])
        _set_control(ezui.page, "#auto-update-interval", original["interval"])
        _set_control(ezui.page, "#auto-update-unit", original["unit"])
        _set_control(ezui.page, "#auto-update-time", original["time"])
        wait_for_post_save(ezui.page, current.locator("[data-set-save]"))

    ezui.cleanup.append(restore_schedule)

    if toggle.is_checked():
        toggle.uncheck()
        expect(schedule).to_be_hidden()
    assert update_time.is_enabled()
    toggle.check()
    expect(schedule).to_be_visible()
    fold_class = schedule.evaluate("el => el.parentElement?.className || ''")
    assert "fold" in fold_class
    transition = schedule.evaluate("el => getComputedStyle(el.parentElement).transitionProperty")
    assert "max-height" in transition

    cadence.select_option("weekly")
    expect(weekly).to_be_visible()
    expect(monthly).to_be_hidden()
    expect(custom).to_be_hidden()
    cadence.select_option("monthly")
    expect(monthly).to_be_visible()
    expect(weekly).to_be_hidden()
    expect(custom).to_be_hidden()
    assert month_day.locator("option[value='last']").count() == 1
    assert month_day.locator("option").count() == 29
    month_day.select_option("last")
    cadence.select_option("custom")
    expect(custom).to_be_visible()
    expect(monthly).to_be_hidden()
    expect(weekly).to_be_hidden()
    assert interval.locator("option").all_inner_texts() == ["1", "2", "3", "4", "5", "6"]
    assert unit.locator("option").all_inner_texts() == ["Days", "Weeks", "Months"]
    interval.select_option("2")
    unit.select_option("weeks")
    update_time.fill("03:17")
    cadence.select_option("daily")
    expect(weekly).to_be_hidden()
    expect(monthly).to_be_hidden()
    expect(custom).to_be_hidden()

    form.locator("[data-set-cancel]").click()
    restored = _schedule_values(ezui.page)
    assert restored == original
    if original["checked"]:
        expect(toggle).to_be_checked()
        expect(schedule).to_be_visible()
    else:
        expect(toggle).not_to_be_checked()
        expect(schedule).to_be_hidden()
    if original["checked"] and original["cadence"] == "weekly":
        expect(weekly).to_be_visible()
    else:
        expect(weekly).to_be_hidden()

    form.locator("[data-set-edit]").click()
    toggle.check()
    cadence.select_option("custom")
    interval.select_option("2")
    unit.select_option("weeks")
    update_time.fill("03:17")
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))

    goto(ezui.page, ezui.config, "/settings")
    form = ezui.page.locator("#general-form")
    schedule = form.locator("[data-auto-update-schedule]")
    toggle = form.locator("#auto-update")
    expect(toggle).to_be_checked()
    expect(toggle).to_be_disabled()
    expect(schedule).to_be_visible()
    expect(schedule).to_have_css("border-top-style", "solid")
    expect(form.locator("[data-auto-update-cadence-view]")).to_have_text("Custom")
    expect(form.locator("[data-auto-update-interval-view]")).to_have_text("2 Weeks")
    expect(form.locator("[data-auto-update-time-view]")).to_have_text("03:17")
    values = _schedule_values(ezui.page)
    assert values["cadence"] == "custom"
    assert values["interval"] == "2"
    assert values["unit"] == "weeks"
    assert values["time"] == "03:17"


def _last_check(
    *,
    router_available: bool = False,
    ezui_available: bool = False,
    router_target: str = "25.12.8",
    ezui_target: str = "0.2.0",
    packages: int = 0,
    release_update: bool | None = None,
    ezui_current: str = "0.1.0",
) -> dict:
    if router_available:
        if release_update is None:
            release_update = router_target != "25.12.7"
        router = {
            "target_version": router_target,
            "release_update": release_update,
            "package_updates": packages,
            "available": True,
        }
    else:
        router = {
            "target_version": "25.12.7",
            "release_update": False,
            "package_updates": 0,
            "available": False,
        }
    ezui = {
        "current_version": ezui_current,
        "target_version": ezui_target if ezui_available else ezui_current,
        "available": ezui_available,
    }
    return {
        "router": router,
        "ezui": ezui,
        "available": router_available or ezui_available,
        "checked_at_ms": 1_700_000_000_000,
    }


def _snapshot(**overrides) -> dict:
    value = {
        "current_version": "25.12.7",
        "ezui_version": "0.1.0",
        "checking": False,
        "check_error": "",
        "checked_at_ms": 1_700_000_000_000,
        "last_check": _last_check(),
        "update": {"state": "idle", "error": ""},
        "check_retry_at_ms": None,
        "schedule_retry_at_ms": None,
        "auto_update": {"enabled": False, "next_run_ms": None},
        "cache_remaining_ms": 3_600_000,
        "now_ms": 1_700_000_000_000,
    }
    value.update(overrides)
    return value


@pytest.mark.browser
@pytest.mark.smoke
def test_dashboard_software_up_to_date_layout_and_settings_link(ezui) -> None:
    next_run = 1_700_172_800_000
    snapshot = _snapshot(
        auto_update={"enabled": True, "next_run_ms": next_run},
    )

    def status(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(snapshot),
        )

    ezui.page.route("**/dashboard/update.json", status)
    try:
        goto(ezui.page, ezui.config, "/")
        overview = ezui.page.locator('section[data-box="overview"]')
        info_cells = overview.locator("[data-overview] .info-cell")
        expect(info_cells).to_have_count(4)
        info_boxes = info_cells.evaluate_all(
            """els => els.map(el => {
              const r = el.getBoundingClientRect();
              return {x: r.x, y: r.y, right: r.right, width: r.width};
            })"""
        )
        assert all(box["x"] > 0 for box in info_boxes)
        assert all(info_boxes[i + 1]["x"] >= info_boxes[i]["right"] - 1 for i in range(3))
        assert max(box["y"] for box in info_boxes) - min(box["y"] for box in info_boxes) <= 1
        assert "·" not in overview.locator("[data-overview]").inner_text()
        assert overview.locator("[data-overview] .info-cell").nth(1).evaluate(
            "el => getComputedStyle(el, '::before').content"
        ) in {"none", "normal"}

        row = overview.locator("[data-software-update]")
        assert row.locator(".actions button").evaluate_all(
            """els => els.map(el => el.hasAttribute('data-update-now') ? 'update' : 'check')"""
        ) == ["update", "check"]
        router_version = row.locator("[data-software-router-version]")
        ezui_version = row.locator("[data-software-ezui-version]")
        status_line = row.locator("[data-software-status]")
        router_indicator = row.locator("[data-software-router-indicator]")
        ezui_indicator = row.locator("[data-software-ezui-indicator]")
        expect(router_version).to_have_text("Router OS: v25.12.7")
        expect(ezui_version).to_have_text("EZUI: v0.1.0")
        expect(status_line).to_contain_text("Up to date")
        expect(status_line).to_contain_text("Next automatic check:")
        for indicator in (router_indicator, ezui_indicator):
            expect(indicator).to_be_visible()
            expect(indicator).to_have_class(re.compile(r"\bok\b"))
            expect(indicator).to_have_attribute("title", "Up to date")
            expect(indicator.locator("svg use")).to_have_attribute("href", re.compile(r"#ok$"))
        row_cells = row.locator(":scope > .info-cell")
        expect(row_cells).to_have_count(4)
        row_cell_boxes = row_cells.evaluate_all(
            """els => els.map(el => {
              const r = el.getBoundingClientRect();
              return {x: r.x, right: r.right};
            })"""
        )
        assert all(row_cell_boxes[i + 1]["x"] >= row_cell_boxes[i]["right"] - 1 for i in range(3))
        actions = row.locator(".actions")
        check = row.locator("[data-update-check]")
        update = row.locator("[data-update-now]")
        gear = overview.locator('.box-head .box-tools button[data-go="/settings#general-form"]')
        expect(check).to_be_visible()
        expect(check).to_be_enabled()
        expect(check.locator(".btn-label")).to_have_text("Check")
        expect(update).to_be_hidden()
        expect(gear).to_be_visible()
        expect(gear.locator(".btn-label")).to_have_text("Settings")
        assert gear.get_attribute("aria-label") == "Settings"
        assert row.locator('button[data-go="/settings#general-form"]').count() == 0
        assert overview.evaluate("el => getComputedStyle(el).marginBottom") == "16px"
        row_box = row.bounding_box()
        actions_box = actions.bounding_box()
        assert row_box and actions_box
        assert (
            abs((actions_box["x"] + actions_box["width"]) - (row_box["x"] + row_box["width"])) <= 3
        )
        assert actions_box["x"] > row_box["x"] + row_box["width"] / 2

        gear.click()
        ezui.page.wait_for_load_state("load")
        assert ezui.page.url.endswith("/settings#general-form")
        form = ezui.page.locator("#general-form")
        assert "editing" not in (form.get_attribute("class") or "")
    finally:
        ezui.page.unroute("**/dashboard/update.json", status)


@pytest.mark.browser
@pytest.mark.smoke
def test_dashboard_combined_update_confirm_and_in_progress(ezui) -> None:
    next_run = 1_700_172_800_000
    available = _snapshot(
        last_check=_last_check(router_available=True, ezui_available=True),
        auto_update={"enabled": True, "next_run_ms": next_run},
    )
    updating = {
        **available,
        "update": {
            "state": "updating",
            "error": "",
            "stage": "ezui_download",
            "operation": "a" * 32,
            "capability": "c" * 40,
        },
    }
    posts = []

    def status(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(available),
        )

    def update(route):
        posts.append(route.request)
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True, "status": updating}),
        )

    ezui.page.route("**/dashboard/update.json", status)
    ezui.page.route("**/dashboard/update", update)
    try:
        goto(ezui.page, ezui.config, "/")
        row = ezui.page.locator("[data-software-update]")
        status_line = row.locator("[data-software-status]")
        expect(row.locator("[data-software-router-version]")).to_have_text("Router OS: v25.12.7")
        expect(row.locator("[data-software-ezui-version]")).to_have_text("EZUI: v0.1.0")
        router_indicator = row.locator("[data-software-router-indicator]")
        ezui_indicator = row.locator("[data-software-ezui-indicator]")
        for indicator, tooltip in (
            (router_indicator, "v25.12.8 available"),
            (ezui_indicator, "v0.2.0 available"),
        ):
            expect(indicator).to_be_visible()
            expect(indicator).to_have_attribute("title", tooltip)
            expect(indicator.locator("svg use")).to_have_attribute("href", re.compile(r"#warning$"))
        expect(status_line).to_contain_text("Updating on")
        expect(status_line).not_to_contain_text("Will update automatically")
        expect(status_line).not_to_contain_text("Updating will restart the router")
        expect(status_line).not_to_contain_text("traffic will be down until it returns")
        update_button = ezui.page.locator("[data-update-now]")
        check = ezui.page.locator("[data-update-check]")
        expect(update_button).to_be_visible()
        expect(update_button.locator(".btn-label")).to_have_text("Update now")
        assert "confirmation" in (update_button.get_attribute("title") or "")
        expect(check).to_be_enabled()
        update_box = update_button.bounding_box()
        check_box = check.bounding_box()
        assert update_box and check_box
        assert update_box["x"] + update_box["width"] <= check_box["x"] + 1
        update_button.click()
        expect(update_button.locator(".btn-label")).to_have_text("Update now")
        expect(update_button).to_have_class(re.compile(r"\barmed\b"))
        armed_animation = update_button.evaluate(
            """el => {
              const cs = getComputedStyle(el);
              const effect = el.getAnimations()[0]?.effect;
              return {
                name: cs.animationName,
                iterations: cs.animationIterationCount,
                opacity: effect ? effect.getKeyframes().map(k => k.opacity) : [],
              };
            }"""
        )
        assert armed_animation["name"] == "armed-flash"
        assert armed_animation["iterations"] == "infinite"
        assert "1" in armed_animation["opacity"]
        assert "0.5" in armed_animation["opacity"]
        expect(ezui.page.locator(".toast")).to_have_text(
            "Click Update now again to update software. "
            "The router will restart; traffic will be down until it returns."
        )
        assert posts == []
        update_button.click()
        expect(ezui.page.locator(".toast")).to_have_text(
            "Update started. The router will restart when it is ready."
        )
        expect(row.locator("[data-software-router-version]")).to_have_text("Router OS: v25.12.7")
        expect(row.locator("[data-software-ezui-version]")).to_have_text("EZUI: v0.1.0")
        expect(status_line).to_contain_text("Updating EZUI")
        expect(check).to_be_disabled()
        expect(update_button).to_be_hidden()
        assert len(posts) == 1
        assert posts[0].method == "POST"
        assert 'name="csrf"' in (posts[0].post_data or "")
    finally:
        ezui.page.unroute("**/dashboard/update.json", status)
        ezui.page.unroute("**/dashboard/update", update)


@pytest.mark.browser
@pytest.mark.smoke
def test_dashboard_ezui_only_update_confirm_and_restart_continuity(ezui) -> None:
    available = _snapshot(
        last_check=_last_check(ezui_available=True),
        update={"state": "idle", "error": ""},
    )
    updating = {
        **available,
        "update": {
            "state": "updating",
            "error": "",
            "stage": "ezui_download",
            "operation": "a" * 32,
            "capability": "c" * 40,
        },
    }
    completed = _snapshot(
        ezui_version="0.2.0",
        last_check=_last_check(ezui_current="0.2.0"),
        update={
            "state": "complete",
            "error": "",
            "stage": "",
            "operation": "a" * 32,
            "capability": "c" * 40,
            "version": "0.2.0",
        },
    )
    mode = {"value": "available"}
    status_headers = []

    def status(route):
        status_headers.append(route.request.headers)
        snapshot = {"available": available, "updating": updating, "complete": completed}[
            mode["value"]
        ]
        route.fulfill(status=200, content_type="application/json", body=json.dumps(snapshot))

    def update(route):
        mode["value"] = "updating"
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True, "status": updating}),
        )

    ezui.page.route("**/dashboard/update.json", status)
    ezui.page.route("**/dashboard/update", update)
    try:
        goto(ezui.page, ezui.config, "/")
        row = ezui.page.locator("[data-software-update]")
        status_line = row.locator("[data-software-status]")
        expect(row.locator("[data-software-router-version]")).to_have_text("Router OS: v25.12.7")
        expect(row.locator("[data-software-ezui-version]")).to_have_text("EZUI: v0.1.0")
        router_indicator = row.locator("[data-software-router-indicator]")
        ezui_indicator = row.locator("[data-software-ezui-indicator]")
        expect(router_indicator).to_have_class(re.compile(r"\bok\b"))
        expect(router_indicator).to_have_attribute("title", "Up to date")
        expect(ezui_indicator).to_have_class(re.compile(r"\bwarning\b"))
        expect(ezui_indicator).to_have_attribute("title", "v0.2.0 available")
        expect(status_line).to_contain_text(
            "Updating will restart EZUI, your networks will keep working."
        )
        update_button = ezui.page.locator("[data-update-now]")
        update_button.click()
        expect(ezui.page.locator(".toast")).to_have_text(
            "Click Update now again to update EZUI. "
            "EZUI will restart; your networks will keep working."
        )
        update_button.click()
        expect(ezui.page.locator(".toast")).to_have_text(
            "EZUI update started. EZUI will restart when it is ready."
        )
        expect(row.locator("[data-software-ezui-version]")).to_have_text("EZUI: v0.1.0")
        expect(status_line).to_contain_text("Updating EZUI")
        mode["value"] = "complete"
        expect(ezui.page.locator(".toast")).to_have_text("EZUI updated to v0.2.0.")
        expect(row.locator("[data-software-router-version]")).to_have_text("Router OS: v25.12.7")
        expect(row.locator("[data-software-ezui-version]")).to_have_text("EZUI: v0.2.0")
        expect(status_line).to_contain_text("Up to date")
        expect(router_indicator).to_have_class(re.compile(r"\bok\b"))
        expect(ezui_indicator).to_have_class(re.compile(r"\bok\b"))
        assert any(header.get("x-ezui-update-token") == "c" * 40 for header in status_headers)
        assert any(header.get("x-ezui-update-operation") == "a" * 32 for header in status_headers)
    finally:
        ezui.page.unroute("**/dashboard/update.json", status)
        ezui.page.unroute("**/dashboard/update", update)


@pytest.mark.browser
@pytest.mark.smoke
def test_dashboard_router_stage_keeps_available_until_done(ezui) -> None:
    snapshot = _snapshot(
        ezui_version="0.2.0",
        last_check=_last_check(
            router_available=True,
            ezui_current="0.2.0",
        ),
        update={
            "state": "updating",
            "error": "",
            "stage": "router_update",
            "operation": "a" * 32,
            "capability": "c" * 40,
        },
    )

    def status(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(snapshot))

    ezui.page.route("**/dashboard/update.json", status)
    try:
        goto(ezui.page, ezui.config, "/")
        row = ezui.page.locator("[data-software-update]")
        status_line = row.locator("[data-software-status]")
        expect(row.locator("[data-software-router-version]")).to_have_text("Router OS: v25.12.7")
        expect(row.locator("[data-software-ezui-version]")).to_have_text("EZUI: v0.2.0")
        expect(row.locator("[data-software-router-indicator]")).to_have_attribute(
            "title", "v25.12.8 available"
        )
        expect(row.locator("[data-software-ezui-indicator]")).to_have_attribute(
            "title", "Up to date"
        )
        expect(status_line).to_contain_text("Updating router OS")
    finally:
        ezui.page.unroute("**/dashboard/update.json", status)


@pytest.mark.browser
@pytest.mark.smoke
def test_dashboard_check_failure_warning_and_manual_retry_reset(ezui) -> None:
    failed = _snapshot(
        last_check=None,
        check_error="failed",
        checked_at_ms=None,
        check_retry_at_ms=1_700_000_300_000,
    )
    manual_failed = _snapshot(
        last_check=None,
        check_error="failed",
        checked_at_ms=None,
        check_retry_at_ms=None,
        now_ms=1_700_000_100_000,
    )
    posts = []

    def status(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(failed))

    def check(route):
        posts.append(route.request)
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True, "status": manual_failed}),
        )

    ezui.page.route("**/dashboard/update.json", status)
    ezui.page.route("**/dashboard/update/check", check)
    try:
        goto(ezui.page, ezui.config, "/")
        row = ezui.page.locator("[data-software-update]")
        status_line = row.locator("[data-software-status]")
        expect(row.locator("[data-software-router-version]")).to_have_text("Router OS: v25.12.7")
        expect(row.locator("[data-software-ezui-version]")).to_have_text("EZUI: v0.1.0")
        expect(row.locator("[data-software-router-indicator]")).to_be_hidden()
        expect(row.locator("[data-software-ezui-indicator]")).to_be_hidden()
        expect(status_line).to_contain_text("Could not check for updates")
        expect(status_line).to_contain_text("Retrying at")
        expect(status_line).to_have_class(re.compile(r"\bwarning-text\b"))
        check_button = ezui.page.locator("[data-update-check]")
        update_button = ezui.page.locator("[data-update-now]")
        expect(check_button).to_be_enabled()
        expect(update_button).to_be_hidden()
        check_button.click()
        expect(ezui.page.locator(".toast")).to_have_text(
            "Could not check for updates. Try again later."
        )
        expect(check_button).to_be_enabled()
        expect(check_button.locator(".btn-label")).to_have_text("Check")
        expect(status_line).to_contain_text("Could not check for updates")
        expect(status_line).not_to_contain_text("Retrying at")
        assert len(posts) == 1
        assert 'name="csrf"' in (posts[0].post_data or "")
    finally:
        ezui.page.unroute("**/dashboard/update.json", status)
        ezui.page.unroute("**/dashboard/update/check", check)


@pytest.mark.browser
@pytest.mark.smoke
def test_dashboard_shows_package_only_update_available(ezui) -> None:
    snapshot = _snapshot(
        last_check=_last_check(router_available=True, packages=7, release_update=False),
    )

    def status(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(snapshot))

    ezui.page.route("**/dashboard/update.json", status)
    try:
        goto(ezui.page, ezui.config, "/")
        row = ezui.page.locator("[data-software-update]")
        status_line = row.locator("[data-software-status]")
        expect(row.locator("[data-software-router-version]")).to_have_text("Router OS: v25.12.7")
        expect(row.locator("[data-software-ezui-version]")).to_have_text("EZUI: v0.1.0")
        expect(row.locator("[data-software-router-indicator]")).to_have_attribute(
            "title", "7 package updates available"
        )
        expect(row.locator("[data-software-ezui-indicator]")).to_have_attribute(
            "title", "Up to date"
        )
        expect(status_line).not_to_contain_text("Updating will restart the router")
        expect(status_line).not_to_contain_text("traffic will be down until it returns")
        expect(status_line).to_contain_text("Automatic updates off")
        expect(ezui.page.locator("[data-update-now]")).to_be_visible()
    finally:
        ezui.page.unroute("**/dashboard/update.json", status)


@pytest.mark.browser
@pytest.mark.smoke
def test_dashboard_shows_update_failure_warning_and_retry(ezui) -> None:
    snapshot = _snapshot(
        last_check=_last_check(router_available=True),
        update={"state": "failed", "error": "overloaded"},
        schedule_retry_at_ms=1_700_000_300_000,
    )

    def status(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(snapshot))

    ezui.page.route("**/dashboard/update.json", status)
    try:
        goto(ezui.page, ezui.config, "/")
        row = ezui.page.locator("[data-software-update]")
        status_line = row.locator("[data-software-status]")
        expect(row.locator("[data-software-router-version]")).to_have_text("Router OS: v25.12.7")
        expect(row.locator("[data-software-ezui-version]")).to_have_text("EZUI: v0.1.0")
        expect(row.locator("[data-software-router-indicator]")).to_have_attribute(
            "title", "v25.12.8 available"
        )
        expect(row.locator("[data-software-ezui-indicator]")).to_have_attribute(
            "title", "Up to date"
        )
        expect(status_line).to_contain_text("Update server is busy")
        expect(status_line).to_contain_text("Retrying at")
        expect(status_line).to_have_class(re.compile(r"\bwarning-text\b"))
        expect(ezui.page.locator("[data-update-now]")).to_be_visible()
        expect(ezui.page.locator("[data-update-check]")).to_be_enabled()
    finally:
        ezui.page.unroute("**/dashboard/update.json", status)
