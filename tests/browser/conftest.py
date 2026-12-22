"""Playwright fixtures for tests/browser/ (collected only via make test-browser)."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from tests.browser.support.config import BrowserConfig, load_config
from tests.browser.support.session import EzuiBrowser, close_browser, open_browser


@pytest.fixture(scope="session")
def browser_config() -> BrowserConfig:
    return load_config()


@pytest.fixture
def ezui(browser_config: BrowserConfig, request: pytest.FixtureRequest) -> EzuiBrowser:
    session = open_browser(browser_config)
    try:
        yield session
    finally:
        try:
            report = getattr(request.node, "rep_call", None)
            if (report is not None and report.failed) or session.console.errors:
                from tests.browser.support.lab_router import diagnostic_state

                folder = Path(".local/browser-failures")
                folder.mkdir(parents=True, exist_ok=True)
                name = re.sub(r"[^A-Za-z0-9_-]", "_", request.node.nodeid)
                session.page.screenshot(
                    path=str(folder / f"{name}.png"), mask=[session.page.locator("input")]
                )
                url = urlsplit(session.page.url)
                (folder / f"{name}.txt").write_text(
                    f"URL: {url.scheme}://{url.netloc}{url.path}\n" + diagnostic_state()
                )
        finally:
            close_browser(session)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    setattr(item, f"rep_{report.when}", report)


@pytest.fixture
def sweep_lab_resources():
    """UCI sweep around tests that create disposable lab networks."""
    from tests.browser.support.lab_router import sweep_test_resources

    sweep_test_resources()
    try:
        yield
    finally:
        sweep_test_resources()


def pytest_sessionstart(session: pytest.Session) -> None:
    from tests.browser.support.lab_router import start_lab_run

    start_lab_run()


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    from tests.browser.support.lab_router import finish_lab_run

    finish_lab_run()


def pytest_runtest_setup(item: pytest.Item) -> None:
    from tests.browser.support.lab_router import ssh_run

    if item.get_closest_marker("requires_adblock"):
        if ssh_run("test -x /etc/init.d/adblock", check=False).returncode:
            pytest.skip("requires OpenWrt adblock package on designated lab")
    if item.get_closest_marker("requires_vlan_lab"):
        if ssh_run(
            "command -v ip >/dev/null && test -d /sys/class/net/eth0", check=False
        ).returncode:
            pytest.skip("requires ip tools and lab eth0 VLAN parent")
