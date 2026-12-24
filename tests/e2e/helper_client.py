"""Host-side client for the read-only E2E helper.

Browser VMs start the helper by default; ``tests/e2e/vm.py`` exports
``EZUI_E2E_HELPER_URL`` and enables this client for their pytest process.
Integration VMs keep the SSH path.

The client keeps one persistent ``http.client`` connection (the helper speaks
HTTP/1.1 with Content-Length) and reconnects once after a dropped connection.
"""

from __future__ import annotations

import http.client
import json
import os
import time
from urllib.parse import urlencode, urlsplit

ENV_ENABLE = "EZUI_E2E_HELPER"
ENV_URL = "EZUI_E2E_HELPER_URL"


class HelperError(RuntimeError):
    """The helper returned an error response."""


def enabled() -> bool:
    return os.environ.get(ENV_ENABLE, "").strip().lower() in {"1", "true", "yes", "on"}


def from_environment() -> HelperClient:
    url = os.environ.get(ENV_URL, "").strip()
    if not url:
        raise RuntimeError(f"{ENV_URL} is unset; run browser tests through tests/e2e/vm.py")
    return HelperClient(url)


class HelperClient:
    def __init__(self, base_url: str, *, timeout: float = 10.0):
        parts = urlsplit(base_url)
        if parts.scheme != "http" or not parts.hostname or parts.port is None:
            raise ValueError(f"bad E2E helper URL: {base_url!r}")
        self.host = parts.hostname
        self.port = parts.port
        self.timeout = timeout
        self.calls = 0
        self.seconds = 0.0
        self._connection: http.client.HTTPConnection | None = None

    def _connect(self) -> http.client.HTTPConnection:
        if self._connection is None:
            self._connection = http.client.HTTPConnection(
                self.host, self.port, timeout=self.timeout
            )
        return self._connection

    def _drop(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def _request(self, target: str) -> dict:
        connection = self._connect()
        connection.request("GET", target, headers={"Accept": "application/json"})
        response = connection.getresponse()
        body = response.read()
        if response.status != 200:
            raise HelperError(f"helper {target} failed: HTTP {response.status}: {body[:200]!r}")
        try:
            payload = json.loads(body)
        except ValueError as exc:
            raise HelperError(f"helper {target} returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise HelperError(f"helper {target} returned a non-object payload")
        return payload

    def _get(self, target: str) -> dict:
        started = time.monotonic()
        try:
            try:
                return self._request(target)
            except (http.client.HTTPException, OSError):
                self._drop()
                return self._request(target)
        finally:
            self.calls += 1
            self.seconds += time.monotonic() - started

    def health(self) -> dict:
        return self._get("/health")

    def uci_show(self, config: str) -> str:
        payload = self._get("/uci?" + urlencode({"config": config}))
        return str(payload["show"])

    def state(self) -> dict:
        return self._get("/state")

    def root_password_set(self) -> bool:
        return bool(self._get("/root-password")["set"])

    def stats(self) -> str:
        average = self.seconds * 1000 / self.calls if self.calls else 0.0
        return f"E2E helper: {self.calls} calls, {self.seconds:.3f}s total, {average:.1f}ms average"

    def close(self) -> None:
        self._drop()
