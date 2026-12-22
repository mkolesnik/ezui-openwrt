"""Offline checks for the browser harness (no live router)."""

from __future__ import annotations

import pytest
from tests.browser.support.console import ConsoleErrorCollector


def test_console_collector_fails_on_errors() -> None:
    collector = ConsoleErrorCollector()
    collector._errors.append("boom")
    try:
        collector.assert_clean()
    except AssertionError as exc:
        assert "1 unexpected events" in str(exc)
        assert "boom" not in str(exc)
    else:
        raise AssertionError("expected assert_clean to raise")


def test_console_metadata_excludes_message_secrets_and_url_query():
    from types import SimpleNamespace

    collector = ConsoleErrorCollector()
    collector._on_console(
        SimpleNamespace(
            type="error",
            text=(
                "Failed to load resource: the server responded with a status of 400 secret-sentinel"
            ),
            location={"url": "http://router.invalid/setup?csrf=secret-sentinel"},
        )
    )
    assert collector.metadata == [{"kind": "http_resource", "status": 400, "path": "/setup"}]
    try:
        collector.assert_clean()
    except AssertionError as exc:
        assert "secret-sentinel" not in str(exc)
    else:
        raise AssertionError("expected HTTP error to remain a failure")


@pytest.mark.parametrize(
    "text,family",
    [
        ("Failed to load resource: net::ERR_CONNECTION_REFUSED secret", "ERR_CONNECTION_REFUSED"),
        ("net::ERR_NOT_APPROVED secret", "unknown_console"),
        (
            "Failed to load resource: the server responded with a status of 503 secret",
            "http_status",
        ),
        ("Refused secret due to Content Security Policy", "csp"),
        ("Uncaught TypeError: secret", "js_error"),
    ],
)
def test_diagnostic_classification_preserves_failure_and_redacts_content(monkeypatch, text, family):
    from types import SimpleNamespace

    from tests.browser.support import console

    clock = iter([10.0, 10.125, 11.0])
    monkeypatch.setattr(console.time, "monotonic", lambda: next(clock))
    collector = ConsoleErrorCollector()
    collector.diagnostic_stage("posting", "http://router.invalid")
    collector._on_console(
        SimpleNamespace(
            type="error",
            text=text,
            location={"url": "http://router.invalid/adblock/status.json?csrf=secret"},
        )
    )
    row = collector.metadata[0]
    assert row["family"] == family
    assert row["location"] == "/adblock/status.json"
    assert row["arrival_stage"] == "posting" and row["arrival_ms"] == 125
    collector.diagnostic_stage("ready", "http://router.invalid")
    collector._on_console(
        SimpleNamespace(
            type="error", text="secret", location={"url": "http://foreign.invalid/settings?secret"}
        )
    )
    assert collector.metadata[1]["location"] == "other"
    assert collector.metadata[1]["arrival_stage"] == "ready"
    assert "secret" not in str(collector.metadata)
    with pytest.raises(AssertionError, match="2 unexpected events"):
        collector.assert_clean()


@pytest.mark.parametrize(
    "case",
    [
        "normal",
        "reset",
        "empty",
        "socket",
        "before",
        "after",
        "expired",
        "foreign",
        "path",
        "query",
        "family",
        "http",
        "js",
        "pageerror",
    ],
)
def test_only_bounded_restart_transport_failures_are_expected(monkeypatch, case):
    from types import SimpleNamespace

    from tests.browser.support import console

    now = [10.0]
    monkeypatch.setattr(console.time, "monotonic", lambda: now[0])
    collector = ConsoleErrorCollector()
    if case != "before":
        collector.begin_restore_restart("http://router.invalid")
    if case == "after":
        collector.end_restore_restart()
    if case == "expired":
        now[0] += 121
    url = "http://router.invalid/settings/clock.json"
    text = "Failed to load resource: net::ERR_CONNECTION_REFUSED"
    if case == "reset":
        text = "Failed to load resource: net::ERR_CONNECTION_RESET"
    if case == "empty":
        text = "Failed to load resource: net::ERR_EMPTY_RESPONSE"
    if case == "socket":
        text = "Failed to load resource: net::ERR_SOCKET_NOT_CONNECTED"
    if case == "foreign":
        url = "http://foreign.invalid/settings/clock.json"
    if case == "path":
        url = "http://router.invalid/settings/restore"
    if case == "query":
        url += "?csrf=secret"
    if case == "family":
        text = "Failed to load resource: net::ERR_NAME_NOT_RESOLVED"
    if case == "http":
        text = "Failed to load resource: the server responded with a status of 503"
    if case == "js":
        text = "Uncaught TypeError: net::ERR_CONNECTION_REFUSED secret"
    if case == "pageerror":
        collector._on_page_error(SimpleNamespace(message="secret", stack=""))
    else:
        collector._on_console(SimpleNamespace(type="error", text=text, location={"url": url}))
    assert len(collector.metadata) == 1
    assert "secret" not in str(collector.metadata)
    if case in {"normal", "reset", "empty", "socket"}:
        assert collector.metadata[0]["expected"] == "intentional_restore_restart_clock_refusal"
        collector.end_restore_restart()
        collector.assert_clean()
        assert collector.errors == [] and len(collector._errors) == 1
    else:
        assert "expected" not in collector.metadata[0]
        with pytest.raises(AssertionError, match="1 unexpected events"):
            collector.assert_clean()
        with pytest.raises(AssertionError):
            collector.begin_restore_restart("http://router.invalid")


def test_service_restart_accepts_bounded_transport_failures(monkeypatch):
    from types import SimpleNamespace

    from tests.browser.support import console

    now = [10.0]
    monkeypatch.setattr(console.time, "monotonic", lambda: now[0])
    collector = ConsoleErrorCollector()
    collector.begin_service_restart("http://router.invalid")
    for text, url in (
        (
            "Failed to load resource: net::ERR_SOCKET_NOT_CONNECTED",
            "http://router.invalid/healthz",
        ),
        (
            "Failed to load resource: net::ERR_EMPTY_RESPONSE",
            "http://router.invalid/settings/services/status.json?operation=abc",
        ),
        (
            "Failed to load resource: net::ERR_CONNECTION_RESET",
            "http://router.invalid/healthz",
        ),
    ):
        collector._on_console(SimpleNamespace(type="error", text=text, location={"url": url}))
    collector.end_service_restart()
    collector.assert_clean()
    assert collector.errors == []
    assert [row.get("expected") for row in collector.metadata] == [
        "intentional_service_restart_refusal",
        "intentional_service_restart_refusal",
        "intentional_service_restart_refusal",
    ]
    assert collector.metadata[1]["location"] == "/settings/services/status.json"
    assert collector.metadata[0]["family"] == "ERR_SOCKET_NOT_CONNECTED"


@pytest.mark.parametrize("post_failure", [False, True])
def test_restart_console_closes_only_after_browser_clock_then_checks_normal_poll(
    monkeypatch, post_failure
):
    from types import SimpleNamespace

    from tests.browser import test_restore_archive as browser

    collector = ConsoleErrorCollector()
    collector.begin_restore_restart("http://router.invalid")
    event = SimpleNamespace(
        type="error",
        text="Failed to load resource: net::ERR_CONNECTION_REFUSED",
        location={"url": "http://router.invalid/settings/clock.json"},
    )
    collector._on_console(event)
    state = {"clock_verified": False, "focused": False}

    class Page:
        def evaluate(self, source):
            if "fetch(" in source:
                assert collector._restart_window is not None
                state["clock_verified"] = True
                return {"ok": True, "body": {"now": 123}}
            if "focus" not in source:
                return None
            assert collector._restart_window is None
            state["focused"] = True
            if post_failure:
                collector._on_console(event)

        def expect_response(self, predicate):
            assert state["clock_verified"] and collector._restart_window is None
            return self

        def __enter__(self):
            return SimpleNamespace(value=SimpleNamespace(ok=True, json=lambda: {"now": 123}))

        def __exit__(self, *args):
            return False

    if post_failure:
        with pytest.raises(AssertionError, match="1 unexpected events"):
            browser._finish_restart_console(SimpleNamespace(page=Page(), console=collector))
    else:
        browser._finish_restart_console(SimpleNamespace(page=Page(), console=collector))
    assert state == {"clock_verified": True, "focused": True}
    assert collector.metadata[0]["expected"] == "intentional_restore_restart_clock_refusal"
    assert collector._restart_window is None
