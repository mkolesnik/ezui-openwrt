"""Mobile layout: toggle/help rows, seen device rows, and SSH timer groups."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Locator, Page, expect
from tests.browser.support.navigation import goto
from tests.browser.support.waits import arm_delete, wait_for_action

MOBILE = {"width": 300, "height": 700}


def _box(locator: Locator) -> dict[str, float]:
    box = locator.bounding_box()
    assert box is not None, f"missing box for {locator}"
    return box


def _card_inner(page: Page, selector: str) -> tuple[float, float]:
    values = page.locator(selector).evaluate(
        """el => {
          const r = el.getBoundingClientRect();
          const cs = getComputedStyle(el);
          return [
            r.left + parseFloat(cs.borderLeftWidth) + parseFloat(cs.paddingLeft),
            r.right - parseFloat(cs.borderRightWidth) - parseFloat(cs.paddingRight),
          ];
        }"""
    )
    return float(values[0]), float(values[1])


def _cell_label_style(locator: Locator) -> dict:
    return locator.evaluate(
        """td => {
          const cs = getComputedStyle(td, '::before');
          return {size: cs.fontSize, color: cs.color, weight: cs.fontWeight};
        }"""
    )


def _action_button_style(button: Locator) -> dict:
    return button.evaluate(
        """el => {
          const cs = getComputedStyle(el);
          return {
            label: getComputedStyle(el, '::after').content,
            bg: cs.backgroundColor,
            display: cs.display,
          };
        }"""
    )


def _field_action_style(button: Locator) -> dict:
    return button.evaluate(
        """el => ({
          after: getComputedStyle(el, '::after').content,
          bg: getComputedStyle(el).backgroundColor,
        })"""
    )


def _assert_toggle_row(row: Locator, card_selector: str, *, require_help: bool = True) -> None:
    data = row.evaluate(
        """(head, cardSelector) => {
          const box = el => {
            const r = el.getBoundingClientRect();
            return {x: r.x, y: r.y, width: r.width, height: r.height};
          };
          const card = document.querySelector(cardSelector);
          const root = document.documentElement;
          const cardRect = card.getBoundingClientRect();
          const cardStyle = getComputedStyle(card);
          const help = head.querySelector('button.help');
          return {
            label: box(head.querySelector('.toggle-label')),
            help: help ? box(help) : null,
            switch: box(head.querySelector('.switch')),
            innerLeft:
              cardRect.left +
              parseFloat(cardStyle.borderLeftWidth) +
              parseFloat(cardStyle.paddingLeft),
            innerRight:
              cardRect.right -
              parseFloat(cardStyle.borderRightWidth) -
              parseFloat(cardStyle.paddingRight),
            helpInside: !!head.querySelector('label.mode button.help'),
            pageOverflow: root.scrollWidth - window.innerWidth,
          };
        }""",
        card_selector,
    )
    assert data["helpInside"] is False
    assert data["pageOverflow"] <= 1
    label_box = data["label"]
    help_box = data["help"]
    switch_box = data["switch"]
    assert abs(label_box["x"] - data["innerLeft"]) <= 1.5, (label_box, data["innerLeft"])
    assert (
        abs(
            (label_box["y"] + label_box["height"] / 2)
            - (switch_box["y"] + switch_box["height"] / 2)
        )
        <= 2
    )
    assert abs(switch_box["x"] + switch_box["width"] - data["innerRight"]) <= 1.5
    if require_help:
        assert help_box is not None
        assert label_box["x"] + label_box["width"] <= help_box["x"]
        assert help_box["x"] < switch_box["x"]
        assert switch_box["x"] - (help_box["x"] + help_box["width"]) <= 12
        assert (
            abs(
                (label_box["y"] + label_box["height"] / 2)
                - (help_box["y"] + help_box["height"] / 2)
            )
            <= 2
        )
    else:
        assert help_box is None
        assert label_box["x"] + label_box["width"] <= switch_box["x"]


@pytest.mark.browser
@pytest.mark.smoke
def test_mobile_toggle_rows_align_and_help_stays_outside_label(ezui) -> None:
    ezui.page.set_viewport_size(MOBILE)
    goto(ezui.page, ezui.config, "/settings")
    form = ezui.page.locator("#general-form")
    assert form.evaluate("el => getComputedStyle(el).marginBottom") == "12px"
    expect(form.locator('[data-edit-field="hostname"] [data-host-view]')).to_be_visible()
    expect(form.locator('[data-edit-field="hostname"] [data-field-edit]')).to_be_visible()
    expect(form.locator('[data-edit-field="hostname"] [data-field-save]')).to_be_hidden()
    expect(form.locator('[data-edit-field="hostname"] [data-field-cancel]')).to_be_hidden()

    host_field = form.locator('[data-edit-field="hostname"]')
    field_label = host_field.locator(".edit-label").first
    field_style = field_label.evaluate(
        "el => ({size: getComputedStyle(el).fontSize, color: getComputedStyle(el).color, "
        "weight: getComputedStyle(el).fontWeight, colon: getComputedStyle(el, '::after').content})"
    )
    assert field_style == {
        "size": "16px",
        "color": "rgb(28, 36, 48)",
        "weight": "400",
        "colon": "none",
    }
    host_value = _box(host_field.locator("[data-host-view]"))
    host_edit = host_field.locator("[data-field-edit]")
    edit_box = _box(host_edit)
    _, general_right = _card_inner(ezui.page, "#general-form")
    assert edit_box["x"] >= host_value["x"] + host_value["width"] - 1
    assert abs(edit_box["x"] + edit_box["width"] - general_right) <= 2
    assert (
        abs((edit_box["y"] + edit_box["height"] / 2) - (host_value["y"] + host_value["height"] / 2))
        <= 2
    )
    assert _field_action_style(host_edit) == {"after": "none", "bg": "rgba(0, 0, 0, 0)"}
    host_edit.click()
    host_input = _box(form.locator("#hostname"))
    host_save = form.locator('[data-edit-field="hostname"] [data-field-save]')
    host_cancel = form.locator('[data-edit-field="hostname"] [data-field-cancel]')
    expect(host_edit).to_be_hidden()
    expect(host_save).to_be_visible()
    expect(host_cancel).to_be_visible()
    save_box = _box(host_save)
    cancel_box = _box(host_cancel)
    assert save_box["x"] >= host_input["x"] + host_input["width"] - 1
    assert cancel_box["x"] >= save_box["x"] + save_box["width"] - 1
    assert abs(cancel_box["x"] + cancel_box["width"] - general_right) <= 2
    assert (
        abs((save_box["y"] + save_box["height"] / 2) - (host_input["y"] + host_input["height"] / 2))
        <= 2
    )
    for button in (host_save, host_cancel):
        assert _field_action_style(button) == {"after": "none", "bg": "rgba(0, 0, 0, 0)"}
    host_cancel.click()
    expect(form.locator("#hostname")).to_be_hidden()
    expect(form.locator('[data-edit-field="hostname"] [data-field-edit]')).to_be_visible()
    expect(form.locator('[data-edit-field="hostname"] [data-field-save]')).to_be_hidden()
    expect(form.locator('[data-edit-field="hostname"] [data-field-cancel]')).to_be_hidden()

    password_form = ezui.page.locator("#password-form")
    pw_current = password_form.locator(".pw-current")
    pw_edit = pw_current.locator("[data-field-edit]")
    expect(pw_edit).to_be_visible()
    assert password_form.locator(".card-head [data-field-edit]").count() == 0
    _, pw_right = _card_inner(ezui.page, "#password-form")
    pw_edit_box = _box(pw_edit)
    assert abs(pw_edit_box["x"] + pw_edit_box["width"] - pw_right) <= 2
    assert pw_edit_box["y"] >= _box(pw_current.locator(":scope > span:first-child"))["y"]
    assert _field_action_style(pw_edit) == {"after": "none", "bg": "rgba(0, 0, 0, 0)"}

    cast_row = ezui.page.locator("#general-form .toggle-head:has(#cast-discovery)")
    _assert_toggle_row(cast_row, "#general-form")
    assert abs(_box(cast_row.locator(".toggle-label"))["x"] - _box(field_label)["x"]) <= 1

    checkbox = form.locator("#cast-discovery")
    before = checkbox.is_checked()
    wait_for_action(ezui.page, cast_row.locator(".toggle-label").click, "/settings/general/action")
    checkbox = ezui.page.locator("#cast-discovery")
    assert checkbox.is_checked() is not before
    cast_row = ezui.page.locator("#general-form .toggle-head:has(#cast-discovery)")
    wait_for_action(ezui.page, cast_row.locator(".toggle-label").click, "/settings/general/action")
    checkbox = ezui.page.locator("#cast-discovery")
    assert checkbox.is_checked() is before

    help_state = checkbox.is_checked()
    cast_row.locator("button.help").click()
    expect(ezui.page.locator("#cast-discovery-note")).to_be_visible()
    assert checkbox.is_checked() is help_state

    advanced = ezui.page.locator("#general-form .toggle-head:has(#trusted-rebind-domains)")
    expect(advanced).to_be_visible()
    _assert_toggle_row(advanced, "#general-form")

    goto(ezui.page, ezui.config, "/")
    dashboard_adblock = ezui.page.locator("[data-box='adblock'] .adblock-line")
    expect(dashboard_adblock).to_be_visible()
    _assert_toggle_row(dashboard_adblock, "[data-box='adblock']", require_help=False)

    goto(ezui.page, ezui.config, "/adblock")
    ezui.page.locator("#feed-root input[data-mode]").check()
    feed_row = ezui.page.locator("#feed-root .feed-main:has(button.help[data-note^='feed-'])").first
    expect(feed_row).to_be_visible()
    _assert_toggle_row(feed_row, "#feed-root")
    long_name = (
        ezui.page.locator("#feed-root .feed-name .marquee-inner")
        .filter(has_text="CertP (Certificate) Blocklist")
        .first
    )
    expect(long_name).to_be_visible()
    assert long_name.evaluate(
        "el => ({white: getComputedStyle(el).whiteSpace, anim: getComputedStyle(el).animationName})"
    ) == {"white": "normal", "anim": "none"}

    global_form = ezui.page.locator("form[action='/adblock/global/action']")
    global_form.locator("input[data-mode]").check()
    ai_field = global_form.locator('[data-edit-field="ai"]')
    ai_pencil = ai_field.locator("[data-field-edit]")
    expect(ai_pencil).to_be_visible()
    ai_switch = _box(ai_field.locator(".switch"))
    ai_pencil_box = _box(ai_pencil)
    assert ai_pencil_box["x"] >= ai_switch["x"] + ai_switch["width"] - 1
    assert (
        abs(
            (ai_pencil_box["y"] + ai_pencil_box["height"] / 2)
            - (ai_switch["y"] + ai_switch["height"] / 2)
        )
        <= 2
    )
    assert _field_action_style(ai_pencil) == {"after": "none", "bg": "rgba(0, 0, 0, 0)"}


@pytest.mark.browser
@pytest.mark.smoke
def test_mobile_seen_rows_stack_without_marquee(ezui) -> None:
    ezui.page.set_viewport_size(MOBILE)
    goto(ezui.page, ezui.config, "/network")
    for selector in (
        "#wan [data-net-ports]",
        "#lan [data-net-ports]",
        '#lan [data-edit-field="network"]',
    ):
        block = ezui.page.locator(selector)
        expect(block).to_be_visible()
        boxes = block.evaluate(
            """el => {
              const box = node => {
                const r = node.getBoundingClientRect();
                return {x: r.x, y: r.y, width: r.width, height: r.height};
              };
              const label = el.querySelector(':scope > span:first-child');
              return {
                label: box(label),
                controls: [...el.children]
                  .filter(node => node !== label && getComputedStyle(node).display !== 'none')
                  .map(box),
              };
            }"""
        )
        assert boxes["controls"]
        assert boxes["label"]["y"] + boxes["label"]["height"] <= boxes["controls"][0]["y"] + 1
    port_labels = ezui.page.locator("#lan [data-net-ports] .checks label:visible")
    assert port_labels.count() >= 1
    for index in range(port_labels.count()):
        assert port_labels.nth(index).locator("input").is_disabled()
    network_field = ezui.page.locator('#lan [data-edit-field="network"]')
    network_edit = network_field.locator("[data-field-edit]")
    expect(network_edit).to_be_visible()
    network_label = _box(network_field.locator(".edit-label"))
    _, inner_right = _card_inner(ezui.page, "#lan")
    network_edit_box = _box(network_edit)
    assert network_edit_box["y"] <= network_label["y"] + 2
    assert abs(network_edit_box["x"] + network_edit_box["width"] - inner_right) <= 2
    network_edit.click()
    expect(network_edit).to_be_hidden()
    net_save = network_field.locator("[data-field-save]")
    net_cancel = network_field.locator("[data-field-cancel]")
    expect(net_save).to_be_visible()
    expect(net_cancel).to_be_visible()
    assert _box(net_save)["y"] <= network_label["y"] + 2
    assert abs(_box(net_cancel)["x"] + _box(net_cancel)["width"] - inner_right) <= 2
    selects = network_field.locator("[data-picker] select")
    select_boxes = selects.evaluate_all(
        """els => els.map(el => {
          const r = el.getBoundingClientRect();
          return {x: r.x, y: r.y, width: r.width};
        })"""
    )
    assert len(select_boxes) == 4
    assert all(box["width"] >= 20 for box in select_boxes)
    assert max(box["y"] for box in select_boxes) - min(box["y"] for box in select_boxes) <= 1
    net_cancel.click()
    expect(network_edit).to_be_visible()
    row = ezui.page.locator("#lan table[data-seen] tr[data-ago]").first
    expect(row).to_be_visible()

    ports = ezui.page.locator("#lan [data-edit-field='ports']")
    expect(ports).to_be_visible()
    ports_label = _box(ports.locator(".edit-label"))
    ports_edit = ports.locator("[data-field-edit]")
    expect(ports_edit).to_be_visible()
    expect(ports.locator("[data-field-save]")).to_be_hidden()
    expect(ports.locator("[data-field-cancel]")).to_be_hidden()
    edit_box = _box(ports_edit)
    assert edit_box["y"] <= ports_label["y"] + 2
    assert abs(edit_box["x"] + edit_box["width"] - inner_right) <= 2
    ports_edit.click()
    expect(ports_edit).to_be_hidden()
    save = ports.locator("[data-field-save]")
    cancel = ports.locator("[data-field-cancel]")
    expect(save).to_be_visible()
    expect(cancel).to_be_visible()
    save_box = _box(save)
    cancel_box = _box(cancel)
    assert save_box["y"] <= ports_label["y"] + 2
    assert abs(cancel_box["y"] - save_box["y"]) <= 1
    assert abs(cancel_box["x"] + cancel_box["width"] - inner_right) <= 2
    cancel.click()
    expect(ports_edit).to_be_visible()
    expect(save).to_be_hidden()
    expect(cancel).to_be_hidden()
    row = ezui.page.locator("#lan table[data-seen] tr[data-ago]").first

    label_style = _cell_label_style(row.locator("td[data-h]").first)
    assert label_style == {
        "size": "16px",
        "color": "rgb(28, 36, 48)",
        "weight": "400",
    }

    def geometry() -> dict:
        return row.evaluate(
            """tr => {
              const rect = el => {
                const r = el.getBoundingClientRect();
                return {x: r.x, y: r.y, width: r.width, height: r.height};
              };
              return {
                cols: getComputedStyle(tr).gridTemplateColumns.split(' ').length,
                row: rect(tr),
                cells: [...tr.children]
                  .filter(td => getComputedStyle(td).display !== 'none')
                  .map(td => ({cls: td.className, ...rect(td)})),
                marquee: [...tr.querySelectorAll('.marquee, .marquee-inner')].map(el => ({
                  animation: getComputedStyle(el).animationName,
                  whiteSpace: getComputedStyle(el).whiteSpace,
                })),
              };
            }"""
        )

    data = geometry()
    assert data["cols"] == 2
    assert len(data["cells"]) == 4
    first = data["cells"][0]
    action_cell = data["cells"][3]
    assert abs(first["x"] - data["row"]["x"]) <= 1
    for index in (1, 2):
        cell = data["cells"][index]
        assert abs(cell["x"] - data["row"]["x"]) <= 1
        assert abs(cell["width"] - data["row"]["width"]) <= 1
        assert cell["y"] > first["y"] + first["height"] - 1
    assert action_cell["x"] >= first["x"] + first["width"] - 1
    assert action_cell["x"] + action_cell["width"] <= data["row"]["x"] + data["row"]["width"] + 1
    assert (
        abs((action_cell["y"] + action_cell["height"] / 2) - (first["y"] + first["height"] / 2))
        <= 2
    )
    assert action_cell["y"] + action_cell["height"] <= data["cells"][1]["y"] + 1
    _, inner_right = _card_inner(ezui.page, "#lan")
    action_button = _box(row.locator(".act [data-fill-pin]"))
    assert abs(action_button["x"] + action_button["width"] - inner_right) <= 1.5
    assert (
        abs((action_button["y"] + action_button["height"] / 2) - (first["y"] + first["height"] / 2))
        <= 2
    )
    assert data["marquee"] and all(
        item["animation"] == "none" and item["whiteSpace"] == "normal" for item in data["marquee"]
    )
    assert data["row"]["x"] + data["row"]["width"] <= 300

    pinned_add = ezui.page.locator("#lan [data-fixed-add-open]")
    expect(pinned_add).to_be_visible()
    expect(pinned_add.locator(".btn-label")).to_be_visible()
    expect(pinned_add.locator(".btn-label")).to_have_text("Pin custom IP")
    add_box = _box(pinned_add)
    assert abs(add_box["x"] + add_box["width"] - inner_right) <= 1.5

    ezui.page.locator("#show-add").click()
    new_form = ezui.page.locator('form.card[data-draft-card="network"]')
    expect(new_form).to_be_visible()
    new_draft = new_form.locator("table[data-fixed] tr[data-draft] td")
    assert [new_draft.nth(i).get_attribute("data-h") for i in range(4)] == [
        "Name",
        "MAC",
        "IP address",
        None,
    ]
    new_form.locator("[data-draft-cancel]").click()


@pytest.mark.browser
@pytest.mark.smoke
def test_mobile_ssh_timer_labels_stack_above_option_groups(ezui) -> None:
    ezui.page.set_viewport_size(MOBILE)
    goto(ezui.page, ezui.config, "/settings")
    form = ezui.page.locator("#general-form")
    expect(form.locator("[data-ssh-dependent]")).to_be_visible()
    assert "Setting a timer also enables this key." not in form.inner_text()
    row = form.locator("[data-ssh-keys] > li[data-set]").first
    expect(row).to_be_visible()
    disclosure_box = _box(row.locator("[data-key-disclosure]"))
    title_box = _box(row.locator("[data-key-title]"))
    assert disclosure_box["x"] + disclosure_box["width"] <= title_box["x"] + 1
    assert (
        abs(
            (disclosure_box["y"] + disclosure_box["height"] / 2)
            - (title_box["y"] + title_box["height"] / 2)
        )
        <= 4
    )
    row.locator("[data-key-clock]").click()
    panel = row.locator("[data-key-expiry-panel]")
    expect(panel).to_be_visible()
    expect(panel).to_have_css("border-top-style", "solid")

    expiry = row.locator("[data-key-expiry-form]")
    temp = _box(expiry.locator(".ssh-temp-label"))
    days_label = _box(expiry.locator(".ssh-days-label"))
    days = _box(expiry.locator(".ssh-preset-days"))
    hours_label = _box(expiry.locator(".ssh-hours-label"))
    hours = _box(expiry.locator(".ssh-preset-hours"))
    actions = _box(expiry.locator(".ssh-expiry-actions"))
    boxes = [temp, days_label, days, hours_label, hours, actions]
    for previous, following in zip(boxes, boxes[1:], strict=False):
        assert previous["y"] + previous["height"] <= following["y"]

    panel_left, panel_right = _card_inner(ezui.page, "#general-form .ssh-expiry-panel")
    keys_left, keys_right = _card_inner(ezui.page, "#ssh-keys")
    panel_box = _box(panel)
    assert abs(panel_box["x"] - keys_left) <= 1.5
    assert abs(panel_box["x"] + panel_box["width"] - keys_right) <= 1.5
    for box in (temp, days_label, days, hours_label, hours, actions):
        assert abs(box["x"] - panel_left) <= 1.5
        assert box["x"] + box["width"] <= panel_right + 1
    assert expiry.locator(".ssh-preset-days [data-key-days]").count() == 8
    assert expiry.locator(".ssh-preset-hours [data-key-hours]").count() == 6

    start_btn = expiry.locator("[data-key-expiry-start]")
    cancel_btn = expiry.locator("[data-key-expiry-close]")
    for button, label in ((start_btn, "Enable"), (cancel_btn, "Cancel")):
        assert button.get_attribute("aria-label") == label
        assert _action_button_style(button) == {
            "label": "none",
            "bg": "rgba(0, 0, 0, 0)",
            "display": "flex",
        }
    assert abs(_box(start_btn)["height"] - _box(cancel_btn)["height"]) <= 1
    cancel_box = _box(cancel_btn)
    assert abs(cancel_box["x"] + cancel_box["width"] - panel_right) <= 1.5
    cancel_btn.click()
    expect(panel).to_be_hidden()

    row.locator("[data-key-disclosure]").click()
    key_text = row.locator("[data-key-text]")
    expect(key_text).to_be_visible()
    assert key_text.evaluate("el => getComputedStyle(el).borderTopStyle") == "solid"
    key_text_box = _box(key_text)
    assert abs(key_text_box["x"] - keys_left) <= 1.5
    assert abs(key_text_box["x"] + key_text_box["width"] - keys_right) <= 1.5
    row.locator("[data-key-disclosure]").click()
    expect(key_text).to_be_hidden()

    _, keys_right = _card_inner(ezui.page, "#ssh-keys")
    control_heights = row.locator(".ssh-disclosure, [data-key-clock], .ssh-delete").evaluate_all(
        "els => els.map(el => el.getBoundingClientRect().height)"
    )
    assert max(control_heights) - min(control_heights) <= 1
    delete_btn = row.locator(".ssh-delete")
    expect(delete_btn).to_be_visible()
    delete_box = _box(delete_btn)
    assert abs(delete_box["x"] + delete_box["width"] - keys_right) <= 1.5

    add_key = form.locator("[data-ssh-add-open]")
    expect(add_key).to_be_visible()
    expect(add_key.locator(".btn-label")).to_have_text("Add key")
    add_box = _box(add_key)
    assert abs(add_box["x"] + add_box["width"] - keys_right) <= 1.5
    assert abs(add_box["height"] - cancel_box["height"]) <= 1
    ssh_add_area = form.locator(".ssh-add-area")
    opened = ssh_add_area.evaluate(
        """area => {
          area.querySelector("[data-ssh-add-open]").click();
          return {
            transition: area.classList.contains("edit-transition"),
            animations: area.getAnimations({ subtree: true }).length,
          };
        }"""
    )
    assert opened["transition"] is True
    assert opened["animations"] > 0
    add_form = form.locator("[data-ssh-add-form]")
    expect(add_form).to_be_visible()
    expect(add_form).to_have_css("border-top-style", "solid")
    _, add_right = _card_inner(ezui.page, "[data-ssh-add-form]")
    save_btn = add_form.locator("[data-ssh-add-save]")
    cancel_add = add_form.locator("[data-ssh-add-cancel]")
    for button, label in ((save_btn, "Add"), (cancel_add, "Cancel")):
        assert button.get_attribute("aria-label") == label
        assert _action_button_style(button) == {
            "label": "none",
            "bg": "rgba(0, 0, 0, 0)",
            "display": "flex",
        }
    assert abs(_box(save_btn)["height"] - _box(cancel_add)["height"]) <= 1
    cancel_add_box = _box(cancel_add)
    assert abs(cancel_add_box["x"] + cancel_add_box["width"] - add_right) <= 1.5
    closed = ssh_add_area.evaluate(
        """area => {
          area.querySelector("[data-ssh-add-cancel]").click();
          return {
            transition: area.classList.contains("edit-transition"),
            animations: area.getAnimations({ subtree: true }).length,
          };
        }"""
    )
    assert closed["transition"] is True
    assert closed["animations"] > 0
    expect(add_form).to_be_hidden()


@pytest.mark.browser
@pytest.mark.smoke
def test_mobile_dashboard_devices_and_gauges(ezui) -> None:
    ezui.page.set_viewport_size(MOBILE)
    goto(ezui.page, ezui.config, "/")
    ezui.page.wait_for_function(
        """() => [...document.querySelectorAll('[data-overview] .info-cell')]
          .every(el => el.textContent.trim())"""
    )
    info_cells = ezui.page.locator("[data-overview] .info-cell")
    expect(info_cells).to_have_count(4)
    info_boxes = info_cells.evaluate_all(
        """els => els.map(el => {
          const r = el.getBoundingClientRect();
          return {x: r.x, y: r.y};
        })"""
    )
    assert max(box["x"] for box in info_boxes) - min(box["x"] for box in info_boxes) <= 1
    assert all(info_boxes[i + 1]["y"] > info_boxes[i]["y"] for i in range(len(info_boxes) - 1))
    assert "·" not in ezui.page.locator("[data-overview]").inner_text()
    update_cells = ezui.page.locator("[data-software-update] > .info-cell")
    expect(update_cells).to_have_count(4)
    update_boxes = update_cells.evaluate_all(
        """els => els.map(el => {
          const r = el.getBoundingClientRect();
          return {x: r.x, y: r.y};
        })"""
    )
    assert max(box["x"] for box in update_boxes) - min(box["x"] for box in update_boxes) <= 1
    assert all(
        update_boxes[i + 1]["y"] > update_boxes[i]["y"] for i in range(len(update_boxes) - 1)
    )
    check_btn = ezui.page.locator("[data-software-update] [data-update-check]")
    expect(check_btn.locator(".btn-label")).to_be_visible()
    expect(check_btn.locator(".btn-label")).to_have_text("Check")
    tools = ezui.page.locator('section[data-box="overview"] .box-tools button')
    tool_heights = tools.evaluate_all("els => els.map(el => el.getBoundingClientRect().height)")
    assert len(tool_heights) == 3
    assert max(tool_heights) - min(tool_heights) <= 1
    iface_tools = ezui.page.locator('section[data-box="networks"] .iface-tools button')
    iface_heights = iface_tools.evaluate_all(
        "els => els.map(el => el.getBoundingClientRect().height)"
    )
    assert iface_heights and max(iface_heights) - min(iface_heights) <= 1
    ezui.page.wait_for_function(
        "() => [...document.querySelectorAll(\"section[data-box='status'] .gauge-value\")]"
        ".every(el => el.textContent.trim())"
    )
    gauges = ezui.page.locator('section[data-box="status"] .gauge-wrap').evaluate_all(
        """gauges => gauges.map(g => {
          const r = el => el.getBoundingClientRect();
          const value = g.querySelector('.gauge-value');
          const sub = g.querySelector('.gauge-sub');
          const svg = g.querySelector('svg');
          return {
            font: getComputedStyle(value).fontSize,
            overlap: r(value).bottom - r(sub).top,
            ratio: r(value).height / r(svg).height,
          };
        })"""
    )
    assert len(gauges) == 4
    for gauge in gauges:
        assert gauge["font"] == "39px"
        assert gauge["overlap"] <= 1
        assert gauge["ratio"] <= 0.45
    gauge_sub = ezui.page.locator('section[data-box="status"] .gauge-sub').first.evaluate(
        "el => ({size: getComputedStyle(el).fontSize, decimals: /\\d[.,]\\d/.test(el.textContent)})"
    )
    assert gauge_sub["size"] == "18.2px"
    assert gauge_sub["decimals"] is False
    subs = ezui.page.locator('section[data-box="status"] .gauge-sub').all_text_contents()
    assert not any(re.search(r"\d[.,]\d", text) for text in subs)

    inner_left, inner_right = _card_inner(ezui.page, "[data-box='devices']")
    tagged = ezui.page.locator("#clients tr[data-ago]:has(.kind-tag)").first
    expect(tagged).to_be_visible()
    who_box = _box(tagged.locator("td.who"))
    assert abs(who_box["x"] - inner_left) <= 1.5
    assert who_box["x"] + who_box["width"] <= inner_right + 1.5
    chip_box = _box(tagged.locator(".who .kind-tag"))
    assert abs(chip_box["x"] + chip_box["width"] - (who_box["x"] + who_box["width"])) <= 1.5
    assert (
        abs((chip_box["y"] + chip_box["height"] / 2) - (who_box["y"] + who_box["height"] / 2))
        <= 1.5
    )

    pin_row = ezui.page.locator("#clients tr[data-ago]:has([data-pin])").first
    expect(pin_row).to_be_visible()
    pin_box = _box(pin_row.locator("[data-pin]"))
    pin_who = _box(pin_row.locator("td.who"))
    ip_box = _box(pin_row.locator("td:nth-child(2)"))
    assert abs(pin_box["x"] + pin_box["width"] - inner_right) <= 1.5
    assert abs((pin_box["y"] + pin_box["height"] / 2) - (pin_who["y"] + pin_who["height"] / 2)) <= 2
    assert pin_box["y"] + pin_box["height"] <= ip_box["y"] + 1


@pytest.mark.browser
@pytest.mark.smoke
def test_mobile_firewall_staged_and_edited_rule_labels_actions(ezui) -> None:
    ezui.page.set_viewport_size(MOBILE)
    goto(ezui.page, ezui.config, "/firewall")
    card = ezui.page.locator("#wan")
    table = card.locator("table[data-rules]")
    inner_left, inner_right = _card_inner(ezui.page, "#wan")
    add_open = table.locator("xpath=..").locator(".table-add-bar [data-add-open]")
    expect(add_open.locator(".btn-label")).to_be_visible()
    expect(add_open.locator(".btn-label")).to_have_text("Add rule")
    add_box = _box(add_open)
    assert abs(add_box["x"] + add_box["width"] - inner_right) <= 1.5
    add_open.click()
    draft = table.locator("tr[data-draft]")
    expect(draft).to_be_visible()

    name = "Mobile staged rule"

    def remove_staged_rule() -> None:
        if ezui.page.is_closed():
            return
        goto(ezui.page, ezui.config, "/firewall")
        row = ezui.page.locator("#wan table[data-rules] tr[data-set]", has_text=name)
        if row.count():
            arm_delete(ezui.page, row.locator("[data-row-del]"))

    ezui.cleanup.append(remove_staged_rule)
    draft.locator('input[data-f="name"]').fill(name)
    draft.locator("input[data-port]").fill("8080")
    assert draft.locator('input[data-f="target"]').count() == 1
    assert draft.locator('input[data-f="target"]').is_visible()
    wait_for_action(ezui.page, draft.locator("[data-rule-submit]").click)
    card = ezui.page.locator("#wan")
    table = card.locator("table[data-rules]")
    staged = table.locator("tr[data-set]").last
    expect(staged).to_contain_text(name)
    expect(staged).to_be_visible()
    assert [staged.locator("td").nth(i).get_attribute("data-h") for i in range(4)] == [
        "Name",
        "To",
        "Port",
        "Allow?",
    ]
    inner_left, inner_right = _card_inner(ezui.page, "#wan")
    staged_add = table.locator("xpath=..").locator(".table-add-bar [data-add-open]")
    expect(staged_add.locator(".btn-label")).to_be_visible()
    table_box = _box(table)
    staged_add_box = _box(staged_add)
    assert abs(staged_add_box["x"] + staged_add_box["width"] - inner_right) <= 1.5
    assert staged_add_box["y"] >= table_box["y"] + table_box["height"] - 1
    for index in range(4):
        assert _cell_label_style(staged.locator("td").nth(index)) == {
            "size": "16px",
            "color": "rgb(28, 36, 48)",
            "weight": "400",
        }

    def assert_actions_top_right_centered(row: Locator) -> None:
        cells = row.locator("td[data-h]")
        first_cell = _box(cells.nth(0))
        action_cell = _box(row.locator("td:last-child"))
        buttons = row.locator("td:last-child button")
        last_button = _box(buttons.last)
        assert abs(last_button["x"] + last_button["width"] - inner_right) <= 1.5
        assert action_cell["y"] >= first_cell["y"] - 1
        assert (
            action_cell["y"] + action_cell["height"] <= first_cell["y"] + first_cell["height"] + 1
        )
        assert (
            abs(
                (action_cell["y"] + action_cell["height"] / 2)
                - (first_cell["y"] + first_cell["height"] / 2)
            )
            <= 2
        )
        assert action_cell["y"] + action_cell["height"] <= _box(cells.nth(1))["y"] + 1
        for index in range(buttons.count()):
            box = _box(buttons.nth(index))
            assert box["x"] >= inner_left - 1
            assert box["x"] + box["width"] <= inner_right + 1

    assert_actions_top_right_centered(staged)
    expect(staged.locator('input[data-f="target"]')).to_be_enabled()
    edit_button = staged.locator("[data-row-edit]")
    delete_button = staged.locator("[data-row-del]")
    assert _action_button_style(edit_button) == {
        "label": "none",
        "bg": "rgba(0, 0, 0, 0)",
        "display": "flex",
    }
    assert _action_button_style(delete_button) == {
        "label": "none",
        "bg": "rgba(0, 0, 0, 0)",
        "display": "flex",
    }
    staged.locator("[data-row-edit]").click()
    expect(staged).to_have_attribute("data-editing", "")
    assert [staged.locator("td").nth(i).get_attribute("data-h") for i in range(4)] == [
        "Name",
        "To",
        "Port",
        "Allow?",
    ]
    assert_actions_top_right_centered(staged)
    staged.locator("[data-row-cancel]").click()
    staged = ezui.page.locator("#wan table[data-rules] tr[data-set]").last
    expect(staged).to_contain_text(name)
    ezui.page.context.add_cookies(
        [{"name": "ezui_lang", "value": "ru", "url": ezui.config.base_url}]
    )
    goto(ezui.page, ezui.config, "/firewall")
    staged = ezui.page.locator("#wan table[data-rules] tr[data-set]", has_text=name)
    expect(staged).to_be_visible()
    expect(staged.locator('input[data-f="target"]')).to_be_enabled()
    first_cell = staged.locator("td").first.bounding_box()
    assert first_cell and first_cell["width"] >= 80
    arm_delete(ezui.page, staged.locator("[data-row-del]"))
    expect(ezui.page.locator("#wan table[data-rules] tr[data-set]", has_text=name)).to_have_count(0)


@pytest.mark.browser
@pytest.mark.smoke
def test_mobile_tri_controls_field_help_and_section_rules(ezui) -> None:
    ezui.page.set_viewport_size(MOBILE)
    goto(ezui.page, ezui.config, "/firewall")
    card = ezui.page.locator("#lan")
    card.locator("input[data-mode]").check()
    row = card.locator(".toggle-head", has_text="Allow the router to connect to this network").first
    _assert_toggle_row(row, "#lan")

    goto(ezui.page, ezui.config, "/parental")
    tri = ezui.page.locator("main .panel .tri").first
    expect(tri).to_be_visible()
    assert tri.locator(".tri-label").evaluate_all(
        "labels => labels.every(el => getComputedStyle(el).display === 'none')"
    )
    add_child = ezui.page.locator("#add-child")
    style_js = """el => ({
      height: el.getBoundingClientRect().height,
      size: getComputedStyle(el).fontSize,
      weight: getComputedStyle(el).fontWeight,
    })"""
    tri_style = tri.locator("button").first.evaluate(style_js)
    button_style = add_child.evaluate(style_js)
    assert abs(tri_style["height"] - button_style["height"]) <= 1
    assert tri_style["size"] == button_style["size"]
    assert tri_style["weight"] == button_style["weight"]
    for name in ("Block", "Schedule", "Allow"):
        expect(tri.get_by_role("button", name=name)).to_be_visible()
    tri_box = _box(tri)
    heading_inner_left, heading_inner_right = _card_inner(ezui.page, "main .panel")
    assert tri_box["x"] >= heading_inner_left - 1
    assert tri_box["x"] + tri_box["width"] <= heading_inner_right + 1

    goto(ezui.page, ezui.config, "/network")
    seen_heading = ezui.page.locator("#lan h2.split-head", has_text="Devices").first
    expect(seen_heading).to_be_attached()
    for viewport in (MOBILE, {"width": 900, "height": 700}):
        ezui.page.set_viewport_size(viewport)
        border = seen_heading.evaluate("h2 => getComputedStyle(h2.parentElement).borderBottomWidth")
        assert border == "2px"
