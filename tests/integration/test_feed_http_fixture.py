"""Local HTTP coverage for feed transport and bounded retry behavior.

These checks deliberately use a loopback server instead of a provider or the
public network.  The same fixture can be extended when a feed protocol case
needs a real HTTP response rather than a mocked ``urlopen`` result.
"""

from __future__ import annotations

import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from ezui.core import feeds
from ezui.core.feeds import ATTEMPTS, MissingFeed, _fetch_once, fetch_domain_count


@dataclass(frozen=True)
class _Reply:
    status: int
    chunks: tuple[bytes, ...]
    headers: tuple[tuple[str, str], ...] = ()


class _FeedFixture(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, replies: dict[str, _Reply]):
        super().__init__(("127.0.0.1", 0), _FeedHandler)
        self.replies = replies
        self._counts: dict[str, int] = {}
        self._counts_lock = threading.Lock()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.server_port}{path}"

    def calls(self, path: str) -> int:
        with self._counts_lock:
            return self._counts.get(path, 0)


class _FeedHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        server = self.server
        assert isinstance(server, _FeedFixture)
        with server._counts_lock:
            server._counts[self.path] = server._counts.get(self.path, 0) + 1
        reply = server.replies.get(self.path)
        if reply is None:
            reply = _Reply(404, (b"not found",))
        payload_size = sum(len(chunk) for chunk in reply.chunks)
        self.send_response(reply.status)
        self.send_header("Content-Length", str(payload_size))
        self.send_header("Connection", "close")
        for name, value in reply.headers:
            self.send_header(name, value)
        self.end_headers()
        for chunk in reply.chunks:
            self.wfile.write(chunk)
            self.wfile.flush()

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        self.do_GET()

    def log_message(self, _format: str, *_args: object) -> None:
        return


@contextmanager
def feed_http_fixture(replies: dict[str, _Reply]) -> Iterator[_FeedFixture]:
    """Serve deterministic feed responses on an ephemeral loopback port."""
    server = _FeedFixture(replies)
    thread = threading.Thread(target=server.serve_forever, name="feed-http-fixture", daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        assert not thread.is_alive(), "local feed fixture did not stop"


def test_loopback_feed_fixture_covers_streaming_http_states(monkeypatch):
    replies = {
        "/chunks": _Reply(
            200,
            (b"# comment\nexa", b"mple.com\n\nother.example"),
        ),
        "/gone": _Reply(404, (b"missing",)),
        "/busy": _Reply(429, (b"try later",)),
        "/failed": _Reply(503, (b"unavailable",)),
        "/llm": _Reply(503, (b"provider unavailable",)),
    }
    with feed_http_fixture(replies) as fixture:
        assert fetch_domain_count(fixture.url("/chunks")) == 2
        with pytest.raises(MissingFeed):
            fetch_domain_count(fixture.url("/gone"))
        assert _fetch_once(fixture.url("/busy")) == ("failed", 0)
        assert _fetch_once(fixture.url("/failed")) == ("failed", 0)
        assert fixture.calls("/busy") == 1
        assert fixture.calls("/failed") == 1

        def local_llm_request(_prompt: str, _system: str, _validate=None) -> str:
            try:
                with urllib.request.urlopen(fixture.url("/llm"), timeout=2) as response:
                    return response.read().decode("utf-8")
            except urllib.error.HTTPError:
                raise

        monkeypatch.setattr(feeds, "_llm_request", local_llm_request)
        monkeypatch.setattr(feeds, "_backoff", lambda *_args, **_kwargs: False)
        feeds._stop.clear()
        assert feeds._run_desc(["local-failure"]) is False
        assert fixture.calls("/llm") == ATTEMPTS


def test_llm_client_refuses_redirects():
    replies = {
        "/redirect": _Reply(302, (), (("Location", "/target"),)),
        "/target": _Reply(200, (b'{"ok":true}',)),
    }
    with feed_http_fixture(replies) as fixture:
        request = urllib.request.Request(
            fixture.url("/redirect"),
            data=b"{}",
            headers={"Authorization": "Bearer secret"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as caught:
            feeds._llm_urlopen(request, timeout=2)
        assert caught.value.code == 302
        assert fixture.calls("/redirect") == 1
        assert fixture.calls("/target") == 0
