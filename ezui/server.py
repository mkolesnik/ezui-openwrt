"""Bind EZUI to LAN addresses and serve HTTP."""

import ipaddress
import logging
import secrets
import socket
import sys
import threading

import uvicorn

from ezui import config as config_module
from ezui import main as ezui_main
from ezui.core import adblock as adblock_core
from ezui.core import discovery, lan_transition, service_restart, sshkeys, updater
from ezui.core import settings as settings_core
from ezui.core.dhcp import vendor as dhcp_vendor
from ezui.core.firewall import zones

log = logging.getLogger("ezui.server")


def listen_addresses(cfg) -> list[str]:
    from ezui.core import uci

    return _listen_addresses(cfg, uci.show("network"), uci.show("firewall"))


def _listen_addresses(cfg, network: dict, firewall: dict) -> list[str]:
    from ezui.core import uci

    blocked = zones._networks(cfg.wan_zone, firewall)
    found: list[str] = []
    for name in cfg.listen_interfaces:
        if name in blocked:
            log.warning("refusing WAN interface %s", name)
            continue
        ip = uci.get_lan_ipv4(name, network)
        if ip and valid_listen_address(ip) and ip not in found:
            found.append(ip)
        elif not ip or not valid_listen_address(ip):
            log.warning("no IPv4 on %s", name)
    return found


def valid_listen_address(value: str) -> bool:
    try:
        address = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError:
        return False
    return not (
        address.is_unspecified
        or address.is_multicast
        or address.is_loopback
        or address == ipaddress.IPv4Address("255.255.255.255")
    )


def bind_sockets(ips: list[str], port: int) -> list[socket.socket]:
    sockets = []
    try:
        for ip in dict.fromkeys(ips):
            if not valid_listen_address(ip):
                raise ValueError("invalid LAN listener address")
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind((ip, port))
                sock.listen(128)
            except OSError as exc:
                log.error("bind %s:%s failed: %s", ip, port, exc)
                sock.close()
                continue
            except BaseException:
                sock.close()
                raise
            sockets.append(sock)
        return sockets
    except BaseException:
        for sock in sockets:
            sock.close()
        raise


def _log_level_name(cfg) -> str:
    import os

    name = os.environ.get("EZUI_LOG_LEVEL", "").strip().upper()
    if name:
        return name
    if cfg.devel_unauth:
        return "DEBUG"
    return "INFO"


_LISTENER_IDLE_S = 5.0
_LISTENER_ACTIVE_S = 0.2
_LISTENER_TICK_S = 0.5
_LISTENER_RECEIPT_S = 1.0
_ACTIVE_TRANSITIONS = {"prepared", "activated", "applying", "awaiting", "rolling_back"}


def _watch_listeners(server, cfg, sockets, stop: threading.Event) -> None:
    from ezui.core import lan_transition, uci
    from ezui.core.run import command_budget

    generation = secrets.token_hex(16)
    bound = [list(sock.getsockname()) for sock in sockets]
    last_discovery = 0.0
    last_receipt = 0.0
    while not stop.is_set():
        record = None
        active = False
        try:
            record = lan_transition.read()
            active = record is not None and record.state in _ACTIVE_TRANSITIONS
            now = lan_transition.now()
            if active or now - last_discovery >= _LISTENER_IDLE_S:
                last_discovery = now
                with command_budget(now + 1):
                    network = uci.show("network")
                    firewall = uci.show("firewall")
                    desired = _listen_addresses(cfg, network, firewall)
                if not active:
                    discovery.refresh(network, firewall, wan_zone=cfg.wan_zone)
                if set(desired) != {item[0] for item in bound}:
                    server.should_exit = True
                    return
            if server.started and now - last_receipt >= _LISTENER_RECEIPT_S:
                last_receipt = now
                lan_transition.publish_receipt(
                    "server",
                    generation,
                    listeners=bound,
                    change=record.id if record else "",
                )
        except Exception as exc:
            log.warning("listener inspection failed (%s)", type(exc).__name__)
        stop.wait(_LISTENER_ACTIVE_S if active else _LISTENER_TICK_S)


def main() -> None:
    lan_transition.read()
    service_restart.settle()
    adblock_core.settle()
    adblock_core.sync_wan_target()
    cfg = config_module.load()
    level_name = _log_level_name(cfg)
    level = getattr(logging, level_name, logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
        force=True,
    )
    logging.getLogger("ezui").setLevel(level)
    log.info("log level %s", level_name)
    try:
        settings_core.reconcile_saved_rebind_domains()
    except Exception as exc:
        log.warning("trusted DNS domains reconciliation failed (%s)", type(exc).__name__)
    try:
        dhcp_vendor.reconcile_hook()
    except Exception as exc:
        log.warning("DHCP vendor hint hook configuration failed (%s)", type(exc).__name__)
    try:
        sshkeys.expire_due()
    except Exception as exc:
        log.warning("SSH key expiry scan failed (%s)", type(exc).__name__)
    ips = listen_addresses(cfg)
    sockets = bind_sockets(ips, cfg.port)
    if not sockets:
        log.error("no LAN address to bind")
        raise SystemExit(1)
    try:
        discovery.start()
    except Exception as exc:
        log.warning("cast and discovery reconciliation failed (%s)", type(exc).__name__)
    app = ezui_main.create_app(start_tick=True)
    config = uvicorn.Config(
        app,
        log_level="info",
        access_log=False,
        proxy_headers=False,
        timeout_graceful_shutdown=2,
    )
    server = uvicorn.Server(config)
    service_restart.replay()
    updater.replay()
    stop = threading.Event()
    watcher = threading.Thread(
        target=_watch_listeners, args=(server, cfg, sockets, stop), daemon=True
    )
    watcher.start()
    try:
        server.run(sockets=sockets)
    finally:
        stop.set()
        watcher.join(timeout=2)
        discovery.stop()
        for sock in sockets:
            sock.close()


if __name__ == "__main__":
    main()
