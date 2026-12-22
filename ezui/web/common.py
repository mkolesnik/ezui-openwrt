"""Shared template helpers and form parsing."""

import hmac
from pathlib import Path
from typing import TypeVar

from fastapi import Request
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context
from pydantic import BaseModel, ValidationError
from starlette.concurrency import run_in_threadpool

from ezui import config as config_module
from ezui import i18n
from ezui.core import auth
from ezui.core.run import CommandError

T = TypeVar("T", bound=BaseModel)


def zone_display_name(name: str) -> str:
    if name == "wan":
        return i18n.t(i18n.current_lang(), "zone.wan")
    if name == "lan":
        return i18n.t(i18n.current_lang(), "zone.lan")
    if name == "tailscale":
        return i18n.t(i18n.current_lang(), "zone.tailscale")
    return name


def clock_text(minutes: int | None) -> str | None:
    if minutes is None:
        return None
    if minutes == 1440:
        return "24:00"
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


templates = Jinja2Templates(directory=str(Path(__file__).resolve().parents[1] / "templates"))


def luci_url(request: Request) -> str:
    host = request.headers.get("host", "127.0.0.1").split(":")[0]
    return f"http://{host}:{config_module.load().luci_port}/cgi-bin/luci/"


def session_from(request: Request) -> auth.Session | None:
    return auth.get(request.cookies.get("ezui_session"))


class Redirect(Exception):
    def __init__(self, url: str):
        self.url = url


def require_admin(request: Request) -> auth.Session:
    if config_module.load().devel_unauth:
        return auth.Session(csrf="dev", user="root")
    if not auth.password_is_set():
        raise Redirect("/setup")
    sess = session_from(request)
    if sess is None or not sess.user:
        raise Redirect("/login")
    return sess


def check_csrf(sess: auth.Session, form: dict) -> None:
    if config_module.load().devel_unauth:
        return
    sent = str(form.get("csrf") or "")
    if not hmac.compare_digest(sent, sess.csrf):
        raise PermissionError("bad csrf")


async def check_csrf_async(sess: auth.Session, form: dict) -> None:
    await run_in_threadpool(check_csrf, sess, form)


def parse_form(form: dict, model: type[T]) -> tuple[T | None, dict[str, str], dict]:
    values = {key: form.get(key) for key in form.keys()}
    try:
        return model.model_validate(form), {}, values
    except ValidationError as exc:
        errors: dict[str, str] = {}
        for err in exc.errors():
            loc = err["loc"]
            name = str(loc[0]) if loc else "form"
            errors[name] = err["msg"].removeprefix("Value error, ")
        return None, errors, values


def exc_message(exc: Exception) -> str:
    """Safe command context or field-dict validation detail."""
    if isinstance(exc, CommandError):
        return f"{Path(exc.argv0).name} failed. Check router service state and retry."
    if isinstance(exc, ValueError) and exc.args and isinstance(exc.args[0], dict):
        parts = [f"{key}: {value}" for key, value in exc.args[0].items()]
        return "; ".join(parts) or "invalid form"
    return str(exc)


def flash(sess: auth.Session, text: str) -> None:
    sess.flash = text


def pop_flash(sess: auth.Session | None) -> str | None:
    if sess is None or not sess.flash:
        return None
    text = sess.flash
    sess.flash = None
    return text


templates.env.globals["luci_url"] = luci_url
templates.env.globals["page_csrf"] = lambda request: (
    session_from(request).csrf if session_from(request) else ""
)
templates.env.globals["page_flash"] = lambda request: pop_flash(session_from(request))


def server_now() -> int:
    import time

    return int(time.time() * 1000)


def asset_v() -> str:
    css = Path(__file__).resolve().parents[1] / "static" / "style.css"
    try:
        return str(int(css.stat().st_mtime))
    except OSError:
        return "0"


templates.env.globals["server_now"] = server_now
templates.env.globals["asset_v"] = asset_v
templates.env.globals["zone_display_name"] = zone_display_name


def _current_lang(request=None) -> str:
    state_lang = getattr(getattr(request, "state", None), "lang", None)
    return state_lang or i18n.current_lang()


@pass_context
def _translate(context, key: str, **params) -> str:
    return i18n.t(_current_lang(context.get("request")), key, **params)


@pass_context
def _translate_message(context, text: str) -> str:
    return i18n.message(_current_lang(context.get("request")), text)


templates.env.globals["t"] = _translate
templates.env.globals["tm"] = _translate_message
templates.env.globals["current_lang"] = _current_lang
