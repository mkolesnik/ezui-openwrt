"""Network page and targeted immediate actions."""

import json
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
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
    save_hosts,
    save_lan_dhcp,
    save_lan_internet,
    save_lan_network,
    save_lan_ports,
    save_wan,
    save_wan_port,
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


class AddressForm(BaseModel):
    model_config = ConfigDict(extra="ignore")

    csrf: str = ""
    ipaddr: str = Field(min_length=1, max_length=15)
    prefix: int = Field(ge=1, le=32)


class NameForm(BaseModel):
    model_config = ConfigDict(extra="ignore")

    csrf: str = ""
    name: str = Field(min_length=1, max_length=12)


class DhcpForm(BaseModel):
    model_config = ConfigDict(extra="ignore")

    csrf: str = ""
    start: int = Field(ge=1, le=65535)
    limit: int = Field(ge=1, le=65535)
    leasetime: str = Field(min_length=2, max_length=8)
    ignore: bool = False
    ipv6: bool = False


class WanConnectionForm(BaseModel):
    model_config = ConfigDict(extra="ignore")

    csrf: str = ""
    proto: Literal["dhcp", "static"]
    ipaddr: str = ""
    prefix: int = 24
    gateway: str = ""
    dns: str = ""
    dns2: str = ""


class VlanForm(BaseModel):
    model_config = ConfigDict(extra="ignore")

    csrf: str = ""
    vlan_on: bool = False
    vid: int | None = Field(default=None, ge=2, le=4094)


class NetworkDraftForm(BaseModel):
    model_config = ConfigDict(extra="ignore")

    csrf: str = ""
    name: str = Field(min_length=1, max_length=12)
    ipaddr: str = Field(min_length=1, max_length=15)
    prefix: int = Field(ge=1, le=30)
    start: int = Field(default=100, ge=1, le=65535)
    limit: int = Field(default=150, ge=1, le=65535)
    leasetime: str = Field(default="12h", min_length=2, max_length=8)
    ignore: bool = False
    internet: bool = False
    ipv6: bool = False
    vlan_on: bool = False
    vid: int | None = Field(default=None, ge=2, le=4094)


class DraftHostRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mac: str
    ip: str
    name: str


class HostForm(BaseModel):
    model_config = ConfigDict(extra="ignore")

    csrf: str = ""
    hostname: str = Field(min_length=1, max_length=63)
    mac: str = Field(min_length=11, max_length=17)
    ip: str = Field(min_length=7, max_length=15)
    old_ip: str = Field(default="", max_length=15)


def _flag(value, name: str) -> bool:
    if value not in {"0", "1"}:
        raise ValueError(f"bad {name} setting")
    return value == "1"


def _posted_hosts_json(form: dict) -> list[dict] | None:
    raw = str(form.get("hosts_json") or "")
    if not raw:
        return None
    try:
        rows = json.loads(raw)
        if not isinstance(rows, list):
            raise ValueError
        return [DraftHostRow.model_validate(row).model_dump() for row in rows]
    except (ValueError, TypeError, ValidationError) as exc:
        raise ValueError("Invalid pinned IP rows") from exc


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
    rendered = await run_in_threadpool(_render, request, sess, text, 400)
    return submit_error(request, text, rendered)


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


def _model(form: dict, model: type[BaseModel]):
    parsed, errors, _values = parse_form(form, model)
    if parsed is None:
        raise ValueError(errors)
    return parsed


@router.post("/network/add")
async def post_add(request: Request, sess: Session = Depends(require_admin)):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    await check_csrf_async(sess, form)
    try:
        parsed = _model(form, NetworkDraftForm)
        hosts = _posted_hosts_json(form)
        ports = [str(item) for item in posted.getlist("port")]
        tagged = [str(item) for item in posted.getlist("port_tagged")]
        if parsed.vlan_on:
            if parsed.vid is None:
                raise ValueError("VLAN id must be from 2 to 4094")
            await run_in_threadpool(
                create_vlan_network,
                parsed.name,
                vlan_id=parsed.vid,
                untagged=ports,
                tagged=tagged,
                ipaddr=parsed.ipaddr,
                prefix=parsed.prefix,
                start=parsed.start,
                limit=parsed.limit,
                leasetime=parsed.leasetime,
                dhcp_enabled=not parsed.ignore,
                ipv6_enabled=parsed.ipv6,
                internet=parsed.internet,
                hosts=hosts,
            )
        else:
            await run_in_threadpool(
                create_bridge_network,
                parsed.name,
                ports=ports,
                ipaddr=parsed.ipaddr,
                prefix=parsed.prefix,
                start=parsed.start,
                limit=parsed.limit,
                leasetime=parsed.leasetime,
                dhcp_enabled=not parsed.ignore,
                ipv6_enabled=parsed.ipv6,
                internet=parsed.internet,
                hosts=hosts,
            )
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _fail(request, sess, exc)
    return submit_ok(request, "/network")


@router.post("/network/wan/action")
async def post_wan_action(request: Request, sess: Session = Depends(require_admin)):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    await check_csrf_async(sess, form)
    action = str(form.get("action") or "")
    try:
        if action == "port":
            await run_in_threadpool(save_wan_port, str(form.get("value") or ""))
        elif action == "connection":
            parsed = _model(form, WanConnectionForm)
            dns = [item for item in (parsed.dns, parsed.dns2) if item.strip()]
            mask = netmask_for(parsed.prefix) if parsed.proto == "static" else ""
            await run_in_threadpool(
                save_wan,
                parsed.proto,
                parsed.ipaddr if parsed.proto == "static" else "",
                mask,
                parsed.gateway if parsed.proto == "static" else "",
                dns if parsed.proto == "static" else [],
                "",
            )
        else:
            raise ValueError("unknown WAN action")
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _fail(request, sess, exc)
    return submit_ok(request, "/network")


@router.post("/network/lan/action")
async def post_lan_action(request: Request, sess: Session = Depends(require_admin)):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    await check_csrf_async(sess, form)
    action = str(form.get("action") or "")
    try:
        if action == "network":
            parsed = _model(form, AddressForm)
            from ezui.web.reconnect import owner

            transition = await run_in_threadpool(
                save_lan_network,
                parsed.ipaddr,
                parsed.prefix,
                origin=request.headers.get("origin", ""),
                owner=owner(sess),
            )
            if transition:
                return submit_ok(request, f"/network/reconnect/{transition.id}")
        elif action == "ports":
            ports = [str(item) for item in posted.getlist("port")]
            await run_in_threadpool(save_lan_ports, ports)
        elif action == "dhcp":
            parsed = _model(form, DhcpForm)
            await run_in_threadpool(
                save_lan_dhcp,
                dhcp_enabled=not parsed.ignore,
                start=parsed.start,
                limit=parsed.limit,
                leasetime=parsed.leasetime,
                ipv6_enabled=parsed.ipv6,
            )
        elif action == "internet":
            await run_in_threadpool(save_lan_internet, _flag(form.get("value"), "internet access"))
        else:
            raise ValueError("unknown LAN action")
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _fail(request, sess, exc)
    return submit_ok(request, "/network")


@router.post("/network/tailscale/action")
async def post_tailscale_action(request: Request, sess: Session = Depends(require_admin)):
    form = {key: value for key, value in (await request.form()).items()}
    await check_csrf_async(sess, form)
    action = str(form.get("action") or "")
    try:
        enabled = _flag(form.get("value"), "Tailscale")
        if action == "enabled":
            await run_in_threadpool(tailscale.set_enabled, enabled)
        elif action == "internet":
            await run_in_threadpool(tailscale.set_internet, enabled)
        else:
            raise ValueError("unknown Tailscale action")
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _fail(request, sess, exc)
    return submit_ok(request, "/network")


@router.post("/network/{name}/action")
async def post_network_action(name: str, request: Request, sess: Session = Depends(require_admin)):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    await check_csrf_async(sess, form)
    action = str(form.get("action") or "")
    try:
        if action == "name":
            parsed = _model(form, NameForm)
            await run_in_threadpool(update_network, parsed.name, old_name=name)
        elif action == "ports":
            ports = [str(item) for item in posted.getlist("port")]
            await run_in_threadpool(update_network, name, ports=ports)
        elif action == "network":
            parsed = _model(form, AddressForm)
            await run_in_threadpool(
                update_network, name, ipaddr=parsed.ipaddr, prefix=parsed.prefix
            )
        elif action == "dhcp":
            parsed = _model(form, DhcpForm)
            await run_in_threadpool(
                update_network,
                name,
                dhcp_enabled=not parsed.ignore,
                start=parsed.start,
                limit=parsed.limit,
                leasetime=parsed.leasetime,
                ipv6_enabled=parsed.ipv6,
            )
        elif action == "vlan":
            parsed = _model(form, VlanForm)
            if parsed.vlan_on:
                if parsed.vid is None:
                    raise ValueError("VLAN id must be from 2 to 4094")
                tagged = [str(item) for item in posted.getlist("port_tagged")]
                await run_in_threadpool(
                    update_network,
                    name,
                    vlan_on=True,
                    vlan_id=parsed.vid,
                    tagged=tagged,
                )
            else:
                await run_in_threadpool(update_network, name, vlan_on=False)
        elif action == "internet":
            await run_in_threadpool(
                update_network,
                name,
                internet=_flag(form.get("value"), "internet access"),
            )
        else:
            raise ValueError("unknown network action")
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


def _host_response(request: Request, form: dict, *, pinned: bool):
    if form.get("view") in {"dashboard", "network"}:
        return JSONResponse({"ok": True, "pinned": pinned})
    return submit_ok(request, "/network")


@router.post("/network/hosts")
async def post_host(request: Request, sess: Session = Depends(require_admin)):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    await check_csrf_async(sess, form)
    try:
        parsed = _model(form, HostForm)
        await run_in_threadpool(save_host, parsed.mac, parsed.ip, parsed.hostname, parsed.old_ip)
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
        pinned = 0
        if form.get("pin") == "1" and candidates:
            rows = [
                {"mac": item["mac"], "ip": item["ip"], "name": item["name"]} for item in candidates
            ]
            await run_in_threadpool(save_hosts, rows)
            pinned = len(candidates)
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _fail(request, sess, exc)
    return JSONResponse({"ok": True, "candidates": candidates, "pinned": pinned})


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


@router.post("/network/{name}/delete")
async def post_delete(name: str, request: Request, sess: Session = Depends(require_admin)):
    form = {key: value for key, value in (await request.form()).items()}
    await check_csrf_async(sess, form)
    try:
        await run_in_threadpool(delete_network, name)
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _fail(request, sess, exc)
    return submit_ok(request, "/network")
