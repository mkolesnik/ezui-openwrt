import logging
from pathlib import Path

import pytest
from ezui.core import auth
from ezui.main import create_app
from ezui.web.adblock import _flag
from ezui.web.common import check_csrf, require_admin
from fastapi.testclient import TestClient
from starlette.requests import Request


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    shadow = tmp_path / "etc"
    shadow.mkdir(parents=True)
    (shadow / "shadow").write_text("root::19000:0:99999:7:::\n", encoding="utf-8")
    app = create_app()
    with TestClient(app) as test:
        yield test


def _csrf(page: str) -> str:
    marker = 'name="csrf" value="'
    start = page.index(marker) + len(marker)
    return page[start : page.index('"', start)]


def test_crypt_schemes():
    for setting in ("$1$testsalt", "$5$testsalt", "$6$testsalt"):
        hashed = auth._crypt("secret", setting)
        assert hashed
        assert auth._crypt("secret", hashed) == hashed
        assert auth._crypt("nope", hashed) != hashed


def test_verify_locked_and_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    etc = tmp_path / "etc"
    etc.mkdir()
    hashed = auth._crypt("secret", "$6$testsalt")
    (etc / "shadow").write_text(
        f"root:{hashed}:19000:0:99999:7:::\nnobody:!x:19000:0:99999:7:::\n",
        encoding="utf-8",
    )
    assert auth.verify("root", "secret")
    assert not auth.verify("root", "wrong")
    assert not auth.verify("nobody", "secret")
    assert not auth.verify("admin", "secret")
    (etc / "shadow").write_text("root::19000:0:99999:7:::\n", encoding="utf-8")
    assert not auth.password_is_set()
    assert not auth.verify("root", "")


def test_page_requests_stay_below_debug(client: TestClient, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.TRACE, logger="ezui.web.security")
    client.get("/login")
    hits = [
        record
        for record in caplog.records
        if record.name == "ezui.web.security" and "/login ->" in record.message
    ]
    assert hits
    assert all(record.levelno < logging.DEBUG for record in hits)


def test_icons_come_from_the_sprite(client: TestClient):
    page = client.get("/login")
    assert page.status_code == 200
    assert "/static/icons.svg?v=" in page.text
    assert page.text.count("<path ") == 0
    sprite = client.get("/static/icons.svg")
    assert sprite.status_code == 200
    assert 'id="edit"' in sprite.text
    assert 'id="eye"' in sprite.text


def test_root_redirects_to_setup_when_empty(client: TestClient):
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/setup"


def test_setup_rejects_mismatch(client: TestClient):
    page = client.get("/setup")
    token = _csrf(page.text)
    response = client.post("/setup", data={"password": "a", "confirm": "b", "csrf": token})
    assert response.status_code == 400
    assert "match" in response.text


def test_setup_rejects_weak_password(client: TestClient):
    page = client.get("/setup")
    token = _csrf(page.text)
    response = client.post(
        "/setup", data={"password": "abcdefgh", "confirm": "abcdefgh", "csrf": token}
    )
    assert response.status_code == 400
    assert not auth.password_is_set()


@pytest.mark.parametrize("control", ["\x00", "\r", "\n"])
def test_setup_rejects_password_controls_without_setting_root(client: TestClient, control: str):
    page = client.get("/setup")
    token = _csrf(page.text)
    password = f"Good-pass-1{control}!"
    response = client.post(
        "/setup", data={"password": password, "confirm": password, "csrf": token}
    )
    assert response.status_code == 400
    assert not auth.password_is_set()


@pytest.mark.parametrize("control", ["\x00", "\r", "\n"])
def test_login_rejects_password_controls_without_verification(
    client: TestClient, tmp_path: Path, control: str
):
    hashed = auth._crypt("Good-pass-1!", "$6$testsalt")
    assert hashed
    (tmp_path / "etc/shadow").write_text(f"root:{hashed}:19000:0:99999:7:::\n", encoding="utf-8")
    page = client.get("/login")
    token = _csrf(page.text)
    response = client.post(
        "/login",
        data={"username": "root", "password": f"Good-pass-1{control}!", "csrf": token},
    )
    assert response.status_code == 400


def test_post_without_csrf_is_403(client: TestClient):
    client.get("/setup")
    response = client.post("/setup", data={"password": "a", "confirm": "a"})
    assert response.status_code == 403


def test_stale_parental_device_delete_checks_csrf_before_child_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from ezui.config import Config

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    monkeypatch.setattr("ezui.config.load", lambda: Config())
    monkeypatch.setattr(auth, "password_is_set", lambda: True)
    monkeypatch.setattr(
        "ezui.web.common.session_from",
        lambda _request: auth.Session(csrf="expected", user="root"),
    )
    import ezui.core.parental as parental

    class Guard:
        def __contains__(self, _child_id):
            pytest.fail("stale child lookup bypassed CSRF")

    monkeypatch.setattr(parental.control, "children", Guard())
    with TestClient(create_app()) as test:
        response = test.post(
            "/parental/not-a-child/action",
            data={"csrf": "wrong", "action": "name", "name": "Kid"},
        )
    assert response.status_code == 403


def test_foreign_origin_is_403(client: TestClient):
    response = client.post(
        "/setup",
        data={"password": "a", "confirm": "a", "csrf": "x"},
        headers={"Origin": "http://evil.example"},
    )
    assert response.status_code == 403


def test_async_settings_saves_do_not_leave_a_flash_for_the_next_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    session = auth.Session(csrf="expected", user="root")
    monkeypatch.setattr(auth, "password_is_set", lambda: True)
    monkeypatch.setattr("ezui.web.common.session_from", lambda _request: session)
    monkeypatch.setattr("ezui.web.settings.settings_core.change_password", lambda *_args: None)
    monkeypatch.setattr(
        "ezui.web.settings.settings_core.save_time",
        lambda *_args, **_kwargs: True,
    )
    app = create_app()
    with TestClient(app) as test:
        for route, data in (
            ("/settings/password", {"csrf": "expected", "current": "", "new": "Good-pass-1!"}),
            ("/settings/time", {"csrf": "expected", "timezone": "UTC", "week_start": "mon"}),
        ):
            response = test.post(route, data=data, headers={"X-EZUI-Submit": "1"})
            assert response.status_code == 200
            assert response.json()["ok"] is True
            assert session.flash is None


def test_404_has_luci_link(client: TestClient):
    response = client.get("/missing")
    assert response.status_code == 404
    assert "Open LuCI" in response.text
    assert ":8080/cgi-bin/luci/" in response.text


def test_api_toggle_without_login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    import ezui.core.parental as parental

    def set_mode(self, mode, leases):
        self.mode = mode

    monkeypatch.setattr(parental.Child, "set_mode", set_mode)
    kid = parental.Child.new("Kid")
    parental.control.children[kid.id] = kid
    app = create_app()
    with TestClient(app) as test:
        status = test.get("/api/parental/status")
        assert status.status_code == 200
        assert status.json()["children"][0]["name"] == "Kid"
        toggled = test.post(f"/api/parental/{kid.id}/toggle", json={"blocked": True})
        assert toggled.json()["children"][0]["manual_block"] is True
        explicit = test.post(f"/api/parental/{kid.id}/toggle", json={"blocked": True})
        assert explicit.status_code == 200
        assert explicit.json()["children"][0]["manual_block"] is True
        before_bad = test.get("/api/parental/status").json()["children"][0]["manual_block"]
        for bad in (
            {},
            {"blocked": "true"},
            {"blocked": None},
            {"blocked": []},
            {"blocked": 0},
            {"blocked": True, "extra": False},
        ):
            rejected = test.post(f"/api/parental/{kid.id}/toggle", json=bad)
            assert rejected.status_code == 400
        malformed = test.post(
            f"/api/parental/{kid.id}/toggle",
            content=b"{",
            headers={"Content-Type": "application/json"},
        )
        assert malformed.status_code == 400
        empty = test.post(
            f"/api/parental/{kid.id}/toggle",
            content=b"",
            headers={"Content-Type": "application/json"},
        )
        assert empty.status_code == 400
        non_json = test.post(
            f"/api/parental/{kid.id}/toggle",
            content=b"blocked=true",
            headers={"Content-Type": "text/plain"},
        )
        assert non_json.status_code == 400
        assert (
            test.post("/api/parental/not-a-child/toggle", json={"blocked": True}).status_code == 404
        )
        assert test.get("/api/parental/status").json()["children"][0]["manual_block"] is before_bad
        assert test.post(f"/api/parental/{kid.id}/toggle").status_code == 400
        assert test.get("/api/parental/status").json()["children"][0]["manual_block"] is before_bad
        assert test.post("/api/parental/global/toggle", json={"blocked": True}).status_code == 200
        assert (
            test.post("/api/parental/global/toggle", json={"blocked": True}).json()["block_all"]
            is True
        )
        assert (
            test.post("/api/parental/global/toggle", json={"blocked": "false"}).status_code == 400
        )
        assert test.post("/api/parental/global/toggle", json={}).status_code == 400
        assert test.post("/api/parental/global/toggle").status_code == 400
        assert test.get("/api/parental/status").json()["block_all"] is True
        assert (
            test.post(
                "/api/parental/global/toggle",
                json={"blocked": False},
                headers={"Origin": "http://evil.example"},
            ).status_code
            == 403
        )
        assert test.get("/api/parental/status").json()["block_all"] is True
        cleared = test.post("/api/parental/global/toggle", json={"blocked": False})
        assert cleared.status_code == 200 and cleared.json()["block_all"] is False
        blocked = test.post(
            "/quick-toggle/mode",
            data={"mode": "deny", "ids": kid.id},
            headers={"Origin": "http://evil.example"},
        )
        assert blocked.status_code == 403


def test_parental_policy_failure_exposes_saved_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    import ezui.core.parental as parental

    kid = parental.Child.new("Kid")
    parental.control.children[kid.id] = kid

    def fail(*_args, **_kwargs):
        raise parental.PolicyApplyError(
            kid.id,
            message="policy recovery",
            recovery_incomplete=True,
            saved=True,
            recovery_uncertain=False,
        )

    monkeypatch.setattr(parental.control, "set_mode", fail)
    app = create_app()
    with TestClient(app) as test:
        for path, kwargs in (
            ("/api/parental/global/toggle", {"json": {"blocked": True}}),
            (f"/api/parental/{kid.id}/toggle", {"json": {"blocked": True}}),
            ("/quick-toggle/mode", {"data": {"mode": "deny", "ids": kid.id}}),
        ):
            response = test.post(path, **kwargs)
            assert response.status_code == 503
            payload = response.json()
            assert payload["saved"] is True
            assert payload["recovery_uncertain"] is False
            assert payload["recovery_incomplete"] is True


def test_login_errors_are_warnings_below_the_form(client: TestClient, tmp_path: Path):
    hashed = auth._crypt("secret", "$6$testsalt")
    (tmp_path / "etc/shadow").write_text(f"root:{hashed}:19000:0:99999:7:::\n", encoding="utf-8")
    page = client.get("/login")
    token = _csrf(page.text)
    for form in (
        {"username": "", "password": ""},
        {"username": "root", "password": "wrong"},
    ):
        response = client.post("/login", data={**form, "csrf": token})
        assert response.status_code == 400
        text = response.text
        assert text.count("login-warning") == 1
        assert '<small class="err"' not in text
        assert text.index("</form>") < text.index("login-warning")
        warning = text[text.index("login-warning") :]
        assert "#warning" in warning


def test_login_cookie_and_rate_limit(client: TestClient, tmp_path: Path):
    hashed = auth._crypt("secret", "$6$testsalt")
    (tmp_path / "etc/shadow").write_text(f"root:{hashed}:19000:0:99999:7:::\n", encoding="utf-8")
    page = client.get("/login")
    assert "HttpOnly" in page.headers.get("set-cookie", "")
    assert "samesite=strict" in page.headers.get("set-cookie", "").lower()
    token = _csrf(page.text)
    for _ in range(5):
        bad = client.post(
            "/login",
            data={"username": "root", "password": "nope", "csrf": token},
        )
        assert bad.status_code == 400
    blocked = client.post(
        "/login",
        data={"username": "root", "password": "nope", "csrf": token},
    )
    assert blocked.status_code == 429


def test_devel_unauth_skips_login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    cfg = tmp_path / "etc" / "ezui"
    cfg.mkdir(parents=True)
    (cfg / "config.yaml").write_text("devel_unauth: true\n", encoding="utf-8")
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "headers": [],
    }
    sess = require_admin(Request(scope))
    assert sess.user == "root"
    check_csrf(sess, {})


@pytest.mark.parametrize(
    ("form", "key"),
    [({}, "enabled"), ({"enabled": "2"}, "enabled")],
    ids=["missing", "invalid"],
)
def test_adblock_flag_requires_explicit_supported_value(form, key):
    with pytest.raises(ValueError, match="not changed"):
        _flag(form.get(key))


def test_auth_pages_render_russian(client: TestClient, tmp_path: Path) -> None:
    client.cookies.set("ezui_lang", "ru")
    page = client.get("/setup")
    assert '<html lang="ru">' in page.text
    assert "Настройка пароля" in page.text
    token = _csrf(page.text)
    weak = client.post(
        "/setup", data={"password": "abcdefgh", "confirm": "abcdefgh", "csrf": token}
    )
    assert "Пароль не соответствует требованиям" in weak.text
    mismatch = client.post(
        "/setup", data={"password": "abcdefgh1!", "confirm": "different", "csrf": token}
    )
    assert "Пароли не совпадают" in mismatch.text
    missing = client.get("/missing")
    assert "Вернуться в EZUI" in missing.text

    hashed = auth._crypt("secret", "$6$testsalt")
    (tmp_path / "etc" / "shadow").write_text(
        f"root:{hashed}:19000:0:99999:7:::\n", encoding="utf-8"
    )
    login = client.get("/login")
    assert "Войти" in login.text
    token = _csrf(login.text)
    failed = client.post("/login", data={"username": "root", "password": "wrong", "csrf": token})
    assert "Не удалось войти" in failed.text
