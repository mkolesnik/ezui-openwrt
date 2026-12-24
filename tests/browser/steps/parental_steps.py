"""Parental controls step definitions."""

from __future__ import annotations

import uuid
from urllib.parse import urlsplit

from playwright.sync_api import expect
from pytest_bdd import then, when
from tests.browser.support import lab_router
from tests.browser.support.navigation import goto
from tests.browser.support.session import EzuiBrowser
from tests.timeouts import BROWSER_TIMEOUT_MS, E2E_NETWORK_TIMEOUT_MS


@when("I open the parental controls page")
def open_parental_page(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/parental")


@then("the all-children Block Schedule and Allow controls should be visible")
def all_children_tri_visible(ezui: EzuiBrowser) -> None:
    tri = ezui.page.locator(".tri[data-all-mode][data-tri-action='/parental/mode']")
    tri.wait_for(state="visible")
    for label in ("Block", "Schedule", "Allow"):
        assert tri.get_by_text(label, exact=True).is_visible()


@when("I click Add child")
def click_add_child(ezui: EzuiBrowser) -> None:
    btn = ezui.page.locator("#add-child")
    btn.scroll_into_view_if_needed()
    btn.click()


@when("I click Add child again")
def click_add_child_again(ezui: EzuiBrowser) -> None:
    click_add_child(ezui)


@then("one blank child card should appear above the add box")
def blank_child_above_add(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator("article.card[data-kid-new]").first
    card.wait_for(state="attached")
    order = ezui.page.evaluate(
        """() => {
          const card = document.querySelector('article.card[data-kid-new]');
          const add = document.getElementById('add-child');
          if (!card || !add) return false;
          return !!(card.compareDocumentPosition(add) & Node.DOCUMENT_POSITION_FOLLOWING);
        }"""
    )
    assert order


@then("I should be told to save or cancel the open child first")
def told_save_cancel_child(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("article.card[data-kid-new]").count() == 1
    msg = ezui.page.get_by_text("Save or cancel the new child first", exact=False)
    try:
        msg.wait_for(state="visible", timeout=BROWSER_TIMEOUT_MS)
    except Exception:
        raise AssertionError("expected second-add child toast")


@then("the new child time table should show its add row")
def new_child_time_add_row(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator("article.card[data-kid-new]").first
    table = card.locator("table.time-table")
    expect(table).to_be_visible()
    expect(table.locator("tr[data-draft]")).to_be_visible()
    assert card.locator("p.list-empty").filter(has_text="No times").count() == 0


@when("I add and remove a time row on the new child")
def add_remove_time_row(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator("article.card[data-kid-new]").first
    draft = card.locator("table.time-table tr[data-draft]")
    draft.locator("button[data-day]").first.click()
    draft.locator("[data-t='sh']").select_option("08")
    draft.locator("[data-t='sm']").select_option("00")
    draft.locator("[data-t='eh']").select_option("09")
    draft.locator("[data-t='em']").select_option("00")
    draft.locator("[data-row-add]").click()
    row = card.locator("table.time-table tr[data-set]").first
    expect(row).to_be_visible()
    row.locator("[data-row-del]").click()
    expect(row).to_have_count(0)


@then("I cancel the open child draft")
def cancel_child_draft(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator("article.card[data-kid-new]").first
    card.locator("[data-kid-cancel]").click()
    assert ezui.page.locator("article.card[data-kid-new]").count() == 0


def _create_child(ezui: EzuiBrowser):
    from tests.browser.support.lab_router import arm_child_creation, own_child

    cards = ezui.page.locator("article.card[id]")
    before = set(cards.evaluate_all("rows => rows.map(row => row.id)"))
    click_add_child(ezui)
    draft = ezui.page.locator("article.card[data-kid-new]")
    name = f"btestkid {uuid.uuid4().hex[:6]}"
    draft.locator("[data-kid-name-input]").fill(name)
    arm_child_creation(
        name,
        {
            "devices": [],
            "schedule": {},
            "mode": "schedule",
        },
    )
    with ezui.page.expect_response(
        lambda r: r.request.method == "POST" and r.url.split("?")[0].endswith("/parental"),
        timeout=E2E_NETWORK_TIMEOUT_MS,
    ) as response:
        draft.locator("[data-kid-save]").click()
    child_id = (
        urlsplit(response.value.headers["location"]).path.rsplit("/", 1)[-1]
        if response.value.status == 303
        else response.value.json().get("child_id", "")
    )
    if child_id:
        own_child(child_id)
    assert response.value.status == 303
    assert child_id not in before
    ezui._child_name = name
    ezui.page.locator(f'article.card[id="{child_id}"]').wait_for(state="visible")
    ezui._child_id = child_id
    return ezui.page.locator(f'article.card[id="{child_id}"]')


def _first_child_card(ezui: EzuiBrowser):
    child_id = getattr(ezui, "_child_id", None)
    if child_id is None:
        return _create_child(ezui)
    return ezui.page.locator(f'article.card[id="{child_id}"]')


@then("the all-children status line should be visible")
def all_children_status_line(ezui: EzuiBrowser) -> None:
    status = ezui.page.locator("#block-all-state")
    assert status.is_visible()
    assert status.inner_text().strip()


@when("a child card is in view mode")
def child_card_view_mode(ezui: EzuiBrowser) -> None:
    open_parental_page(ezui)
    card = _first_child_card(ezui)
    assert "editing" not in (card.get_attribute("class") or "")


@when("I click Edit on that child card")
def edit_that_child_card(ezui: EzuiBrowser) -> None:
    card = _first_child_card(ezui)
    card.locator("[data-kid-edit]").click()
    assert "editing" in (card.get_attribute("class") or "")


@then("child schedule editing should be hidden")
def child_schedule_hidden(ezui: EzuiBrowser) -> None:
    card = _first_child_card(ezui)
    panel = card.locator(".kid-edit").first
    assert panel.evaluate("el => el.classList.contains('hidden')")


@then("child schedule editing should be visible")
def child_schedule_visible(ezui: EzuiBrowser) -> None:
    card = _first_child_card(ezui)
    panel = card.locator(".kid-edit").first
    assert not panel.evaluate("el => el.classList.contains('hidden')")
    assert card.locator("table.time-table tr[data-draft]").is_visible()


@when("I create a disposable child with a unique name")
def create_disposable_child(ezui: EzuiBrowser) -> None:
    open_parental_page(ezui)
    _create_child(ezui)


def _save_child(ezui: EzuiBrowser, card) -> None:
    child_id = card.get_attribute("id")
    with ezui.page.expect_navigation(wait_until="load", timeout=E2E_NETWORK_TIMEOUT_MS):
        with ezui.page.expect_response(
            lambda r: (
                r.request.method == "POST" and r.url.split("?")[0].endswith(f"/parental/{child_id}")
            ),
            timeout=E2E_NETWORK_TIMEOUT_MS,
        ) as response:
            card.locator("[data-kid-save]").click()
    assert response.value.status == 303
    ezui.page.locator("#add-child").wait_for(state="visible")


@when("I add the random-MAC lab device to that child")
def add_random_mac_device(ezui: EzuiBrowser) -> None:
    ezui.page.reload()
    card = _first_child_card(ezui)
    card.locator("[data-kid-edit]").click()
    pool = card.locator("table[data-pool='other']")
    row = pool.locator("tr[data-mac='52:54:00:5b:b7:34']").first
    expect(row).to_be_visible()
    expect(row.locator("button.warning")).to_be_visible()
    row.locator("[data-device-add]").click()


@when("I save that child card")
def save_that_child(ezui: EzuiBrowser) -> None:
    _save_child(ezui, _first_child_card(ezui))


@then("the child should show the random-MAC device with its MAC and warning")
def random_mac_device_visible(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator(f'article.card[id="{ezui._child_id}"]')
    row = card.locator("table[data-kid-devices] tr[data-mac='52:54:00:5b:b7:34']")
    expect(row).to_be_visible()
    expect(row.locator("td").nth(1)).to_contain_text("52:54:00:5b:b7:34")
    warning = row.locator("button.warning")
    expect(warning).to_be_visible()
    warning.click()
    note = card.locator("p.warning-text:visible")
    expect(note).to_contain_text("random MAC")
    assert note.evaluate("el => getComputedStyle(el).color") == "rgb(142, 27, 27)"


@when("I remove the random-MAC device from the child")
def remove_random_mac_device(ezui: EzuiBrowser) -> None:
    card = _first_child_card(ezui)
    card.locator("[data-kid-edit]").click()
    row = card.locator("table[data-kid-devices] tr[data-mac='52:54:00:5b:b7:34']")
    row.locator("[data-device-del]").click()
    expect(row).to_have_count(0)


@then("the random-MAC device should be in other known devices")
def random_mac_in_known(ezui: EzuiBrowser) -> None:
    card = _first_child_card(ezui)
    if "editing" not in (card.get_attribute("class") or ""):
        card.locator("[data-kid-edit]").click()
    pool = card.locator("table[data-pool='other']")
    row = pool.locator("tr[data-mac='52:54:00:5b:b7:34']").first
    expect(row).to_be_visible()
    expect(row.locator("button.warning")).to_be_visible()
    expect(row.locator("[data-device-add]")).to_be_visible()


@when("I cancel the edited child card")
def cancel_edited_child(ezui: EzuiBrowser) -> None:
    card = _first_child_card(ezui)
    card.locator("[data-kid-cancel]").click()
    assert "editing" not in (card.get_attribute("class") or "")


@then("the random-MAC device should not be in other known devices")
def random_mac_not_in_known(ezui: EzuiBrowser) -> None:
    card = _first_child_card(ezui)
    if "editing" not in (card.get_attribute("class") or ""):
        card.locator("[data-kid-edit]").click()
    pool = card.locator("table[data-pool='other']")
    row = pool.locator("tr[data-mac='52:54:00:5b:b7:34']")
    expect(row).to_have_count(0)


@then("the child should show no schedule rows")
def child_no_schedule_rows(ezui: EzuiBrowser) -> None:
    card = _first_child_card(ezui)
    if "editing" not in (card.get_attribute("class") or ""):
        card.locator("[data-kid-edit]").click()
    expect(card.locator("table.time-table tr[data-set]")).to_have_count(0)
    card.locator("[data-kid-cancel]").click()


@when("I delete that child card")
def delete_that_child(ezui: EzuiBrowser) -> None:
    card = _first_child_card(ezui)
    button = card.locator("[data-kid-delete]")
    button.click()
    expect(button.locator(".btn-label")).to_have_text("Delete")
    assert "armed" in (button.get_attribute("class") or "")
    button.click()
    expect(card).to_have_count(0)


@then("I add a new child draft")
def add_new_child_draft(ezui: EzuiBrowser) -> None:
    ezui.page.locator("#add-child").click()
    ezui.page.locator("article[data-kid-new]").wait_for(state="visible")


@then("the new child should include the random-MAC device")
def new_child_includes_random(ezui: EzuiBrowser) -> None:
    card = ezui.page.locator("article[data-kid-new]")
    row = card.locator("table[data-pool='other'] tr[data-mac='52:54:00:5b:b7:34']").first
    expect(row).to_be_visible()
    expect(row.locator("button.warning")).to_be_visible()
    expect(row.locator("[data-device-add]")).to_be_visible()


@when("I reload the parental controls page")
def reload_parental_page(ezui: EzuiBrowser) -> None:
    ezui.page.reload()
    ezui.page.locator("#add-child").wait_for(state="visible")


@then("I should see my saved child card")
def see_btestkid_card(ezui: EzuiBrowser) -> None:
    card = _first_child_card(ezui)
    assert card.count() == 1
    assert card.locator("[data-kid-name]").inner_text() == ezui._child_name
    assert card.is_visible()


@when("I add two schedule rows to that child")
def add_two_schedule_rows(ezui: EzuiBrowser) -> None:
    card = _first_child_card(ezui)
    if "editing" not in (card.get_attribute("class") or ""):
        card.locator("[data-kid-edit]").click()
    table = card.locator("table.time-table")
    for day_index, times in enumerate((("08", "00", "09", "00"), ("10", "00", "11", "00"))):
        draft = table.locator("tr[data-draft]")
        draft.locator("button[data-day]").nth(day_index).click()
        draft.locator("[data-t='sh']").select_option(times[0])
        draft.locator("[data-t='sm']").select_option(times[1])
        draft.locator("[data-t='eh']").select_option(times[2])
        draft.locator("[data-t='em']").select_option(times[3])
        draft.locator("[data-row-add]").click()
    assert table.locator("tr[data-set]").count() == 2


@when("I rename that child")
def rename_child(ezui: EzuiBrowser) -> None:
    card = _first_child_card(ezui)
    if "editing" not in (card.get_attribute("class") or ""):
        card.locator("[data-kid-edit]").click()
    ezui._child_name = f"{ezui._child_name} renamed 🦊"
    card.locator("[data-kid-name-input]").fill(ezui._child_name)
    _save_child(ezui, card)


@then("the renamed child should keep its device and schedule")
def renamed_child_keeps_policy(ezui: EzuiBrowser) -> None:
    card = _first_child_card(ezui)
    assert card.locator("[data-kid-name]").inner_text() == ezui._child_name
    device = card.locator("table[data-kid-devices] tr[data-mac='52:54:00:5b:b7:34']")
    expect(device).to_be_visible()
    saved = lab_router.child(ezui._child_id)
    assert saved["name"] == ezui._child_name
    assert saved["schedule"]["0"] == [["08:00", "09:00"]]
    assert saved["schedule"]["1"] == [["10:00", "11:00"]]
    assert [row["mac"] for row in saved["devices"]] == ["52:54:00:5b:b7:34"]
    assert saved["mode"] == "schedule"


@then("the child should show two saved schedule rows")
def saved_schedule_rows(ezui: EzuiBrowser) -> None:
    card = _first_child_card(ezui)
    card.locator("[data-kid-edit]").click()
    rows = card.locator("table.time-table tr[data-set]")
    expect(rows).to_have_count(2)
    text = " ".join(rows.all_inner_texts())
    assert "08:00" in text and "10:00" in text
    schedule = lab_router.child(ezui._child_id)["schedule"]
    assert schedule["0"] == [["08:00", "09:00"]]
    assert schedule["1"] == [["10:00", "11:00"]]
    policy = [
        body
        for section, body in lab_router.uci_sections("firewall").items()
        if section.startswith(f"ezui_pc_schedule_{ezui._child_id}_s")
    ]
    assert policy
    assert any(
        body.get("weekdays") == "Mon"
        and body.get("start_time") == "08:00:00"
        and body.get("stop_time") == "08:59:59"
        for body in policy
    )
    assert any(
        body.get("weekdays") == "Tue"
        and body.get("start_time") == "10:00:00"
        and body.get("stop_time") == "10:59:59"
        for body in policy
    )
    for body in policy:
        assert body.get("ezui_type") == "parental"
        assert body.get("target") == "ACCEPT"
        assert "52:54:00:5b:b7:34" in (body.get("src_mac") or [])


@then("the random-MAC warning should be visible before saving")
def random_mac_warning_before_save(ezui: EzuiBrowser) -> None:
    card = _first_child_card(ezui)
    row = card.locator("table[data-kid-devices] tr[data-mac='52:54:00:5b:b7:34']")
    expect(row.locator("button.warning")).to_be_visible()


def _all_tri(ezui: EzuiBrowser):
    return ezui.page.locator(".tri[data-all-mode]")


def _ui_mode(server_mode: str | None) -> str:
    if server_mode == "deny":
        return "block"
    if server_mode == "allow":
        return "allow"
    return "schedule"


def _wait_all_mode(ezui: EzuiBrowser, server_mode: str) -> None:
    phrases = {
        "deny": "All children are blocked",
        "allow": "All children are allowed",
        "schedule": "All children follow their set schedule",
    }
    expect(_all_tri(ezui)).to_have_attribute("data-all-mode", server_mode)
    expect(ezui.page.locator("#block-all-state")).to_have_text(phrases[server_mode])


def _set_all_mode(ezui: EzuiBrowser, server_mode: str) -> None:
    _all_tri(ezui).locator(f"button[data-mode='{_ui_mode(server_mode)}']").click()
    _wait_all_mode(ezui, server_mode)


def _restore_all_mode(ezui: EzuiBrowser) -> None:
    if ezui.page.is_closed():
        return
    original = getattr(ezui, "_all_mode_original", None)
    if original is None:
        return
    goto(ezui.page, ezui.config, "/parental")
    if _all_tri(ezui).get_attribute("data-all-mode") != original:
        _set_all_mode(ezui, original)


@when("I remember the all-children mode")
def remember_all_mode(ezui: EzuiBrowser) -> None:
    tri = _all_tri(ezui)
    ezui._all_mode_original = tri.get_attribute("data-all-mode")
    assert ezui._all_mode_original
    ezui.cleanup.append(lambda: _restore_all_mode(ezui))


@when("I set all children to block")
def set_all_children_block(ezui: EzuiBrowser) -> None:
    _set_all_mode(ezui, "deny")


def _assert_child_block(ezui: EzuiBrowser, expected: bool) -> None:
    section = f"ezui_pc_block_{ezui._child_id}"
    body = lab_router.uci_section("firewall", section)
    assert body, f"missing firewall.{section}"
    assert body.get("ezui_type") == "parental"
    assert body.get("target") == "REJECT"
    assert "52:54:00:5b:b7:34" in (body.get("src_mac") or [])
    assert body.get("enabled") == ("1" if expected else "0")


@then("all children should be blocked")
def all_children_blocked(ezui: EzuiBrowser) -> None:
    expect(ezui.page.locator("#block-all-state")).to_have_text("All children are blocked")
    assert lab_router.child(ezui._child_id)["mode"] == "deny"
    _assert_child_block(ezui, True)


@when("I set all children to allow")
def set_all_children_allow(ezui: EzuiBrowser) -> None:
    _set_all_mode(ezui, "allow")


@then("all children should be allowed")
def all_children_allowed(ezui: EzuiBrowser) -> None:
    expect(ezui.page.locator("#block-all-state")).to_have_text("All children are allowed")
    assert lab_router.child(ezui._child_id)["mode"] == "allow"
    _assert_child_block(ezui, False)


@when("I restore the all-children mode")
def restore_all_children_mode(ezui: EzuiBrowser) -> None:
    _restore_all_mode(ezui)


@then("all children should match the original mode")
def all_children_original(ezui: EzuiBrowser) -> None:
    assert _all_tri(ezui).get_attribute("data-all-mode") == ezui._all_mode_original
    assert lab_router.child(ezui._child_id)["mode"] == "schedule"
    _assert_child_block(ezui, True)


@when("I open the quick controls page")
def open_quick_controls(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/quick-toggle")


@then("quick controls should show the child and all-children controls")
def quick_controls_visible(ezui: EzuiBrowser) -> None:
    expect(
        ezui.page.locator(".tri[data-all-mode][data-tri-action='/quick-toggle/mode']")
    ).to_be_visible()
    expect(ezui.page.locator(f'article.card[id="{ezui._child_id}"]')).to_be_visible()
    expect(ezui.page.locator("#block-all-state")).to_be_visible()
    expect(ezui.page.locator("#block-all-state")).not_to_have_text("")
    expect(
        ezui.page.locator(f'article.card[id="{ezui._child_id}"] [data-kid-status]')
    ).not_to_have_text("")


def _child_tri(ezui: EzuiBrowser):
    return _first_child_card(ezui).locator(".tri[data-kid-mode]")


def _set_child_mode(ezui: EzuiBrowser, ui_mode: str, page: str = "parental") -> None:
    child_id = ezui._child_id
    with ezui.page.expect_response(
        lambda response: (
            response.request.method == "POST"
            and response.url.split("?")[0].endswith(f"/{page}/mode")
        ),
        timeout=E2E_NETWORK_TIMEOUT_MS,
    ) as response:
        _child_tri(ezui).locator(f"button[data-mode='{ui_mode}']").click()
    assert response.value.status < 400
    expected = {"block": "deny", "allow": "allow", "schedule": "schedule"}[ui_mode]
    assert lab_router.child(child_id)["mode"] == expected


@when("I set the child to block")
def set_child_block(ezui: EzuiBrowser) -> None:
    _set_child_mode(ezui, "block")


@then("the child block policy should be in UCI")
def child_block_policy(ezui: EzuiBrowser) -> None:
    _assert_child_block(ezui, True)


@when("I set the child to allow")
def set_child_allow(ezui: EzuiBrowser) -> None:
    _set_child_mode(ezui, "allow")


@then("the child allow policy should be in UCI")
def child_allow_policy(ezui: EzuiBrowser) -> None:
    _assert_child_block(ezui, False)


@when("I set the child back to schedule")
def set_child_schedule(ezui: EzuiBrowser) -> None:
    _set_child_mode(ezui, "schedule")


@then("the child schedule policy should be in UCI")
def child_schedule_policy(ezui: EzuiBrowser) -> None:
    _assert_child_block(ezui, True)


def _set_quick_child_mode(ezui: EzuiBrowser, ui_mode: str) -> None:
    _set_child_mode(ezui, ui_mode, "quick-toggle")


@when("I set the quick child to block")
def set_quick_child_block(ezui: EzuiBrowser) -> None:
    _set_quick_child_mode(ezui, "block")


@when("I set the quick child to allow")
def set_quick_child_allow(ezui: EzuiBrowser) -> None:
    _set_quick_child_mode(ezui, "allow")


@when("I set the quick child back to schedule")
def set_quick_child_schedule(ezui: EzuiBrowser) -> None:
    _set_quick_child_mode(ezui, "schedule")
