"""Playwright fixtures for tests/browser/ (collected only via make test-browser)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from tests.browser.support.config import BrowserConfig, load_config
from tests.browser.support.session import (
    BrowserRuntime,
    EzuiBrowser,
    close_browser,
    open_browser,
    start_browser,
)


@pytest.fixture(scope="session")
def browser_config() -> BrowserConfig:
    return load_config()


@pytest.fixture(scope="session", autouse=True)
def lab_session():
    yield
    from tests.browser.support.lab_router import finish_lab_run

    finish_lab_run()


@pytest.fixture(scope="session")
def browser_runtime(browser_config: BrowserConfig, lab_session):
    runtime = start_browser(browser_config)
    try:
        yield runtime
    finally:
        runtime.close()


@pytest.fixture
def ezui(
    browser_config: BrowserConfig,
    browser_runtime: BrowserRuntime,
    request: pytest.FixtureRequest,
) -> EzuiBrowser:
    session = open_browser(browser_runtime, browser_config)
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
def sweep_lab_resources(ezui):
    """Pre-test sweep for tests with disposable lab resources.

    Requiring ezui guarantees close_browser() owns the per-test post-test sweep
    and protected-state check.
    """
    del ezui
    from tests.browser.support.lab_router import sweep_test_resources

    sweep_test_resources()
    yield


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    spec = os.environ.get("EZUI_E2E_SHARD", "")
    if not spec:
        return
    try:
        shard_text, total_text = spec.split("/", 1)
        shard, total = int(shard_text), int(total_text)
    except ValueError:
        raise pytest.UsageError(f"invalid EZUI_E2E_SHARD: {spec!r}") from None
    if total < 1 or not 1 <= shard <= total:
        raise pytest.UsageError(f"invalid EZUI_E2E_SHARD: {spec!r}")
    selected = []
    deselected = []
    for index, item in enumerate(items):
        (selected if index % total == shard - 1 else deselected).append(item)
    if deselected:
        config.hook.pytest_deselected(items=deselected)
    items[:] = selected


def _auth_mode() -> bool:
    mode = os.environ.get("EZUI_E2E_MODE", "")
    if mode not in {"", "auth"}:
        raise RuntimeError(f"unsupported EZUI_E2E_MODE: {mode!r}")
    return mode == "auth"


def pytest_sessionstart(session: pytest.Session) -> None:
    from tests.browser.support.lab_router import start_auth_run, start_lab_run

    if _auth_mode():
        start_auth_run()
    else:
        start_lab_run()


@pytest.hookimpl(trylast=True)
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
