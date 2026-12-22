"""Network forms."""

from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from ezui.core import discovery, pending, tailscale
from ezui.core.application import ApplicationError
from ezui.core.auth import Session
from ezui.core.network.logic import (
    bounce_interface,
    create_bridge_network,
    create_vlan_network,
    delete_host_by_ip,
    delete_network,
    netmask_for,
    save_host,
    save_wan,
    update_lan,
    update_network,
)
from ezui.core.run import CommandError
from ezui.web.async_submit import submit_error, submit_ok, wants_async
from ezui.web.common import (
    check_csrf_async,
    exc_message,
    parse_form,
    require_admin,
    templates,
)
from ezui.web.network_view import page

router = APIRouter()


def _dhcp_requested(form: dict) -> bool:
    if "ignore" in form:
        return str(form.get("ignore") or "").lower() not in {"1", "true", "yes", "on"}
    return str(form.get("dhcp") or "").lower() in {"1", "true", "yes", "on"}


def hosts_from_form(form) -> list[dict]:
    macs = form.getlist("host_mac")
    ips = form.getlist("host_ip")
    names = form.getlist("host_name")
    rows = []
    for index, mac in enumerate(macs):
        rows.append(
            {
                "mac": mac,
                "ip": ips[index] if index < len(ips) else "",
                "name": names[index] if index < len(names) else "device",
            }
        )
    return rows


class LanForm(BaseModel):
    model_config = {"extra": "ignore"}

    csrf: str = ""
    ipaddr: str = Field(min_length=1, max_length=15)
    prefix: int = Field(ge=1, le=32)
    start: int = Field(ge=1, le=65535)
    limit: int = Field(ge=1, le=65535)
    leasetime: str = Field(min_length=2, max_length=8)
    ignore: bool = False
    internet: bool = False
    vid: int | None = Field(default=None, ge=2, le=4094)
    vlan_on: bool | None = None
    ipv6: bool = False


class WanForm(BaseModel):
    model_config = {"extra": "ignore"}

    csrf: str = ""
    proto: Literal["dhcp", "static"]
    wan_port: str = Field(default="", alias="wan-port")
    ipaddr: str = ""
    prefix: int = 24
    gateway: str = ""
    dns: str = ""
    dns2: str = ""


class PrivateNetworkForm(BaseModel):
    model_config = {"extra": "ignore"}

    csrf: str = ""
    name: str = Field(min_length=1, max_length=12)
    ipaddr: str = Field(min_length=1, max_length=15)
    prefix: int = Field(default=24, ge=1, le=30)
    start: int = Field(default=100, ge=1, le=65535)
    limit: int = Field(default=150, ge=1, le=65535)
    leasetime: str = Field(default="12h", min_length=2, max_length=8)
    ignore: bool = False
    dhcp: bool = False
    internet: bool = False
    ipv6: bool = False


class BridgeForm(PrivateNetworkForm):
    pass


class VlanForm(PrivateNetworkForm):
    vid: int = Field(ge=2, le=4094)


class HostForm(BaseModel):
    model_config = {"extra": "ignore"}

    csrf: str = ""
    hostname: str = Field(min_length=1, max_length=63)
    mac: str = Field(min_length=11, max_length=17)
    ip: str = Field(min_length=7, max_length=15)


class CsrfForm(BaseModel):
    model_config = {"extra": "ignore"}

    csrf: str = ""


class TailscaleForm(BaseModel):
    model_config = {"extra": "ignore"}

    csrf: str = ""
    enabled: bool = False
    internet: bool = False


def _render(request: Request, sess: Session, error: str = "", status: int = 200):
    return templates.TemplateResponse(
        request,
        "network.html",
        {"page": page(), "csrf": sess.csrf, "error": error},
        status_code=status,
    )


async def _fail(request: Request, sess: Session, exc: Exception):
    if isinstance(exc, ApplicationError):
        from ezui.web.async_submit import application_failure

        return application_failure(request, sess.csrf, exc, "/network/actions/apply", "/network")
    text = exc_message(exc)
    if wants_async(request):
        return submit_error(request, text)
    page = await run_in_threadpool(_render, request, sess, text, 400)
    return submit_error(request, text, page)


def _apply_saved_network() -> None:
    pending.apply_current(["network", "dhcp", "firewall"])
    discovery.sync(force=True)
    tailscale.apply_current()


@router.post("/network/actions/apply")
async def apply_network(request: Request, sess: Session = Depends(require_admin)):
    form = dict(await request.form())
    await check_csrf_async(sess, form)
    try:
        await run_in_threadpool(_apply_saved_network)
    except ApplicationError as exc:
        return await _fail(request, sess, exc)
    return submit_ok(request, "/network", "Current saved network settings applied")


@router.get("/network", response_class=HTMLResponse)
def network_page(request: Request, sess: Session = Depends(require_admin)):
    return _render(request, sess)


def _posted_hosts(posted):
    if posted.get("hosts_included") != "1":
        return None
    return hosts_from_form(posted)


@router.post("/network/lan")
async def post_lan(request: Request, sess: Session = Depends(require_admin)):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    parsed, errors, _values = parse_form(form, LanForm)
    if parsed is None:
        return await _fail(request, sess, ValueError(errors))
    await check_csrf_async(sess, form)
    try:
        hosts = _posted_hosts(posted)
        from ezui.web.reconnect import owner

        transition = await run_in_threadpool(
            update_lan,
            ipaddr=parsed.ipaddr,
            prefix=parsed.prefix,
            start=parsed.start,
            limit=parsed.limit,
            leasetime=parsed.leasetime,
            dhcp_enabled=not parsed.ignore,
            internet=parsed.internet,
            hosts=hosts,
            origin=request.headers.get("origin", ""),
            owner=owner(sess),
        )
        if transition:
            return submit_ok(request, f"/network/reconnect/{transition.id}")
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _fail(request, sess, exc)
    return submit_ok(request, "/network")


@router.post("/network/wan")
async def post_wan(request: Request, sess: Session = Depends(require_admin)):
    form = {key: value for key, value in (await request.form()).items()}
    parsed, errors, _values = parse_form(form, WanForm)
    if parsed is None:
        return await _fail(request, sess, ValueError(errors))
    await check_csrf_async(sess, form)
    dns = [item for item in (parsed.dns, parsed.dns2) if item.strip()]
    try:
        mask = netmask_for(parsed.prefix) if parsed.proto == "static" else ""
        await run_in_threadpool(
            save_wan,
            parsed.proto,
            parsed.ipaddr,
            mask,
            parsed.gateway,
            dns,
            parsed.wan_port,
        )
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _fail(request, sess, exc)
    return submit_ok(request, "/network")


@router.post("/network/bounce/{iface}")
async def post_bounce(iface: str, request: Request, sess: Session = Depends(require_admin)):
    form = {key: value for key, value in (await request.form()).items()}
    await check_csrf_async(sess, form)
    try:
        await run_in_threadpool(bounce_interface, iface)
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _fail(request, sess, exc)
    return submit_ok(request, "/")


@router.post("/network/add")
async def post_add(request: Request, sess: Session = Depends(require_admin)):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    await check_csrf_async(sess, form)
    try:
        dhcp_enabled = _dhcp_requested(form)
        hosts = _posted_hosts(posted)
        if form.get("bridge") == "1":
            parsed, errors, _values = parse_form(form, BridgeForm)
            if parsed is None:
                return await _fail(request, sess, ValueError(errors))
            await run_in_threadpool(
                create_bridge_network,
                parsed.name,
                ports=[str(item) for item in posted.getlist("port")],
                ipaddr=parsed.ipaddr,
                prefix=parsed.prefix,
                start=parsed.start,
                limit=parsed.limit,
                leasetime=parsed.leasetime,
                dhcp_enabled=dhcp_enabled,
                ipv6_enabled=parsed.ipv6,
                internet=parsed.internet,
                hosts=hosts,
            )
        else:
            parsed, errors, _values = parse_form(form, VlanForm)
            if parsed is None:
                return await _fail(request, sess, ValueError(errors))
            await run_in_threadpool(
                create_vlan_network,
                parsed.name,
                vlan_id=parsed.vid,
                untagged=[str(item) for item in posted.getlist("port")],
                tagged=[str(item) for item in posted.getlist("port_tagged")],
                ipaddr=parsed.ipaddr,
                prefix=parsed.prefix,
                start=parsed.start,
                limit=parsed.limit,
                leasetime=parsed.leasetime,
                dhcp_enabled=dhcp_enabled,
                ipv6_enabled=parsed.ipv6,
                internet=parsed.internet,
                hosts=hosts,
            )
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _fail(request, sess, exc)
    return submit_ok(request, "/network")


def _host_response(request: Request, form: dict, *, pinned: bool):
    if form.get("view") == "dashboard":
        return JSONResponse({"ok": True, "pinned": pinned})
    return submit_ok(request, "/network")


@router.post("/network/hosts")
async def post_host(request: Request, sess: Session = Depends(require_admin)):
    form = {key: value for key, value in (await request.form()).items()}
    parsed, errors, _values = parse_form(form, HostForm)
    if parsed is None:
        return await _fail(request, sess, ValueError(errors))
    await check_csrf_async(sess, form)
    try:
        await run_in_threadpool(save_host, parsed.mac, parsed.ip, parsed.hostname)
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _fail(request, sess, exc)
    return _host_response(request, form, pinned=True)


@router.post("/network/hosts/pin-services")
async def post_pin_services(request: Request, sess: Session = Depends(require_admin)):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    await check_csrf_async(sess, form)
    macs = [str(item) for item in posted.getlist("mac")]
    if len(macs) > 256:
        return submit_error(request, "Too many devices to scan. Narrow the seen filter and retry.")
    try:
        from ezui.core import devices as devices_core

        candidates = await run_in_threadpool(
            devices_core.pin_service_candidates,
            str(form.get("network") or ""),
            macs,
        )
    except (ValueError, RuntimeError) as exc:
        return submit_error(request, exc_message(exc))
    return JSONResponse({"ok": True, "candidates": candidates})


@router.post("/network/hosts/unpin")
async def post_unpin_host(request: Request, sess: Session = Depends(require_admin)):
    form = {key: value for key, value in (await request.form()).items()}
    await check_csrf_async(sess, form)
    try:
        await run_in_threadpool(delete_host_by_ip, str(form.get("ip") or ""))
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _fail(request, sess, exc)
    return _host_response(request, form, pinned=False)


@router.get("/network/tailscale/status.json")
def tailscale_status(_sess: Session = Depends(require_admin)):
    return JSONResponse(tailscale.status(), headers={"Cache-Control": "no-store"})


@router.post("/network/tailscale/restart")
async def post_tailscale_restart(request: Request, sess: Session = Depends(require_admin)):
    form = {key: value for key, value in (await request.form()).items()}
    await check_csrf_async(sess, form)
    try:
        await run_in_threadpool(tailscale.restart_service)
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _fail(request, sess, exc)
    return submit_ok(request, "/")


@router.post("/network/tailscale")
async def post_tailscale(request: Request, sess: Session = Depends(require_admin)):
    form = {key: value for key, value in (await request.form()).items()}
    parsed, errors, _values = parse_form(form, TailscaleForm)
    if parsed is None:
        return await _fail(request, sess, ValueError(errors))
    await check_csrf_async(sess, form)
    try:
        await run_in_threadpool(tailscale.save, parsed.enabled, parsed.internet)
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _fail(request, sess, exc)
    return submit_ok(request, "/network")


@router.post("/network/{name}")
async def post_iface(name: str, request: Request, sess: Session = Depends(require_admin)):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    parsed, errors, _values = parse_form(form, LanForm)
    if parsed is None:
        return await _fail(request, sess, ValueError(errors))
    await check_csrf_async(sess, form)
    try:
        requested = str(form.get("iface_name") or name)
        await run_in_threadpool(
            update_network,
            requested,
            old_name=None if requested == name else name,
            ipaddr=parsed.ipaddr,
            prefix=parsed.prefix,
            start=parsed.start,
            limit=parsed.limit,
            leasetime=parsed.leasetime,
            dhcp_enabled=not parsed.ignore,
            ipv6_enabled=parsed.ipv6,
            internet=parsed.internet,
            hosts=_posted_hosts(posted),
            vlan_id=parsed.vid,
            tagged=[str(item) for item in posted.getlist("port_tagged")],
            vlan_on=parsed.vlan_on,
        )
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _fail(request, sess, exc)
    return submit_ok(request, "/network")


@router.post("/network/{name}/delete")
async def post_delete(name: str, request: Request, sess: Session = Depends(require_admin)):
    form = {key: value for key, value in (await request.form()).items()}
    parsed, _errors, _values = parse_form(form, CsrfForm)
    if parsed is None:
        raise PermissionError("bad csrf")
    await check_csrf_async(sess, form)
    try:
        await run_in_threadpool(delete_network, name)
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _fail(request, sess, exc)
    return submit_ok(request, "/network")
