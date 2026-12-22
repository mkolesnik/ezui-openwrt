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


def posted_reach(values: list[str] | None, wan: str) -> tuple[list[str] | None, bool | None]:
    """WAN in this list is the internet switch. The other names stay network forwardings."""
    if values is None:
        return None, None
    return [item for item in values if item != wan], wan in values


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
            row["network"] = uci.as_list(body.get("network"))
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
    listen = set(cfg.listen_interfaces)
    for card in fw["cards"]:
        card["locked"] = bool(set(card["zone"].get("network") or []) & listen)
    facts = network_logic.host_facts()
    fw["pinned_zones"] = _pinned_zones(facts)
    fw["pinned"] = _pinned(facts)
    fw["wan_zone"] = cfg.wan_zone
    return templates.TemplateResponse(
        request,
        "firewall.html",
        {"fw": fw, "csrf": sess.csrf, "error": error},
        status_code=status,
    )


async def _error_page(request: Request, sess: Session, error: str, status: int = 400):
    return await run_in_threadpool(_page, request, sess, error, status)


def _list(form, key: str) -> list[str]:
    if hasattr(form, "getlist"):
        return [str(item) for item in form.getlist(key)]
    value = form.get(key)
    return [str(value)] if value is not None else []


def _rule_rows(form, kind: str, src_zone: str = "", wan_zone: str = "") -> list[dict]:
    sections = _list(form, "rule_section")
    names = _list(form, "rule_name")
    targets = _list(form, "rule_target")
    protos = _list(form, "rule_proto")
    rows = []
    if kind == "global":
        srcs = _list(form, "rule_src")
        dests = _list(form, "rule_dest")
        ports = _list(form, "rule_dest_port")
        for index, name in enumerate(names):
            row = {
                "section": sections[index] if index < len(sections) else "",
                "name": name,
                "src": srcs[index] if index < len(srcs) else "",
                "dest": dests[index] if index < len(dests) else "",
                "dest_port": ports[index] if index < len(ports) else "",
                "target": targets[index] if index < len(targets) else "",
                "proto": protos[index] if index < len(protos) else "tcp",
            }
            fields = firewall_logic.global_rule_fields(row)
            fields["section"] = row["section"]
            rows.append(fields)
        return rows
    if kind == "device":
        srcs = _list(form, "rule_src")
        dests = _list(form, "rule_dest")
        src_ips = _list(form, "rule_src_ip")
        dest_ips = _list(form, "rule_dest_ip")
        src_macs = _list(form, "rule_src_mac")
        ports = _list(form, "rule_dest_port")
        for index, name in enumerate(names):
            row = {
                "section": sections[index] if index < len(sections) else "",
                "name": name,
                "src": srcs[index] if index < len(srcs) else "",
                "dest": dests[index] if index < len(dests) else "",
                "src_ip": src_ips[index] if index < len(src_ips) else "",
                "dest_ip": dest_ips[index] if index < len(dest_ips) else "",
                "src_mac": src_macs[index] if index < len(src_macs) else "",
                "dest_port": ports[index] if index < len(ports) else "",
                "target": targets[index] if index < len(targets) else "",
                "proto": protos[index] if index < len(protos) else "tcp",
            }
            fields = firewall_logic.device_rule_fields(row)
            fields["section"] = row["section"]
            rows.append(fields)
        return rows
    src_ips = _list(form, "rule_src_ip")
    dest_ips = _list(form, "rule_dest_ip")
    dests = _list(form, "rule_dest")
    ports = _list(form, "rule_dest_port")
    for index, name in enumerate(names):
        row = {
            "section": sections[index] if index < len(sections) else "",
            "name": name,
            "src_ip": src_ips[index] if index < len(src_ips) else "",
            "dest": dests[index] if index < len(dests) else "",
            "dest_ip": dest_ips[index] if index < len(dest_ips) else "",
            "dest_port": ports[index] if index < len(ports) else "",
            "target": targets[index] if index < len(targets) else "",
            "proto": protos[index] if index < len(protos) else "tcp",
        }
        fields = firewall_logic.zone_rule_fields(src_zone, row)
        if src_zone == wan_zone and fields.get("dest") == "*" and not fields.get("dest_ip"):
            fields["ezui_section"] = "global"
        else:
            fields["ezui_section"] = "zone"
        fields["section"] = row["section"]
        rows.append(fields)
    return rows


def _redirect_rows(form) -> list[dict]:
    sections = _list(form, "redir_section")
    dest_ips = _list(form, "redir_dest_ip")
    src_dports = _list(form, "redir_src_dport")
    dest_ports = _list(form, "redir_dest_port")
    names = _list(form, "redir_name")
    protos = _list(form, "redir_proto")
    rows = []
    for index, dest_ip in enumerate(dest_ips):
        rows.append(
            {
                "section": sections[index] if index < len(sections) else "",
                "name": names[index] if index < len(names) else "",
                "dest_ip": dest_ip.split(" ", 1)[0],
                "src_dport": src_dports[index] if index < len(src_dports) else "",
                "dest_port": dest_ports[index] if index < len(dest_ports) else "",
                "proto": protos[index] if index < len(protos) else "",
            }
        )
    return rows


def _zone_reach(form: dict, posted, wan: str) -> tuple[list[str] | None, bool | None]:
    if form.get("reach_set") == "1":
        return posted_reach([str(item) for item in posted.getlist("reach")], wan)
    if form.get("internet_set") == "1":
        return None, form.get("internet") == "1"
    return None, None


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


@router.post("/firewall/zones/{zone_id}")
async def post_zone(zone_id: str, request: Request, sess: Session = Depends(common.require_admin)):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    await common.check_csrf_async(sess, form)

    def action() -> None:
        cfg = config_module.load()
        zone_rules = (
            _rule_rows(posted, "zone", zone_id, cfg.wan_zone)
            if form.get("rules_save") == "1"
            else None
        )
        redirects = _redirect_rows(posted) if form.get("redir_save") == "1" else None
        reach, internet = _zone_reach(form, posted, cfg.wan_zone)
        firewall_logic.save_firewall_zone(
            zone_id,
            str(form.get("input")),
            str(form.get("output")),
            str(form.get("forward") or ""),
            form.get("masq") == "1",
            reach=reach,
            internet=internet,
            zone_rules=zone_rules,
            redirects=redirects,
            redirect_src=str(form.get("redir_src_zone") or cfg.wan_zone),
        )

    try:
        await run_in_threadpool(action)
    except (ValueError, RuntimeError, CommandError) as exc:
        if isinstance(exc, ApplicationError):
            return _application_failure(request, sess, exc)
        message = common.exc_message(exc)
        if async_submit.wants_async(request):
            return async_submit.submit_error(request, message)
        return async_submit.submit_error(
            request, message, await _error_page(request, sess, message)
        )
    has_redirects = form.get("redir_save") == "1"
    return async_submit.submit_ok(request, "/firewall#wan" if has_redirects else "/firewall")


@router.post("/firewall/rules")
async def post_rule(request: Request, sess: Session = Depends(common.require_admin)):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    await common.check_csrf_async(sess, form)
    kind = str(form.get("rules_kind") or "")
    try:
        if form.get("rules_save") != "1":
            raise ValueError("unknown rules form")
        if kind == "global":
            rows = _rule_rows(posted, "global")
            await run_in_threadpool(firewall_logic.save_rules, "global", rows)
        elif kind == "device":
            rows = _rule_rows(posted, "device")
            await run_in_threadpool(firewall_logic.save_rules, "device", rows)
        else:
            raise ValueError("unknown rules form")
    except (ValueError, RuntimeError, CommandError) as exc:
        if isinstance(exc, ApplicationError):
            return _application_failure(request, sess, exc)
        message = common.exc_message(exc)
        if async_submit.wants_async(request):
            return async_submit.submit_error(request, message)
        return async_submit.submit_error(
            request, message, await _error_page(request, sess, message)
        )
    return async_submit.submit_ok(request, "/firewall")
