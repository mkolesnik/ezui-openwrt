"""Machine-restart acceptance and readiness response contracts."""

import pytest
from ezui.core.application import ApplicationError


@pytest.fixture
def reboot_client(app_client):
    return app_client.client, app_client.boot


@pytest.fixture
def protected_reboot_client(protected_app_client):
    return protected_app_client.client, protected_app_client.session


def test_healthz_exposes_complete_readiness_and_boot_identity(reboot_client):
    client, _boot = reboot_client
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "ok": True,
        "ready": True,
        "service": "ezui",
        "boot": "old-boot",
    }


def test_reboot_acknowledges_before_background_action(reboot_client, monkeypatch):
    client, _boot = reboot_client
    calls = []
    monkeypatch.setattr("ezui.web.settings.settings_core.reboot", lambda: calls.append("requested"))
    response = client.post(
        "/settings/reboot",
        data={"csrf": "dev"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert response.status_code == 202
    assert response.json() == {
        "ok": True,
        "pending": True,
        "boot": "old-boot",
        "message": "Router restart accepted; waiting for the new boot.",
        "redirect": "/settings",
    }
    assert calls == ["requested"]


def test_reboot_action_failure_keeps_accepted_observation_contract(reboot_client, monkeypatch):
    client, _boot = reboot_client

    def fail():
        raise ApplicationError("router restart request", saved=False)

    monkeypatch.setattr("ezui.web.settings.settings_core.reboot", fail)
    response = client.post(
        "/settings/reboot",
        data={"csrf": "dev"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert response.status_code == 202
    assert response.json()["pending"] is True


@pytest.mark.parametrize(
    "data",
    [{}, {"csrf": "wrong"}],
    ids=["missing-csrf", "wrong-csrf"],
)
def test_reboot_rejects_invalid_csrf_without_dispatch(protected_reboot_client, monkeypatch, data):
    client, _session = protected_reboot_client
    calls = []
    monkeypatch.setattr("ezui.web.settings.settings_core.reboot", lambda: calls.append("requested"))
    response = client.post(
        "/settings/reboot",
        data=data,
        headers={"X-EZUI-Submit": "1"},
    )
    assert response.status_code == 403
    assert calls == []


def test_reboot_rejects_missing_admin_session_without_dispatch(
    protected_reboot_client, monkeypatch
):
    client, _session = protected_reboot_client
    client.cookies.delete("ezui_session")
    calls = []
    monkeypatch.setattr("ezui.web.settings.settings_core.reboot", lambda: calls.append("requested"))
    response = client.post(
        "/settings/reboot",
        data={"csrf": "not-used"},
        headers={"X-EZUI-Submit": "1"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert calls == []


def test_healthz_without_boot_identity_is_not_ready(reboot_client):
    client, boot = reboot_client
    boot.unlink()
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"ok": True, "ready": False, "service": "ezui", "boot": ""}
