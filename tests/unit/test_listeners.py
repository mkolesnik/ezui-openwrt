"""Listener selection/acquisition never opens host sockets."""

from types import SimpleNamespace

import pytest
from ezui import server


@pytest.mark.parametrize(
    "address", ["0.0.0.0", "224.0.0.1", "127.0.0.1", "255.255.255.255", "::1", "bad"]
)
def test_listener_rejects_unsafe_candidates(address):
    assert server.valid_listen_address(address) is False


def test_candidates_exclude_wan_invalid_and_duplicates(monkeypatch):
    monkeypatch.setattr(server.zones, "_networks", lambda _zone, _data: {"wan"})
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {})
    addresses = {"lan": "10.20.0.1", "extra": "10.20.0.1", "missing": None, "bad": "0.0.0.0"}
    monkeypatch.setattr("ezui.core.uci.get_lan_ipv4", lambda name, _network=None: addresses[name])
    cfg = SimpleNamespace(
        wan_zone="wan", listen_interfaces=["wan", "lan", "extra", "missing", "bad"]
    )
    assert server.listen_addresses(cfg) == ["10.20.0.1"]


def test_watcher_uses_few_uci_snapshots_when_idle_and_prompt_when_active(monkeypatch):
    from types import SimpleNamespace

    from ezui.core import lan_transition, uci

    def run(state):
        clock = {"now": 0.0}
        shows: list[str] = []
        receipts: list[float] = []

        class Stop:
            def is_set(self):
                return clock["now"] >= 12

            def wait(self, seconds):
                clock["now"] += seconds

        class ListenSocket:
            def getsockname(self):
                return ("10.20.0.1", 80)

        def show(name):
            shows.append(name)
            return {"lan": {"ipaddr": "10.20.0.1"}}

        record = SimpleNamespace(state=state, id="a" * 32)
        monkeypatch.setattr(server.zones, "_networks", lambda _zone, _data: set())
        monkeypatch.setattr(uci, "show", show)
        monkeypatch.setattr(lan_transition, "read", lambda: record)
        monkeypatch.setattr(lan_transition, "now", lambda: clock["now"])
        monkeypatch.setattr(
            lan_transition,
            "publish_receipt",
            lambda *_args, **_kwargs: receipts.append(clock["now"]),
        )
        server._watch_listeners(
            SimpleNamespace(started=True, should_exit=False),
            SimpleNamespace(wan_zone="wan", listen_interfaces=["lan"]),
            [ListenSocket()],
            Stop(),
        )
        return len(shows), len(receipts)

    idle_shows, idle_receipts = run("rolled_back")
    active_shows, _active_receipts = run("awaiting")
    assert idle_shows <= 4, f"terminal record ran {idle_shows} idle discoveries"
    assert active_shows >= 50, f"active transition ran only {active_shows} discoveries"
    assert 10 <= idle_receipts <= 13, "receipt heartbeat stays within the 2 second freshness bound"


class Socket:
    def __init__(self, fail=False):
        self.fail = fail
        self.closed = False
        self.bound = None

    def setsockopt(self, *_args):
        pass

    def bind(self, address):
        self.bound = address

    def listen(self, _backlog):
        if self.fail:
            raise OSError("missing address")

    def close(self):
        self.closed = True


def test_bind_failure_closes_owned_socket_and_preserves_other_listener(monkeypatch):
    failed, ready = Socket(True), Socket()
    sockets = iter([failed, ready])
    monkeypatch.setattr(server.socket, "socket", lambda *_args: next(sockets))
    assert server.bind_sockets(["10.20.0.1", "10.20.0.2", "10.20.0.2"], 80) == [ready]
    assert failed.closed is True
    assert ready.closed is False
    assert ready.bound == ("10.20.0.2", 80)


def test_fatal_candidate_after_acquisition_closes_every_socket(monkeypatch):
    ready = Socket()
    monkeypatch.setattr(server.socket, "socket", lambda *_args: ready)
    with pytest.raises(ValueError, match="invalid"):
        server.bind_sockets(["10.20.0.1", "0.0.0.0"], 80)
    assert ready.closed is True


def test_no_surviving_listener_has_no_wildcard_fallback(monkeypatch):
    failed = Socket(True)
    monkeypatch.setattr(server.socket, "socket", lambda *_args: failed)
    assert server.bind_sockets(["10.20.0.1"], 80) == []
    assert failed.closed is True
