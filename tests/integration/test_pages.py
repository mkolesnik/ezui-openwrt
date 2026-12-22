"""In-process route/template integration with temporary files and no OS effects."""

import subprocess
from pathlib import Path

import pytest
from ezui.main import create_app
from fastapi.testclient import TestClient
from tests.auth_state import reset_auth_state


@pytest.fixture(autouse=True)
def isolated_pages(monkeypatch):
    def refuse_process(*args, **kwargs):
        raise AssertionError("local HTTP integration must substitute OS command boundary")

    monkeypatch.setattr(subprocess, "Popen", refuse_process)
    reset_auth_state()
    yield
    reset_auth_state()


def test_shell_nav(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {})
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    cfg = tmp_path / "etc" / "ezui"
    cfg.mkdir(parents=True)
    (cfg / "config.yaml").write_text("devel_unauth: true\n", encoding="utf-8")
    reset_auth_state()
    app = create_app()
    with TestClient(app) as test:
        page = test.get("/settings")
        assert page.status_code == 200
        assert "Networks" in page.text
        assert "Ad blocking" in page.text
        assert "Parental controls" in page.text
        assert "Expert mode" in page.text
        assert 'class="here" href="/settings"' in page.text
        assert "General" in page.text
        assert "Backup and restart" in page.text
        assert 'id="tz-trunk"' in page.text
        assert 'id="tz-catalog"' in page.text
        assert "Europe/Berlin" in page.text
        assert "VLANs" not in page.text
        assert "Quick toggle" not in page.text
        login = test.get("/login")
        assert "nav-desktop" not in login.text
    reset_auth_state()
