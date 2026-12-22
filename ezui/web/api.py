"""Home Assistant JSON API. Open on the LAN. No admin cookie."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool, ValidationError
from starlette.concurrency import run_in_threadpool

from ezui.core import parental
from ezui.web import async_submit, common

router = APIRouter()


class ToggleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    blocked: StrictBool


async def _toggle_request(request: Request) -> bool:
    """Require one explicit strict JSON state; never invert stored state."""
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise ValueError("blocked must be a boolean JSON field")
    raw = await request.body()
    if not raw.strip():
        raise ValueError("blocked must be a boolean JSON field")
    try:
        return ToggleBody.model_validate_json(raw).blocked
    except (ValueError, ValidationError) as exc:
        raise ValueError("blocked must be a boolean JSON field") from exc


def _status() -> dict:
    with parental.policy_ownership():
        kids = list(parental.control.children.values())
        children = []
        for kid in kids:
            current = kid.status()
            children.append(
                {
                    "id": kid.id,
                    "name": kid.name,
                    "blocked": current.blocked,
                    "reason": current.reason,
                    "until": common.clock_text(current.until),
                    "applied": kid.applied,
                    "manual_block": kid.mode == "deny" and kid.applied,
                }
            )
        block_all = bool(kids) and all(kid.mode == "deny" and kid.applied for kid in kids)
    return {"block_all": block_all, "children": children}


def _json(body: dict, status: int = 200) -> JSONResponse:
    response = JSONResponse(body, status_code=status)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/api/parental/status")
def status():
    return _json(_status())


@router.post("/api/parental/global/toggle")
async def global_toggle(request: Request):
    try:
        requested = await _toggle_request(request)
    except ValueError as exc:
        return _json({"error": str(exc)}, 400)

    def action():
        with parental.policy_ownership():
            ids = list(parental.control.children)
        parental.control.set_mode(ids, "deny" if requested else "schedule")
        return _status()

    try:
        return _json(await run_in_threadpool(action))
    except parental.PolicyApplyError as exc:
        return _json(async_submit.policy_failure_payload(exc), 503)


@router.post("/api/parental/{child_id}/toggle")
async def toggle(child_id: str, request: Request):
    try:
        requested = await _toggle_request(request)
    except ValueError as exc:
        return _json({"error": str(exc)}, 400)

    def action():
        try:
            parental.control.set_mode([child_id], "deny" if requested else "schedule")
        except KeyError:
            return None
        return _status()

    try:
        result = await run_in_threadpool(action)
    except parental.PolicyApplyError as exc:
        return _json(async_submit.policy_failure_payload(exc), 503)
    return _json(result) if result is not None else _json({"error": "not found"}, 404)
