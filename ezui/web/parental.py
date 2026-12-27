"""Parental control pages."""

import json
from dataclasses import replace

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from starlette.concurrency import run_in_threadpool

from ezui.core import parental, uci
from ezui.core.auth import Session
from ezui.core.parental import Device, Window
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


def _checked_schedule_rows(rows: list[dict]) -> list[dict]:
    for row in rows:
        days = row["days"]
        if len(set(days)) != len(days) or any(day not in range(7) for day in days):
            raise ValueError("bad schedule days")
        try:
            Window.parse(row["start"], row["end"])
        except ValueError:
            raise ValueError("bad schedule time") from None
    return rows


def _validated_schedule_rows(raw: str) -> list[dict]:
    return _checked_schedule_rows(_json_rows(raw, ScheduleRow))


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


def _device_ip_index(rows: list[dict]) -> tuple[dict[str, str], dict[str, str]]:
    by_mac: dict[str, str] = {}
    by_host: dict[str, str] = {}
    for row in rows:
        ip = str(row.get("ip") or "").strip()
        if not ip:
            continue
        mac = str(row.get("mac") or "").strip().lower()
        if mac:
            by_mac.setdefault(mac, ip)
        hostname = str(row.get("hostname") or "").strip().lower()
        if hostname:
            by_host.setdefault(hostname, ip)
    return by_mac, by_host


def _device_ip(device: Device, by_mac: dict[str, str], by_host: dict[str, str]) -> str:
    if device.match == "mac" and device.mac:
        return by_mac.get(device.mac.lower(), "")
    if device.hostname:
        return by_host.get(device.hostname.lower(), "")
    return ""


def _pool_devices(devices: list[dict]) -> list[dict]:
    taken_macs: set[str] = set()
    taken_hosts: set[str] = set()
    for kid in parental.control.children.values():
        for device in kid.devices:
            if device.mac:
                taken_macs.add(device.mac.lower())
            if device.hostname:
                taken_hosts.add(device.hostname.lower())
    rows = []
    for row in devices:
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
                "in_range": row.get("in_range", True),
                "randomized": row["randomized"],
            }
        )
    return rows


def _children(devices: list[dict]) -> list[dict]:
    by_mac, by_host = _device_ip_index(devices)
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
                "device_rows": [
                    {
                        "label": device.label,
                        "mac": device.mac or "",
                        "hostname": device.hostname or "",
                        "match": device.match,
                        "ip": _device_ip(device, by_mac, by_host),
                    }
                    for device in kid.devices
                ],
            }
        )
    return children


@router.get("/parental", response_class=HTMLResponse)
def parental_page(request: Request, sess: Session = Depends(common.require_admin)):
    from ezui import config as config_module

    cfg = config_module.load()
    week_start = cfg.week_start
    day_order = _DAY_ORDER_SUN if week_start == "sun" else _DAY_ORDER_MON
    from ezui.core import devices as devices_core

    with parental.policy_ownership():
        devices = devices_core.list_devices()
        children = _children(devices)
        pool = _pool_devices(devices)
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


def _posted_schedule(posted, prefix: str = "") -> dict:
    days_raw = posted.getlist(f"{prefix}days")
    try:
        days = [int(str(item)) for item in days_raw]
    except ValueError as exc:
        raise ValueError("bad schedule days") from exc
    row = ScheduleRow.model_validate(
        {
            "days": days,
            "start": str(posted.get(f"{prefix}start") or ""),
            "end": str(posted.get(f"{prefix}end") or ""),
        }
    ).model_dump()
    return _checked_schedule_rows([row])[0]


def _posted_device(posted) -> dict:
    return DeviceRow.model_validate(
        {
            "label": str(posted.get("label") or ""),
            "mac": str(posted.get("mac") or ""),
            "hostname": str(posted.get("hostname") or ""),
            "match": str(posted.get("match") or "mac"),
        }
    ).model_dump()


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
        return async_submit.submit_error(request, str(exc))
    try:
        await run_in_threadpool(parental.control.save_child, candidate)
    except parental.PolicyApplyError as exc:
        payload = async_submit.policy_failure_payload(exc)
        payload["child_id"] = exc.child_id
        return JSONResponse(payload, status_code=503)
    return async_submit.submit_ok(request, f"/parental#{candidate.id}")


@router.post("/parental/mode")
async def set_mode(request: Request, sess: Session = Depends(common.require_admin)):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    await common.check_csrf_async(sess, form)
    ids = [str(value) for value in posted.getlist("ids")]
    mode = str(posted.get("mode") or "")
    try:
        await run_in_threadpool(parental.control.set_mode, ids, mode)
    except (ValueError, KeyError) as exc:
        return async_submit.submit_error(request, str(exc))
    except parental.PolicyApplyError as exc:
        return JSONResponse(async_submit.policy_failure_payload(exc), status_code=503)
    return async_submit.submit_ok(request, "/parental")


@router.post("/parental/{child_id}/action")
async def child_action(
    child_id: str, request: Request, sess: Session = Depends(common.require_admin)
):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    await common.check_csrf_async(sess, form)
    action = str(form.get("action") or "")
    try:
        if action == "name":
            result = await run_in_threadpool(
                parental.control.rename_child, child_id, str(form.get("name") or "")
            )
        elif action == "schedule_add":
            row = _posted_schedule(posted)
            result = await run_in_threadpool(
                parental.control.add_schedule_window,
                child_id,
                row["days"],
                row["start"],
                row["end"],
            )
        elif action == "schedule_edit":
            old = _posted_schedule(posted, "old_")
            row = _posted_schedule(posted)
            result = await run_in_threadpool(
                parental.control.update_schedule_window,
                child_id,
                old["days"],
                old["start"],
                old["end"],
                row["days"],
                row["start"],
                row["end"],
            )
        elif action == "schedule_delete":
            row = _posted_schedule(posted)
            result = await run_in_threadpool(
                parental.control.delete_schedule_window,
                child_id,
                row["days"],
                row["start"],
                row["end"],
            )
        elif action in {"device_add", "device_remove"}:
            device = _posted_device(posted)
            method = (
                parental.control.add_device
                if action == "device_add"
                else parental.control.remove_device
            )
            result = await run_in_threadpool(
                method,
                child_id,
                label=device["label"],
                match=device["match"],
                mac=device["mac"] or "",
                hostname=device["hostname"] or "",
            )
        else:
            raise ValueError("unknown child action")
    except parental.PolicyApplyError as exc:
        return JSONResponse(async_submit.policy_failure_payload(exc), status_code=503)
    except (ValueError, TypeError) as exc:
        return async_submit.submit_error(request, str(exc))
    if result is None:
        return async_submit.submit_error(
            request, "This child no longer exists. Reload the page and try again."
        )
    return async_submit.submit_ok(request, f"/parental#{child_id}")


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
    return async_submit.submit_ok(request, "/parental")
