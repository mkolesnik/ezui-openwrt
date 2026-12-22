"""Parental control pages."""

import json
from dataclasses import replace

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from starlette.concurrency import run_in_threadpool

from ezui.core import parental, uci
from ezui.core.auth import Session
from ezui.core.parental import Child, Device, Window
from ezui.core.text import has_control
from ezui.web import async_submit, common
from ezui.web.common import templates

router = APIRouter()

_DAY_ORDER_MON = [0, 1, 2, 3, 4, 5, 6]
_DAY_ORDER_SUN = [6, 0, 1, 2, 3, 4, 5]


class ScheduleRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: list[int] = Field(min_length=1)
    start: StrictStr = Field(min_length=1)
    end: StrictStr = Field(min_length=1)


class DeviceRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: StrictStr = ""
    mac: StrictStr | None = ""
    hostname: StrictStr | None = ""
    match: StrictStr = "mac"


def _json_rows(raw: str, row_type: type[BaseModel]) -> list[dict]:
    rows = json.loads(raw)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Expected a list of child settings rows")
    return [row_type.model_validate(row).model_dump() for row in rows]


def _validated_schedule_rows(raw: str) -> list[dict]:
    rows = _json_rows(raw, ScheduleRow)
    for row in rows:
        days = row["days"]
        if len(set(days)) != len(days) or any(day not in range(7) for day in days):
            raise ValueError("bad schedule days")
        try:
            Window.parse(row["start"], row["end"])
        except ValueError:
            raise ValueError("bad schedule time") from None
    return rows


def _devices_from_json(raw: str) -> list[Device]:
    devices: list[Device] = []
    if not raw:
        return devices
    for row in _json_rows(raw, DeviceRow):
        match = row["match"] or "mac"
        devices.append(
            Device(
                label=row["label"],
                match=match,
                mac=row["mac"] or None,
                hostname=row["hostname"] or None,
            )
        )
    return devices


def _pool_devices() -> list[dict]:
    from ezui.core import devices as devices_core

    taken_macs: set[str] = set()
    taken_hosts: set[str] = set()
    for kid in parental.control.children.values():
        for device in kid.devices:
            if device.mac:
                taken_macs.add(device.mac.lower())
            if device.hostname:
                taken_hosts.add(device.hostname.lower())
    rows = []
    for row in devices_core.list_devices():
        mac = row["mac"]
        if mac.lower() in taken_macs:
            continue
        hostname = str(row.get("hostname") or "")
        if hostname and hostname.lower() in taken_hosts:
            continue
        rows.append(
            {
                "mac": mac,
                "ip": row["ip"],
                "hostname": hostname,
                "ago": row["ago"],
                "last_seen": row.get("last_seen", 0),
                "iot": row["iot"],
                "category": row.get("category") or "",
                "label": row.get("label") or "",
                "in_range": row.get("in_range", True),
                "randomized": row["randomized"],
            }
        )
    return rows


def _children() -> list[dict]:
    children = []
    for kid in parental.control.children.values():
        current = kid.status()
        rows = parental.schedule_to_rows(kid.schedule)
        children.append(
            {
                "child": kid,
                "mode": kid.mode,
                "applied": kid.applied,
                "reason": current.reason,
                "blocked": current.blocked,
                "until": common.clock_text(current.until),
                "time_rows": rows,
            }
        )
    return children


@router.get("/parental", response_class=HTMLResponse)
def parental_page(request: Request, sess: Session = Depends(common.require_admin)):
    from ezui import config as config_module

    cfg = config_module.load()
    week_start = cfg.week_start
    day_order = _DAY_ORDER_SUN if week_start == "sun" else _DAY_ORDER_MON
    with parental.policy_ownership():
        children = _children()
        pool = _pool_devices()
        all_mode = parental.control.all_mode
    return templates.TemplateResponse(
        request,
        "parental.html",
        {
            "children": children,
            "recovery_required": uci.recovery_required(),
            "pool": pool,
            "day_order": day_order,
            "all_mode": all_mode,
            "week_start": week_start,
            "csrf": sess.csrf,
            "error": "",
        },
    )


@router.post("/parental")
async def create_child(request: Request, sess: Session = Depends(common.require_admin)):
    form = {key: value for key, value in (await request.form()).items()}
    await common.check_csrf_async(sess, form)
    raw_name = str(form.get("name") or "")
    name = raw_name if raw_name.strip() or has_control(raw_name) else "Child"
    try:
        draft = parental.Child.new(name)
        schedule = draft.schedule
        sched_raw = str(form.get("schedule_json") or "")
        if sched_raw:
            schedule = parental.schedule_from_rows(_validated_schedule_rows(sched_raw))
        devices = _devices_from_json(str(form.get("devices_json") or ""))
        candidate = replace(draft, devices=devices, schedule=schedule)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return await _save_child(candidate, f"/parental/{candidate.id}")


async def _save_child(candidate: Child, location: str):
    try:
        await run_in_threadpool(parental.control.save_child, candidate)
    except parental.PolicyApplyError as exc:
        payload = async_submit.policy_failure_payload(exc)
        payload["child_id"] = exc.child_id
        return JSONResponse(payload, status_code=503)
    return RedirectResponse(location, status_code=303)


@router.post("/parental/mode")
async def set_mode(request: Request, sess: Session = Depends(common.require_admin)):
    form = await request.form()
    await common.check_csrf_async(sess, form)
    ids = [str(value) for value in form.getlist("ids")]
    mode = str(form.get("mode") or "")
    try:
        await run_in_threadpool(parental.control.set_mode, ids, mode)
    except (ValueError, KeyError):
        return RedirectResponse("/parental", status_code=303)
    except parental.PolicyApplyError as exc:
        return JSONResponse(async_submit.policy_failure_payload(exc), status_code=503)
    return RedirectResponse("/parental", status_code=303)


@router.post("/parental/{child_id}")
async def save_child(
    child_id: str, request: Request, sess: Session = Depends(common.require_admin)
):
    form = {key: value for key, value in (await request.form()).items()}
    await common.check_csrf_async(sess, form)
    sched_raw = str(form.get("schedule_json") or "")
    dev_raw = str(form.get("devices_json") or "")
    try:
        schedule = (
            parental.schedule_from_rows(_validated_schedule_rows(sched_raw)) if sched_raw else None
        )
        devices = _devices_from_json(dev_raw) if dev_raw else None
        raw_name = str(form.get("name") or "")
        updated = await run_in_threadpool(
            parental.control.update_child,
            child_id,
            name=(raw_name if raw_name.strip() or has_control(raw_name) else None),
            schedule=schedule,
            devices=devices,
        )
    except parental.PolicyApplyError as exc:
        return JSONResponse(async_submit.policy_failure_payload(exc), status_code=503)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    if updated is None:
        return RedirectResponse("/parental", status_code=303)
    return RedirectResponse(f"/parental#{child_id}", status_code=303)


@router.post("/parental/{child_id}/delete")
async def delete_child(
    child_id: str, request: Request, sess: Session = Depends(common.require_admin)
):
    form = {key: value for key, value in (await request.form()).items()}
    await common.check_csrf_async(sess, form)
    try:
        await run_in_threadpool(parental.control.delete_child, child_id)
    except parental.PolicyApplyError as exc:
        return JSONResponse(async_submit.policy_failure_payload(exc), status_code=503)
    return RedirectResponse("/parental", status_code=303)
