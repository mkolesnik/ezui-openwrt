"""Thin authenticated preparation and capability-scoped LAN reconnect routes."""

import hashlib

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from ezui.core import lan_transition
from ezui.core.auth import Session
from ezui.web import common
from ezui.web.common import templates

router = APIRouter()
PROTOCOL_PATHS = {
    "/network/reconnect/probe",
    "/network/reconnect/confirm",
    "/network/reconnect/status",
}


class Probe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-f0-9]{32}$")


class Authorization(Probe):
    capability: str = Field(min_length=40, max_length=64)


def owner(sess: Session) -> str:
    return hashlib.sha256(sess.csrf.encode()).hexdigest()


def allowed_origin(origin: str) -> bool:
    try:
        record = lan_transition.read()
        return bool(record and record.origin == origin)
    except (ValueError, RuntimeError):
        return False


@router.get("/network/reconnect/{change}")
def reconnect(change: str, request: Request, sess: Session = Depends(common.require_admin)):
    record = lan_transition.prepared(change, owner(sess))
    target = f"http://{record.new_ip}" + (f":{record.port}" if record.port != 80 else "")
    response = templates.TemplateResponse(
        request,
        "reconnect.html",
        {
            "csrf": sess.csrf,
            "transition": {
                "id": record.id,
                "proof": record.proof,
                "capability": record.capability,
                "target": target,
                "original": record.origin,
                "address": record.new_ip,
            },
        },
    )
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; "
        f"connect-src 'self' {target}; form-action 'self'; frame-ancestors 'none'"
    )
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/network/reconnect/{change}/activate")
async def activate(change: str, request: Request, sess: Session = Depends(common.require_admin)):
    form = dict(await request.form())
    await common.check_csrf_async(sess, form)
    return JSONResponse(
        await run_in_threadpool(lan_transition.activate, change, owner(sess)),
        headers={"Cache-Control": "no-store"},
    )


def _local_ip(request: Request) -> str:
    server = request.scope.get("server")
    return server[0] if server else ""


@router.post("/network/reconnect/probe")
def probe(body: Probe, request: Request):
    return _protocol(
        lambda: lan_transition.probe(
            body.id,
            request.headers.get("origin", ""),
            _local_ip(request),
        )
    )


@router.post("/network/reconnect/confirm")
def confirm(body: Authorization, request: Request):
    return _protocol(
        lambda: lan_transition.confirm(
            body.id,
            body.capability,
            request.headers.get("origin", ""),
            _local_ip(request),
        )
    )


@router.post("/network/reconnect/status")
def status(body: Authorization, request: Request):
    return _protocol(
        lambda: lan_transition.status(
            body.id,
            body.capability,
            request.headers.get("origin", ""),
        )
    )


def _protocol(action):
    try:
        result = action()
    except (PermissionError, ValueError, RuntimeError):
        return JSONResponse(
            {"error": "LAN transition is unavailable"},
            status_code=403,
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(result, headers={"Cache-Control": "no-store"})
