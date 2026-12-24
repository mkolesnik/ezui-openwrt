"""Parental schedule persistence and saved-identity error recovery."""

import json
import re
import time
import uuid
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import expect
from tests.browser.steps.parental_steps import (
    _create_child,
    open_parental_page,
    open_quick_controls,
)
from tests.browser.support import lab_router
from tests.browser.support.lab_actions import _python
from tests.timeouts import BROWSER_TIMEOUT_MS, BROWSER_TIMEOUT_S


def _child(identity):
    return json.loads(
        _python(
            "from ezui.core import parental as p; import json; "
            f"kid=p.Child.load(p.child_path({identity!r})); "
            "print(json.dumps({'mode': kid.mode, "
            "'schedule': {day: [w.wire() for w in windows] "
            "for day, windows in kid.schedule.items()}}))"
        )
    )


def _child_ids():
    return json.loads(
        _python(
            "from ezui.core import parental as p; import json; "
            "p.control.load(); "
            "print(json.dumps([k.id for k in p.control.children.values()]))"
        )
    )


def _accept_expected_failure(ezui, status, path="/parental"):
    expected = {
        "kind": "http_resource" if status else "console",
        "status": status,
        "path": path,
    }
    assert all(row == expected for row in ezui.console.metadata)
    assert len(ezui.console.errors) == len(ezui.console.metadata) <= 1
    ezui.console._errors.clear()
    ezui.console._metadata.clear()


@pytest.mark.browser
@pytest.mark.smoke
def test_all_children_controls_are_disabled_without_saved_children(ezui):
    message = re.compile(
        r"No children exist yet\.\s+Create a new child to manage their device schedule\."
    )
    all_tri = ezui.page.locator(".tri[data-all-mode]")
    state = ezui.page.locator("#block-all-state")

    def visibly_disabled():
        return all_tri.locator("button[data-mode]").evaluate_all(
            """buttons => {
                const backgrounds = buttons.map(
                    (button) => getComputedStyle(button).backgroundColor,
                );
                return buttons.length === 3
                    && new Set(backgrounds).size === 1
                    && buttons.every((button) => {
                        const style = getComputedStyle(button);
                        return button.disabled
                            && style.opacity !== "1"
                            && style.cursor === "default";
                    });
            }"""
        )

    open_parental_page(ezui)
    assert visibly_disabled()
    expect(state).to_have_text(message)

    ezui.page.locator("#add-child").click()
    assert visibly_disabled()
    expect(state).to_have_text(message)

    open_quick_controls(ezui)
    assert visibly_disabled()
    expect(state).to_have_text(message)


@pytest.mark.browser
@pytest.mark.slow
def test_changed_schedule_save_and_reload(ezui):
    open_parental_page(ezui)
    card = _create_child(ezui)
    identity = ezui._child_id
    card.locator("[data-kid-edit]").click()
    for button in card.locator("table.time-table tr[data-set] [data-row-del]").all():
        button.click()
    draft = card.locator("table.time-table tr[data-draft]")
    draft.locator('[data-day="0"]').click()
    for field, value in {"sh": "07", "sm": "00", "eh": "08", "em": "00"}.items():
        draft.locator(f'[data-t="{field}"]').select_option(value)
    draft.locator("[data-row-add]").click()
    with ezui.page.expect_response(
        lambda r: r.request.method == "POST" and urlsplit(r.url).path == f"/parental/{identity}"
    ) as response:
        card.locator("[data-kid-save]").click()
    assert response.value.status == 303
    expect(ezui.page.locator(f'article.card[id="{identity}"]')).not_to_have_class(
        re.compile(r"\bediting\b")
    )
    ezui.page.wait_for_load_state("domcontentloaded")
    ezui.page.reload(wait_until="domcontentloaded")
    card = ezui.page.locator(f'article.card[id="{identity}"]')
    expect(card.locator("table.time-table tr[data-set]")).to_have_count(1)
    expect(card.locator("table.time-table tr[data-set]")).to_contain_text("07:00 - 08:00")
    saved = _child(identity)
    assert saved["mode"] == "schedule"
    assert saved["schedule"] == {"0": [["07:00", "08:00"]]}


@pytest.mark.browser
@pytest.mark.slow
def test_created_child_remains_manageable_after_application_failure(ezui):
    open_parental_page(ezui)
    ezui.page.locator("#add-child").click()
    draft = ezui.page.locator("article[data-kid-new]")
    name = f"Saved {uuid.uuid4().hex[:6]}"
    draft.locator("[data-kid-name-input]").fill(name)
    before = set(_child_ids())
    saved = {}

    def save_then_report_unapplied(route):
        if route.request.method != "POST":
            route.continue_()
            return
        upstream = route.fetch(max_redirects=0)
        location = upstream.headers.get("location") or ""
        saved["id"] = urlsplit(location).path.rsplit("/", 1)[-1]
        assert upstream.status == 303 and re.fullmatch(r"[0-9a-f]{8}", saved["id"])
        lab_router.own_child(saved["id"])
        route.fulfill(
            status=503,
            content_type="application/json",
            body=json.dumps(
                {
                    "error": "Child saved, but its restrictions could not be applied. Retry Save.",
                    "saved": True,
                    "child_id": saved["id"],
                }
            ),
        )

    ezui.page.route("**/parental", save_then_report_unapplied)
    try:
        with ezui.page.expect_response(
            lambda response: (
                response.request.method == "POST" and urlsplit(response.url).path == "/parental"
            )
        ):
            draft.locator("[data-kid-save]").click()
        identity = saved["id"]
        card = ezui.page.locator(f'article.card[id="{identity}"]')
        expect(card).to_have_count(1)
        expect(ezui.page.locator(".toast")).to_contain_text("could not be applied")
        assert set(_child_ids()) == before | {identity}

        if "editing" not in (card.get_attribute("class") or ""):
            card.locator("[data-kid-edit]").click()
        with ezui.page.expect_request(
            lambda request: (
                request.method == "POST" and urlsplit(request.url).path == f"/parental/{identity}"
            )
        ):
            card.locator("[data-kid-save]").click()
        expect(ezui.page.locator(f'article.card[id="{identity}"] [data-kid-name]')).to_have_text(
            name, timeout=BROWSER_TIMEOUT_MS
        )
        assert set(_child_ids()) == before | {identity}
        _accept_expected_failure(ezui, 503)
    finally:
        ezui.page.unroute("**/parental")


@pytest.mark.browser
@pytest.mark.slow
def test_delete_failure_reports_removed_restrictions_and_keeps_child(ezui):
    open_parental_page(ezui)
    card = _create_child(ezui)
    identity = ezui._child_id
    message = "Restrictions removed, but this child could not be deleted. Try Delete again."
    ezui.page.route(
        f"**/parental/{identity}/delete",
        lambda route: route.fulfill(
            status=503,
            content_type="application/json",
            body=json.dumps({"error": message, "saved": True}),
        ),
    )
    try:
        card.locator("[data-kid-delete]").click()
        card.locator("[data-kid-delete]").click()
        expect(ezui.page.locator(".toast")).to_contain_text(message)
        expect(ezui.page.locator(f'article.card[id="{identity}"]')).to_have_count(1)
        expect(card.locator("[data-kid-status]")).to_have_text("Saved, not applied yet")
        assert identity in _child_ids()
        _accept_expected_failure(ezui, 503)
    finally:
        ezui.page.unroute(f"**/parental/{identity}/delete")


@pytest.mark.browser
@pytest.mark.slow
def test_delete_transport_failure_restores_controls_and_keeps_child(ezui):
    open_parental_page(ezui)
    card = _create_child(ezui)
    identity = ezui._child_id
    ezui.page.route(
        f"**/parental/{identity}/delete",
        lambda route: route.abort("failed"),
    )
    try:
        with ezui.page.expect_event(
            "requestfailed",
            predicate=lambda request: (
                request.method == "POST"
                and urlsplit(request.url).path == f"/parental/{identity}/delete"
            ),
        ):
            card.locator("[data-kid-delete]").click()
            card.locator("[data-kid-delete]").click()
        expect(card.locator("[data-kid-edit]")).to_be_enabled()
        expect(card.locator("[data-kid-delete]")).to_be_enabled()
        expect(ezui.page.locator(".toast")).to_contain_text("Could not confirm")
        expect(ezui.page.locator(f'article.card[id="{identity}"]')).to_have_count(1)
        assert identity in _child_ids()
        _accept_expected_failure(ezui, None)
    finally:
        ezui.page.unroute(f"**/parental/{identity}/delete")


@pytest.mark.browser
@pytest.mark.slow
def test_pending_child_save_locks_mode_buttons(ezui):
    open_parental_page(ezui)
    card = _create_child(ezui)
    identity = ezui._child_id
    card.locator("[data-kid-edit]").click()
    pending = []
    ezui.page.route(
        f"**/parental/{identity}",
        lambda route: pending.append(route),
    )
    try:
        with ezui.page.expect_request(
            lambda request: (
                request.method == "POST" and urlsplit(request.url).path == f"/parental/{identity}"
            )
        ):
            card.locator("[data-kid-save]").click()
        mode_buttons = card.locator("[data-kid-mode] button[data-mode]")
        assert mode_buttons.evaluate_all(
            "buttons => buttons.length >= 1 && buttons.every(button => button.disabled)"
        )
        all_tri = ezui.page.locator(".tri[data-all-mode]")
        all_tri.locator("button[data-mode='block']").click()
        expect(ezui.page.locator(".toast")).to_contain_text("Wait for the current change to finish")
        assert pending
        pending[0].fulfill(status=303, headers={"Location": "/parental"}, body="")
        ezui.page.wait_for_load_state("domcontentloaded")
        expect(ezui.page.locator(f'article.card[id="{identity}"]')).to_have_count(1)
        expect(
            ezui.page.locator(
                f'article.card[id="{identity}"] [data-kid-mode] button[data-mode]'
            ).first
        ).to_be_enabled()
    finally:
        ezui.page.unroute(f"**/parental/{identity}")


@pytest.mark.browser
@pytest.mark.slow
def test_stale_status_response_does_not_clear_unapplied_state(ezui):
    open_parental_page(ezui)
    card = _create_child(ezui)
    identity = ezui._child_id
    status_routes = []
    ezui.page.route("**/api/parental/status", lambda route: status_routes.append(route))
    ezui.page.route(
        "**/parental/mode",
        lambda route: route.fulfill(
            status=503,
            content_type="application/json",
            body=json.dumps(
                {
                    "error": "Mode saved, but its restrictions could not be applied.",
                    "saved": True,
                }
            ),
        ),
    )
    try:
        ezui.page.evaluate("void refreshKidStatuses()")
        deadline = time.monotonic() + BROWSER_TIMEOUT_S
        while not status_routes and time.monotonic() < deadline:
            ezui.page.wait_for_timeout(50)
        assert status_routes
        card.locator("[data-kid-mode] button[data-mode='block']").click()
        expect(card.locator("[data-kid-status]")).to_have_text("Saved, not applied yet")
        status_routes[0].fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "block_all": False,
                    "children": [
                        {
                            "id": identity,
                            "name": "stale",
                            "blocked": True,
                            "reason": "manual",
                            "until": None,
                            "applied": True,
                            "manual_block": True,
                        }
                    ],
                }
            ),
        )
        ezui.page.wait_for_timeout(100)
        expect(card.locator("[data-kid-status]")).to_have_text("Saved, not applied yet")
        _accept_expected_failure(ezui, 503)
    finally:
        ezui.page.unroute("**/api/parental/status")
        ezui.page.unroute("**/parental/mode")


@pytest.mark.browser
@pytest.mark.slow
def test_mode_acts_immediately_during_edit_and_cancel_keeps_it(ezui):
    open_parental_page(ezui)
    card = _create_child(ezui)
    identity = ezui._child_id
    card.locator("[data-kid-edit]").click()
    card.locator("[data-kid-name-input]").fill("unrelated draft")
    with ezui.page.expect_response(
        lambda r: r.request.method == "POST" and urlsplit(r.url).path == "/parental/mode"
    ):
        card.locator("[data-kid-mode] button[data-mode='block']").click()
    expect(card.locator("[data-kid-status]")).to_have_text("Temporarily blocked")
    assert _child(identity)["mode"] == "deny"
    card.locator("[data-kid-cancel]").click()
    card = ezui.page.locator(f'article.card[id="{identity}"]')
    expect(card.locator("[data-kid-mode] button[data-mode='block']")).to_have_class(
        re.compile(r"\bon\b")
    )
    assert _child(identity)["mode"] == "deny"

    card.locator("[data-kid-edit]").click()
    card.locator("[data-kid-name-input]").fill("saved unrelated draft")
    with ezui.page.expect_response(
        lambda r: r.request.method == "POST" and urlsplit(r.url).path == f"/parental/{identity}"
    ):
        card.locator("[data-kid-save]").click()
    assert _child(identity)["mode"] == "deny"


@pytest.mark.browser
@pytest.mark.slow
def test_schedule_mode_status_refreshes_from_backend(ezui):
    open_parental_page(ezui)
    card = _create_child(ezui)
    identity = ezui._child_id
    tri = card.locator("[data-kid-mode]")
    with ezui.page.expect_response(
        lambda r: r.request.method == "POST" and urlsplit(r.url).path == "/parental/mode"
    ):
        tri.locator("button[data-mode='block']").click()
    ezui.page.reload(wait_until="domcontentloaded")
    card = ezui.page.locator(f'article.card[id="{identity}"]')
    status = card.locator("[data-kid-status]")
    expect(status).to_have_text("Temporarily blocked")
    with ezui.page.expect_response(
        lambda r: r.request.method == "POST" and urlsplit(r.url).path == "/parental/mode"
    ):
        card.locator("[data-kid-mode] button[data-mode='schedule']").click()
    expect(status).not_to_have_text("Temporarily blocked")


@pytest.mark.browser
@pytest.mark.slow
def test_child_override_precedence_and_failed_change_keeps_visible_state(ezui):
    open_parental_page(ezui)
    first = _create_child(ezui)
    first_id = ezui._child_id
    second = _create_child(ezui)
    second_id = ezui._child_id
    all_tri = ezui.page.locator(".tri[data-all-mode]")
    initial = all_tri.get_attribute("data-all-mode") or "schedule"
    initial_mode = {"deny": "block", "allow": "allow"}.get(initial, "schedule")

    def state(card):
        return card.locator("[data-kid-status]")

    def tri(card):
        return card.locator("[data-kid-mode]")

    def choose(target, path, mode):
        with ezui.page.expect_response(
            lambda r: r.request.method == "POST" and urlsplit(r.url).path == path
        ) as response:
            target.locator(f"button[data-mode='{mode}']").click()
        assert response.value.status == 303

    try:
        choose(all_tri, "/parental/mode", "block")
        expect(state(first)).to_have_text("Temporarily blocked")
        expect(state(second)).to_have_text("Temporarily blocked")
        choose(all_tri, "/parental/mode", "allow")
        expect(state(first)).to_have_text("Temporarily allowed")
        expect(state(second)).to_have_text("Temporarily allowed")
        ezui.page.reload(wait_until="domcontentloaded")
        first = ezui.page.locator(f'article.card[id="{first_id}"]')
        second = ezui.page.locator(f'article.card[id="{second_id}"]')
        expect(state(first)).to_have_text("Temporarily allowed")
        expect(state(second)).to_have_text("Temporarily allowed")
        choose(tri(first), "/parental/mode", "block")
        expect(state(first)).to_have_text("Temporarily blocked")
        expect(state(second)).to_have_text("Temporarily allowed")
        expect(ezui.page.locator("#block-all-state")).to_have_text("Children are set individually")
        expect(all_tri.locator("button[data-mode].on")).to_have_count(0)
        ezui.page.route(
            "**/parental/mode",
            lambda route: route.fulfill(
                status=503,
                content_type="application/json",
                body=json.dumps({"error": "Policy application failed.", "retry": None}),
            ),
        )
        tri(first).locator("button[data-mode='schedule']").click()
        expect(state(first)).to_have_text("Temporarily blocked")
        expect(tri(first).locator("button[data-mode='block']")).to_have_class(re.compile(r"\bon\b"))
        expect(ezui.page.locator(".toast")).to_contain_text("Policy application failed")
        _accept_expected_failure(ezui, 503)
    finally:
        ezui.page.unroute("**/parental/mode")
        choose(all_tri, "/parental/mode", initial_mode)


@pytest.mark.browser
@pytest.mark.slow
def test_mode_change_locks_clicked_child_until_the_response(ezui):
    open_parental_page(ezui)
    card = _create_child(ezui)
    other = _create_child(ezui)
    tri = card.locator("[data-kid-mode]")
    pending = []
    ezui.page.route("**/parental/mode", lambda route: pending.append(route))
    try:
        with ezui.page.expect_request(
            lambda request: (
                request.method == "POST" and urlsplit(request.url).path == "/parental/mode"
            )
        ):
            tri.locator("button[data-mode='block']").click()
        assert tri.locator("button[data-mode]").evaluate_all(
            "buttons => buttons.every(button => button.disabled)"
        )
        expect(card.locator("[data-kid-edit]")).to_be_disabled()
        expect(other.locator("[data-kid-edit]")).to_be_enabled()
        assert pending
        pending[0].fulfill(
            status=503,
            content_type="application/json",
            body=json.dumps({"error": "Policy application failed."}),
        )
        ezui.page.wait_for_function(
            """() => [...document.querySelectorAll('[data-kid-mode] button[data-mode]')]
                .every(button => !button.disabled)"""
        )
        expect(card.locator("[data-kid-edit]")).to_be_enabled()
        expect(tri.locator("button[data-mode='schedule']")).to_have_class(re.compile(r"\bon\b"))
        expect(ezui.page.locator(".toast")).to_contain_text("Policy application failed")
        _accept_expected_failure(ezui, 503)
    finally:
        ezui.page.unroute("**/parental/mode")


@pytest.mark.browser
@pytest.mark.slow
def test_bulk_change_locks_every_child_until_the_response(ezui):
    open_parental_page(ezui)
    first = _create_child(ezui)
    second = _create_child(ezui)
    pending = []
    ezui.page.route("**/parental/mode", lambda route: pending.append(route))
    all_tri = ezui.page.locator(".tri[data-all-mode]")
    try:
        with ezui.page.expect_request(
            lambda request: (
                request.method == "POST" and urlsplit(request.url).path == "/parental/mode"
            )
        ):
            all_tri.locator("button[data-mode='allow']").click()
        assert ezui.page.locator(
            "article.card[id] .tri[data-kid-mode] button[data-mode]"
        ).evaluate_all("buttons => buttons.length >= 6 && buttons.every(button => button.disabled)")
        expect(first.locator("[data-kid-edit]")).to_be_disabled()
        expect(second.locator("[data-kid-edit]")).to_be_disabled()
        assert pending
        pending[0].fulfill(
            status=303,
            headers={"Location": "/parental"},
            body="",
        )
        ezui.page.wait_for_function(
            """() => [...document.querySelectorAll('[data-kid-mode] button[data-mode]')]
                .every(button => !button.disabled)"""
        )
        for card in (first, second):
            expect(card.locator("[data-kid-mode] button[data-mode='allow']")).to_have_class(
                re.compile(r"\bon\b")
            )
    finally:
        ezui.page.unroute("**/parental/mode")


@pytest.mark.browser
@pytest.mark.smoke
def test_mobile_child_edit_keeps_actions_with_name_field(sweep_lab_resources, ezui):
    open_parental_page(ezui)
    card = _create_child(ezui)
    ezui.page.set_viewport_size({"width": 300, "height": 700})
    tri = card.locator("[data-kid-mode]")
    expect(tri).to_be_visible()
    card.locator("[data-kid-edit]").click()
    expect(tri).to_be_hidden()
    name_input = card.locator("[data-kid-name-input]")
    save = card.locator("[data-kid-save]")
    cancel = card.locator("[data-kid-cancel]")
    delete = card.locator("[data-kid-delete]")
    for control in (name_input, save, cancel, delete):
        expect(control).to_be_visible()
    boxes = {
        name: card.locator(selector).bounding_box()
        for name, selector in (
            ("name", "[data-kid-name-input]"),
            ("save", "[data-kid-save]"),
            ("cancel", "[data-kid-cancel]"),
            ("delete", "[data-kid-delete]"),
        )
    }
    assert all(boxes.values())
    centers = [box["y"] + box["height"] / 2 for box in boxes.values()]
    assert max(centers) - min(centers) <= 2
    assert boxes["name"]["width"] >= 128
    assert boxes["name"]["x"] + boxes["name"]["width"] <= boxes["save"]["x"] + 1
    assert boxes["delete"]["x"] + boxes["delete"]["width"] <= 300


@pytest.mark.browser
@pytest.mark.smoke
def test_bulk_mode_leaves_unsaved_child_on_schedule(ezui):
    open_parental_page(ezui)
    saved = _create_child(ezui)
    ezui.page.locator("#add-child").click()
    draft = ezui.page.locator("article[data-kid-new]")
    draft.locator("[data-kid-name-input]").fill(f"Draft {uuid.uuid4().hex[:6]}")
    expect(draft.locator("[data-kid-mode]")).to_have_count(0)

    all_tri = ezui.page.locator(".tri[data-all-mode]")
    with ezui.page.expect_request(
        lambda request: request.method == "POST" and urlsplit(request.url).path == "/parental/mode"
    ):
        all_tri.locator("button[data-mode='block']").click()

    expect(saved.locator("[data-kid-mode] button[data-mode='block']")).to_have_class(
        re.compile(r"\bon\b")
    )
    expect(draft.locator("[data-kid-mode]")).to_have_count(0)
    expect(draft.locator("[data-kid-status]")).not_to_have_text("Temporarily blocked")


@pytest.mark.browser
@pytest.mark.slow
def test_saved_mode_stays_visible_and_retry_applies(ezui):
    open_parental_page(ezui)
    card = _create_child(ezui)
    tri = card.locator("[data-kid-mode]")
    requests = []

    def handler(route):
        requests.append(route.request)
        if len(requests) == 1:
            route.fulfill(
                status=503,
                content_type="application/json",
                body=json.dumps(
                    {
                        "error": (
                            "Mode saved, but its restrictions could not be applied. Retry Save."
                        ),
                        "saved": True,
                    }
                ),
            )
        else:
            route.fulfill(status=303, headers={"Location": "/parental"}, body="")

    ezui.page.route("**/parental/mode", handler)
    try:
        tri.locator("button[data-mode='block']").click()
        expect(ezui.page.locator(".toast")).to_contain_text("Mode saved")
        expect(tri.locator("button[data-mode='block']")).to_have_class(re.compile(r"\bon\b"))
        expect(tri.locator("button[data-mode='block']")).to_be_enabled()
        expect(card.locator("[data-kid-status]")).to_have_text("Saved, not applied yet")
        expect(ezui.page.locator("#block-all-state")).to_have_text("Saved, not applied yet")
        tri.locator("button[data-mode='block']").click()
        ezui.page.wait_for_function(
            """() => document.querySelector(
                '[data-kid-mode] button[data-mode="block"]'
            ).classList.contains('on')"""
        )
        expect(card.locator("[data-kid-status]")).to_have_text("Temporarily blocked")
        expect(ezui.page.locator("#block-all-state")).to_have_text("All children are blocked")
        assert len(requests) == 2
        _accept_expected_failure(ezui, 503)
    finally:
        ezui.page.unroute("**/parental/mode")


@pytest.mark.browser
@pytest.mark.smoke
def test_new_child_has_no_mode_control_before_save(ezui):
    open_parental_page(ezui)
    ezui.page.locator("#add-child").click()
    draft = ezui.page.locator("article[data-kid-new]")
    expect(draft.locator("[data-kid-mode]")).to_have_count(0)
    expect(draft.locator("[data-kid-status]")).to_have_text("Blocked")
    draft.locator("[data-kid-name-input]").fill(f"btestkid {uuid.uuid4().hex[:6]}")
    ezui.page.route(
        "**/parental",
        lambda route: (
            route.fulfill(
                status=503,
                content_type="application/json",
                body=json.dumps({"error": "Could not save this child.", "saved": False}),
            )
            if route.request.method == "POST"
            else route.continue_()
        ),
    )
    try:
        draft.locator("[data-kid-save]").click()
        expect(ezui.page.locator(".toast")).to_contain_text("Could not save this child.")
        expect(draft.locator("[data-kid-mode]")).to_have_count(0)
        _accept_expected_failure(ezui, 503)
    finally:
        ezui.page.unroute("**/parental")
    draft.locator("[data-kid-cancel]").click()
    expect(draft).to_have_count(0)


@pytest.mark.browser
@pytest.mark.slow
def test_lost_creation_response_preserves_draft_and_refuses_duplicate(ezui):
    open_parental_page(ezui)
    ezui.page.locator("#add-child").click()
    draft = ezui.page.locator("article[data-kid-new]")
    name = f"Unknown {uuid.uuid4().hex[:6]}"
    draft.locator("[data-kid-name-input]").fill(name)
    before = set(_child_ids())
    saved = {}

    def lose_after_save(route):
        if route.request.method != "POST":
            route.continue_()
            return
        lab_router.arm_child_creation(
            name,
            {
                "devices": [],
                "schedule": {},
                "mode": "schedule",
            },
        )
        upstream = route.fetch(max_redirects=0)
        identity = (
            urlsplit(upstream.headers["location"]).path.rsplit("/", 1)[-1]
            if upstream.status == 303
            else ""
        )
        if re.fullmatch(r"[0-9a-f]{8}", identity):
            saved["id"] = identity
            lab_router.own_child(identity)
        lab_router.recover_child_creations()
        assert upstream.status == 303
        route.abort("failed")

    ezui.page.route("**/parental", lose_after_save)
    try:
        with ezui.page.expect_event(
            "requestfailed",
            predicate=lambda request: (
                request.method == "POST" and urlsplit(request.url).path == "/parental"
            ),
        ):
            draft.locator("[data-kid-save]").click()
        expect(draft.locator("[data-kid-create-unknown]")).to_contain_text("may have been saved")
        expect(draft.locator("[data-kid-name-input]")).to_have_value(name)
        expect(draft.locator("[data-kid-name-input]")).to_be_editable()
        expect(draft.locator("[data-kid-save]")).to_be_enabled()
        expect(draft.get_by_role("button", name="Reload to inspect")).to_be_visible()
        assert set(_child_ids()) == before | {saved["id"]}
        _accept_expected_failure(ezui, None)
        with pytest.raises(PlaywrightTimeoutError):
            with ezui.page.expect_request(
                lambda request: (
                    request.method == "POST" and urlsplit(request.url).path == "/parental"
                ),
                timeout=500,
            ):
                draft.locator("[data-kid-save]").click()
        assert set(_child_ids()) == before | {saved["id"]}
        expect(draft.locator("[data-kid-name-input]")).to_have_value(name)
        # Explicit inspection reload is the recovery path; no automatic claim
        # that an unreadable/lost response has been reconciled.
        draft.get_by_role("button", name="Reload to inspect").click()
        identity = saved["id"]
        expect(ezui.page.locator(f'article.card[id="{identity}"] [data-kid-name]')).to_have_text(
            name
        )
    finally:
        ezui.page.unroute("**/parental", lose_after_save)
