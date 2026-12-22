"""Capture browser console errors for assertions."""

from __future__ import annotations

import re
import time
from urllib.parse import urlsplit

from playwright.sync_api import ConsoleMessage, Page

_RESTART_TRANSPORT_ERRORS = frozenset(
    f"Failed to load resource: net::{code}"
    for code in (
        "ERR_ABORTED",
        "ERR_CONNECTION_CLOSED",
        "ERR_CONNECTION_REFUSED",
        "ERR_CONNECTION_RESET",
        "ERR_CONNECTION_TIMED_OUT",
        "ERR_EMPTY_RESPONSE",
        "ERR_FAILED",
        "ERR_NETWORK_CHANGED",
        "ERR_SOCKET_NOT_CONNECTED",
        "ERR_TIMED_OUT",
    )
)


class ConsoleErrorCollector:
    def __init__(self) -> None:
        self._errors: list[str] = []
        self._metadata: list[dict] = []
        self._arrival = None
        self._restart_window = None
        self._restart_paths: set[str] = set()

    def begin_restore_restart(self, origin: str) -> None:
        self._begin_restart(origin, {"/settings/clock.json"})

    def end_restore_restart(self) -> None:
        self._end_restart()

    def begin_service_restart(self, origin: str) -> None:
        self._begin_restart(origin, {"/healthz", "/settings/services/status.json"})

    def end_service_restart(self) -> None:
        self._end_restart()

    def _begin_restart(self, origin: str, paths: set[str]) -> None:
        self.assert_clean()
        if self._restart_window is not None:
            raise ValueError("restart window already open")
        self.diagnostic_stage("posting", origin)
        self._restart_window = time.monotonic()
        self._restart_paths = paths

    def _end_restart(self) -> None:
        self._restart_window = None
        self._restart_paths = set()
        self.assert_clean()

    def diagnostic_stage(self, stage: str, origin: str) -> None:
        if stage not in {"posting", "restart_wait", "ready", "cleanup"}:
            raise ValueError("unknown console diagnostic stage")
        parsed = urlsplit(origin)
        started = self._arrival[0] if self._arrival else time.monotonic()
        self._arrival = (started, stage, (parsed.scheme, parsed.netloc))

    def attach(self, page: Page) -> None:
        page.on("console", self._on_console)
        page.on("pageerror", self._on_page_error)

    def _on_console(self, msg: ConsoleMessage) -> None:
        if msg.type == "error":
            self._errors.append("console error")
            status = re.match(
                r"Failed to load resource: the server responded with a status of (\d{3})", msg.text
            )
            path = urlsplit(msg.location.get("url", "")).path
            top = "/" + path.strip("/").split("/", 1)[0]
            safe_path = (
                top
                if top in {"/", "/static", "/setup", "/parental", "/dashboard.json", "/favicon.ico"}
                else "other"
            )
            self._metadata.append(
                {
                    "kind": "invalid_html_pattern"
                    if "Pattern attribute value" in msg.text
                    else "http_resource"
                    if status
                    else "console",
                    "status": int(status[1]) if status else None,
                    "path": safe_path,
                }
            )
            if self._arrival:
                started, stage, origin = self._arrival
                location = urlsplit(msg.location.get("url", ""))
                network = re.search(r"net::(ERR_[A-Z_]+)\b", msg.text)
                known_network = {
                    "ERR_CONNECTION_REFUSED",
                    "ERR_CONNECTION_RESET",
                    "ERR_CONNECTION_CLOSED",
                    "ERR_EMPTY_RESPONSE",
                    "ERR_FAILED",
                    "ERR_ABORTED",
                    "ERR_TIMED_OUT",
                    "ERR_NETWORK_CHANGED",
                    "ERR_SOCKET_NOT_CONNECTED",
                    "ERR_INTERNET_DISCONNECTED",
                    "ERR_NAME_NOT_RESOLVED",
                }
                family = (
                    network[1]
                    if network and network[1] in known_network
                    else "http_status"
                    if status
                    else "csp"
                    if "Content Security Policy" in msg.text
                    else "js_error"
                    if re.match(
                        r"(?:Uncaught )?(?:Type|Reference|Syntax|Range|Eval|URI)?Error\b", msg.text
                    )
                    else "unknown_console"
                )
                paths = {
                    "/settings",
                    "/settings/restore",
                    "/settings/clock.json",
                    "/settings/services/status.json",
                    "/adblock/status.json",
                    "/healthz",
                    "/dashboard.json",
                    "/favicon.ico",
                }
                safe_location = "other"
                if (location.scheme, location.netloc) == origin:
                    if location.path in paths:
                        safe_location = location.path
                    elif location.path.startswith("/static/"):
                        safe_location = "/static"
                # Arrival is callback delivery, not Chromium's occurrence time.
                self._metadata[-1].update(
                    family=family,
                    location=safe_location,
                    arrival_stage=stage,
                    arrival_ms=round((time.monotonic() - started) * 1000),
                )
                if (
                    self._restart_window is not None
                    and time.monotonic() - self._restart_window <= 120
                    and (location.scheme, location.netloc) == origin
                    and location.path in self._restart_paths
                    and (location.path != "/settings/clock.json" or not location.query)
                    and msg.text in _RESTART_TRANSPORT_ERRORS
                ):
                    self._metadata[-1]["expected"] = (
                        "intentional_restore_restart_clock_refusal"
                        if location.path == "/settings/clock.json"
                        else "intentional_service_restart_refusal"
                    )

    def _on_page_error(self, exc: BaseException) -> None:
        self._errors.append("page error")
        frames = []
        for line in (getattr(exc, "stack", "") or "").splitlines()[1:]:
            frame = re.search(r"(https?://[^\s)]+):(\d+):(\d+)\)?$", line)
            if frame:
                path = urlsplit(frame[1]).path
                frames.append(
                    {
                        "script": path if path.startswith("/static/") else "inline",
                        "line": int(frame[2]),
                        "column": int(frame[3]),
                    }
                )
        message = getattr(exc, "message", "")
        category = (
            "undefined_reference"
            if "is not defined" in message
            else "missing_function"
            if "is not a function" in message
            else "undefined_property"
            if "Cannot read properties" in message
            else "resize_observer_loop"
            if "ResizeObserver loop" in message
            else "pageerror"
        )
        self._metadata.append({"kind": category, "frames": frames[:3]})

    @property
    def metadata(self) -> list[dict]:
        return [dict(row) for row in self._metadata]

    @property
    def errors(self) -> list[str]:
        return [
            error
            for index, error in enumerate(self._errors)
            if index >= len(self._metadata) or not self._metadata[index].get("expected")
        ]

    def assert_clean(self) -> None:
        if self.errors:
            raise AssertionError(
                f"browser console errors: {len(self.errors)} unexpected events; {self._metadata}"
            )
