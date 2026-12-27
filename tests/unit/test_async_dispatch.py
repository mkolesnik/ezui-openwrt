import threading

from ezui.main import create_app
from fastapi.testclient import TestClient


def test_blocking_json_action_does_not_hold_request_loop(tmp_path, monkeypatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    started = threading.Event()
    release = threading.Event()
    read_done = threading.Event()
    post_done = threading.Event()
    state = {"blocked": False}

    import ezui.web.api as api

    def set_all(child_ids: list[str], mode: str) -> None:
        assert child_ids == []
        started.set()
        if not release.wait(timeout=5):
            raise AssertionError("blocking action was not released")
        state["blocked"] = mode == "deny"

    def status() -> dict:
        read_done.set()
        return {"block_all": state["blocked"], "children": []}

    monkeypatch.setattr(api.parental.control, "set_mode", set_all)
    monkeypatch.setattr(api, "_status", status)
    app = create_app()
    responses = {}

    with TestClient(app) as client:

        def post() -> None:
            responses["post"] = client.post("/api/parental/global/toggle", json={"blocked": True})
            post_done.set()

        post_thread = threading.Thread(target=post)
        post_thread.start()
        assert started.wait(timeout=5)

        read_thread = threading.Thread(
            target=lambda: responses.setdefault("read", client.get("/api/parental/status"))
        )
        read_thread.start()
        assert read_done.wait(timeout=5)
        assert not post_done.is_set()

        release.set()
        post_thread.join(timeout=5)
        read_thread.join(timeout=5)
        repeated = client.post("/api/parental/global/toggle", json={"blocked": True})
        assert repeated.status_code == 200
        assert repeated.json()["block_all"] is True

    assert not post_thread.is_alive()
    assert not read_thread.is_alive()
    assert responses["read"].status_code == 200
    assert responses["post"].status_code == 200
    assert responses["post"].json()["block_all"] is True
    assert state["blocked"] is True


def test_blocking_csrf_does_not_hold_request_loop(tmp_path, monkeypatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    config_dir = tmp_path / "etc" / "ezui"
    config_dir.mkdir(parents=True)
    (config_dir / "config.yaml").write_text("devel_unauth: true\n", encoding="utf-8")

    import ezui.web.api as api
    import ezui.web.common as common
    import ezui.web.network as network

    csrf_started = threading.Event()
    release = threading.Event()
    read_done = threading.Event()

    def blocking_check(_sess, _form):
        csrf_started.set()
        if not release.wait(timeout=5):
            raise AssertionError("CSRF check was not released")

    def render(*_args, **_kwargs):
        from fastapi.responses import HTMLResponse

        return HTMLResponse("invalid", status_code=400)

    monkeypatch.setattr(common, "check_csrf", blocking_check)
    monkeypatch.setattr(network, "_render", render)

    def failed_save(*_args):
        raise ValueError("controlled failure")

    monkeypatch.setattr(network, "save_wan", failed_save)
    monkeypatch.setattr(api, "_status", lambda: read_done.set() or {"children": []})
    app = create_app()
    responses = {}

    with TestClient(app) as client:
        post_thread = threading.Thread(
            target=lambda: responses.setdefault(
                "post",
                client.post(
                    "/network/wan/action", data={"action": "connection", "proto": "static"}
                ),
            )
        )
        post_thread.start()
        assert csrf_started.wait(timeout=5)

        read_thread = threading.Thread(
            target=lambda: responses.setdefault("read", client.get("/api/parental/status"))
        )
        read_thread.start()
        assert read_done.wait(timeout=5)
        release.set()
        post_thread.join(timeout=5)
        read_thread.join(timeout=5)

    assert not post_thread.is_alive()
    assert not read_thread.is_alive()
    assert responses["read"].status_code == 200
    assert responses["post"].status_code == 400
