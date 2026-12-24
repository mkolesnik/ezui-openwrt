"""Step definitions for global chrome scenarios."""

from __future__ import annotations

from urllib.parse import urlparse

from pytest_bdd import given, parsers, then, when
from tests.browser.support.navigation import goto
from tests.browser.support.session import EzuiBrowser


@given("I am logged in as admin")
def logged_in_admin(ezui: EzuiBrowser) -> None:
    """Main E2E profile runs with devel_unauth; direct page loads prove access."""
    del ezui


@when(
    parsers.re(
        r'I visit "(?P<p1>[^"]+)", "(?P<p2>[^"]+)", "(?P<p3>[^"]+)", '
        r'"(?P<p4>[^"]+)", "(?P<p5>[^"]+)", and "(?P<p6>[^"]+)"'
    )
)
def visit_main_pages(
    ezui: EzuiBrowser,
    p1: str,
    p2: str,
    p3: str,
    p4: str,
    p5: str,
    p6: str,
) -> None:
    paths = [p1, p2, p3, p4, p5, p6]
    ezui.paths_visited[:] = paths
    ezui.path_titles = {}
    for path in paths:
        goto(ezui.page, ezui.config, path)
        ezui.path_titles[path] = ezui.page.title() or ""


@then('each browser title should contain "EZUI"')
def titles_contain_ezui(ezui: EzuiBrowser) -> None:
    paths = getattr(ezui, "paths_visited", [])
    titles = getattr(ezui, "path_titles", {})
    assert paths
    for path in paths:
        title = titles.get(path, "")
        assert "EZUI" in title, f"{path}: unexpected title {title!r}"


@then("there should be no uncaught browser-console error")
def no_console_errors(ezui: EzuiBrowser) -> None:
    ezui.console.assert_clean()


@then(
    "it should contain Dashboard, Networks, Firewall, Ad blocking, Parental controls, "
    "Settings, Expert mode, and Logout"
)
def nav_items(ezui: EzuiBrowser) -> None:
    for label in (
        "Dashboard",
        "Networks",
        "Firewall",
        "Ad blocking",
        "Parental controls",
        "Settings",
        "Expert mode",
        "Logout",
    ):
        assert ezui.page.locator("nav.nav-desktop", has_text=label).count() >= 1


@then("the current page should be highlighted")
def nav_highlighted(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("nav.nav-desktop a.here").count() >= 1


@then("Logout should be the rightmost desktop item")
def logout_rightmost(ezui: EzuiBrowser) -> None:
    items = ezui.page.locator(
        "nav.nav-desktop > a, nav.nav-desktop > button, nav.nav-desktop > form"
    )
    assert items.count() >= 1
    last = items.nth(items.count() - 1)
    assert "logout" in (last.inner_text() or "").lower() or last.locator(".nav-logout").count()


@when("I follow Expert mode")
def follow_expert(ezui: EzuiBrowser) -> None:
    if not ezui.page.locator("nav.nav-desktop").count():
        goto(ezui.page, ezui.config, "/")
    with ezui.page.expect_popup() as popup_info:
        ezui.page.locator("nav.nav-desktop a", has_text="Expert mode").click()
    ezui.popup = popup_info.value


@then("a new tab should target LuCI on the same host at port 8080")
def luci_popup(ezui: EzuiBrowser) -> None:
    popup = getattr(ezui, "popup", None)
    assert popup is not None
    host = urlparse(ezui.config.base_url).hostname or "127.0.0.1"
    assert host in popup.url
    assert ":8080" in popup.url


def _select_language(ezui: EzuiBrowser, code: str) -> None:
    picker = ezui.page.locator("nav.nav-desktop [data-lang-picker]")
    picker.locator("[data-lang-toggle]").click()
    option = picker.locator(f"[data-lang-option='{code}']")
    with ezui.page.expect_navigation():
        option.click()
    ezui.page.wait_for_load_state("domcontentloaded")


@when("I select Russian in the language picker")
def select_russian(ezui: EzuiBrowser) -> None:
    _select_language(ezui, "ru")


@when("I select English in the language picker")
def select_english(ezui: EzuiBrowser) -> None:
    _select_language(ezui, "en")


@then("the page should be in Russian")
def page_in_russian(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("html").get_attribute("lang") == "ru"
    assert ezui.page.locator("nav.nav-desktop a.here").inner_text() == "Обзор"
    assert ezui.page.title() == "Обзор - EZUI"
    nav_text = ezui.page.locator("nav.nav-desktop").inner_text()
    for label in ("Фаервол", "Антиреклама", "Контроль детей", "Эксперт"):
        assert label in nav_text
    assert ezui.page.locator("h1.page-title").inner_text() == "Обзор"
    assert ezui.page.locator("[data-box='overview'] h2").inner_text() == "Сводка"
    assert "Показаны за" in ezui.page.locator("#dash-devices").inner_text()


@then("the page should still be in Russian")
def page_still_russian(ezui: EzuiBrowser) -> None:
    page_in_russian(ezui)


@when("I open the firewall page")
def open_firewall_ru(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/firewall")


@then("the firewall page should be in Russian")
def firewall_page_in_russian(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("html").get_attribute("lang") == "ru"
    assert ezui.page.locator("h1.page-title").inner_text() == "Фаервол"
    text = ezui.page.locator("main").inner_text()
    assert "Проброс портов" in text
    assert "Правила между сетями" in text
    assert "Правила между устройствами" in text
    assert "Правил пока нет..." in text
    options = ezui.page.locator("select[data-ip]").first.locator("option").all_text_contents()
    assert "<этот роутер>" in options
    assert "<любое устройство>" in options
    lan_to = ezui.page.locator("form#lan select[data-role='to']").first.locator("option")
    lan_options = lan_to.all_text_contents()
    assert "<этот роутер>" in lan_options
    assert "<любое устройство>" in lan_options
    device_options = (
        ezui.page.locator("form#device-rules select[data-side='to']")
        .first.locator("option")
        .all_text_contents()
    )
    assert "<любое устройство>" in device_options
    assert "<этот роутер>" not in device_options
    assert "<любая сеть>" in ezui.page.locator("#rules-note").text_content()


@when("I open the adblock page")
def open_adblock_ru(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/adblock")


@then("the adblock page should be in Russian")
def adblock_page_in_russian(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("html").get_attribute("lang") == "ru"
    assert ezui.page.locator("h1.page-title").inner_text() == "Антиреклама"
    text = ezui.page.locator("main").inner_text()
    assert "Общие настройки" in text
    assert "Использовать DNS роутера на всех устройствах" in text
    assert "Принудительно включать безопасный поиск" in text
    assert "Списки блокировки" in text
    assert "Рекомендуемые списки" in text
    assert "Всегда разрешать" in text
    assert "Всегда блокировать" in text


@when("I open the parental page")
def open_parental_ru(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/parental")


@then("the parental page should be in Russian")
def parental_page_in_russian(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("html").get_attribute("lang") == "ru"
    assert ezui.page.locator("h1.page-title").inner_text() == "Контроль детей"
    text = ezui.page.locator("main").inner_text()
    assert "Настройки для всех детей" in text
    assert "Добавить ребёнка" in text


@when("I open the quick controls page")
def open_quick_ru(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/quick-toggle")


@then("the quick controls page should be in Russian")
def quick_page_in_russian(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("html").get_attribute("lang") == "ru"
    assert ezui.page.locator("h1").inner_text() == "Быстрое управление"
    text = ezui.page.locator("main").inner_text()
    assert "Все дети" in text
    assert "Открыть полную страницу" in text


@when("I open the settings page")
def open_settings_ru(ezui: EzuiBrowser) -> None:
    goto(ezui.page, ezui.config, "/settings")


@then("the settings page should be in Russian")
def settings_page_in_russian(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("html").get_attribute("lang") == "ru"
    assert ezui.page.locator("h1.page-title").inner_text() == "Настройки"
    text = ezui.page.locator("main").inner_text()
    assert "Общие" in text
    assert "Имя роутера" in text
    assert "Пароль" in text
    assert "Настройки времени" in text
    assert "Резервная копия и перезапуск" in text
    assert "Скачать резервную копию" in text
    assert "Перезапустить" in text


@then("the network page should be in Russian")
def network_page_in_russian(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("html").get_attribute("lang") == "ru"
    assert ezui.page.locator("h1.page-title").inner_text() == "Сети"
    assert ezui.page.locator("#show-add").inner_text() == "Добавить сеть"
    assert ezui.page.locator("form#lan .card-head h2").inner_text() == "LAN (ваша сеть)"
    assert "Закреплённые IP" in ezui.page.locator("form#lan").inner_text()
    assert "Разрешить доступ в интернет" in ezui.page.locator("form#lan").inner_text()


@then("the page should be in English")
def page_in_english(ezui: EzuiBrowser) -> None:
    assert ezui.page.locator("html").get_attribute("lang") == "en"
    assert ezui.page.locator("nav.nav-desktop a.here").inner_text() == "Dashboard"
    assert ezui.page.title() == "Dashboard - EZUI"
