"""Ad blocking page step definitions."""

from __future__ import annotations

import time

from playwright.sync_api import expect
from pytest_bdd import given, then, when
from tests.browser.support import lab_router
from tests.browser.support.navigation import goto
from tests.browser.support.session import EzuiBrowser
from tests.browser.support.waits import wait_for_post_save
from tests.timeouts import E2E_SERVICE_TIMEOUT_MS


def _wait_adblock_settled(ezui: EzuiBrowser, timeout: int = E2E_SERVICE_TIMEOUT_MS) -> None:
    """Wait until controls are enabled and a fresh status reports idle/non-loading."""
    deadline = time.monotonic() + timeout / 1000
    last: dict[str, object] = {}
    while True:
        last = ezui.page.evaluate(
            """async () => {
              const button = document.querySelector('[data-adblock-restart]');
              const box = document.querySelector('[data-adblock-enabled]');
              const pause = document.querySelector('[data-adblock-pause-btn]');
              const snapshot = {
                button: Boolean(button),
                disabled: Boolean(button?.disabled),
                enabledChecked: Boolean(box?.checked),
                pauseDisabled: Boolean(pause?.disabled),
                http: 0,
                runtime: '',
                restarting: null,
                app: '',
                error: '',
              };
              if (!button || button.disabled) return {settled: false, ...snapshot};
              if (box?.checked && pause?.disabled) return {settled: false, ...snapshot};
              try {
                const response = await fetch('/adblock/status.json', {
                  cache: 'no-store',
                  headers: { Accept: 'application/json' },
                });
                snapshot.http = response.status;
                if (!response.ok) return {settled: false, ...snapshot};
                const view = await response.json();
                snapshot.runtime = view.runtime || '';
                snapshot.restarting = Boolean(view.restarting);
                snapshot.app = view.application?.state || '';
                snapshot.error = view.application?.error || '';
                const settled = !view.restarting
                  && snapshot.app !== 'pending'
                  && snapshot.app !== 'failed'
                  && ['running', 'paused', 'off'].includes(snapshot.runtime);
                return {settled, ...snapshot};
              } catch (error) {
                snapshot.error = String(error);
                return {settled: false, ...snapshot};
              }
            }"""
        )
        if last.get("settled"):
            return
        if last.get("app") == "failed":
            logs = lab_router.ssh_run(
                "logread 2>/dev/null | grep -Ei 'adblock|config apply' | tail -30",
                check=False,
            ).stdout
            raise AssertionError(f"adblock application failed: {last!r}\n{logs}")
        if time.monotonic() >= deadline:
            raise AssertionError(f"adblock did not settle within {timeout}ms: {last!r}")
        ezui.page.wait_for_timeout(500)


@given("adblock is installed")
def adblock_installed(ezui: EzuiBrowser) -> None:
    """Adblock package presence is enforced by the requires_adblock marker."""
    del ezui


@when("I open the adblock page")
def open_adblock_page(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/adblock")
    assert ezui.page.locator("[data-adblock-card]").count() == 1


@then("the adblock card should show on or off with the domain count when on")
def adblock_card_line(ezui: EzuiBrowser) -> None:
    text = ezui.page.locator("[data-adblock-card]").inner_text()
    assert "Block ads" in text
    if ezui.page.locator("[data-adblock-enabled]").is_checked():
        assert "Domains blocked:" in text


def _global_form(ezui: EzuiBrowser):
    return ezui.page.locator("form[action='/adblock/global']")


def _feeds_form(ezui: EzuiBrowser):
    return ezui.page.locator("form[action='/adblock/feeds']")


def _watch_adblock(ezui: EzuiBrowser) -> None:
    def restore():
        if ezui.page.is_closed():
            return
        open_adblock_page(ezui)
        _wait_adblock_settled(ezui)
        button = ezui.page.locator("[data-adblock-pause-btn]")
        if button.get_attribute("data-adblock-paused") == "1":
            button.click()
            _wait_adblock_state(ezui, True)

    ezui.cleanup.append(restore)


@when("I pause ad blocking")
def pause_adblock(ezui: EzuiBrowser) -> None:
    open_adblock_page(ezui)
    _wait_adblock_settled(ezui)
    _watch_adblock(ezui)
    button = ezui.page.locator("[data-adblock-pause-btn]")
    if button.get_attribute("data-adblock-paused") == "1":
        button.click()
        _wait_adblock_state(ezui, True)
    assert button.get_attribute("data-adblock-paused") == "0"
    with ezui.page.expect_response(
        lambda response: (
            response.request.method == "POST"
            and response.url.split("?")[0].endswith("/adblock/pause")
        ),
        timeout=E2E_SERVICE_TIMEOUT_MS,
    ) as pending:
        button.click()
    response = pending.value
    assert response.status < 400, (
        f"adblock pause failed HTTP {response.status}: {response.text()[:500]}"
    )


@then("adblock controls should be disabled")
def adblock_controls_disabled(ezui: EzuiBrowser) -> None:
    for selector in (
        "[data-adblock-enabled]",
        "[data-adblock-pause-btn]",
        "[data-adblock-restart]",
    ):
        expect(ezui.page.locator(selector).first).to_be_disabled()
    expect(ezui.page.locator("button.help").first).to_be_enabled()
    expect(ezui.page.locator("#show-advanced")).to_be_enabled()
    expect(ezui.page.locator("form[action='/adblock/feeds'] [data-set-edit]")).to_be_enabled()


@when("adblock settles paused")
def adblock_settles_paused(ezui: EzuiBrowser) -> None:
    ezui.page.wait_for_function(
        "() => { const b=document.querySelector('[data-adblock-pause-btn]');"
        " const r=document.querySelector('[data-adblock-runtime]');"
        " return b && b.dataset.adblockPaused==='1' && !b.disabled"
        " && r && r.textContent==='paused'; }",
        timeout=E2E_SERVICE_TIMEOUT_MS,
    )
    assert "failed" not in ezui.page.locator("[data-adblock-card]").inner_text().lower()


_ADBLOCK_EDIT_CONTROLS = (
    "form[action='/adblock/global'] [data-set-edit]",
    "form[action='/adblock/feeds'] [data-set-edit]",
    "form[action='/adblock/names/allow'] [data-set-edit]",
    "form[action='/adblock/names/block'] [data-set-edit]",
)


@then("all adblock edit controls should be enabled again")
def adblock_edit_controls_enabled(ezui: EzuiBrowser) -> None:
    for selector in _ADBLOCK_EDIT_CONTROLS:
        expect(ezui.page.locator(selector).first).to_be_enabled()


@then("adblock controls should be enabled again")
def adblock_controls_enabled(ezui: EzuiBrowser) -> None:
    expect(ezui.page.locator("[data-adblock-enabled]").first).to_be_enabled()
    expect(ezui.page.locator("[data-adblock-pause-btn]").first).to_be_enabled()
    expect(ezui.page.locator("[data-adblock-restart]").first).to_be_enabled()


@then("adblock controls should be ready again")
def adblock_controls_ready(ezui: EzuiBrowser) -> None:
    expect(ezui.page.locator("[data-adblock-enabled]").first).to_be_enabled()
    expect(ezui.page.locator("[data-adblock-restart]").first).to_be_enabled()
    if _enabled_box(ezui).is_checked():
        expect(ezui.page.locator("[data-adblock-pause-btn]").first).to_be_enabled()


@when("I resume ad blocking")
def resume_adblock(ezui: EzuiBrowser) -> None:
    button = ezui.page.locator("[data-adblock-pause-btn]")
    assert button.get_attribute("data-adblock-paused") == "1"
    button.click()


@when("adblock settles running")
def adblock_settles_running(ezui: EzuiBrowser) -> None:
    ezui.page.wait_for_function(
        "() => { const b=document.querySelector('[data-adblock-pause-btn]');"
        " const r=document.querySelector('[data-adblock-runtime]');"
        " return b && b.dataset.adblockPaused==='0' && !b.disabled"
        " && r && r.textContent==='running'; }",
        timeout=E2E_SERVICE_TIMEOUT_MS,
    )
    assert "failed" not in ezui.page.locator("[data-adblock-card]").inner_text().lower()


@when("I edit adblock global settings")
def edit_adblock_global(ezui: EzuiBrowser) -> None:
    open_adblock_page(ezui)
    form = _global_form(ezui)
    form.locator("[data-set-edit]").click()
    assert "editing" in (form.get_attribute("class") or "")


@when("I toggle router DNS and Safe Search without saving")
def toggle_global_without_save(ezui: EzuiBrowser) -> None:
    edit_adblock_global(ezui)
    boxes = (_force_dns_box(ezui), _safesearch_box(ezui))
    ezui._adblock_global_original = tuple(box.is_checked() for box in boxes)
    for box in boxes:
        box.click()
    ezui._adblock_global_toggled = tuple(box.is_checked() for box in boxes)
    assert ezui._adblock_global_toggled != ezui._adblock_global_original


@when("I cancel the adblock global settings")
def cancel_adblock_global(ezui: EzuiBrowser) -> None:
    form = _global_form(ezui)
    form.locator("[data-set-cancel]").click()
    assert "editing" not in (form.get_attribute("class") or "")


@then("router DNS and Safe Search should match their saved values")
def global_matches_saved(ezui: EzuiBrowser) -> None:
    want = getattr(ezui, "_adblock_global_original", None)
    assert want is not None
    boxes = (_force_dns_box(ezui), _safesearch_box(ezui))
    assert tuple(box.is_checked() for box in boxes) == want
    _assert_global_uci(ezui)


@then("router DNS should appear before Force Safe Search")
def adblock_global_order(ezui: EzuiBrowser) -> None:
    rows = _global_form(ezui).locator(".toggle .toggle-label")
    texts = rows.all_inner_texts()
    dns_at = next(
        (i for i, t in enumerate(texts) if "Use this router's DNS on all devices" in t), -1
    )
    safe_at = next((i for i, t in enumerate(texts) if "Force Safe Search" in t), -1)
    assert dns_at >= 0 and safe_at > dns_at


@when("I edit adblock block lists")
def edit_adblock_feeds(ezui: EzuiBrowser) -> None:
    open_adblock_page(ezui)
    form = _feeds_form(ezui)
    form.locator("[data-set-edit]").click()
    assert "editing" in (form.get_attribute("class") or "")


@then("individual block lists should be hidden while bundles are visible")
def adblock_catalog_hidden(ezui: EzuiBrowser) -> None:
    form = _feeds_form(ezui)
    assert not form.locator("[data-feed-catalog]").is_visible()
    assert form.locator("[data-bundle]").first.is_visible()


@when("I open the Advanced block list view")
def show_advanced_block_lists(ezui: EzuiBrowser) -> None:
    _show_advanced_feeds(ezui)
    assert _feeds_form(ezui).locator("[data-feed-catalog]").is_visible()


@then("recommended lists should show a gold star when marked")
def adblock_feed_stars(ezui: EzuiBrowser) -> None:
    stars = ezui.page.locator("svg.feed-tag-star")
    assert stars.count() >= 1, "expected at least one recommended feed star"
    assert stars.first.is_visible()


@then("built-in block lists should precede package feed families")
def adblock_feeds_order(ezui: EzuiBrowser) -> None:
    order = ezui.page.evaluate(
        """() => {
          const built = [...document.querySelectorAll('h2')].find((h) =>
            h.textContent.includes('Built-in block lists'),
          );
          const cat = document.querySelector('.feed-cat');
          if (!built) return 'no-built';
          if (!cat) return 'ok';
          const follows = !!(built.compareDocumentPosition(cat) & Node.DOCUMENT_POSITION_FOLLOWING);
          return follows ? 'ok' : 'bad';
        }"""
    )
    assert order != "no-built", "lab adblock has no built-in feed section"
    assert order == "ok"


def _force_dns_box(ezui: EzuiBrowser):
    return _global_form(ezui).locator('input[name="nftforce"]')


def _safesearch_box(ezui: EzuiBrowser):
    return _global_form(ezui).locator('input[name="safesearch"]')


_FEED_UCI_OPTIONS = (
    "adb_feed",
    "adb_hag_feed",
    "adb_hst_feed",
    "adb_ipf_feed",
    "adb_stb_feed",
    "adb_utc_feed",
)


def _global_uci() -> dict:
    return lab_router.uci_section("adblock", "global") or {}


def _feed_uci_state() -> dict[str, tuple[str, ...]]:
    global_ = _global_uci()
    return {option: tuple(_as_list(global_.get(option))) for option in _FEED_UCI_OPTIONS}


def _assert_global_uci(ezui: EzuiBrowser) -> None:
    box = _global_uci()
    assert box.get("adb_nftforce") == ("1" if _force_dns_box(ezui).is_checked() else "0")
    assert box.get("adb_safesearch") == ("1" if _safesearch_box(ezui).is_checked() else "0")


@when("I toggle router DNS and save")
def toggle_force_dns_and_save(ezui: EzuiBrowser) -> None:
    edit_adblock_global(ezui)
    boxes = (_force_dns_box(ezui), _safesearch_box(ezui))
    ezui._adblock_global_original = tuple(box.is_checked() for box in boxes)
    ezui.cleanup.append(lambda: restore_force_dns(ezui))
    for box in boxes:
        box.click()
    ezui._adblock_global_toggled = tuple(box.is_checked() for box in boxes)
    assert ezui._adblock_global_toggled != ezui._adblock_global_original
    wait_for_post_save(ezui.page, _global_form(ezui).locator("[data-set-save]"))


@then("router DNS and Safe Search should match the toggled values after reload")
def force_dns_matches_toggled(ezui: EzuiBrowser) -> None:
    open_adblock_page(ezui)
    want = getattr(ezui, "_adblock_global_toggled", None)
    assert want is not None
    assert (_force_dns_box(ezui).is_checked(), _safesearch_box(ezui).is_checked()) == want
    _assert_global_uci(ezui)


@when("I leave the adblock page and return")
def leave_and_return_adblock(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/settings")
    goto(ezui.page, ezui.config, "/adblock")
    assert ezui.page.locator("[data-adblock-card]").count() == 1


@then("the adblock page should show the saved global values consistently")
def adblock_after_return(ezui: EzuiBrowser) -> None:
    want = getattr(ezui, "_adblock_global_toggled", None)
    assert want is not None
    assert (_force_dns_box(ezui).is_checked(), _safesearch_box(ezui).is_checked()) == want
    _assert_global_uci(ezui)
    ezui.page.wait_for_function(
        """() => {
          const button = document.querySelector('[data-adblock-restart]');
          const runtime = document.querySelector('[data-adblock-runtime]');
          return button && runtime
            && ['running', 'paused', 'off', 'loading'].includes(runtime.textContent);
        }""",
        timeout=E2E_SERVICE_TIMEOUT_MS,
    )
    button = ezui.page.locator("[data-adblock-restart]").first
    pending = button.is_disabled()
    if pending:
        expect(button).to_be_disabled()
        for selector in _ADBLOCK_EDIT_CONTROLS:
            expect(ezui.page.locator(selector).first).to_be_enabled()
    else:
        expect(button).to_be_enabled()
        for selector in _ADBLOCK_EDIT_CONTROLS:
            expect(ezui.page.locator(selector).first).to_be_enabled()


@when("I restore router DNS and Safe Search to their original values")
def restore_force_dns(ezui: EzuiBrowser) -> None:
    open_adblock_page(ezui)
    _wait_adblock_settled(ezui)
    boxes = (_force_dns_box(ezui), _safesearch_box(ezui))
    original = getattr(ezui, "_adblock_global_original", (False, False))
    if tuple(box.is_checked() for box in boxes) == original:
        return
    edit_adblock_global(ezui)
    for box, want in zip(boxes, original, strict=True):
        if box.is_checked() != want:
            box.click()
    assert tuple(box.is_checked() for box in boxes) == original
    wait_for_post_save(ezui.page, _global_form(ezui).locator("[data-set-save]"))
    _wait_adblock_settled(ezui)


@then("router DNS and Safe Search should match the original values after reload")
def force_dns_matches_original(ezui: EzuiBrowser) -> None:
    open_adblock_page(ezui)
    original = getattr(ezui, "_adblock_global_original", None)
    assert original is not None
    assert (_force_dns_box(ezui).is_checked(), _safesearch_box(ezui).is_checked()) == original
    _assert_global_uci(ezui)


_ALLOW_DOMAIN = "ezui-test-allow.example"
_BLOCK_DOMAIN = "ezui-test-block.example"
_DRAFT_DOMAIN = "ezui-draft-cancel.example"


def _enabled_box(ezui: EzuiBrowser):
    return ezui.page.locator("[data-adblock-enabled]").first


def _wait_adblock_state(ezui: EzuiBrowser, on: bool) -> None:
    state = "running" if on else "off"
    ezui.page.wait_for_function(
        """(values) => {
          const box = document.querySelector('[data-adblock-enabled]');
          const runtime = document.querySelector('[data-adblock-runtime]');
          return box && !box.disabled && box.checked === values.on
            && runtime && runtime.textContent === values.state;
        }""",
        arg={"on": on, "state": state},
        timeout=E2E_SERVICE_TIMEOUT_MS,
    )


def _toggle_enabled(ezui: EzuiBrowser, on: bool) -> None:
    box = _enabled_box(ezui)
    if box.is_checked() != on:
        box.click()
    assert box.is_checked() == on


def _restore_adblock_enabled(ezui: EzuiBrowser) -> None:
    if ezui.page.is_closed():
        return
    original = getattr(ezui, "_adblock_original", None)
    if original is None:
        return
    open_adblock_page(ezui)
    _wait_adblock_settled(ezui)
    box = _enabled_box(ezui)
    if box.is_checked() != original:
        box.click()
        _wait_adblock_state(ezui, original)


def _remember_adblock_original(ezui: EzuiBrowser) -> None:
    if getattr(ezui, "_adblock_original", None) is not None:
        return
    ezui._adblock_original = _enabled_box(ezui).is_checked()
    ezui.cleanup.append(lambda: _restore_adblock_enabled(ezui))


@when("I toggle ad blocking off")
def toggle_adblock_off(ezui: EzuiBrowser) -> None:
    open_adblock_page(ezui)
    _wait_adblock_settled(ezui)
    _remember_adblock_original(ezui)
    box = _enabled_box(ezui)
    if not box.is_checked():
        box.click()
        _wait_adblock_state(ezui, True)
        box = _enabled_box(ezui)
    box.click()
    assert not box.is_checked()


@when("adblock settles off")
def adblock_settles_off(ezui: EzuiBrowser) -> None:
    _wait_adblock_state(ezui, False)
    assert "failed" not in ezui.page.locator("[data-adblock-card]").inner_text().lower()


@when("I reload the adblock page")
def reload_adblock_page(ezui: EzuiBrowser) -> None:
    open_adblock_page(ezui)


@then("ad blocking should be off")
def adblock_is_off(ezui: EzuiBrowser) -> None:
    assert not _enabled_box(ezui).is_checked()
    assert _global_uci().get("adb_enabled") == "0"


@when("I toggle ad blocking on")
def toggle_adblock_on(ezui: EzuiBrowser) -> None:
    open_adblock_page(ezui)
    _wait_adblock_settled(ezui)
    _remember_adblock_original(ezui)
    _toggle_enabled(ezui, True)


@then("ad blocking should be on")
def adblock_is_on(ezui: EzuiBrowser) -> None:
    assert _enabled_box(ezui).is_checked()
    assert _global_uci().get("adb_enabled") == "1"


@when("I restart ad blocking")
def restart_adblock(ezui: EzuiBrowser) -> None:
    _wait_adblock_settled(ezui)
    ezui.page.locator("[data-adblock-restart]").first.click()


@then("a toast should confirm ad blocking restarted")
def adblock_restart_toast(ezui: EzuiBrowser) -> None:
    expect(ezui.page.locator(".toast")).to_have_text("Ad blocking is restarting")


def _names_form(ezui: EzuiBrowser, kind: str):
    return ezui.page.locator(f"form[action='/adblock/names/{kind}']")


def _remove_name(ezui: EzuiBrowser, kind: str, name: str) -> None:
    if ezui.page.is_closed():
        return
    open_adblock_page(ezui)
    _wait_adblock_settled(ezui)
    form = _names_form(ezui, kind)
    row = form.locator("tr[data-set]", has_text=name)
    if row.count() == 0:
        return
    form.locator("[data-set-edit]").click()
    row.locator("[data-row-del]").click()
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))
    assert not lab_router.file_has_line(f"/etc/adblock/adblock.{kind}list", name)
    _wait_adblock_settled(ezui)


def _add_name(ezui: EzuiBrowser, kind: str, name: str) -> None:
    open_adblock_page(ezui)
    _wait_adblock_settled(ezui)
    form = _names_form(ezui, kind)
    form.locator("[data-set-edit]").click()
    form.locator("tr[data-draft] input").first.fill(name)
    form.locator("[data-row-add]").click()
    assert form.locator("tr[data-set]", has_text=name).count() == 1
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))
    assert lab_router.file_has_line(f"/etc/adblock/adblock.{kind}list", name)
    ezui.cleanup.append(lambda: _remove_name(ezui, kind, name))
    _wait_adblock_settled(ezui)


@when("I add a disposable allowed domain without saving")
def add_allowed_domain_without_save(ezui: EzuiBrowser) -> None:
    open_adblock_page(ezui)
    _wait_adblock_settled(ezui)
    form = _names_form(ezui, "allow")
    form.locator("[data-set-edit]").click()
    form.locator("tr[data-draft] input").first.fill(_DRAFT_DOMAIN)
    form.locator("[data-row-add]").click()
    assert form.locator("tr[data-set]", has_text=_DRAFT_DOMAIN).count() == 1


@when("I cancel the adblock allowed list")
def cancel_allowed_list(ezui: EzuiBrowser) -> None:
    form = _names_form(ezui, "allow")
    form.locator("[data-set-cancel]").click()
    assert "editing" not in (form.get_attribute("class") or "")


@then("the disposable allowed domain should not be listed")
def draft_allowed_domain_gone(ezui: EzuiBrowser) -> None:
    form = _names_form(ezui, "allow")
    assert form.locator("tr[data-set]", has_text=_DRAFT_DOMAIN).count() == 0
    assert form.locator("tr[data-draft] input").first.input_value() == ""


@when("I add an allowed domain")
def add_allowed_domain(ezui: EzuiBrowser) -> None:
    _add_name(ezui, "allow", _ALLOW_DOMAIN)


@when("I add a blocked domain")
def add_blocked_domain(ezui: EzuiBrowser) -> None:
    _add_name(ezui, "block", _BLOCK_DOMAIN)


@then("both domains should be visible after reload")
def names_visible(ezui: EzuiBrowser) -> None:
    open_adblock_page(ezui)
    assert _names_form(ezui, "allow").locator("tr[data-set]", has_text=_ALLOW_DOMAIN).count() == 1
    assert _names_form(ezui, "block").locator("tr[data-set]", has_text=_BLOCK_DOMAIN).count() == 1


@when("I remove both domains")
def remove_both_domains(ezui: EzuiBrowser) -> None:
    _remove_name(ezui, "allow", _ALLOW_DOMAIN)
    _remove_name(ezui, "block", _BLOCK_DOMAIN)


@then("both domains should be gone after reload")
def names_gone(ezui: EzuiBrowser) -> None:
    open_adblock_page(ezui)
    assert _names_form(ezui, "allow").locator("tr[data-set]", has_text=_ALLOW_DOMAIN).count() == 0
    assert _names_form(ezui, "block").locator("tr[data-set]", has_text=_BLOCK_DOMAIN).count() == 0


def _as_list(value) -> list[str]:
    if value is None:
        return []
    return value if isinstance(value, list) else [str(value)]


def _show_advanced_feeds(ezui: EzuiBrowser) -> None:
    show_advanced = ezui.page.locator("#show-advanced")
    if not show_advanced.is_checked():
        show_advanced.check()


def _feed_box(ezui: EzuiBrowser, feed: str):
    return _feeds_form(ezui).locator(f".feed-built-in input[data-list][value='{feed}']")


def _bundle_box(ezui: EzuiBrowser):
    return _feeds_form(ezui).locator(f"[data-bundle='{ezui._bundle_tag}']")


def _selected_feed(ezui: EzuiBrowser) -> tuple[str, set[str]]:
    form = _feeds_form(ezui)
    _show_advanced_feeds(ezui)
    feeds = form.locator(".feed-built-in .feed-cell input[data-list]")
    assert feeds.count() > 0, "installed adblock catalog has no built-in feed"
    chosen = feeds.first
    tags = chosen.evaluate("el => el.closest('.feed-cell')?.dataset.tags || ''") or ""
    return chosen.get_attribute("value") or "", set(tags.split())


def _set_feed(ezui: EzuiBrowser, feed: str, on: bool) -> None:
    form = _feeds_form(ezui)
    _show_advanced_feeds(ezui)
    box = _feed_box(ezui, feed)
    assert box.count() == 1
    if box.is_checked() == on:
        return
    box.click()
    assert box.is_checked() == on
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))
    _wait_adblock_settled(ezui)


def _restore_feeds(ezui: EzuiBrowser) -> None:
    if ezui.page.is_closed():
        return
    original = getattr(ezui, "_feed_active_original", None)
    uci_original = getattr(ezui, "_feed_uci_original", None)
    if original is None or uci_original is None:
        return
    if _feed_uci_state() == uci_original:
        return
    open_adblock_page(ezui)
    _wait_adblock_settled(ezui)
    edit_adblock_feeds(ezui)
    form = _feeds_form(ezui)
    form.locator("input[data-list]").evaluate_all(
        """(boxes, active) => boxes.forEach((box) => {
          box.checked = active.includes(box.value);
          box.dispatchEvent(new Event("change", { bubbles: true }));
        })""",
        list(original),
    )
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))
    _wait_adblock_settled(ezui)


@when("I toggle a built-in block list and save")
def toggle_builtin_feed(ezui: EzuiBrowser) -> None:
    open_adblock_page(ezui)
    _wait_adblock_settled(ezui)
    edit_adblock_feeds(ezui)
    feed, tags = _selected_feed(ezui)
    form = _feeds_form(ezui)
    box = _feed_box(ezui, feed)
    ezui._feed_choice = feed
    ezui._feed_original = box.is_checked()
    ezui._feed_toggled = not ezui._feed_original
    ezui._feed_active_original = form.locator("input[data-list]:checked").evaluate_all(
        "els => els.map((el) => el.value)"
    )
    ezui._feed_uci_original = _feed_uci_state()
    keys = form.locator("[data-bundle]").evaluate_all("els => els.map((el) => el.dataset.bundle)")
    candidates = [key for key in keys if key not in tags]
    assert candidates, "installed feeds share every bundle tag; cannot isolate hidden selection"
    ezui._bundle_tag = candidates[0]
    ezui.cleanup.append(lambda: _restore_feeds(ezui))
    _set_feed(ezui, feed, ezui._feed_toggled)


@when("I close Advanced and change a block-list bundle")
def close_all_and_change_bundle(ezui: EzuiBrowser) -> None:
    open_adblock_page(ezui)
    _wait_adblock_settled(ezui)
    show_advanced = ezui.page.locator("#show-advanced")
    if show_advanced.is_checked():
        show_advanced.uncheck()
    edit_adblock_feeds(ezui)
    form = _feeds_form(ezui)
    assert not show_advanced.is_checked()
    assert not form.locator("[data-feed-catalog]").is_visible()
    assert not _feed_box(ezui, ezui._feed_choice).is_visible()
    bundle = _bundle_box(ezui)
    ezui._bundle_original = bundle.is_checked()
    bundle.click()
    assert bundle.is_checked() != ezui._bundle_original


@then("cancelling the block-list bundle edit should restore it")
def cancel_bundle_edit(ezui: EzuiBrowser) -> None:
    form = _feeds_form(ezui)
    assert _bundle_box(ezui).is_checked() != ezui._bundle_original
    form.locator("[data-set-cancel]").click()
    assert _bundle_box(ezui).is_checked() == ezui._bundle_original
    assert _feed_box(ezui, ezui._feed_choice).is_checked() == ezui._feed_toggled
    assert not ezui.page.locator("#show-advanced").is_checked()
    assert not form.locator("[data-feed-catalog]").is_visible()
    _show_advanced_feeds(ezui)
    assert form.locator("[data-feed-catalog]").is_visible()
    assert _feed_box(ezui, ezui._feed_choice).is_visible()


@when("I change the block-list bundle again and save")
def change_bundle_and_save(ezui: EzuiBrowser) -> None:
    edit_adblock_feeds(ezui)
    show_advanced = ezui.page.locator("#show-advanced")
    if show_advanced.is_checked():
        show_advanced.uncheck()
    form = _feeds_form(ezui)
    bundle = _bundle_box(ezui)
    assert bundle.is_checked() == ezui._bundle_original
    bundle.click()
    ezui._bundle_saved = bundle.is_checked()
    assert ezui._bundle_saved != ezui._bundle_original
    assert not ezui.page.locator("#show-advanced").is_checked()
    wait_for_post_save(ezui.page, form.locator("[data-set-save]"))
    _wait_adblock_settled(ezui)


@then("the hidden block list choice should survive reload")
def hidden_feed_survives(ezui: EzuiBrowser) -> None:
    feed = getattr(ezui, "_feed_choice", None)
    assert feed
    active = _as_list(_global_uci().get("adb_feed"))
    assert (feed in active) == ezui._feed_toggled
    open_adblock_page(ezui)
    _wait_adblock_settled(ezui)
    edit_adblock_feeds(ezui)
    form = _feeds_form(ezui)
    assert not ezui.page.locator("#show-advanced").is_checked()
    assert not form.locator("[data-feed-catalog]").is_visible()
    assert _bundle_box(ezui).is_checked() == ezui._bundle_saved
    box = _feed_box(ezui, feed)
    assert box.is_checked() == ezui._feed_toggled
    _show_advanced_feeds(ezui)
    assert box.is_checked() == ezui._feed_toggled
    assert box.is_visible()


@then("the block list choice should match UCI")
def feed_choice_matches_uci(ezui: EzuiBrowser) -> None:
    feed = getattr(ezui, "_feed_choice", None)
    assert feed
    active = _as_list(_global_uci().get("adb_feed"))
    if getattr(ezui, "_feed_toggled", False):
        assert feed in active
    else:
        assert feed not in active
    open_adblock_page(ezui)
    edit_adblock_feeds(ezui)
    _show_advanced_feeds(ezui)
    box = _feed_box(ezui, feed)
    assert box.is_checked() == getattr(ezui, "_feed_toggled", False)


@when("I restore the block list choice")
def restore_builtin_feed(ezui: EzuiBrowser) -> None:
    _restore_feeds(ezui)


@then("the block list choice should match the original UCI state")
def feed_choice_matches_original(ezui: EzuiBrowser) -> None:
    feed = getattr(ezui, "_feed_choice", None)
    assert feed
    active = _as_list(_global_uci().get("adb_feed"))
    assert (feed in active) == getattr(ezui, "_feed_original", False)
    assert _feed_uci_state() == getattr(ezui, "_feed_uci_original", {})
