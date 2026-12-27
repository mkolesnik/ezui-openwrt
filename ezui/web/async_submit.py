"""JSON responses for in-page actions and saves (X-EZUI-Submit)."""

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from ezui.core.application import ApplicationError
from ezui.core.parental import PolicyApplyError
from ezui.web.common import templates


def wants_async(request: Request) -> bool:
    return request.headers.get("x-ezui-submit", "").lower() == "1"


def submit_ok(request: Request, redirect: str, message: str | None = None) -> Response:
    if wants_async(request):
        payload: dict = {"ok": True, "redirect": redirect}
        if message:
            payload["message"] = message
        return JSONResponse(payload)
    return RedirectResponse(redirect, status_code=303)


def submit_error(request: Request, message: str, html: Response | None = None) -> Response:
    if wants_async(request):
        return JSONResponse({"ok": False, "error": message}, status_code=400)
    if html is not None:
        return html
    return HTMLResponse(message, status_code=400)


def policy_failure_payload(error: PolicyApplyError) -> dict:
    return {
        "error": str(error),
        "recovery_incomplete": error.recovery_incomplete,
        "saved": error.saved,
        "recovery_uncertain": error.recovery_uncertain,
    }


def application_failure(
    request: Request, csrf: str, error: ApplicationError, retry: str, inspect: str
) -> Response:
    message = str(error)
    if error.recovery_incomplete:
        if error.recovery_uncertain:
            message = (
                "Some settings may have been saved, but recovery is incomplete. "
                "Check the router before retrying."
            )
        elif error.saved:
            message = (
                "Some settings were saved but could not be fully applied. "
                "Check the router before retrying."
            )
        elif getattr(error, "action", "") == "firewall runtime recovery":
            message = (
                "Settings were not saved, and the previous running state could not be restored. "
                "Check the router before retrying."
            )
        else:
            message = (
                "Settings were not saved, and recovery is incomplete. "
                "Check the router before retrying."
            )
    payload = {
        "ok": False,
        "saved": error.saved,
        "error": message,
        "recovery_incomplete": error.recovery_incomplete,
        "recovery_uncertain": error.recovery_uncertain,
        "retry": retry if error.saved and not error.recovery_incomplete else None,
        "inspect": inspect,
    }
    if wants_async(request) or request.url.path.startswith("/api/"):
        return JSONResponse(payload, status_code=503)
    return templates.TemplateResponse(
        request, "application_failed.html", {**payload, "csrf": csrf}, status_code=503
    )
