"""Service-restart HTTP acknowledgement and protection contracts."""

import pytest
from ezui.core.application import ApplicationError
from ezui.web import settings as settings_web


@pytest.fixture
def service_client(app_client):
    return app_client.client


@pytest.fixture
def protected_service_client(protected_app_client):
    return protected_app_client.client, protected_app_client.session


def test_service_restart_acknowledges_before_worker_dispatch(service_client, monkeypatch):
    operation = {"id": "a" * 32, "boot": "old-boot", "capability": "capability"}
    dispatch = []
    monkeypatch.setattr(
        "ezui.core.service_restart.request",
        lambda operation_id, capability: dispatch.append((operation_id, capability)) or operation,
    )
    monkeypatch.setattr(
        settings_web, "_launch_service_restart", lambda operation_id: dispatch.append(operation_id)
    )
    response = service_client.post(
        "/settings/services/restart",
        data={"csrf": "dev", "operation": "a" * 32, "capability": "capability"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert response.status_code == 202
    assert response.json() == {
        "ok": True,
        "pending": True,
        "operation": "a" * 32,
        "boot": "old-boot",
        "capability": "capability",
        "message": "Service restart accepted; waiting for OpenWrt services to recover.",
        "redirect": "/settings",
    }
    assert dispatch == [("a" * 32, "capability"), "a" * 32]


def test_service_status_is_authenticated(protected_service_client):
    client, _session = protected_service_client
    client.cookies.delete("ezui_session")
    response = client.get("/settings/services/status.json", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_service_status_accepts_only_operation_capability_after_restart(
    protected_service_client, monkeypatch
):
    client, _session = protected_service_client
    client.cookies.delete("ezui_session")
    no_token = client.get(
        "/settings/services/status.json?operation=" + "a" * 32,
        follow_redirects=False,
    )
    assert no_token.status_code == 303
    value = {
        "ok": True,
        "id": "a" * 32,
        "state": "waiting",
        "boot": "old-boot",
        "services": [],
        "completed": [],
        "current": "",
        "readiness": {},
        "evidence": {},
        "error": "",
    }
    monkeypatch.setattr("ezui.core.service_restart.authorize", lambda _id, token: token == "cap")
    monkeypatch.setattr("ezui.core.service_restart.status", lambda _operation: value)
    response = client.get(
        "/settings/services/status.json?operation=" + "a" * 32,
        headers={"X-EZUI-Service-Token": "cap"},
    )
    assert response.status_code == 200
    assert response.json() == value


def test_lost_ack_after_session_replacement_requires_operation_capability(
    protected_service_client, monkeypatch
):
    client, session = protected_service_client
    operation_id = "a" * 32
    capability = "c" * 64
    accepted = {
        "id": operation_id,
        "boot": "old-boot",
        "capability": capability,
        "state": "accepted",
        "services": [],
    }
    value = {
        "ok": True,
        "id": operation_id,
        "state": "complete",
        "boot": "old-boot",
        "services": [],
        "completed": [],
        "current": "",
        "readiness": {},
        "evidence": {},
        "error": "",
    }
    monkeypatch.setattr(
        "ezui.core.service_restart.request", lambda _operation, _capability: accepted
    )
    monkeypatch.setattr(settings_web, "_launch_service_restart", lambda _operation: None)
    monkeypatch.setattr("ezui.core.service_restart.status", lambda _operation: value)

    response = client.post(
        "/settings/services/restart",
        data={"csrf": session.csrf, "operation": operation_id, "capability": capability},
        headers={"X-EZUI-Submit": "1"},
    )
    assert response.status_code == 202

    # A restarted EZUI process replaces the session. The lost acknowledgement
    # must not make the durable status endpoint public.
    client.cookies.delete("ezui_session")
    no_token = client.get(
        "/settings/services/status.json?operation=" + operation_id,
        follow_redirects=False,
    )
    assert no_token.status_code == 303
    monkeypatch.setattr(
        "ezui.core.service_restart.authorize", lambda _operation, token: token == capability
    )
    recovered = client.get(
        "/settings/services/status.json?operation=" + operation_id,
        headers={"X-EZUI-Service-Token": capability},
    )
    assert recovered.status_code == 200
    assert recovered.json() == value


def test_service_restart_rejects_invalid_csrf_without_dispatch(
    protected_service_client, monkeypatch
):
    client, _session = protected_service_client
    calls = []
    monkeypatch.setattr(
        "ezui.core.service_restart.request",
        lambda *_args: calls.append("bad"),
    )
    response = client.post(
        "/settings/services/restart",
        data={"csrf": "wrong"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert response.status_code == 403
    assert calls == []


def test_service_restart_failure_stays_incomplete_and_retryable(service_client, monkeypatch):
    failure = ApplicationError("service restart is already in progress", saved=False)
    monkeypatch.setattr(
        "ezui.core.service_restart.request",
        lambda *_args: (_ for _ in ()).throw(failure),
    )
    response = service_client.post(
        "/settings/services/restart",
        data={"csrf": "dev"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert response.status_code == 503
    assert response.json()["ok"] is False
    assert "already in progress" in response.json()["error"]


def test_service_status_returns_durable_operation(service_client, monkeypatch):
    value = {
        "ok": True,
        "id": "a" * 32,
        "state": "waiting",
        "boot": "old-boot",
        "services": ["network", "firewall", "dnsmasq", "dropbear", "uhttpd", "ezui"],
        "completed": ["network", "firewall"],
        "current": "",
        "readiness": {"network": True},
        "evidence": {"ezui_pid_changed": False},
        "error": "",
    }
    monkeypatch.setattr("ezui.core.service_restart.status", lambda _operation: value)
    response = service_client.get("/settings/services/status.json?operation=" + "a" * 32)
    assert response.status_code == 200
    assert response.json() == value
