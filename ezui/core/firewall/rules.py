"""Typed firewall rule sections and their validation."""

from __future__ import annotations

import ipaddress
import re
import secrets

from ezui.core import uci
from ezui.core.firewall.types import EzuiType
from ezui.core.text import has_control

_NAME = re.compile(r"^[A-Za-z0-9_]+$")
MAX_DISPLAY_BYTES = 122


def valid_rule_name(value: str) -> bool:
    return bool(_NAME.fullmatch(value))


def valid_target(value: str) -> bool:
    return value in _TARGET


_PROTO = {"tcp", "udp", "tcp udp", "tcp udp icmp", "icmp", "all"}
_TARGET = {"ACCEPT", "REJECT", "DROP"}


def service_rule_name(network: str) -> str:
    return f"EZUI {network} DNS and DHCP"


def discovery_rule_name(network: str) -> str:
    return fit_display_name(f"EZUI {network} cast and discovery")


def check_name(value: str) -> None:
    if not _NAME.fullmatch(value):
        raise ValueError("bad name")


def check_display_name(value: str) -> str:
    raw = str(value or "")
    if has_control(raw):
        raise ValueError("bad name")
    text = raw.strip()
    if not text or len(text.encode("utf-8")) > MAX_DISPLAY_BYTES:
        raise ValueError("bad name")
    return text


def fit_display_name(name: str, *, prefix: str = "", suffix: str = "") -> str:
    """Fit a human label into the nft comment budget, truncating on UTF-8 boundaries."""
    budget = MAX_DISPLAY_BYTES - len(prefix.encode("utf-8")) - len(suffix.encode("utf-8"))
    text = str(name or "")
    if has_control(text):
        raise ValueError("bad name")
    encoded = text.encode("utf-8")
    if len(encoded) > budget:
        text = ""
        if budget >= 3:
            text = encoded[: budget - 3].decode("utf-8", "ignore") + "…"
    return check_display_name(prefix + text + suffix)


def enabled_flag(value) -> bool | None:
    """Translate stored or posted enabled state once at the owning boundary."""
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        return value
    if value == "1":
        return True
    if value == "0":
        return False
    raise ValueError("bad enabled")


def _enabled_value(enabled: bool | None) -> str | None:
    if enabled is None:
        return None
    return "1" if enabled else "0"


def _list(kind: EzuiType, data: dict) -> dict[str, dict]:
    wanted = EzuiType(kind).value
    return {
        name: body
        for name, body in data.items()
        if body.get(".type") == "rule" and body.get("ezui_type") == wanted
    }


def list(kind: EzuiType = EzuiType.RULE) -> dict[str, dict]:
    return _list(kind, uci.show("firewall"))


def write(
    section: str,
    *,
    name: str,
    ezui_type: EzuiType,
    src: str,
    dest: str,
    proto: str = "all",
    target: str,
    src_ip: str = "",
    dest_ip: str = "",
    src_mac: tuple[str, ...] | list[str] = (),
    dest_port: str = "",
    enabled: bool | None = None,
    weekdays: str = "",
    start_time: str = "",
    stop_time: str = "",
    ezui_section: str = "",
    family: str = "",
) -> None:
    """Replace the owned rule body in place. Callers own validation."""
    kind = EzuiType(ezui_type)
    display = check_display_name(name)
    body = uci.show_section("firewall", section)
    uci.write("firewall", section, "rule")
    for option in body:
        if option != ".type":
            uci.delete("firewall", section, option)
    uci.set_option("firewall", section, "ezui_type", kind.value)
    uci.set_option("firewall", section, "name", display)
    for key, value in (
        ("src", src),
        ("dest", dest),
        ("proto", proto),
        ("target", target),
        ("src_ip", src_ip),
        ("dest_ip", dest_ip),
        ("dest_port", dest_port),
        ("family", family),
        ("weekdays", weekdays),
        ("start_time", start_time),
        ("stop_time", stop_time),
        ("ezui_section", ezui_section),
    ):
        text = str(value or "")
        if text:
            uci.set_option("firewall", section, key, text)
    macs = [src_mac] if isinstance(src_mac, str) else [*(src_mac or ())]
    macs = [str(item) for item in macs if str(item)]
    if macs:
        uci.set_option("firewall", section, "src_mac", macs)
    enabled_text = _enabled_value(enabled)
    if enabled_text is not None:
        uci.set_option("firewall", section, "enabled", enabled_text)


def update(
    section: str,
    *,
    name: str | None = None,
    src: str | None = None,
    dest: str | None = None,
) -> None:
    for key, value in (("name", name), ("src", src), ("dest", dest)):
        if value is None:
            continue
        if key == "name":
            value = check_display_name(value)
        uci.set_option("firewall", section, key, value)


def _service_section(network: str, name: str) -> str:
    for section, body in uci.show("firewall").items():
        if (
            body.get(".type") == "rule"
            and body.get("ezui_type") == EzuiType.SERVICE.value
            and body.get("src") == network
            and body.get("name") == name
        ):
            return section
    section = f"ezui_r_{network}_svc"
    while uci.show_section("firewall", section):
        section = f"ezui_r_{network}_{secrets.token_hex(3)}"
    return section


def write_service(
    network: str,
    *,
    name: str,
    proto: str = "tcp udp",
    target: str = "ACCEPT",
    dest_port: str = "53 67",
) -> None:
    write(
        _service_section(network, name),
        name=name,
        ezui_type=EzuiType.SERVICE,
        src=network,
        dest="",
        proto=proto,
        target=target,
        dest_port=dest_port,
    )


def delete(section: str) -> None:
    uci.delete("firewall", section)


def normalize_port_list(raw: str, *, required: bool = False) -> str:
    """Commas become spaces. Empty is allowed unless required. A blank token is not."""
    text = "" if raw is None else str(raw)
    if text == "":
        if required:
            raise ValueError("bad port")
        return ""
    if has_control(text) or not text.strip():
        raise ValueError("bad port")
    pieces: list[str] = []
    for chunk in text.split(","):
        if not chunk.strip():
            raise ValueError("bad port")
        pieces.extend(chunk.split())
    out: list[str] = []
    for part in pieces:
        ends = part.split("-")
        if len(ends) == 2:
            if not ends[0].isdigit() or not ends[1].isdigit():
                raise ValueError("bad port")
            start, end = int(ends[0]), int(ends[1])
            if start < 1 or end > 65535 or start > end:
                raise ValueError("bad port")
            out.append(f"{start}-{end}")
            continue
        if len(ends) != 1 or not part.isdigit():
            raise ValueError("bad port")
        number = int(part)
        if number < 1 or number > 65535:
            raise ValueError("bad port")
        out.append(str(number))
    if required and not out:
        raise ValueError("bad port")
    return " ".join(out)


def proto_for_ports(dest_port: str) -> str:
    return "tcp udp icmp" if not dest_port else "tcp udp"


def with_port_proto(fields: dict) -> dict:
    """The port field decides the protocol. A new row does not take a source port."""
    out = {key: value for key, value in fields.items() if key != "src_port"}
    out["dest_port"] = normalize_port_list(str(fields.get("dest_port") or ""))
    out["proto"] = proto_for_ports(out["dest_port"])
    return out


def validate_rule(fields: dict) -> None:
    if fields.get("proto") not in _PROTO or fields.get("target") not in _TARGET:
        raise ValueError("bad protocol or target")
    for key in ("src", "dest"):
        value = str(fields.get(key) or "")
        if value and value != "*" and not _NAME.fullmatch(value):
            raise ValueError("bad zone")
    for key in ("weekdays", "start_time", "stop_time"):
        if has_control(str(fields.get(key) or "")):
            raise ValueError("bad rule")
    check_display_name(str(fields.get("name") or "rule"))
    raw_macs = fields.get("src_mac") or ()
    raw_macs = [raw_macs] if isinstance(raw_macs, str) else [*raw_macs]
    if any(has_control(str(mac)) for mac in raw_macs):
        raise ValueError("bad device address")
    normalize_port_list(str(fields.get("dest_port") or ""))
    for key in ("src_ip", "dest_ip"):
        raw = str(fields.get(key) or "")
        if has_control(raw):
            raise ValueError("bad address")
        raw = raw.strip()
        if not raw:
            continue
        try:
            ipaddress.ip_network(raw, strict=False)
        except ValueError:
            ipaddress.ip_address(raw)
    if not fields.get("src"):
        has_src = bool(fields.get("src_ip") or fields.get("src_mac"))
        if has_src and not fields.get("dest_ip"):
            raise ValueError("a device rule needs both ends")
    enabled = fields.get("enabled")
    if enabled not in (None, True, False):
        raise ValueError("bad enabled")
