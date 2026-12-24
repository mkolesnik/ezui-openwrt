"""Mobile layout: toggle/help rows, seen device rows, and SSH timer groups."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Locator, Page, expect
from tests.browser.support.navigation import goto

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
    form.locator("[data-set-edit]").click()
    expect(form.locator("[data-set-save]")).to_be_visible()

    field_label = form.locator("label:has(#hostname) > span:first-child").first
    field_style = field_label.evaluate(
        "el => ({size: getComputedStyle(el).fontSize, color: getComputedStyle(el).color})"
    )
    assert field_style == {"size": "16px", "color": "rgb(28, 36, 48)"}

    cast_row = ezui.page.locator("#general-form .toggle-head:has(#cast-discovery)")
    _assert_toggle_row(cast_row, "#general-form")
    assert abs(_box(cast_row.locator(".toggle-label"))["x"] - _box(field_label)["x"]) <= 1

    checkbox = form.locator("#cast-discovery")
    before = checkbox.is_checked()
    cast_row.locator(".toggle-label").click()
    assert checkbox.is_checked() is not before
    cast_row.locator(".toggle-label").click()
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


@pytest.mark.browser
@pytest.mark.smoke
def test_mobile_seen_rows_stack_without_marquee(ezui) -> None:
    ezui.page.set_viewport_size(MOBILE)
    goto(ezui.page, ezui.config, "/network")
    for selector in (
        "#wan [data-net-ports]",
        "#lan [data-net-ports]",
        "#lan [data-picker] .field",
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
    row = ezui.page.locator("#lan table[data-seen] tr[data-ago]").first
    expect(row).to_be_visible()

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
    assert data["cols"] == 1
    assert len(data["cells"]) == 3
    for index, cell in enumerate(data["cells"]):
        assert abs(cell["x"] - data["cells"][0]["x"]) <= 1
        assert abs(cell["width"] - data["cells"][0]["width"]) <= 1
        if index:
            assert cell["y"] > data["cells"][index - 1]["y"]
    assert data["marquee"] and all(
        item["animation"] == "none" and item["whiteSpace"] == "normal" for item in data["marquee"]
    )
    assert data["row"]["x"] + data["row"]["width"] <= 300

    ezui.page.locator("#lan [data-net-edit]").click()
    expect(ezui.page.locator("#lan")).to_have_class(re.compile(r"\bediting\b"))
    assert not ezui.page.locator("#lan [data-net-ports] input").first.is_disabled()
    data = geometry()
    assert data["cols"] == 1
    assert len(data["cells"]) == 4
    for index, cell in enumerate(data["cells"][:3]):
        assert abs(cell["x"] - data["cells"][0]["x"]) <= 1
        assert abs(cell["width"] - data["cells"][0]["width"]) <= 1
        if index:
            assert cell["y"] > data["cells"][index - 1]["y"]
    action_cell = data["cells"][3]
    assert action_cell["y"] >= data["cells"][2]["y"] + data["cells"][2]["height"] - 1
    assert action_cell["x"] + action_cell["width"] <= data["row"]["x"] + data["row"]["width"] + 1
    _, inner_right = _card_inner(ezui.page, "#lan")
    action_button = _box(row.locator(".act button"))
    assert abs(action_button["x"] + action_button["width"] - inner_right) <= 1.5
    assert action_button["y"] >= data["cells"][2]["y"] + data["cells"][2]["height"] - 1
    assert data["marquee"] and all(
        item["animation"] == "none" and item["whiteSpace"] == "normal" for item in data["marquee"]
    )
    ezui.page.locator("#lan [data-net-cancel]").click()

    ezui.page.locator("#show-add").click()
    new_form = ezui.page.locator("form.card[data-net-new]")
    expect(new_form).to_be_visible()
    new_draft = new_form.locator("table[data-fixed] tr[data-draft] td")
    assert [new_draft.nth(i).get_attribute("data-h") for i in range(4)] == [
        "Name",
        "MAC",
        "IP address",
        None,
    ]
    new_form.locator("[data-net-cancel]").click()


@pytest.mark.browser
@pytest.mark.smoke
def test_mobile_ssh_timer_labels_stack_above_option_groups(ezui) -> None:
    ezui.page.set_viewport_size(MOBILE)
    goto(ezui.page, ezui.config, "/settings")
    form = ezui.page.locator("#general-form")
    form.locator("[data-set-edit]").click()
    expect(form).to_have_class(re.compile(r"\bediting\b"))
    expect(form.locator("[data-ssh-dependent]")).to_be_visible()
    row = form.locator("[data-ssh-keys] > li[data-set]").first
    expect(row).to_be_visible()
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
    for button, label in ((start_btn, "Start timer"), (cancel_btn, "Cancel")):
        style = _action_button_style(button)
        assert style["label"] == f'"{label}"'
        assert style["bg"] == "rgb(231, 238, 245)"
        assert style["display"] == "flex"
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
    add_key.click()
    add_form = form.locator("[data-ssh-add-form]")
    expect(add_form).to_be_visible()
    expect(add_form).to_have_css("border-top-style", "solid")
    _, add_right = _card_inner(ezui.page, "[data-ssh-add-form]")
    save_btn = add_form.locator("[data-ssh-add-save]")
    cancel_add = add_form.locator("[data-ssh-add-cancel]")
    for button, label in ((save_btn, "Add"), (cancel_add, "Cancel")):
        style = _action_button_style(button)
        assert style["label"] == f'"{label}"'
        assert style["bg"] == "rgb(231, 238, 245)"
        assert style["display"] == "flex"
    assert abs(_box(save_btn)["height"] - _box(cancel_add)["height"]) <= 1
    cancel_add_box = _box(cancel_add)
    assert abs(cancel_add_box["x"] + cancel_add_box["width"] - add_right) <= 1.5
    cancel_add.click()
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
    assert abs(who_box["x"] + who_box["width"] - inner_right) <= 1.5
    chip_box = _box(tagged.locator(".who .kind-tag"))
    assert abs(chip_box["x"] + chip_box["width"] - inner_right) <= 1.5
    assert (
        abs((chip_box["y"] + chip_box["height"] / 2) - (who_box["y"] + who_box["height"] / 2))
        <= 1.5
    )

    pin_row = ezui.page.locator("#clients tr[data-ago]:has([data-pin])").first
    expect(pin_row).to_be_visible()
    pin_box = _box(pin_row.locator("[data-pin]"))
    ip_box = _box(pin_row.locator("td:nth-child(2)"))
    assert abs(pin_box["x"] + pin_box["width"] - inner_right) <= 1.5
    assert pin_box["y"] >= ip_box["y"] - 1
    assert pin_box["y"] + pin_box["height"] <= ip_box["y"] + ip_box["height"] + 1


@pytest.mark.browser
@pytest.mark.smoke
def test_mobile_firewall_staged_and_edited_rule_labels_actions(ezui) -> None:
    ezui.page.set_viewport_size(MOBILE)
    goto(ezui.page, ezui.config, "/firewall")
    card = ezui.page.locator("#wan")
    card.locator("[data-net-edit]").click()
    draft = card.locator("table[data-rules] tr[data-draft]")
    expect(draft).to_be_visible()

    draft.locator('input[data-f="name"]').fill("Mobile staged rule")
    draft.locator("input[data-port]").fill("8080")
    assert draft.locator('input[data-f="target"]').count() == 1
    assert draft.locator('input[data-f="target"]').is_visible()
    draft.locator("[data-rule-submit]").click()
    staged = card.locator("table[data-rules] tr[data-set]").last
    expect(staged).to_be_visible()
    assert [staged.locator("td").nth(i).get_attribute("data-h") for i in range(4)] == [
        "Name",
        "To",
        "Port",
        "Allow?",
    ]
    inner_left, inner_right = _card_inner(ezui.page, "#wan")
    for index in range(4):
        assert _cell_label_style(staged.locator("td").nth(index)) == {
            "size": "16px",
            "color": "rgb(28, 36, 48)",
            "weight": "400",
        }

    def assert_actions_last_row_right(row: Locator) -> None:
        cells = row.locator("td[data-h]")
        previous_bottom = max(
            _box(cells.nth(i))["y"] + _box(cells.nth(i))["height"] for i in range(4)
        )
        action_cell = _box(row.locator("td:last-child"))
        buttons = row.locator("td:last-child button")
        last_button = _box(buttons.last)
        assert action_cell["y"] >= previous_bottom - 1
        assert abs(last_button["x"] + last_button["width"] - inner_right) <= 1.5
        for index in range(buttons.count()):
            box = _box(buttons.nth(index))
            assert box["x"] >= inner_left - 1
            assert box["x"] + box["width"] <= inner_right + 1

    assert_actions_last_row_right(staged)
    edit_button = staged.locator("[data-row-edit]")
    delete_button = staged.locator("[data-row-del]")
    assert _action_button_style(edit_button) == {
        "label": '"Edit"',
        "bg": "rgb(231, 238, 245)",
        "display": "flex",
    }
    assert _action_button_style(delete_button)["label"] == '"Delete"'
    staged.locator("[data-row-edit]").click()
    expect(staged).to_have_attribute("data-editing", "")
    assert [staged.locator("td").nth(i).get_attribute("data-h") for i in range(4)] == [
        "Name",
        "To",
        "Port",
        "Allow?",
    ]
    assert_actions_last_row_right(staged)
    ezui.page.reload(wait_until="load")


@pytest.mark.browser
@pytest.mark.smoke
def test_mobile_tri_controls_field_help_and_section_rules(ezui) -> None:
    ezui.page.set_viewport_size(MOBILE)
    goto(ezui.page, ezui.config, "/firewall")
    card = ezui.page.locator("#lan")
    card.locator("[data-net-edit]").click()
    card.locator("input[data-mode]").check()
    row = card.locator(".toggle-head", has_text="Allow the router to connect to this network").first
    _assert_toggle_row(row, "#lan")
    card.locator("[data-net-cancel]").click()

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
