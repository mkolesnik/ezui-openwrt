"""App factory."""

import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from ezui import i18n
from ezui.core import system
from ezui.core.application import ApplicationError
from ezui.web import common
from ezui.web.adblock import router as adblock_router
from ezui.web.api import router as api_router
from ezui.web.auth import router as auth_router
from ezui.web.common import Redirect, templates
from ezui.web.dashboard import router as dashboard_router
from ezui.web.firewall import router as firewall_router
from ezui.web.network import router as network_router
from ezui.web.parental import router as parental_router
from ezui.web.quick_toggle import router as quick_router
from ezui.web.reconnect import router as reconnect_router
from ezui.web.security import GuardMiddleware
from ezui.web.settings import router as settings_router


def create_app(start_tick: bool = False) -> FastAPI:
    app = FastAPI(title="EZUI")
    app.add_middleware(GuardMiddleware)

    @app.middleware("http")
    async def _language(request: Request, call_next):
        lang = i18n.resolve_lang(
            request.cookies.get("ezui_lang"), request.headers.get("accept-language")
        )
        request.state.lang = lang
        token = i18n.set_lang(lang)
        try:
            response = await call_next(request)
            if response.headers.get("content-type", "").startswith("text/html"):
                response.headers["Content-Language"] = lang
                vary = response.headers.get("Vary")
                response.headers["Vary"] = ", ".join(
                    part for part in (vary, "Cookie", "Accept-Language") if part
                )
            return response
        finally:
            i18n.reset_lang(token)

    static = str(Path(__file__).resolve().parent / "static")
    app.mount("/static", StaticFiles(directory=static), name="static")
    app.include_router(auth_router)
    app.include_router(dashboard_router)
    app.include_router(network_router)
    app.include_router(reconnect_router)
    app.include_router(firewall_router)
    app.include_router(adblock_router)
    app.include_router(parental_router)
    app.include_router(settings_router)
    app.include_router(quick_router)
    app.include_router(api_router)
    if start_tick:
        import threading

        from ezui.core import feeds, parental, probes, sshkeys, updater

        parental.control.load()
        feeds.ensure_catalog_daemon()
        threading.Thread(target=parental.loop, daemon=True).start()
        threading.Thread(target=probes.loop, daemon=True, name="ezui-probes").start()
        threading.Thread(target=sshkeys.expiry_loop, daemon=True).start()
        threading.Thread(target=updater.loop, daemon=True, name="ezui-updater").start()

    @app.get("/healthz")
    def healthz(request: Request) -> JSONResponse:
        identity = system.boot_id()
        value = {
            "ok": True,
            "ready": bool(identity),
            "service": "ezui",
            "boot": identity,
        }
        # PID evidence is opt-in so the stable machine-readiness contract stays
        # unchanged for ordinary health checks.
        if request.query_params.get("service_restart"):
            value["pid"] = os.getpid()
        return JSONResponse(value, headers={"Cache-Control": "no-store"})

    @app.exception_handler(PermissionError)
    def _csrf(_request: Request, _exc: PermissionError):
        return HTMLResponse("bad csrf", status_code=403)

    @app.exception_handler(ApplicationError)
    def _application(request: Request, exc: ApplicationError):
        from ezui.web import async_submit

        path = request.url.path
        if path.startswith("/quick-toggle"):
            return templates.TemplateResponse(
                request,
                "quick_application_failed.html",
                {
                    "error": (
                        "Parental controls could not apply the change. "
                        "Open the full page and try again."
                    )
                },
                status_code=503,
            )
        # Other subsystems translate their component/partial-save context at
        # the route.
        if path.startswith("/adblock"):
            sess = common.session_from(request)
            return async_submit.application_failure(
                request, sess.csrf if sess else "dev", exc, "/adblock/restart", "/adblock"
            )
        return async_submit.application_failure(request, "", exc, "", "/")

    @app.exception_handler(Redirect)
    def _redirect(_request: Request, exc: Redirect):
        return RedirectResponse(exc.url, status_code=303)

    @app.exception_handler(StarletteHTTPException)
    def _http(request: Request, exc: StarletteHTTPException):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
        return templates.TemplateResponse(
            request,
            "error.html",
            {
                "status": exc.status_code,
                "message": str(exc.detail),
                "luci": common.luci_url(request),
            },
            status_code=exc.status_code,
        )

    return app
