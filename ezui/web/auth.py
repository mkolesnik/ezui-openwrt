"""Login, first-run password, and logout."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field, model_validator
from starlette.concurrency import run_in_threadpool

from ezui.core import auth
from ezui.web import common
from ezui.web.common import templates

router = APIRouter()


class LoginForm(BaseModel):
    model_config = {"extra": "ignore"}

    username: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=128)
    csrf: str = ""


class SetupForm(BaseModel):
    model_config = {"extra": "ignore"}

    password: str = Field(min_length=8, max_length=128)
    confirm: str = ""
    csrf: str = ""

    @model_validator(mode="after")
    def same(self) -> "SetupForm":
        if self.password != self.confirm:
            raise ValueError("passwords do not match")
        auth.validate_new_password(self.password)
        return self


def _ensure_session(request: Request) -> tuple[auth.Session, str, bool]:
    token = request.cookies.get("ezui_session")
    sess = auth.get(token)
    created = False
    if sess is None:
        token = auth.create(None)
        sess = auth.get(token)
        created = True
    assert sess is not None and token is not None
    return sess, token, created


def _page(request: Request, name: str, status: int, **extra) -> HTMLResponse:
    sess, token, created = _ensure_session(request)
    context = {
        "csrf": sess.csrf,
        "errors": extra.get("errors") or {},
        "values": extra.get("values") or {},
    }
    response = templates.TemplateResponse(request, name, context, status_code=status)
    if created:
        response.set_cookie("ezui_session", token, httponly=True, samesite="strict", path="/")
    return response


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    if not auth.password_is_set():
        return RedirectResponse("/setup", status_code=303)
    return _page(request, "login.html", 200)


def _form_dict(form) -> dict:
    return {key: form.get(key) for key in form.keys()}


@router.post("/login")
async def login_post(request: Request):
    if not await run_in_threadpool(auth.password_is_set):
        return RedirectResponse("/setup", status_code=303)
    ip = request.client.host if request.client else "?"
    if await run_in_threadpool(auth.login_blocked, ip):
        return HTMLResponse("too many attempts", status_code=429)
    sess, token, created = await run_in_threadpool(_ensure_session, request)
    form = _form_dict(await request.form())
    try:
        await common.check_csrf_async(sess, form)
    except PermissionError:
        return HTMLResponse("bad csrf", status_code=403)
    parsed, errors, values = common.parse_form(form, LoginForm)
    if parsed is None or not await run_in_threadpool(auth.verify, parsed.username, parsed.password):
        await run_in_threadpool(auth.login_failed, ip)
        response = templates.TemplateResponse(
            request,
            "login.html",
            {
                "csrf": sess.csrf,
                "errors": errors or {"form": "login failed"},
                "values": values,
            },
            status_code=400,
        )
        if created:
            response.set_cookie("ezui_session", token, httponly=True, samesite="strict", path="/")
        return response
    await run_in_threadpool(auth.destroy, token)
    new_token = await run_in_threadpool(auth.create, parsed.username)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie("ezui_session", new_token, httponly=True, samesite="strict", path="/")
    return response


@router.get("/setup", response_class=HTMLResponse)
def setup_form(request: Request):
    if auth.password_is_set():
        return HTMLResponse("not found", status_code=404)
    return _page(request, "setup.html", 200)


@router.post("/setup")
async def setup_post(request: Request):
    if await run_in_threadpool(auth.password_is_set):
        return HTMLResponse("not found", status_code=404)
    ip = request.client.host if request.client else "?"
    if await run_in_threadpool(auth.login_blocked, ip):
        return HTMLResponse("too many attempts", status_code=429)
    sess, token, created = await run_in_threadpool(_ensure_session, request)
    form = _form_dict(await request.form())
    try:
        await common.check_csrf_async(sess, form)
    except PermissionError:
        return HTMLResponse("bad csrf", status_code=403)
    parsed, errors, values = common.parse_form(form, SetupForm)
    if parsed is None:
        response = templates.TemplateResponse(
            request,
            "setup.html",
            {"csrf": sess.csrf, "errors": errors, "values": {}},
            status_code=400,
        )
        if created:
            response.set_cookie("ezui_session", token, httponly=True, samesite="strict", path="/")
        return response
    await run_in_threadpool(auth.set_root_password, parsed.password)
    await run_in_threadpool(auth.destroy, token)
    new_token = await run_in_threadpool(auth.create, "root")
    response = RedirectResponse("/", status_code=303)
    response.set_cookie("ezui_session", new_token, httponly=True, samesite="strict", path="/")
    return response


@router.post("/logout")
async def logout(request: Request):
    sess = await run_in_threadpool(common.session_from, request)
    form = _form_dict(await request.form())
    if sess is not None:
        try:
            await common.check_csrf_async(sess, form)
        except PermissionError:
            return HTMLResponse("bad csrf", status_code=403)
    await run_in_threadpool(auth.destroy, request.cookies.get("ezui_session"))
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie("ezui_session", path="/")
    return response
