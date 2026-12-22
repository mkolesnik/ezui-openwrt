"""Unauthenticated quick parental controls for parents' phones."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from ezui.core import parental, uci
from ezui.web import async_submit, common
from ezui.web.common import templates

router = APIRouter()


def _rows() -> tuple[list[dict], str]:
    with parental.policy_ownership():
        all_mode = parental.control.all_mode
        children = list(parental.control.children.values())
    rows = []
    for kid in children:
        current = kid.status()
        rows.append(
            {
                "id": kid.id,
                "name": kid.name,
                "mode": kid.mode,
                "applied": kid.applied,
                "reason": current.reason,
                "blocked": current.blocked,
                "until": common.clock_text(current.until),
            }
        )
    return rows, all_mode


@router.get("/quick-toggle", response_class=HTMLResponse)
def page(request: Request):
    rows, all_mode = _rows()
    return templates.TemplateResponse(
        request,
        "quick_toggle.html",
        {
            "rows": rows,
            "all_mode": all_mode,
            "recovery_required": uci.recovery_required(),
        },
    )


@router.post("/quick-toggle/mode")
async def set_mode(request: Request):
    form = await request.form()
    ids = [str(value) for value in form.getlist("ids")]
    mode = str(form.get("mode") or "")
    try:
        await run_in_threadpool(parental.control.set_mode, ids, mode)
    except (ValueError, KeyError):
        return RedirectResponse("/quick-toggle", status_code=303)
    except parental.PolicyApplyError as exc:
        return JSONResponse(async_submit.policy_failure_payload(exc), status_code=503)
    return RedirectResponse("/quick-toggle", status_code=303)
