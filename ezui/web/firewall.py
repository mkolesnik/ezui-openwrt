"""Firewall forms."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from starlette.concurrency import run_in_threadpool

from ezui import config as config_module
from ezui.core import discovery, pending, uci
from ezui.core.application import ApplicationError
from ezui.core.auth import Session
from ezui.core.firewall import forwardings
from ezui.core.firewall import logic as firewall_logic
from ezui.core.network import logic as network_logic
from ezui.core.run import CommandError
from ezui.web import async_submit, common
from ezui.web.common import templates

router = APIRouter()


def _pinned_zones(facts: list[dict]) -> dict[str, list[str]]:
    zones: dict[str, list[str]] = {"wan": []}
    all_labels: list[str] = []
    for host in facts:
        name = str(host["hostname"] or host["ip"])
        label = f"{host['ip']} ({name})" if name else str(host["ip"])
        zone = str(host["network"] or "")
        if zone:
            zones.setdefault(zone, []).append(label)
            all_labels.append(label)
    zones["*"] = list(dict.fromkeys(all_labels))
    return zones


def _pinned(facts: list[dict]) -> list[dict]:
    rows = []
    for host in facts:
        ip = str(host["ip"])
        name = str(host["hostname"] or ip)
        rows.append({"ip": ip, "label": f"{ip} ({name})" if name else ip, "zone": host["network"]})
    return rows


def display_port_list(raw: str) -> str:
    """Commas for the page. UCI keeps the space-separated list."""
    text = str(raw or "").replace(",", " ")
    return ", ".join(part for part in text.split() if part)


def order_zone_cards(zones: list[dict], wan: str) -> list[dict]:
    """WAN first, then Tailscale and LAN, then other zones (matches Networks page)."""
    by_name = {str(zone.get("name") or ""): zone for zone in zones}
    ordered: list[dict] = []
    for key in (wan, "tailscale", "lan"):
        zone = by_name.get(key)
        if zone is not None:
            ordered.append(zone)
    for zone in zones:
        if zone not in ordered:
            ordered.append(zone)
    return ordered


def _classify(body: dict) -> str:
    """Page category for one firewall object from its ownership marker."""
    kind = body.get(".type")
    if kind == "zone":
        return "zone"
    if kind == "forwarding":
        return "forwarding"
    if kind not in {"rule", "redirect"}:
        return "other"
    owned = str(body.get("ezui_type") or "")
    if kind == "redirect":
        return "redirect" if owned == "forward" else "hidden"
    if owned != "rule":
        return "hidden"
    marker = str(body.get("ezui_section") or "")
    if marker == "zone":
        return "zone-rule" if body.get("src") else "hidden"
    if marker == "device":
        return "device"
    if marker == "global":
        return "global"
    return "hidden"


def layout(wan_zone: str) -> dict:
    data = uci.show("firewall")
    zones = []
    bucket = {"global": [], "device": [], "redirect": []}
    rules_for: dict[str, list] = {}
    forwards = []
    for name, body in data.items():
        kind = _classify(body)
        row = {"section": name, **body}
        for key in ("dest_port", "src_dport"):
            if row.get(key):
                row[key] = display_port_list(str(row[key]))
        if kind == "zone":
            zones.append(row)
        elif kind == "forwarding":
            forwards.append(row)
        elif kind == "zone-rule":
            rules_for.setdefault(str(body.get("src") or ""), []).append(row)
        elif kind in bucket:
            bucket[kind].append(row)
    cards = []
    ordered = order_zone_cards(zones, wan_zone)
    # Same order as zone cards: WAN, Tailscale, LAN, then the rest (WAN first in reach).
    ordered_names = [str(zone.get("name") or "") for zone in ordered if zone.get("name")]
    for zone in ordered:
        zname = str(zone.get("name") or "")
        others = [name for name in ordered_names if name != zname]
        reach = {
            row.get("dest")
            for row in forwards
            if row.get("src") == zname and row.get("dest") not in {wan_zone, zname}
        }
        online = forwardings._enabled(zname, wan_zone, data)
        cards.append(
            {
                "zone": zone,
                "title": common.zone_display_name(zname),
                "others": [
                    {
                        "name": name,
                        "label": common.zone_display_name(name),
                        "on": online if name == wan_zone else name in reach,
                    }
                    for name in others
                ],
                "rules": rules_for.get(zname, []),
                "wan": zname == wan_zone,
            }
        )
    return {
        "cards": cards,
        "global": bucket["global"],
        "device": bucket["device"],
        "redirects": bucket["redirect"],
    }


def _page(request: Request, sess: Session, error: str = "", status: int = 200):
    cfg = config_module.load()
    fw = layout(cfg.wan_zone)
    facts = network_logic.host_facts()
    fw["pinned_zones"] = _pinned_zones(facts)
    fw["pinned"] = _pinned(facts)
    return templates.TemplateResponse(
        request,
        "firewall.html",
        {"fw": fw, "csrf": sess.csrf, "error": error},
        status_code=status,
    )


async def _error_page(request: Request, sess: Session, error: str, status: int = 400):
    return await run_in_threadpool(_page, request, sess, error, status)


@router.get("/firewall", response_class=HTMLResponse)
def firewall_page(request: Request, sess: Session = Depends(common.require_admin)):
    return _page(request, sess)


def _application_failure(request: Request, sess: Session, exc: ApplicationError):
    return async_submit.application_failure(request, sess.csrf, exc, "/firewall/apply", "/firewall")


def _apply_saved_firewall() -> None:
    from ezui.core import tailscale

    pending.apply_current(["firewall"])
    discovery.apply_saved()
    tailscale.sync_if_enabled()


@router.post("/firewall/apply")
async def apply_firewall(request: Request, sess: Session = Depends(common.require_admin)):
    await common.check_csrf_async(sess, dict(await request.form()))
    try:
        await run_in_threadpool(_apply_saved_firewall)
    except ApplicationError as exc:
        return _application_failure(request, sess, exc)
    return async_submit.submit_ok(request, "/firewall", "Current saved firewall settings applied")


def _flag(value: str, name: str) -> bool:
    if value not in {"0", "1"}:
        raise ValueError(f"bad {name} setting")
    return value == "1"


def _rule_row(form: dict) -> dict:
    return {
        "section": str(form.get("section") or ""),
        "name": str(form.get("name") or ""),
        "src": str(form.get("src") or ""),
        "dest": str(form.get("dest") or ""),
        "src_ip": str(form.get("src_ip") or ""),
        "dest_ip": str(form.get("dest_ip") or ""),
        "src_mac": str(form.get("src_mac") or ""),
        "dest_port": str(form.get("dest_port") or ""),
        "target": str(form.get("target") or ""),
    }


def _forward_row(form: dict) -> dict:
    return {
        "name": str(form.get("name") or ""),
        "dest_ip": str(form.get("dest_ip") or ""),
        "src_dport": str(form.get("src_dport") or ""),
        "dest_port": str(form.get("dest_port") or ""),
        "proto": str(form.get("proto") or ""),
    }


async def _failed(request: Request, sess: Session, exc: Exception):
    if isinstance(exc, ApplicationError):
        return _application_failure(request, sess, exc)
    message = common.exc_message(exc)
    if async_submit.wants_async(request):
        return async_submit.submit_error(request, message)
    return async_submit.submit_error(request, message, await _error_page(request, sess, message))


def _run_rule_action(kind: str, form: dict, *, src_zone: str = "") -> None:
    action = str(form.get("action") or "")
    section = str(form.get("section") or "")
    if action == "rule_add":
        firewall_logic.save_rule_add(kind, _rule_row(form), src_zone=src_zone)
    elif action == "rule_edit":
        if not section:
            raise ValueError("rule is missing")
        firewall_logic.save_rule_update(section, kind, _rule_row(form), src_zone=src_zone)
    elif action == "rule_delete":
        if not section:
            raise ValueError("rule is missing")
        firewall_logic.save_rule_delete(section, kind=kind, src_zone=src_zone)
    elif action == "rule_allow":
        firewall_logic.save_rule_allow(
            section,
            str(form.get("target") or ""),
            kind=kind,
            src_zone=src_zone,
        )
    else:
        raise ValueError("unknown firewall rule action")


@router.post("/firewall/zones/{zone_id}/action")
async def post_zone_action(
    zone_id: str, request: Request, sess: Session = Depends(common.require_admin)
):
    form = {key: value for key, value in (await request.form()).items()}
    await common.check_csrf_async(sess, form)
    action = str(form.get("action") or "")

    def run() -> None:
        if action == "policy":
            firewall_logic.save_zone_policy(
                zone_id,
                str(form.get("field") or ""),
                str(form.get("value") or ""),
            )
        elif action == "masq":
            firewall_logic.save_zone_masq(
                zone_id, _flag(str(form.get("value") or ""), "masquerade")
            )
        elif action == "reach":
            firewall_logic.save_zone_reach(
                zone_id,
                str(form.get("dest") or ""),
                _flag(str(form.get("value") or ""), "reach"),
            )
        elif action.startswith("rule_"):
            _run_rule_action("zone", form, src_zone=zone_id)
        else:
            raise ValueError("unknown firewall zone action")

    try:
        await run_in_threadpool(run)
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _failed(request, sess, exc)
    return async_submit.submit_ok(request, "/firewall")


@router.post("/firewall/rules/action")
async def post_rule_action(request: Request, sess: Session = Depends(common.require_admin)):
    form = {key: value for key, value in (await request.form()).items()}
    await common.check_csrf_async(sess, form)
    kind = str(form.get("kind") or "")
    if kind not in {"global", "device"}:
        return await _failed(request, sess, ValueError("unknown firewall rule kind"))
    try:
        await run_in_threadpool(_run_rule_action, kind, form)
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _failed(request, sess, exc)
    return async_submit.submit_ok(request, "/firewall")


@router.post("/firewall/forwards/action")
async def post_forward_action(request: Request, sess: Session = Depends(common.require_admin)):
    form = {key: value for key, value in (await request.form()).items()}
    await common.check_csrf_async(sess, form)
    action = str(form.get("action") or "")
    section = str(form.get("section") or "")

    def run() -> None:
        if action == "add":
            firewall_logic.save_forward_add(_forward_row(form))
        elif action == "edit":
            if not section:
                raise ValueError("port forward is missing")
            firewall_logic.save_forward_update(section, _forward_row(form))
        elif action == "delete":
            if not section:
                raise ValueError("port forward is missing")
            firewall_logic.save_forward_delete(section)
        elif action == "protocol":
            if not section:
                raise ValueError("port forward is missing")
            firewall_logic.save_forward_protocol(section, str(form.get("proto") or ""))
        else:
            raise ValueError("unknown port forward action")

    try:
        await run_in_threadpool(run)
    except (ValueError, RuntimeError, CommandError) as exc:
        return await _failed(request, sess, exc)
    return async_submit.submit_ok(request, "/firewall")
