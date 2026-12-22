"""Admin home."""

import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from ezui.core import adblock as adblock_core
from ezui.core import devices as devices_core
from ezui.core import settings as settings_core
from ezui.core import system, updater
from ezui.core import tailscale as tailscale_core
from ezui.core.auth import Session
from ezui.core.network import logic as network_logic
from ezui.web import common
from ezui.web.common import Redirect, templates

router = APIRouter()


def iface_uptimes(names: list[str]) -> dict[str, int | None]:
    return {name: system.iface_uptime(name) for name in names}


def _payload() -> dict:
    return system.snapshot()


def _devices() -> list[dict]:
    """Dashboard device rows; pin state needs both the sighting and a reservation."""
    pinned = devices_core.pinned_ips()
    rows = devices_core.list_devices()
    for row in rows:
        row["pinned"] = row["in_range"] and row["ip"] in pinned
    return rows


def _update_status_auth(request: Request) -> Session:
    try:
        return common.require_admin(request)
    except Redirect:
        operation = request.headers.get("x-ezui-update-operation", "")
        token = request.headers.get("x-ezui-update-token", "")
        if updater.authorize(operation, token):
            return Session(csrf="", user="root")
        raise


@router.get("/", response_class=HTMLResponse)
def home(request: Request, sess: Session = Depends(common.require_admin)):
    info = _payload()
    rates = {row["name"]: row for row in info["ifaces"]}
    cards = network_logic.network_cards()
    ts = tailscale_core.status(timeout=2)
    if ts.get("enabled"):
        cards.insert(
            next((index + 1 for index, card in enumerate(cards) if card.get("name") == "wan"), 0),
            {
                "name": "tailscale",
                "kind": "tailscale",
                "proto": "tailscale",
                "device": tailscale_core.DEVICE,
                "member_ports": [],
                "tagged_ports": [],
                "ports": {},
                "ipaddr": ts.get("ip") or "",
                "prefix": 32,
                "zone": "tailscale",
                "vid": "",
                "tailscale": ts,
            },
        )
    for card in cards:
        parts = str(card["device"] or "").split()
        dev = parts[0] if parts else ""
        rate = rates.get(dev, {})
        card["down_bps"] = int(rate.get("down") or 0)
        card["up_bps"] = int(rate.get("up") or 0)
        roots = list(
            dict.fromkeys([*(card.get("member_ports") or []), *(card.get("tagged_ports") or [])])
        )
        card.update(system.iface_detail(dev, ports=roots))
    adblock = adblock_core.live_view()
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "flash": common.pop_flash(sess),
            "user": sess.user,
            "cards": cards,
            "seen": _devices(),
            "initial_json": json.dumps(
                {
                    "observation": info,
                    "iface_uptime": iface_uptimes([card["name"] for card in cards]),
                    "timezone": settings_core.current_timezone(),
                }
            ),
            "adblock": adblock,
            "software_version": updater.current_version(),
            "ezui_version": updater.current_ezui_version(),
            "csrf": sess.csrf,
        },
    )


@router.get("/dashboard/update.json")
def dashboard_update_status(_sess: Session = Depends(_update_status_auth)):
    return JSONResponse(updater.status(trigger_auto=True), headers={"Cache-Control": "no-store"})


@router.post("/dashboard/update/check")
async def dashboard_update_check(request: Request, sess: Session = Depends(common.require_admin)):
    await common.check_csrf_async(sess, dict(await request.form()))
    result = await run_in_threadpool(updater.manual_check)
    return JSONResponse({"ok": True, "status": result}, headers={"Cache-Control": "no-store"})


@router.post("/dashboard/update")
async def dashboard_update_apply(request: Request, sess: Session = Depends(common.require_admin)):
    await common.check_csrf_async(sess, dict(await request.form()))
    result = await run_in_threadpool(updater.manual_update)
    return JSONResponse({"ok": True, "status": result}, headers={"Cache-Control": "no-store"})


@router.get("/dashboard.json")
def dashboard_json(
    _sess: Session = Depends(common.require_admin), devices: bool = False, uptime: bool = False
):
    payload = {"observation": _payload()}
    if uptime:
        names = network_logic.interface_names()
        if tailscale_core.enabled():
            names.append("tailscale")
        payload["iface_uptime"] = iface_uptimes(names)
    if devices:
        payload["seen"] = _devices()
    return JSONResponse(payload)
