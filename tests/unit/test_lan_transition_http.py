"""Isolated HTTP policy proof; local destinations are explicit trusted ASGI scope."""

import hashlib

import pytest
from ezui.core import auth
from ezui.core import lan_transition as lan
from ezui.main import create_app
from fastapi.testclient import TestClient
from tests.auth_state import reset_auth_state


@pytest.fixture
def protocol(monkeypatch):
    monkeypatch.setattr(lan, "now", lambda: 100.0)
    monkeypatch.setattr(lan, "boot_id", lambda: "test-boot")
    monkeypatch.setattr(auth, "password_is_set", lambda *_args: True)
    token = auth.create("root")
    session = auth.get(token)
    record = lan.Transition(
        id="a" * 32,
        state="awaiting",
        boot="test-boot",
        prepared_at=90,
        activated_at=100,
        deadline=160,
        old_ip="10.20.0.1",
        new_ip="10.20.0.2",
        old_prefix=24,
        new_prefix=24,
        port=80,
        origin="http://router.lan:8088",
        owner=hashlib.sha256(session.csrf.encode()).hexdigest(),
        worker="worker-generation",
        proof="p" * 43,
        capability="c" * 43,
        edits=[],
    )
    lan._publish(record)
    app = create_app()

    def client(ip):
        async def scoped(scope, receive, send):
            if scope["type"] == "http":
                scope["server"] = (ip, 80)
            await app(scope, receive, send)

        return TestClient(scoped, base_url="http://router.lan:8088")

    return record, token, session, client


def test_probe_cors_is_exact_and_carries_no_credentials_policy(protocol):
    record, _token, _session, client = protocol
    with client(record.new_ip) as test:
        headers = {
            "Origin": record.origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        }
        response = test.options("/network/reconnect/probe", headers=headers)
        assert response.status_code == 204
        assert response.headers["access-control-allow-origin"] == record.origin
        assert "access-control-allow-credentials" not in response.headers
        assert response.headers["vary"] == "Origin"
        assert response.headers["cache-control"] == "no-store"
        response = test.post(
            "/network/reconnect/probe", json={"id": record.id}, headers={"Origin": record.origin}
        )
        assert response.json()["proof"] == record.proof
        assert "set-cookie" not in response.headers
        assert lan.read().state == "awaiting"
        headers["Origin"] = "http://evil.example"
        assert test.options("/network/reconnect/probe", headers=headers).status_code == 403
        assert (
            test.post(
                "/network/reconnect/probe",
                json={"id": record.id},
                headers={"Origin": "http://evil.example"},
            ).status_code
            == 403
        )


def test_host_spoof_cannot_prove_actual_new_destination(protocol):
    record, _token, _session, client = protocol
    with client(record.old_ip) as test:
        response = test.post(
            "/network/reconnect/confirm",
            json={
                "id": record.id,
                "capability": record.capability,
            },
            headers={"Origin": record.origin, "Host": record.new_ip},
        )
        assert response.status_code == 403
        assert lan.read().state == "awaiting"
        assert test.get("/healthz").status_code == 200
        assert lan.read().state == "awaiting"


def test_confirmation_needs_capability_but_never_creates_admin_session(protocol):
    record, _token, _session, client = protocol
    with client(record.new_ip) as test:
        body = {"id": record.id, "capability": "wrong" * 9}
        assert (
            test.post(
                "/network/reconnect/confirm", json=body, headers={"Origin": record.origin}
            ).status_code
            == 403
        )
        body["capability"] = record.capability
        response = test.post(
            "/network/reconnect/confirm", json=body, headers={"Origin": record.origin}
        )
        assert response.status_code == 200
        assert response.json()["state"] == "confirmed"
        assert "set-cookie" not in response.headers
        assert test.cookies.get("ezui_session") is None
        assert test.get("/network", follow_redirects=False).headers["location"] == "/login"


def test_reconnect_document_requires_original_session_and_has_narrow_csp(protocol):
    record, token, _session, client = protocol
    record.state = "prepared"
    lan._publish(record)
    with client(record.old_ip) as test:
        path = f"/network/reconnect/{record.id}"
        assert test.get(path, follow_redirects=False).headers["location"] == "/login"
        test.cookies.set("ezui_session", token)
        response = test.get(path)
        assert response.status_code == 200
        assert (
            f"connect-src 'self' http://{record.new_ip}"
            in response.headers["content-security-policy"]
        )
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert "reconnect-data" in response.text
        assert "connect-src" not in test.get("/login").headers["content-security-policy"]


def test_activation_is_authenticated_csrf_and_generation_guarded(protocol, monkeypatch):
    record, token, session, client = protocol
    record.state = "prepared"
    record.deadline = None
    lan._publish(record)
    monkeypatch.setattr(lan, "_receipt", lambda _name: {"generation": record.worker})
    with client(record.old_ip) as test:
        path = f"/network/reconnect/{record.id}/activate"
        assert test.post(path, follow_redirects=False).headers["location"] == "/login"
        test.cookies.set("ezui_session", token)
        assert test.post(path, headers={"Origin": record.origin}).status_code == 403
        response = test.post(path, data={"csrf": session.csrf}, headers={"Origin": record.origin})
        assert response.status_code == 200
        assert lan.read().state == "activated"
        assert lan.read().activated_at == 100
        assert lan.read().deadline is None


def test_status_survives_lost_original_session_without_confirming(protocol):
    record, _token, _session, client = protocol
    reset_auth_state()
    with client(record.old_ip) as test:
        response = test.post(
            "/network/reconnect/status",
            json={
                "id": record.id,
                "capability": record.capability,
            },
            headers={"Origin": record.origin},
        )
        assert response.status_code == 200
        assert response.json()["state"] == "awaiting"
        assert lan.read().state == "awaiting"
