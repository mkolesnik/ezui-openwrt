"""First-run /setup page step definitions (reachable without resetting lab auth)."""

from __future__ import annotations

from pytest_bdd import then, when
from tests.browser.support.navigation import goto
from tests.browser.support.session import EzuiBrowser


@when("I open the password setup page")
def open_setup_page(ezui: EzuiBrowser) -> None:
    ezui.page.context.clear_cookies()
    goto(ezui.page, ezui.config, "/setup")


@then("I should reach the password setup page")
def on_setup(ezui: EzuiBrowser) -> None:
    assert "/setup" in ezui.page.url
    assert ezui.page.locator("h1").inner_text().strip() == "Configure password"


@then('the heading should be "Configure password"')
def heading_configure(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("h1").inner_text().strip() == "Configure password"


@then('I should not see "Same password as Expert Mode"')
def no_expert_same_line(ezui: EzuiBrowser) -> None:
    assert "Same password as Expert Mode" not in ezui.page.content()


@then("new and repeat password fields should each have a show-password control")
def setup_show_password(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator("#setup-password")
    assert form.locator("#setup-pass").count() == 1
    assert form.locator("#setup-pass-2").count() == 1
    assert form.locator("button.icon.eye").count() >= 2


@when("I type a weak setup password")
def type_weak_setup_password(ezui: EzuiBrowser) -> None:
    ezui.page.fill("#setup-pass", "abc")
    ezui.page.fill("#setup-pass-2", "ab")


@then("the 8 character, number, and special-character rules should update immediately")
def setup_rules_update(ezui: EzuiBrowser) -> None:
    rules = ezui.page.locator('#setup-password [data-pw-rules="setup-pass"] li')
    assert rules.count() >= 3
    joined = " ".join(rules.all_inner_texts()).lower()
    assert "8 character" in joined
    assert "number" in joined
    assert "special" in joined


@then("unmet rules should show a dark-red X")
def unmet_rules_red_x(ezui: EzuiBrowser) -> None:
    items = ezui.page.locator('#setup-password [data-pw-rules="setup-pass"] li')
    assert items.count() >= 3
    for i in range(items.count()):
        assert "met" not in (items.nth(i).get_attribute("class") or "")
    mark = items.first.evaluate("""el => getComputedStyle(el, '::before').content""")
    assert "✕" in mark or "\\2715" in mark or mark.strip("'\"") in {"✕", "✗", "×"}


@then("the repeat field should report whether the passwords match")
def repeat_reports_match(ezui: EzuiBrowser) -> None:
    item = ezui.page.locator('#setup-password [data-pw-match] li[data-need="match"]')
    assert item.count() == 1
    assert "match" in item.inner_text().lower()
    assert "met" not in (item.get_attribute("class") or "")


@when("I type a strong matching setup password")
def type_strong_setup_password(ezui: EzuiBrowser) -> None:
    ezui.page.fill("#setup-pass", "GoodPass1!")
    ezui.page.fill("#setup-pass-2", "GoodPass1!")


@then("all setup password rules should show as met")
def all_setup_rules_met(ezui: EzuiBrowser) -> None:
    items = ezui.page.locator("#setup-password .pw-rules li")
    assert items.count() >= 4
    for i in range(items.count()):
        assert "met" in (items.nth(i).get_attribute("class") or "")


@when("I submit a strong matching setup password")
def submit_setup_password(ezui: EzuiBrowser) -> None:
    from tests.browser.support import lab_router
    from tests.browser.support.waits import wait_for_post_save

    ezui.cleanup.append(lab_router.clear_lab_root_password)
    form = ezui.page.locator("#setup-password")
    form.locator("#setup-pass").fill("GoodPass1!")
    form.locator("#setup-pass-2").fill("GoodPass1!")
    wait_for_post_save(ezui.page, form.locator("button[type='submit']"))


@then("the root password should be set")
def root_password_is_set(ezui: EzuiBrowser) -> None:
    from tests.browser.support import lab_router

    assert lab_router.root_password_set()


@then("the setup page should no longer be available")
def setup_page_gone(ezui: EzuiBrowser) -> None:
    response = ezui.page.request.get(f"{ezui.config.base_url}/setup")
    assert response.status == 404
