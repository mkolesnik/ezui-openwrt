"""Settings page step definitions."""

from __future__ import annotations

import shlex
from urllib.parse import urlsplit

from playwright.sync_api import expect
from pytest_bdd import then, when
from tests.browser.support import lab_router
from tests.browser.support.navigation import goto
from tests.browser.support.session import EzuiBrowser
from tests.browser.support.waits import wait_for_post_save
from tests.timeouts import E2E_SERVICE_TIMEOUT_S

_GENERAL = "#general-form"
_PASSWORD = "#password-form"


@when("I open the settings page")
def open_settings_page(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/settings")


@when("I edit the General settings card")
def edit_general_settings(ezui: EzuiBrowser) -> None:
    open_settings_page(ezui)
    form = ezui.page.locator(_GENERAL)
    form.locator("[data-set-edit]").click()
    assert "editing" in (form.get_attribute("class") or "")


@when("I view the Password settings card")
def view_password_settings(ezui: EzuiBrowser) -> None:
    open_settings_page(ezui)
    form = ezui.page.locator(_PASSWORD)
    assert form.count() == 1
    assert "editing" not in (form.get_attribute("class") or "")


@then("both settings cards should be editing")
def both_settings_cards_editing(ezui: EzuiBrowser) -> None:
    for selector in (_GENERAL, _PASSWORD):
        form = ezui.page.locator(selector)
        assert "editing" in (form.get_attribute("class") or "")


@then("the General settings card should stay in edit mode")
def general_card_stays_editing(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator(_GENERAL)
    assert "editing" in (form.get_attribute("class") or "")


@then("the Password settings card should leave edit mode")
def password_card_leaves_edit(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator(_PASSWORD)
    assert "editing" not in (form.get_attribute("class") or "")


@then("the current password row should show a mask or empty marker")
def current_password_marker(ezui: EzuiBrowser) -> None:
    row = ezui.page.locator(f"{_PASSWORD} .pw-current")
    assert row.count() == 1 and row.is_visible()
    if ezui.page.locator(f"{_PASSWORD} .pw-empty").count():
        assert row.inner_text().strip().endswith("<empty>")
    else:
        assert ezui.page.locator(f"{_PASSWORD} .pw-mask").is_visible()


@when("I click Edit on the Password settings card")
def edit_password_settings(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator(_PASSWORD)
    form.locator("[data-set-edit]").click()
    assert "editing" in (form.get_attribute("class") or "")


@when("I click Cancel on the Password settings card")
def cancel_password_settings(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator(_PASSWORD)
    form.locator("[data-set-cancel]").click()
    assert "editing" not in (form.get_attribute("class") or "")


@when("I type a new password without saving")
def type_new_password(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator(_PASSWORD)
    form.locator("#new-pass").fill("Disposable-9!")
    form.locator("#new-pass-2").fill("Disposable-9!")
    assert form.locator("[data-pw-rules] li.met").count() > 0


@when("I reveal the new password")
def reveal_new_password(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator(_PASSWORD)
    form.locator("#new-pass + button.eye").click()
    form.locator("#new-pass-2 + button.eye").click()
    assert form.locator("#new-pass").get_attribute("type") == "text"
    assert form.locator("#new-pass-2").get_attribute("type") == "text"


@when("I click Restart on the settings page")
def click_settings_restart(ezui: EzuiBrowser) -> None:
    btn = ezui.page.locator("#reboot")
    btn.scroll_into_view_if_needed()
    ezui.page.clock.install()
    btn.click()


@then("settings cards should be ordered General, Password, Time settings, and Backup and restart")
def settings_card_order(ezui: EzuiBrowser) -> None:
    titles = ezui.page.evaluate(
        """() => [...document.querySelectorAll(
          'form.card.set > .card-head > h2, section.card > .card-head > h2',
        )].map((h) => h.textContent.trim())"""
    )
    want = ["General", "Password", "Time settings", "Backup and restart"]
    assert titles == want


@then("there should be no NTP server control on settings")
def no_ntp_control(ezui: EzuiBrowser) -> None:
    body = ezui.page.locator("body").inner_text().lower()
    assert "ntp server" not in body
    assert ezui.page.locator("input[name*='ntp'], select[name*='ntp']").count() == 0


@then("hostname should enforce the OpenWrt hostname limit")
def hostname_limit(ezui: EzuiBrowser) -> None:
    host = ezui.page.locator("#hostname")
    assert host.get_attribute("maxlength") == "63"


@then("the General card should show its controls without an Advanced control")
def general_controls_visible(ezui: EzuiBrowser) -> None:
    form = _general_form(ezui)
    assert form.locator("#hostname").is_visible()
    assert form.locator("#trusted-rebind-domains").is_visible()
    assert form.locator("#ssh-on").is_visible()
    assert form.locator("input[data-mode]").count() == 0
    assert form.locator("[data-k='advanced']").count() == 0
    ops = ezui.page.locator("#operations-advanced")
    assert ops.locator("input[data-mode]").count() == 0
    expect(ops.locator("#restart-services")).to_be_visible()


def _toggle_label(ezui: EzuiBrowser, selector: str) -> str:
    return ezui.page.locator(f"label.mode:has({selector}) .toggle-label").inner_text().strip()


@then("SSH should use the common dimmed-or-editable switch")
def ssh_switch(ezui: EzuiBrowser) -> None:
    box = ezui.page.locator("#ssh-on")
    assert box.is_visible()
    assert _toggle_label(ezui, "#ssh-on") == "Allow SSH access"
    password = ezui.page.locator("#ssh-password")
    assert password.is_visible()
    assert _toggle_label(ezui, "#ssh-password") == "Allow SSH password login"


@then("SSH Keys should appear only when SSH is on")
def ssh_keys_toggle(ezui: EzuiBrowser) -> None:
    form = _general_form(ezui)
    dependent = form.locator("[data-ssh-dependent]")
    password = ezui.page.locator("#ssh-password")
    keys = ezui.page.locator("#ssh-keys")
    box = ezui.page.locator("#ssh-on")
    assert dependent.evaluate("el => getComputedStyle(el).borderTopStyle") == "solid"
    if box.is_checked():
        expect(dependent).to_be_visible()
        expect(password).to_be_visible()
        expect(keys).to_be_visible()
        box.click()
        expect(dependent).to_be_hidden()
        assert not password.is_disabled()
        box.click()
        expect(dependent).to_be_visible()
    else:
        expect(dependent).to_be_hidden()
        box.click()
        expect(dependent).to_be_visible()
        expect(password).to_be_visible()
        box.click()
        expect(dependent).to_be_hidden()
    assert "fold" in dependent.evaluate("el => el.parentElement?.className || ''")
    assert "max-height" in dependent.evaluate(
        "el => getComputedStyle(el.parentElement).transitionProperty"
    )


@then("SSH options should have help controls")
def ssh_help_controls(ezui: EzuiBrowser) -> None:
    dependent = _general_form(ezui).locator("[data-ssh-dependent]")
    for note_id in ("ssh-access-note", "ssh-password-note", "ssh-keys-note"):
        button = ezui.page.locator(f'[data-note="{note_id}"]')
        note = ezui.page.locator(f"#{note_id}")
        expect(button).to_be_visible()
        expect(note).to_be_hidden()
        if note_id != "ssh-access-note":
            assert note.evaluate("el => !!el.closest('[data-ssh-dependent]')")
            expect(dependent).to_be_visible()
        button.click()
        expect(note).to_be_visible()
        assert note.inner_text().strip()
        button.click()
        expect(note).to_be_hidden()


@then("New password and Repeat new password should each have an eye control")
def password_eye_controls(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator(_PASSWORD)
    eyes = form.locator("button.icon.eye")
    want = 3 if form.locator("input[name='current']").count() else 2
    assert eyes.count() >= want
    boxes = eyes.evaluate_all(
        """els => els.map(el => {
          const input = el.parentElement?.querySelector("input");
          if (!input) return null;
          const e = el.getBoundingClientRect();
          const i = input.getBoundingClientRect();
          if (!e.width || !i.width) return null;
          return {
            inside: e.left >= i.left && e.right <= i.right + 1 &&
              e.top >= i.top && e.bottom <= i.bottom + 1,
            rightGap: i.right - e.right,
            eyeWidth: e.width,
            inputWidth: i.width,
          };
        }).filter(Boolean)"""
    )
    assert len(boxes) >= want
    for box in boxes:
        assert box["inside"]
        assert 0 <= box["rightGap"] <= 8
        assert box["eyeWidth"] < box["inputWidth"] / 2


@then("the same live rules as first run should apply")
def password_live_rules(ezui: EzuiBrowser) -> None:
    rules = ezui.page.locator(f"{_PASSWORD} .pw-rules li")
    texts = rules.all_inner_texts()
    joined = " ".join(texts).lower()
    assert "8 character" in joined
    assert "number" in joined
    assert "special" in joined
    assert "match" in joined


@then("password fields should be hidden and rule indicators reset")
def password_cancel_reset(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator(_PASSWORD)
    assert "editing" not in (form.get_attribute("class") or "")
    assert form.locator("#new-pass").is_hidden()
    assert form.locator("#new-pass").input_value() == ""
    assert form.locator("#new-pass-2").input_value() == ""
    assert form.locator("#new-pass").get_attribute("type") == "password"
    assert form.locator("#new-pass-2").get_attribute("type") == "password"
    assert form.locator(".pw-rules li.met").count() == 0
    assert form.locator(".pw-rules").first.is_hidden()


@then("Backup and restart actions should show icons and visible labels")
def operations_actions(ezui: EzuiBrowser) -> None:
    ops = ezui.page.locator("section.card > .ops")
    assert ops.locator("a.with-ico svg, button.with-ico svg").count() >= 4
    for label in ("Download backup", "Restore backup", "Restart"):
        assert ops.locator(".btn-label", has_text=label).first.is_visible()

    def visible_boxes() -> list[dict[str, float]]:
        boxes = [
            box
            for item in ops.locator("a.with-ico, button.with-ico").all()
            if (box := item.bounding_box()) is not None
        ]
        assert boxes
        assert max(box["y"] for box in boxes) - min(box["y"] for box in boxes) <= 2
        assert max(box["height"] for box in boxes) - min(box["height"] for box in boxes) <= 1
        return boxes

    boxes = visible_boxes()
    assert len(boxes) == 4
    assert ezui.page.locator("#operations-advanced input[data-mode]").count() == 0
    expect(ops.locator("#restart-services .btn-label")).to_have_text("Restart services")
    restart = ezui.page.locator("#reboot").bounding_box()
    restart_services = ezui.page.locator("#restart-services").bounding_box()
    assert restart and restart_services
    assert restart_services["x"] > restart["x"]
    inner_left, inner_right = ezui.page.locator("#operations-advanced").evaluate(
        """el => {
          const r = el.getBoundingClientRect();
          const cs = getComputedStyle(el);
          return [
            r.left + parseFloat(cs.borderLeftWidth) + parseFloat(cs.paddingLeft),
            r.right - parseFloat(cs.borderRightWidth) - parseFloat(cs.paddingRight),
          ];
        }"""
    )
    left_gap = min(box["x"] for box in boxes) - inner_left
    right_gap = inner_right - max(box["x"] + box["width"] for box in boxes)
    assert abs(left_gap - right_gap) <= 1.5


@then("Restart should arm with its label unchanged")
def restart_confirm_label(ezui: EzuiBrowser) -> None:
    btn = ezui.page.locator("#reboot")
    text = btn.locator(".btn-label").inner_text().strip()
    assert text == "Restart"
    assert "armed" in (btn.get_attribute("class") or "")
    animation = btn.evaluate(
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
    assert animation["name"] == "armed-flash"
    assert animation["iterations"] == "infinite"
    assert "1" in animation["opacity"]
    assert "0.5" in animation["opacity"]


@then("Restart should restore after confirm expiry")
def restart_confirm_expires(ezui: EzuiBrowser) -> None:
    btn = ezui.page.locator("#reboot")
    label = btn.locator(".btn-label")
    ezui.page.clock.fast_forward(6000)
    assert label.inner_text().strip() == "Restart"
    assert "armed" not in (btn.get_attribute("class") or "")
    restored = btn.evaluate(
        """el => {
          const cs = getComputedStyle(el);
          return {animation: cs.animationName, opacity: cs.opacity};
        }"""
    )
    assert restored == {"animation": "none", "opacity": "1"}


_TIME = "#time-settings"


@when("I edit the time settings card")
def edit_time_settings(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator(_TIME)
    form.locator("[data-set-edit]").click()
    assert "editing" in (form.get_attribute("class") or "")
    if not hasattr(ezui, "_time_original"):
        ezui._time_original = ezui.page.evaluate(
            """() => ({
              zone: document.querySelector('#timezone').value,
              trunk: document.querySelector('#tz-trunk').value,
              city: document.querySelector('#tz-city').value,
              week: document.querySelector('#week-start').value,
              zoneView: document.querySelector('[data-zone-view]').textContent,
              weekView: document.querySelector('[data-week-view]').textContent,
            })"""
        )


@then("the time settings should show the server timezone")
def time_server_timezone(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("#timezone").input_value() == ezui._time_original["zone"]


@when("I sync time from a New York browser")
def sync_new_york(ezui: EzuiBrowser) -> None:
    ezui.page.evaluate(
        """() => {
          const real = Intl.DateTimeFormat;
          window.__ezuiRealDateTimeFormat = real;
          Intl.DateTimeFormat = function (...args) {
            if (!args.length) return { resolvedOptions: () => ({ timeZone: "America/New_York" }) };
            return new real(...args);
          };
          Intl.DateTimeFormat.prototype = real.prototype;
        }"""
    )
    ezui.page.locator("#sync-time").click()
    assert ezui.page.locator("#timezone").input_value() == "America/New_York"


@then("the time settings should show America/New_York")
def time_new_york(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("#timezone").input_value() == "America/New_York"
    assert ezui.page.locator("#week-start").input_value() == "sun"


@when("I cancel the time settings card")
def cancel_time_settings(ezui: EzuiBrowser) -> None:
    ezui.page.locator(f"{_TIME} [data-set-cancel]").click()
    assert "editing" not in (ezui.page.locator(_TIME).get_attribute("class") or "")


@then("the time settings should show the original values")
def time_original_values(ezui: EzuiBrowser) -> None:
    original = ezui._time_original
    assert ezui.page.locator("#timezone").input_value() == original["zone"]
    assert ezui.page.locator("#tz-trunk").input_value() == original["trunk"]
    assert ezui.page.locator("#tz-city").input_value() == original["city"]
    assert ezui.page.locator("#week-start").input_value() == original["week"]
    assert ezui.page.locator("[data-zone-view]").inner_text() == original["zoneView"]
    assert ezui.page.locator("[data-week-view]").inner_text() == original["weekView"]


def _restore_timezone(ezui: EzuiBrowser) -> None:
    if ezui.page.is_closed():
        return
    original = getattr(ezui, "_time_original", None)
    if original is None:
        return
    open_settings_page(ezui)
    form = ezui.page.locator(_TIME)
    if (
        form.locator("#timezone").input_value() == original["zone"]
        and form.locator("#week-start").input_value() == original["week"]
        and form.locator("#tz-trunk").input_value() == original["trunk"]
        and form.locator("#tz-city").input_value() == original["city"]
    ):
        return
    form.locator("[data-set-edit]").click()
    form.locator("#tz-trunk").select_option(original["trunk"])
    form.locator("#tz-city").select_option(original["zone"])
    form.locator("#week-start").select_option(original["week"])
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))


def _save_time_form(ezui: EzuiBrowser) -> None:
    form = ezui.page.locator(_TIME)
    ezui._time_saved = {
        "zone": form.locator("#timezone").input_value(),
        "week": form.locator("#week-start").input_value(),
    }
    if not getattr(ezui, "_time_cleanup_registered", False):
        ezui.cleanup.append(lambda: _restore_timezone(ezui))
        ezui._time_cleanup_registered = True
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))


@when("I save the time settings card")
def save_time_settings(ezui: EzuiBrowser) -> None:
    _save_time_form(ezui)


@when("I set the timezone to UTC and save")
def set_timezone_utc_and_save(ezui: EzuiBrowser) -> None:
    open_settings_page(ezui)
    form = ezui.page.locator(_TIME)
    if "editing" not in (form.get_attribute("class") or ""):
        form.locator("[data-set-edit]").click()
    form.locator("#tz-trunk").select_option("<UTC/GMT>")
    form.locator("#tz-city option[value='UTC']").wait_for(state="attached")
    form.locator("#tz-city").select_option("UTC")
    _save_time_form(ezui)


@then("the time settings should show UTC")
def time_shows_utc(ezui: EzuiBrowser) -> None:
    open_settings_page(ezui)
    assert ezui.page.locator("#timezone").input_value() == "UTC"
    assert _system_section().get("zonename") == "UTC"


@then("the time settings should match UCI")
def time_matches_uci(ezui: EzuiBrowser) -> None:
    system = _system_section()
    assert system.get("zonename") == ezui._time_saved["zone"]
    assert lab_router.ssh_run("cat /etc/TZ").stdout == f"{system.get('timezone')}\n"


@when("I restore the timezone")
def restore_timezone(ezui: EzuiBrowser) -> None:
    _restore_timezone(ezui)


@then("the time settings should match the original UCI state")
def time_matches_original_uci(ezui: EzuiBrowser) -> None:
    system = _system_section()
    assert system.get("zonename") == ezui._time_original["zone"]
    assert lab_router.ssh_run("cat /etc/TZ").stdout == f"{system.get('timezone')}\n"


@when("I flip the Week starts setting and save")
def flip_week_start_and_save(ezui: EzuiBrowser) -> None:
    from tests.browser.support.waits import wait_for_post_save

    open_settings_page(ezui)
    form = ezui.page.locator(_TIME)
    form.locator("[data-set-edit]").click()
    select = form.locator("#week-start")
    original = select.input_value()
    ezui._week_start_original = original

    def restore():
        if not ezui.page.is_closed():
            restore_week_start(ezui)

    ezui.cleanup.append(restore)
    flipped = "mon" if original == "sun" else "sun"
    select.select_option(flipped)
    ezui._week_start_flipped = flipped
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))


@then("Week starts should match the flipped value after reload")
def week_start_matches_flipped(ezui: EzuiBrowser) -> None:
    open_settings_page(ezui)
    want = getattr(ezui, "_week_start_flipped", None)
    assert want is not None
    assert ezui.page.locator("#week-start").input_value() == want


@when("I restore the Week starts setting")
def restore_week_start(ezui: EzuiBrowser) -> None:
    from tests.browser.support.waits import wait_for_post_save

    open_settings_page(ezui)
    form = ezui.page.locator(_TIME)
    form.locator("[data-set-edit]").click()
    original = getattr(ezui, "_week_start_original", "sun")
    form.locator("#week-start").select_option(original)
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))


@then("Week starts should match the original value after reload")
def week_start_matches_original(ezui: EzuiBrowser) -> None:
    open_settings_page(ezui)
    original = getattr(ezui, "_week_start_original", None)
    assert original is not None
    assert ezui.page.locator("#week-start").input_value() == original


_SSH_KEY_ATTR = "_disposable_ssh_key"
_SSH_KEY_COMMENT_ATTR = "_disposable_ssh_key_comment"


def _disposable_key(ezui: EzuiBrowser) -> str:
    import secrets

    if not hasattr(ezui, _SSH_KEY_ATTR):
        material = "AAAAC3NzaC1lZDI1NTE5AAAAICXZRHFzXkYRRMXv15vn4PB54lHO4g5BVcCBPLng/I9x"
        comment = "ezui-browser-" + secrets.token_hex(4)
        setattr(ezui, _SSH_KEY_COMMENT_ATTR, comment)
        setattr(ezui, _SSH_KEY_ATTR, f"ssh-ed25519 {material} {comment}")
    return getattr(ezui, _SSH_KEY_ATTR)


def _disposable_comment(ezui: EzuiBrowser) -> str:
    _disposable_key(ezui)
    return getattr(ezui, _SSH_KEY_COMMENT_ATTR)


def _ssh_key_rows(ezui: EzuiBrowser):
    return _general_form(ezui).locator("[data-ssh-keys] > li[data-set]")


def _disposable_row(ezui: EzuiBrowser):
    return _ssh_key_rows(ezui).filter(has_text=_disposable_comment(ezui))


def _add_ssh_key_draft(form, value: str) -> None:
    form.locator("[data-ssh-add-open]").click()
    textarea = form.locator("[data-ssh-add-input]")
    expect(textarea).to_be_visible()
    textarea.fill(value)
    form.locator("[data-ssh-add-save]").click()
    expect(textarea).to_be_hidden()


def _open_key_timer(row, days: str = "0", hours: str = "1") -> None:
    row.locator("[data-key-clock]").click()
    expect(row.locator("[data-key-expiry-panel]")).to_be_visible()
    row.locator(f"[data-key-days][value='{days}']").check(force=True)
    row.locator(f"[data-key-hours][value='{hours}']").check(force=True)
    row.locator("[data-key-expiry-start]").click()
    expect(row.locator("[data-key-expiry-panel]")).to_be_hidden()


def _general_form(ezui: EzuiBrowser):
    return ezui.page.locator(_GENERAL)


def _system_section() -> dict:
    for body in lab_router.uci_sections("system").values():
        if body.get(".type") == "system":
            return body
    raise AssertionError("system section missing")


def _restore_hostname(ezui: EzuiBrowser) -> None:
    if ezui.page.is_closed():
        return
    original = getattr(ezui, "_hostname_original", None)
    if original is None:
        return
    open_settings_page(ezui)
    form = _general_form(ezui)
    if form.locator("#hostname").input_value() == original:
        return
    _ensure_general_editing(ezui)
    form.locator("#hostname").fill(original)
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))


@when("I change the hostname and save")
def change_hostname_and_save(ezui: EzuiBrowser) -> None:
    import secrets

    open_settings_page(ezui)
    form = _general_form(ezui)
    _ensure_general_editing(ezui)
    field = form.locator("#hostname")
    ezui._hostname_original = field.input_value()
    ezui._hostname_value = f"ezui-{secrets.token_hex(3)}"
    ezui.cleanup.append(lambda: _restore_hostname(ezui))
    field.fill(ezui._hostname_value)
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))


@when("I change the hostname without saving")
def change_hostname_without_saving(ezui: EzuiBrowser) -> None:
    import secrets

    open_settings_page(ezui)
    form = _general_form(ezui)
    _ensure_general_editing(ezui)
    field = form.locator("#hostname")
    ezui._hostname_original = field.input_value()
    ezui._hostname_value = f"ezui-{secrets.token_hex(3)}"
    ezui.cleanup.append(lambda: _restore_hostname(ezui))
    field.fill(ezui._hostname_value)


@when("I add a disposable SSH key without saving")
def add_disposable_ssh_key_without_saving(ezui: EzuiBrowser) -> None:
    key = _disposable_key(ezui)
    form = _general_form(ezui)
    _ensure_general_editing(ezui)
    box = ezui.page.locator("#ssh-on")
    if not box.is_checked():
        box.check()
    _add_ssh_key_draft(form, key)
    ezui.cleanup.append(lambda: _remove_ssh_key(ezui, _disposable_comment(ezui)))


@when("I save the General settings card")
def save_general_card(ezui: EzuiBrowser) -> None:
    form = _general_form(ezui)
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))


@when("I add a draft SSH key with a quoted special option")
def add_draft_special_key(ezui: EzuiBrowser) -> None:
    form = _general_form(ezui)
    _ensure_general_editing(ezui)
    value = 'command="echo hi",@cert-authority ' + _disposable_key(ezui)
    _add_ssh_key_draft(form, value)


@then("that draft SSH key should be marked special")
def draft_special_key_marked(ezui: EzuiBrowser) -> None:
    row = _disposable_row(ezui)
    assert row.count() == 1
    assert row.get_attribute("data-key-special") == "1"


@when("I cancel the General settings card")
def cancel_general_card(ezui: EzuiBrowser) -> None:
    form = _general_form(ezui)
    form.locator("[data-set-cancel]").click()
    assert "editing" not in (form.get_attribute("class") or "")


@then("the hostname should show the value from before the edit")
def hostname_shows_edit_start(ezui: EzuiBrowser) -> None:
    original = getattr(ezui, "_hostname_original", None)
    assert original is not None
    form = _general_form(ezui)
    assert form.locator("#hostname").input_value() == original
    assert form.locator("[data-host-view]").inner_text() == original


@then("the hostname should match UCI")
def hostname_matches_uci(ezui: EzuiBrowser) -> None:
    assert _system_section().get("hostname") == ezui._hostname_value


@then("the hostname should match the saved value")
def hostname_matches_saved(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("#hostname").input_value() == ezui._hostname_value
    assert _system_section().get("hostname") == ezui._hostname_value


@then("the saved router hostname should resolve in local DNS")
def saved_hostname_resolves(ezui: EzuiBrowser) -> None:
    hostname = getattr(ezui, "_hostname_value", None)
    assert hostname
    lan = lab_router.uci_section("network", "lan") or {}
    address = str(lan.get("ipaddr") or "").split("/", 1)[0]
    assert address
    assert lab_router.resolve_ipv4(hostname + ".lan") == address


@when("I restore the hostname")
def restore_hostname(ezui: EzuiBrowser) -> None:
    _restore_hostname(ezui)


@then("the hostname should match the original value after reload")
def hostname_matches_original(ezui: EzuiBrowser) -> None:
    open_settings_page(ezui)
    assert ezui.page.locator("#hostname").input_value() == ezui._hostname_original
    assert _system_section().get("hostname") == ezui._hostname_original


def _ensure_general_editing(ezui: EzuiBrowser) -> None:
    form = _general_form(ezui)
    if "editing" not in (form.get_attribute("class") or ""):
        form.locator("[data-set-edit]").click()
    assert "editing" in (form.get_attribute("class") or "")


def _remove_ssh_key(ezui: EzuiBrowser, marker: str) -> None:
    if ezui.page.is_closed():
        return
    open_settings_page(ezui)
    form = _general_form(ezui)
    row = form.locator("[data-ssh-keys] > li[data-set]", has_text=marker)
    if row.count() == 0:
        return
    _ensure_general_editing(ezui)
    delete = row.locator("[data-row-del]")
    delete.click()
    if row.count() and "armed" in (delete.get_attribute("class") or ""):
        delete.click()
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))


@then("SSH access should be on")
def ssh_access_on(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("#ssh-on").is_checked()


@when("I add a disposable SSH key")
def add_disposable_ssh_key(ezui: EzuiBrowser) -> None:
    key = _disposable_key(ezui)
    form = _general_form(ezui)
    _ensure_general_editing(ezui)
    box = ezui.page.locator("#ssh-on")
    if not box.is_checked():
        box.check()
    _add_ssh_key_draft(form, key)
    ezui.cleanup.append(lambda: _remove_ssh_key(ezui, _disposable_comment(ezui)))
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))


@then("the disposable SSH key should be listed")
def disposable_ssh_key_listed(ezui: EzuiBrowser) -> None:
    open_settings_page(ezui)
    assert _disposable_row(ezui).count() == 1


@when("I show the disposable SSH key")
def show_disposable_ssh_key(ezui: EzuiBrowser) -> None:
    row = _disposable_row(ezui)
    assert row.count() == 1
    row.locator("[data-key-disclosure]").click()


@then("the full disposable SSH key should be visible")
def disposable_ssh_key_visible(ezui: EzuiBrowser) -> None:
    row = _disposable_row(ezui)
    text = row.locator("[data-key-text]")
    assert text.is_visible()
    assert "AAAAC3NzaC1lZDI1NTE5" in text.inner_text()


@when("I hide the disposable SSH key")
def hide_disposable_ssh_key(ezui: EzuiBrowser) -> None:
    row = _disposable_row(ezui)
    row.locator("[data-key-disclosure]").click()


@then("the full disposable SSH key should be hidden")
def disposable_ssh_key_hidden(ezui: EzuiBrowser) -> None:
    row = _disposable_row(ezui)
    expect(row.locator("[data-key-text]")).to_be_hidden()


@when("I rename the disposable SSH key comment")
def rename_disposable_ssh_key_comment(ezui: EzuiBrowser) -> None:
    import secrets

    _ensure_general_editing(ezui)
    row = _disposable_row(ezui)
    assert row.count() == 1
    row.locator("[data-key-title]").click()
    expect(row.locator("[data-key-title]")).to_be_hidden()
    comment = "ezui-browser-renamed-" + secrets.token_hex(4)
    field = row.locator(".ssh-key-title-input")
    field.fill(comment)
    field.press("Enter")
    setattr(ezui, "_disposable_new_comment", comment)
    updated = _general_form(ezui).locator("[data-ssh-keys] > li[data-set]", has_text=comment)
    assert updated.count() == 1
    expect(updated.locator("[data-key-title]")).to_be_visible()
    assert comment in updated.locator("[data-key-title]").inner_text()


@when("I type a new disposable SSH key comment")
def type_new_disposable_ssh_key_comment(ezui: EzuiBrowser) -> None:
    import secrets

    _ensure_general_editing(ezui)
    row = _disposable_row(ezui)
    assert row.count() == 1
    row.locator("[data-key-title]").click()
    expect(row.locator("[data-key-title]")).to_be_hidden()
    comment = "ezui-browser-renamed-" + secrets.token_hex(4)
    field = row.locator(".ssh-key-title-input")
    field.fill(comment)
    assert field.input_value() == comment
    expect(row.locator("[data-key-title]")).to_be_hidden()
    setattr(ezui, "_disposable_new_comment", comment)


@then("the disposable SSH key should be listed with the new comment")
def disposable_ssh_key_renamed(ezui: EzuiBrowser) -> None:
    open_settings_page(ezui)
    comment = getattr(ezui, "_disposable_new_comment", _disposable_comment(ezui))
    row = _general_form(ezui).locator("[data-ssh-keys] > li[data-set]", has_text=comment)
    assert row.count() == 1
    assert comment in row.locator("[data-key-title]").inner_text()
    setattr(ezui, _SSH_KEY_COMMENT_ATTR, comment)


@when("I remove the disposable SSH key")
def remove_disposable_ssh_key(ezui: EzuiBrowser) -> None:
    _remove_ssh_key(ezui, _disposable_comment(ezui))


@then("the disposable SSH key should be gone")
def disposable_ssh_key_gone(ezui: EzuiBrowser) -> None:
    open_settings_page(ezui)
    assert _disposable_row(ezui).count() == 0


@when("I choose a 1-hour timer for the disposable SSH key")
def choose_timer_for_disposable_key(ezui: EzuiBrowser) -> None:
    _ensure_general_editing(ezui)
    row = _disposable_row(ezui)
    assert row.count() == 1
    _open_key_timer(row)
    assert row.locator("[data-key-enabled]").is_checked()


@then("the disposable SSH key should show a temporary access timer")
def disposable_key_timer_shown(ezui: EzuiBrowser) -> None:
    import time

    open_settings_page(ezui)
    row = _disposable_row(ezui)
    assert row.count() == 1
    assert row.locator("[data-key-enabled]").is_checked()
    assert "active" in (row.locator("[data-key-clock]").get_attribute("class") or "")
    assert row.locator("[data-key-countdown]").inner_text().strip()
    assert int(row.get_attribute("data-key-expiry") or 0) > int(time.time())


@when("I disable the disposable SSH key")
def disable_disposable_key(ezui: EzuiBrowser) -> None:
    _ensure_general_editing(ezui)
    row = _disposable_row(ezui)
    box = row.locator("[data-key-enabled]")
    if box.is_checked():
        box.click()
    assert not box.is_checked()


@then("the disposable SSH key should be disabled")
def disposable_key_disabled(ezui: EzuiBrowser) -> None:
    open_settings_page(ezui)
    row = _disposable_row(ezui)
    assert row.count() == 1
    assert not row.locator("[data-key-enabled]").is_checked()
    assert "is-disabled" in (row.get_attribute("class") or "")


@then("the disposable SSH key should be enabled with a temporary access timer")
def disposable_key_enabled_with_timer(ezui: EzuiBrowser) -> None:
    import time

    open_settings_page(ezui)
    row = _disposable_row(ezui)
    assert row.locator("[data-key-enabled]").is_checked()
    assert "active" in (row.locator("[data-key-clock]").get_attribute("class") or "")
    assert row.locator("[data-key-countdown]").inner_text().strip()
    assert int(row.get_attribute("data-key-expiry") or 0) > int(time.time())


@when("I remove the disposable SSH key timer")
def remove_disposable_timer(ezui: EzuiBrowser) -> None:
    _ensure_general_editing(ezui)
    row = _disposable_row(ezui)
    row.locator("[data-key-clock]").click()
    assert row.locator("[data-key-expiry-summary]").is_visible()
    cancel = row.locator("[data-key-cancel-timer]")
    expect(cancel).to_be_visible()
    cancel.click()
    assert "armed" in (cancel.get_attribute("class") or "")
    cancel.click()


@then("the disposable SSH key should be enabled without a timer")
def disposable_key_without_timer(ezui: EzuiBrowser) -> None:
    open_settings_page(ezui)
    row = _disposable_row(ezui)
    assert row.locator("[data-key-enabled]").is_checked()
    assert "active" not in (row.locator("[data-key-clock]").get_attribute("class") or "")
    assert row.locator("[data-key-countdown]").inner_text().strip() == ""
    assert row.get_attribute("data-key-expiry") == "0"


@when("I leave only the last enabled SSH key enabled in the draft")
def leave_last_enabled_key(ezui: EzuiBrowser) -> None:
    _ensure_general_editing(ezui)
    rows = _ssh_key_rows(ezui)
    count = rows.count()
    assert count >= 1
    ezui._last_key_original = [
        rows.nth(index).locator("[data-key-enabled]").is_checked() for index in range(count)
    ]
    enabled = [
        index
        for index in range(count)
        if rows.nth(index).locator("[data-key-enabled]").is_checked()
        and rows.nth(index).get_attribute("data-key-special") != "1"
    ]
    assert enabled
    for index in enabled[:-1]:
        box = rows.nth(index).locator("[data-key-enabled]")
        box.click()
        assert not box.is_checked()
    ezui._last_key_index = enabled[-1]


@when("I choose a 1-hour timer for the last enabled SSH key")
def choose_timer_for_last_key(ezui: EzuiBrowser) -> None:
    rows = _ssh_key_rows(ezui)
    row = rows.nth(ezui._last_key_index)
    _open_key_timer(row)
    assert row.locator("[data-key-enabled]").is_checked()


@then("the only enabled SSH key timer warning should be available before save")
def last_key_timer_warning_before_save(ezui: EzuiBrowser) -> None:
    form = _general_form(ezui)
    warning = form.locator("[data-key-warning-wrap]")
    expect(warning).to_be_visible()
    button = warning.locator("button.warning")
    expect(button).to_be_visible()
    button.click()
    note = form.locator("#ssh-key-warning-note")
    expect(note).to_be_visible()
    assert "only enabled key" in note.inner_text()
    assert "timer" in note.inner_text()


@when("I click the last enabled SSH key switch")
def click_last_enabled_switch(ezui: EzuiBrowser) -> None:
    row = _ssh_key_rows(ezui).nth(ezui._last_key_index)
    row.locator("[data-key-enabled]").click()


@then("the last enabled SSH key switch should stay on with a confirmation toast")
def last_enabled_switch_stays_on(ezui: EzuiBrowser) -> None:
    row = _ssh_key_rows(ezui).nth(ezui._last_key_index)
    assert row.locator("[data-key-enabled]").is_checked()
    toast = ezui.page.locator(".toast")
    expect(toast).to_contain_text("That is the last enabled key")
    assert "Click the switch again to disable it." in toast.inner_text()


@when("I click the last enabled SSH key switch again")
def click_last_enabled_switch_again(ezui: EzuiBrowser) -> None:
    click_last_enabled_switch(ezui)


@then("the last enabled SSH key switch should be off")
def last_enabled_switch_off(ezui: EzuiBrowser) -> None:
    row = _ssh_key_rows(ezui).nth(ezui._last_key_index)
    assert not row.locator("[data-key-enabled]").is_checked()


@then("the SSH key switches should match their edit-start values")
def ssh_key_switches_restored(ezui: EzuiBrowser) -> None:
    rows = _ssh_key_rows(ezui)
    current = [
        rows.nth(index).locator("[data-key-enabled]").is_checked() for index in range(rows.count())
    ]
    assert current == ezui._last_key_original


@when("I set a new disposable password")
def set_disposable_password(ezui: EzuiBrowser) -> None:
    from tests.browser.support import lab_router

    form = ezui.page.locator(_PASSWORD)
    if "editing" not in (form.get_attribute("class") or ""):
        form.locator("[data-set-edit]").click()
    password = "Ezui-Test-9!"
    form.locator("#new-pass").fill(password)
    form.locator("#new-pass-2").fill(password)
    ezui.cleanup.append(lab_router.clear_lab_root_password)
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))


@then("the current password row should show a mask")
def current_password_masked_after_change(ezui: EzuiBrowser) -> None:
    open_settings_page(ezui)
    assert ezui.page.locator(f"{_PASSWORD} .pw-mask").is_visible()
    assert lab_router.root_password_set()


def _dropbear_main() -> dict:
    return lab_router.uci_sections("dropbear").get("main", {})


def _restore_ssh_password_options(values: tuple[str, str]) -> None:
    main = _dropbear_main()
    if (main.get("PasswordAuth"), main.get("RootPasswordAuth")) == values:
        return
    password, root_password = values
    lab_router.ssh_run(
        f"uci set dropbear.main.PasswordAuth='{password}'; "
        f"uci set dropbear.main.RootPasswordAuth='{root_password}'; "
        "uci commit dropbear; /etc/init.d/dropbear restart"
    )


def _register_ssh_password_cleanup(ezui: EzuiBrowser) -> None:
    if getattr(ezui, "_ssh_password_cleanup", False):
        return
    main = _dropbear_main()
    original = (
        str(main.get("PasswordAuth") or "on"),
        str(main.get("RootPasswordAuth") or "on"),
    )
    ezui.cleanup.append(lambda: _restore_ssh_password_options(original))
    ezui._ssh_password_cleanup = True


@when("I click the SSH password login switch")
def click_ssh_password_switch(ezui: EzuiBrowser) -> None:
    _register_ssh_password_cleanup(ezui)
    box = ezui.page.locator("#ssh-password")
    box.scroll_into_view_if_needed()
    box.click()


@when("I click the SSH password login switch again")
def click_ssh_password_switch_again(ezui: EzuiBrowser) -> None:
    click_ssh_password_switch(ezui)


def _assert_ssh_password(ezui: EzuiBrowser, checked: bool) -> None:
    assert ezui.page.locator("#ssh-password").is_checked() is checked
    assert _toggle_label(ezui, "#ssh-password") == "Allow SSH password login"


@then("SSH password login should be on")
def ssh_password_on(ezui: EzuiBrowser) -> None:
    _assert_ssh_password(ezui, True)


@then("SSH password login should stay on with a confirmation toast")
def ssh_password_confirm_toast(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("#ssh-password").is_checked()
    assert "Click the switch again to turn off SSH password login." in (
        ezui.page.locator(".toast").inner_text()
    )


@then("SSH password login should be off")
def ssh_password_off(ezui: EzuiBrowser) -> None:
    _assert_ssh_password(ezui, False)


@then("both Dropbear password login options should be off")
def dropbear_password_options_off() -> None:
    main = _dropbear_main()
    assert main.get("PasswordAuth") == "off"
    assert main.get("RootPasswordAuth") == "off"


@when("I restore the SSH password login setting")
def restore_ssh_password_setting(ezui: EzuiBrowser) -> None:
    open_settings_page(ezui)
    form = _general_form(ezui)
    _ensure_general_editing(ezui)
    box = ezui.page.locator("#ssh-password")
    if not box.is_checked():
        box.click()
    assert box.is_checked()
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))


@then("both Dropbear password login options should be on")
def dropbear_password_options_on() -> None:
    main = _dropbear_main()
    assert main.get("PasswordAuth") == "on"
    assert main.get("RootPasswordAuth") == "on"


_MANAGED_REBIND_DOMAINS = {"sslip.io", "nip.io"}


def _wait_adblock_idle() -> None:
    script = f"""
import os, time
from pathlib import Path
pidfile = Path("/var/run/adblock/adblock.pid")
deadline = time.monotonic() + {E2E_SERVICE_TIMEOUT_S}
while time.monotonic() < deadline:
    try:
        pid = int(pidfile.read_text().strip())
        os.kill(pid, 0)
    except (OSError, ValueError):
        raise SystemExit(0)
    time.sleep(1)
raise SystemExit("adblock restart did not settle")
"""
    lab_router.ssh_run("python3 -c " + shlex.quote(script))


def _rebind_values() -> set[str]:
    for body in lab_router.uci_sections("dhcp").values():
        if body.get(".type") == "dnsmasq":
            return {
                str(item).strip().lower() for item in lab_router.as_list(body.get("rebind_domain"))
            }
    raise AssertionError("dnsmasq section missing")


def _allowlist_domains() -> set[str]:
    text = lab_router.ssh_run("cat /etc/adblock/adblock.allowlist").stdout
    return {
        line.strip().lower()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    }


def _unrelated_rebind_entries(ezui: EzuiBrowser) -> tuple[set[str], set[str]]:
    if not hasattr(ezui, "_rebind_unrelated"):
        ezui._rebind_unrelated = (
            _rebind_values() - _MANAGED_REBIND_DOMAINS,
            _allowlist_domains() - _MANAGED_REBIND_DOMAINS,
        )
    return ezui._rebind_unrelated


def _restore_trusted_rebind_domains(ezui: EzuiBrowser) -> None:
    if ezui.page.is_closed():
        return
    open_settings_page(ezui)
    form = _general_form(ezui)
    box = form.locator("#trusted-rebind-domains")
    want = bool(getattr(ezui, "_trusted_rebind_initial", False))
    if box.is_checked() == want:
        return
    _wait_adblock_idle()
    _ensure_general_editing(ezui)
    box.click()
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))
    _wait_adblock_idle()


def _register_trusted_rebind_cleanup(ezui: EzuiBrowser) -> None:
    _unrelated_rebind_entries(ezui)
    if getattr(ezui, "_trusted_rebind_cleanup", False):
        return
    ezui._trusted_rebind_initial = ezui.page.locator("#trusted-rebind-domains").is_checked()
    ezui.cleanup.append(lambda: _restore_trusted_rebind_domains(ezui))
    ezui._trusted_rebind_cleanup = True


def _assert_trusted_rebind(ezui: EzuiBrowser, checked: bool) -> None:
    assert ezui.page.locator("#trusted-rebind-domains").is_checked() is checked
    assert _toggle_label(ezui, "#trusted-rebind-domains") == "Allow local DNS domains"


@then("trusted local DNS domains should be on")
def trusted_rebind_on(ezui: EzuiBrowser) -> None:
    _assert_trusted_rebind(ezui, True)


@then("trusted local DNS domains should be on without saving")
def trusted_rebind_on_draft(ezui: EzuiBrowser) -> None:
    _assert_trusted_rebind(ezui, True)


@then("trusted local DNS domains should be off without saving")
def trusted_rebind_off_draft(ezui: EzuiBrowser) -> None:
    _assert_trusted_rebind(ezui, False)


@then("trusted local DNS domains should be off")
def trusted_rebind_off(ezui: EzuiBrowser) -> None:
    _assert_trusted_rebind(ezui, False)


@then("the trusted DNS domains help should explain development use and LAN risk")
def trusted_rebind_help(ezui: EzuiBrowser) -> None:
    button = ezui.page.locator('[data-note="rebind-domains-note"]')
    note = ezui.page.locator("#rebind-domains-note")
    assert button.is_visible()
    assert not note.is_visible()
    button.click()
    assert note.is_visible()
    text = note.inner_text().lower()
    assert "sslip.io" in text and "nip.io" in text
    assert "development" in text and "attackers" in text
    assert "keep this off" in text
    assert "other domains" not in text


@when("I turn off trusted local DNS domains")
def turn_off_trusted_rebind(ezui: EzuiBrowser) -> None:
    _register_trusted_rebind_cleanup(ezui)
    box = ezui.page.locator("#trusted-rebind-domains")
    assert box.is_checked()
    box.scroll_into_view_if_needed()
    box.click()
    assert not box.is_checked()


@when("I turn on trusted local DNS domains")
def turn_on_trusted_rebind(ezui: EzuiBrowser) -> None:
    _register_trusted_rebind_cleanup(ezui)
    box = ezui.page.locator("#trusted-rebind-domains")
    assert not box.is_checked()
    box.scroll_into_view_if_needed()
    box.click()
    assert box.is_checked()


@then("trusted DNS domains should be absent from dnsmasq and adblock")
def trusted_rebind_absent(ezui: EzuiBrowser) -> None:
    rebind = _rebind_values()
    allow = _allowlist_domains()
    unrelated_rebind, unrelated_allow = _unrelated_rebind_entries(ezui)
    assert not (_MANAGED_REBIND_DOMAINS & rebind)
    assert not (_MANAGED_REBIND_DOMAINS & allow)
    assert unrelated_rebind <= rebind
    assert unrelated_allow <= allow
    _wait_adblock_idle()


@then("trusted DNS domains should be present in dnsmasq and adblock")
def trusted_rebind_present(ezui: EzuiBrowser) -> None:
    rebind = _rebind_values()
    allow = _allowlist_domains()
    unrelated_rebind, unrelated_allow = _unrelated_rebind_entries(ezui)
    assert _MANAGED_REBIND_DOMAINS <= rebind
    assert _MANAGED_REBIND_DOMAINS <= allow
    assert unrelated_rebind <= rebind
    assert unrelated_allow <= allow
    _wait_adblock_idle()


def _expect_key_action(ezui: EzuiBrowser):
    return ezui.page.expect_response(
        lambda response: (
            response.request.method == "POST"
            and urlsplit(response.url).path == "/settings/keys/action"
        )
    )


@when("I set a temporary access timer for the disposable SSH key from view")
def set_view_key_timer(ezui: EzuiBrowser) -> None:
    open_settings_page(ezui)
    form = _general_form(ezui)
    assert "editing" not in (form.get_attribute("class") or "")
    row = _disposable_row(ezui)
    assert row.count() == 1
    row.locator("[data-key-clock]").click()
    expect(row.locator("[data-key-expiry-panel]")).to_be_visible()
    row.locator("[data-key-days][value='0']").check(force=True)
    row.locator("[data-key-hours][value='1']").check(force=True)
    with _expect_key_action(ezui) as response:
        row.locator("[data-key-expiry-start]").click()
    assert response.value.ok
    expect(row.locator("[data-key-expiry-panel]")).to_be_hidden()
    expect(ezui.page.locator(".toast")).to_contain_text("Temporary access timer set.")


@when("I disable the disposable SSH key from view")
def disable_view_key(ezui: EzuiBrowser) -> None:
    form = _general_form(ezui)
    assert "editing" not in (form.get_attribute("class") or "")
    row = _disposable_row(ezui)
    assert row.count() == 1
    box = row.locator("[data-key-enabled]")
    assert box.is_checked()
    with _expect_key_action(ezui) as response:
        box.click()
    assert response.value.ok
    expect(box).not_to_be_checked()
    assert "is-disabled" in (row.get_attribute("class") or "")
    expect(ezui.page.locator(".toast")).to_contain_text("SSH key disabled.")


@when("I enable the disposable SSH key from view")
def enable_view_key(ezui: EzuiBrowser) -> None:
    form = _general_form(ezui)
    assert "editing" not in (form.get_attribute("class") or "")
    row = _disposable_row(ezui)
    assert row.count() == 1
    box = row.locator("[data-key-enabled]")
    assert not box.is_checked()
    with _expect_key_action(ezui) as response:
        box.click()
    assert response.value.ok
    expect(box).to_be_checked()
    assert "is-disabled" not in (row.get_attribute("class") or "")
    expect(ezui.page.locator(".toast")).to_contain_text("SSH key enabled.")


@when("I remove the disposable SSH key timer from view")
def remove_view_key_timer(ezui: EzuiBrowser) -> None:
    form = _general_form(ezui)
    assert "editing" not in (form.get_attribute("class") or "")
    row = _disposable_row(ezui)
    row.locator("[data-key-clock]").click()
    expect(row.locator("[data-key-expiry-summary]")).to_be_visible()
    cancel = row.locator("[data-key-cancel-timer]")
    expect(cancel).to_be_visible()
    cancel.click()
    assert "armed" in (cancel.get_attribute("class") or "")
    with _expect_key_action(ezui) as response:
        cancel.click()
    assert response.value.ok
    expect(row.locator("[data-key-expiry-panel]")).to_be_hidden()
    expect(ezui.page.locator(".toast")).to_contain_text("Temporary access timer removed.")
