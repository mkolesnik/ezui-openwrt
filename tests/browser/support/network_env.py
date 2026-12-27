"""Browser-side disposable custom-network setup shared by browser steps."""

from __future__ import annotations

from playwright.sync_api import Locator, Page
from tests.browser.support.waits import arm_delete, wait_for_action, wait_for_post_save
from tests.lab_env import CustomNetwork
from tests.timeouts import E2E_NETWORK_TIMEOUT_MS


def add_network(page: Page) -> None:
    button = page.locator("#show-add")
    button.scroll_into_view_if_needed()
    button.click()


def blank_form(page: Page) -> Locator:
    return page.locator('form.card[data-draft-card="network"]').first


def wait_fold(page: Page, selector: str) -> None:
    page.wait_for_function(
        """selector => {
          const card = document.querySelector(selector);
          const fold = card?.parentElement;
          return !!card &&
            (!fold?.classList.contains("fold") || fold.style.maxHeight === "none");
        }""",
        arg=selector,
    )


def open_advanced(form: Locator) -> None:
    toggle = form.locator("input[data-mode]").first
    if not toggle.is_checked():
        toggle.check()
    assert form.locator("[data-k='advanced']").first.is_visible()


def ipv6_is_last(root: Locator) -> bool:
    return root.evaluate(
        """root => {
          const card = root.querySelector('[data-dhcp-fields]');
          const box = card?.querySelector('input[name="ipv6"]');
          const heading = [...root.querySelectorAll('h2')].find(
            (item) => item.textContent.includes('Automatic IP addresses'),
          );
          const range = card?.querySelector('[data-k="range"]');
          if (!box || !heading || !range) return false;
          return !!(
            heading.compareDocumentPosition(box) & Node.DOCUMENT_POSITION_FOLLOWING
          ) && !!(range.compareDocumentPosition(box) & Node.DOCUMENT_POSITION_FOLLOWING);
        }"""
    )


def address_fields(form: Locator, spec: CustomNetwork) -> None:
    values = spec.address_fields()
    for key, value in values.items():
        form.locator(f"select[data-k={key}]").select_option(value)


def fill_network(form: Locator, spec: CustomNetwork, *, tag_ports: bool = False) -> None:
    form.locator("[data-net-name-input]").fill(spec.name)
    open_advanced(form)
    vlan = form.locator("[data-vlan]")
    if spec.vlan_id is None:
        if vlan.is_checked():
            vlan.click()
        assert not vlan.is_checked()
    else:
        if not vlan.is_checked():
            vlan.click()
        wait_fold(form.page, 'form.card[data-draft-card="network"] [data-vlan-on]')
        field = form.locator("[data-vlan-id]")
        field.wait_for(state="visible")
        field.fill(str(spec.vlan_id))
        if tag_ports:
            assert spec.tagged_port
            form.locator(f"[data-vlan-tagged] .checks input[value='{spec.tagged_port}']").check()
    address_fields(form, spec)
    internet = form.locator('input[name="internet"]')
    if internet.is_checked():
        internet.uncheck()


def save_form(page: Page, form: Locator) -> None:
    wait_for_post_save(page, form.locator("[data-draft-save]"))


def create_network(page: Page, spec: CustomNetwork, *, tag_ports: bool = False) -> None:
    add_network(page)
    form = blank_form(page)
    fill_network(form, spec, tag_ports=tag_ports)
    save_form(page, form)
    page.locator(f"form.card#{spec.name}").wait_for(state="visible", timeout=E2E_NETWORK_TIMEOUT_MS)


def ensure_network(page: Page, spec: CustomNetwork) -> None:
    if page.locator(f"form.card#{spec.name}").count():
        return
    create_network(page, spec)


def delete_network(page: Page, name: str) -> None:
    card = page.locator(f"form.card#{name}")
    if card.count() == 0:
        return
    button = card.locator("button[data-confirm-del]")
    button.click()
    button.click()
    card.wait_for(state="detached", timeout=E2E_NETWORK_TIMEOUT_MS)


def edit_field(card: Locator, kind: str) -> Locator:
    field = card.locator(f'[data-edit-field="{kind}"]')
    assert field.count() == 1, f"network field {kind} missing"
    if "editing" not in (field.get_attribute("class") or ""):
        field.locator("[data-field-edit]").click()
    assert "editing" in (field.get_attribute("class") or ""), (
        f"network field {kind} did not enter edit"
    )
    return field


def save_field(page: Page, field: Locator) -> None:
    wait_for_action(page, field.locator("[data-field-save]").click)


def cancel_field(field: Locator) -> None:
    field.locator("[data-field-cancel]").click()
    assert "editing" not in (field.get_attribute("class") or "")


def rename_network(page: Page, old: str, new: str) -> None:
    card = page.locator(f"form.card#{old}")
    field = edit_field(card, "name")
    field.locator("[data-net-name-input]").fill(new)
    save_field(page, field)
    page.locator(f"form.card#{new}").wait_for(state="visible", timeout=E2E_NETWORK_TIMEOUT_MS)


def set_address(page: Page, name: str, spec: CustomNetwork) -> None:
    card = page.locator(f"form.card#{name}")
    field = edit_field(card, "network")
    values = spec.address_fields()
    for key, value in values.items():
        field.locator(f"select[data-k={key}]").select_option(value)
    save_field(page, field)
    page.locator(f"form.card#{name}").wait_for(state="visible", timeout=E2E_NETWORK_TIMEOUT_MS)


def add_fixed_host(page: Page, name: str, hostname: str, mac: str) -> str:
    card = page.locator(f"form.card#{name}")
    table = card.locator("table[data-fixed]")
    used = {
        table.locator("tr[data-set]").nth(index).get_attribute("data-ip") or ""
        for index in range(table.locator("tr[data-set]").count())
    }
    options = table.locator("tr[data-draft] select[data-f=ip] option")
    ip = ""
    for index in range(options.count()):
        value = options.nth(index).get_attribute("value") or ""
        if value and value not in used:
            ip = value
            break
    assert ip, "no free fixed-address choice"
    draft = table.locator("tr[data-draft]")
    if draft.is_hidden():
        card.locator("[data-fixed-add-open]").click()
    draft.locator("[data-f=name]").fill(hostname)
    draft.locator("[data-f=mac]").fill(mac)
    draft.locator("[data-f=ip]").select_option(ip)
    wait_for_action(page, draft.locator(".icon-ok").click, "/network/hosts")
    table.locator("tr[data-set]", has_text=hostname).wait_for(
        state="visible", timeout=E2E_NETWORK_TIMEOUT_MS
    )
    return ip


def edit_fixed_host(page: Page, name: str, hostname: str, new_hostname: str) -> None:
    card = page.locator(f"form.card#{name}")
    table = card.locator("table[data-fixed]")
    row = table.locator(f"tr[data-set][data-name='{hostname}']")
    assert row.count() == 1, f"fixed address {hostname} not found on {name}"
    row.locator("[data-row-edit]").click()
    row.locator("[data-f=name]").fill(new_hostname)
    wait_for_action(page, row.locator("[data-row-save]").click, "/network/hosts")
    table.locator("tr[data-set]", has_text=new_hostname).wait_for(
        state="visible", timeout=E2E_NETWORK_TIMEOUT_MS
    )


def remove_fixed_host(page: Page, name: str, hostname: str) -> None:
    card = page.locator(f"form.card#{name}")
    rows = card.locator("table[data-fixed] tr[data-set]", has_text=hostname)
    assert rows.count() == 1, f"fixed address {hostname} not found on {name}"
    row = rows.first
    arm_delete(page, row.locator("[data-row-del]"), "/network/hosts/unpin")
    rows.wait_for(state="detached", timeout=E2E_NETWORK_TIMEOUT_MS)


def toggle_dhcp(page: Page, name: str, on: bool) -> None:
    card = page.locator(f"form.card#{name}")
    open_advanced(card)
    field = edit_field(card, "dhcp")
    box = field.locator("[data-dhcp-toggle]")
    box.wait_for(state="visible")
    if box.is_checked() != on:
        box.click()
    save_field(page, field)


def dhcp_enabled(page: Page, name: str) -> bool:
    card = page.locator(f"form.card#{name}")
    open_advanced(card)
    box = card.locator("[data-dhcp-toggle]")
    box.wait_for(state="attached")
    return box.is_checked()
