"""Router HTTP/UCI system integ. Part of `make test-integration` (SSH as root).

HTTP base and LAN host addresses come from live UCI (or EZUI_BASE_URL); the
disposable E2E VM's connection is provided by the test runner. Do not hardcode
router addresses here.
"""

import html
import ipaddress
import json
import os
import re
import secrets
import shlex
import signal
import stat
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

try:
    from ezui_lab_env import (
        E2E_PAIR,
        E2E_PAIR_PREFIXED,
        E2E_VLAN,
        client_peer,
        create_client_commands,
        delete_client_commands,
        dhcp_client_commands,
        lan_ipv6_enabled,
    )
except ImportError:
    from tests.lab_env import (
        E2E_PAIR,
        E2E_PAIR_PREFIXED,
        E2E_VLAN,
        client_peer,
        create_client_commands,
        delete_client_commands,
        dhcp_client_commands,
        lan_ipv6_enabled,
    )

KID_MAC = "52:54:00:11:22:33"
HOST_MAC = "52:54:00:e2:e2:01"
CHILD_MAC = "00:11:22:33:44:66"
VLAN_NAME = E2E_VLAN.name
RENAMED_VLAN_NAME = "e2erenamed"
VLAN_VID = E2E_VLAN.vlan_id
VLAN_IP = E2E_VLAN.address
VLAN_PARENT = E2E_VLAN.tagged_port
PAIR_NAME = E2E_PAIR.name
PAIR_PREFIXED_NAME = E2E_PAIR_PREFIXED.name
PAIR_VID = E2E_PAIR.vlan_id
PAIR_PREFIXED_VID = E2E_PAIR_PREFIXED.vlan_id
# Off-subnet client for discover (any private net that is not the LAN).
OUTSIDE_IP = "10.50.0.72"
LOCK = Path("/tmp/ezui-test-run.lock")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
E2E_NETWORK_TIMEOUT_S = float(os.environ.get("E2E_NETWORK_TIMEOUT", "60"))
E2E_SERVICE_TIMEOUT_S = float(os.environ.get("E2E_SERVICE_TIMEOUT", "180"))


class Fail(Exception):
    pass


def acquire_lock() -> tuple[dict, Path]:
    owner = secrets.token_hex(16)
    LOCK.mkdir()
    LOCK.chmod(0o700)
    value = LOCK.lstat()
    receipt = {
        "owner": owner,
        "boot": BOOT_ID.read_text().strip(),
        "dev": value.st_dev,
        "ino": value.st_ino,
        "ctime_ns": value.st_ctime_ns,
        "uid": value.st_uid,
        "gid": value.st_gid,
        "mode": stat.S_IMODE(value.st_mode),
        "type": stat.S_IFMT(value.st_mode),
    }
    if not stat.S_ISDIR(value.st_mode) or value.st_mode & 0o077:
        raise Fail("lab lock has unsafe identity")
    receipt_path = Path(f"/tmp/ezui-router-lock-{owner}.json")
    descriptor = os.open(receipt_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(descriptor, json.dumps(receipt).encode())
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return receipt, receipt_path


def release_lock(receipt: dict, receipt_path: Path) -> None:
    value = LOCK.lstat()
    current = {
        "owner": receipt["owner"],
        "boot": BOOT_ID.read_text().strip(),
        "dev": value.st_dev,
        "ino": value.st_ino,
        "ctime_ns": value.st_ctime_ns,
        "uid": value.st_uid,
        "gid": value.st_gid,
        "mode": stat.S_IMODE(value.st_mode),
        "type": stat.S_IFMT(value.st_mode),
    }
    if current != receipt or not stat.S_ISDIR(value.st_mode) or list(LOCK.iterdir()):
        raise Fail("lab lock identity or contents changed")
    LOCK.rmdir()
    receipt_path.unlink()


def check(cond: bool, message: str) -> None:
    if not cond:
        raise Fail(message)
    print(f"ok {message}")


def sh(argv: list[str], check_status: bool = True) -> str:
    done = subprocess.run(argv, text=True, capture_output=True, timeout=E2E_SERVICE_TIMEOUT_S)
    if check_status and done.returncode != 0:
        raise Fail(f"{argv[0]} failed: {done.stderr.strip() or done.stdout.strip()}")
    return done.stdout


def vlan_device(network: dict[str, dict], name: str) -> tuple[str | None, dict]:
    for section, body in network.items():
        if (
            body.get(".type") == "device"
            and body.get("type") == "8021q"
            and body.get("name") == name
        ):
            return section, body
    return None, {}


def uci_show(config: str) -> dict[str, dict]:
    sections: dict[str, dict] = {}
    for raw in sh(["uci", "-X", "show", config]).splitlines():
        line = raw.strip()
        if "=" not in line:
            continue
        left, right = line.split("=", 1)
        parts = left.split(".")
        values = shlex.split(right)
        stored: str | list[str] = values if len(values) > 1 else (values[0] if values else "")
        if len(parts) == 2:
            sections.setdefault(parts[1], {})[".type"] = stored
        elif len(parts) == 3:
            sections.setdefault(parts[1], {})[parts[2]] = stored
    return sections


def prefix_of(mask: str) -> int:
    return sum(bin(int(part)).count("1") for part in mask.split("."))


def lan_ipv4() -> str:
    return str(uci_show("network")["lan"]["ipaddr"]).split("/")[0]


def lan_network() -> ipaddress.IPv4Network:
    lan = uci_show("network")["lan"]
    raw = str(lan["ipaddr"])
    ip, slash, cidr = raw.partition("/")
    mask = str(lan.get("netmask") or (f"/{int(cidr)}" if slash else "255.255.255.0"))
    if mask.startswith("/"):
        return ipaddress.IPv4Network(f"{ip}{mask}", strict=False)
    return ipaddress.IPv4Network(f"{ip}/{mask}", strict=False)


def lan_host(last_octet: int) -> str:
    """In-subnet host; prefer gateway /24 + last_octet when that address is in the LAN."""
    net = lan_network()
    gateway = ipaddress.IPv4Address(lan_ipv4())
    candidate = ipaddress.IPv4Address((int(gateway) & 0xFFFFFF00) | (last_octet & 0xFF))
    if (
        candidate in net
        and candidate != gateway
        and candidate != net.network_address
        and candidate != net.broadcast_address
    ):
        return str(candidate)
    usable = [addr for addr in net.hosts() if addr != gateway]
    check(bool(usable), "lan has usable host addresses")
    return str(usable[(last_octet - 1) % len(usable)])


def http_base() -> str:
    env = os.environ.get("EZUI_BASE_URL", "").rstrip("/")
    if env:
        return env
    return f"http://{lan_ipv4()}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)


class Client:
    def __init__(self, base: str | None = None) -> None:
        self.base = base or http_base()
        self.plain = urllib.request.build_opener(_NoRedirect)

    def open(
        self,
        path: str,
        data: dict[str, str] | list[tuple[str, str]] | None = None,
        follow: bool = True,
        headers: dict[str, str] | None = None,
    ):
        body = urllib.parse.urlencode(data).encode() if data else None
        req = urllib.request.Request(self.base + path, data=body, headers=headers or {})
        try:
            if follow:
                with urllib.request.urlopen(req, timeout=E2E_NETWORK_TIMEOUT_S) as res:
                    return res.status, res.geturl(), res.read().decode("utf-8", "replace")
            with self.plain.open(req, timeout=E2E_NETWORK_TIMEOUT_S) as res:
                return res.status, res.headers.get("Location") or "", res.read().decode()
        except urllib.error.HTTPError as exc:
            return (
                exc.code,
                exc.headers.get("Location") or "",
                exc.read().decode("utf-8", "replace"),
            )

    def get(self, path: str) -> str:
        status, _url, text = self.open(path)
        check(status == 200, f"GET {path} -> {status}")
        return text

    def post(self, path: str, data: dict) -> str:
        status, _url, text = self.open(path, data, follow=False)
        if status not in {200, 201, 202, 204, 301, 302, 303}:
            raise Fail(f"POST {path} -> {status} {text[:180]}")
        print(f"ok POST {path}")
        return text if status in {200, 201, 202, 204} else ""


def service_restart(http: Client) -> None:
    """Restart explicit runtime services and prove same-boot readiness."""
    before_boot = BOOT_ID.read_text().strip()
    configs = {
        name: uci_show(name)
        for name in ("network", "dhcp", "firewall", "dropbear", "uhttpd", "system")
    }
    children_root = Path("/etc/ezui/profiles")
    children = {
        str(path.relative_to(children_root)): path.read_bytes()
        for path in children_root.rglob("*")
        if path.is_file()
    }
    keys_path = Path("/etc/dropbear/authorized_keys")
    keys = keys_path.read_bytes() if keys_path.exists() else b""
    operation = secrets.token_hex(16)
    capability = secrets.token_hex(32)
    try:
        accepted = http.open(
            "/settings/services/restart",
            {"csrf": "dev", "operation": operation, "capability": capability},
            headers={"X-EZUI-Submit": "1", "Accept": "application/json"},
        )
    except (OSError, urllib.error.URLError):
        accepted = (0, "", "")
    if accepted[0] == 202:
        payload = json.loads(accepted[2])
        boot = payload.get("boot", "")
        check(
            payload.get("pending") is True
            and payload.get("operation") == operation
            and payload.get("capability") == capability
            and boot == before_boot,
            "service restart identity is durable",
        )
    else:
        print("ok service restart acknowledgement was lost; observing durable status")

    deadline = time.time() + E2E_SERVICE_TIMEOUT_S
    status = None
    while time.time() < deadline:
        try:
            health_status, _url, health_text = http.open("/healthz")
            if health_status == 200:
                health = json.loads(health_text)
                check(
                    health.get("boot") == before_boot,
                    "service restart keeps machine boot identity",
                )
            status_path = "/settings/services/status.json"
            status_path += "?operation=" + urllib.parse.quote(operation)
            status_code, _url, status_text = http.open(
                status_path, headers={"X-EZUI-Service-Token": capability}
            )
            if status_code == 200:
                candidate = json.loads(status_text)
                if operation and candidate.get("id") == operation:
                    status = candidate
                if status is not None and status.get("state") in {"complete", "failed"}:
                    break
        except (OSError, ValueError, urllib.error.URLError):
            pass
        time.sleep(1)
    check(status is not None, "service restart publishes a result")
    check(status.get("state") == "complete", "service restart completes all services")
    check(all(status.get("readiness", {}).values()), "service restart reports every service ready")
    check(status.get("evidence", {}).get("ezui_pid_changed") is True, "EZUI process was replaced")
    check(status.get("boot") == before_boot, "service result retains original boot identity")
    check(BOOT_ID.read_text().strip() == before_boot, "SSH confirms machine did not reboot")
    for name, value in configs.items():
        check(uci_show(name) == value, f"service restart preserves {name} configuration")
    after_children = {
        str(path.relative_to(children_root)): path.read_bytes()
        for path in children_root.rglob("*")
        if path.is_file()
    }
    check(after_children == children, "service restart preserves saved children")
    check(
        (keys_path.read_bytes() if keys_path.exists() else b"") == keys,
        "service restart preserves SSH keys",
    )
    worker_deadline = time.time() + E2E_NETWORK_TIMEOUT_S
    while True:
        worker_lines = [
            line for line in sh(["ps", "w"]).splitlines() if "ezui.core.service_restart" in line
        ]
        if not worker_lines or time.time() >= worker_deadline:
            break
        time.sleep(0.1)
    check(not worker_lines, f"service worker does not linger: {worker_lines}")

    host = urllib.parse.urlsplit(http.base).hostname
    check(host is not None, "service restart has a management host")
    luci_status, _url, _body = Client(f"http://{host}:8080").open("/cgi-bin/luci/")
    check(
        luci_status in {200, 302, 303, 401, 403},
        "LuCI backup port responds after service restart",
    )


def form_by_id(html: str, form_id: str) -> str:
    needle = f'id="{form_id}"'
    start = html.find(needle)
    check(start >= 0, f"form {form_id} is on the page")
    form_start = html.rfind("<form", 0, start)
    end = html.find("</form>", start)
    return html[form_start:end]


def internet_checked(form: str) -> bool:
    start = form.find('name="reach" value="wan"')
    if start < 0:
        start = form.find('name="internet"')
    check(start >= 0, "internet switch is on the card")
    tag_start = form.rfind("<input", 0, start)
    tag_end = form.find(">", start)
    return "checked" in form[tag_start:tag_end]


def lan_wan_count() -> int:
    count = 0
    for body in uci_show("firewall").values():
        if (
            body.get(".type") == "forwarding"
            and body.get("src") == "lan"
            and body.get("dest") == "wan"
        ):
            count += 1
    return count


def forwarding_body(firewall: dict, src: str, dest: str) -> dict | None:
    for body in firewall.values():
        if (
            body.get(".type") == "forwarding"
            and body.get("src") == src
            and body.get("dest") == dest
        ):
            return body
    return None


class Cleanup:
    def __init__(self) -> None:
        self._jobs: list = []

    def defer(self, fn) -> None:
        self._jobs.append(fn)

    def run(self) -> None:
        jobs, self._jobs = self._jobs, []
        errors = []
        for fn in reversed(jobs):
            try:
                fn()
            except Exception as exc:
                self._jobs.insert(0, fn)
                errors.append(exc)
        if errors:
            raise ExceptionGroup("router cleanup failed", errors)


def lan_post_fields() -> dict:
    lan = uci_show("network")["lan"]
    dhcp = uci_show("dhcp").get("lan", {})
    raw = str(lan["ipaddr"])
    ip, slash, cidr = raw.partition("/")
    if lan.get("netmask"):
        prefix = prefix_of(str(lan["netmask"]))
    elif slash:
        prefix = int(cidr)
    else:
        prefix = 24
    fields = {
        "csrf": "dev",
        "ipaddr": ip,
        "prefix": str(prefix),
        "start": str(dhcp.get("start") or "100"),
        "limit": str(dhcp.get("limit") or "150"),
        "leasetime": str(dhcp.get("leasetime") or "12h"),
    }
    if str(dhcp.get("dhcpv4") or "") == "disabled" or str(dhcp.get("ignore") or "") == "1":
        fields["ignore"] = "1"
    if lan_ipv6_enabled(lan, dhcp):
        fields["ipv6"] = "1"
    return fields


def firewall_zone(zone_id: str) -> tuple[str, dict]:
    matches = [
        (section, body)
        for section, body in uci_show("firewall").items()
        if body.get(".type") == "zone" and body.get("name") == zone_id
    ]
    if len(matches) != 1:
        raise AssertionError(f"expected one firewall zone {zone_id!r}, got {len(matches)}")
    return matches[0]


def set_lan_internet(http: Client, on: bool) -> None:
    fw = http.get("/firewall")
    card = form_by_id(fw, "lan")
    action = card.split('action="', 1)[1].split('"', 1)[0]
    zone_id = urllib.parse.unquote(action.rsplit("/", 1)[-1])
    section, zone = firewall_zone(zone_id)
    network = zone.get("network") or "lan"
    if isinstance(network, list):
        network = " ".join(network)
    http.post(
        action,
        {
            "csrf": "dev",
            "input": str(zone.get("input") or "ACCEPT"),
            "output": str(zone.get("output") or "ACCEPT"),
            "forward": str(zone.get("forward") or "ACCEPT"),
            "network": network,
            "masq": "1" if str(zone.get("masq") or "") == "1" else "0",
            "internet_set": "1",
            "internet": "1" if on else "0",
        },
    )


DISCOVER_MACS = (
    "52:54:00:11:22:33",
    "52:54:00:e2:e2:11",
    "20:a6:0c:00:00:71",
    "20:a6:0c:00:00:72",
)
DISCOVER_NETS = ("ezui-dyn", "ezui-res", "ezui-in", "ezui-out")
_owned_netns: set[str] = set()
_seen_baseline: dict | None = None
_owned_dhcp: dict[str, tuple[str, str]] = {}
_release_attempts: dict[str, set[str]] = {}


def _has_lease(mac: str) -> bool:
    path = Path("/tmp/dhcp.leases")
    return path.exists() and any(
        len(fields := line.split()) > 1 and fields[1].lower() == mac
        for line in path.read_text().splitlines()
    )


def _owned_dhcp_pids(name: str) -> list[str]:
    owned = []
    for pid in sh(["ip", "netns", "pids", name]).split():
        try:
            command = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        except FileNotFoundError:
            # DHCP event hooks can finish after the namespace PID listing.
            continue
        if (
            Path(command[0].decode()).name == "udhcpc"
            and (b"-i", name.encode()) in zip(command, command[1:])
            and (b"-x", ("hostname:" + _owned_dhcp[name][1]).encode()) in zip(command, command[1:])
        ):
            owned.append(pid)
            print(f"ok owned DHCP process identity: ns={name} pid={pid}")
    return owned


def cleanup_netns() -> None:
    current = {line.split()[0] for line in sh(["ip", "netns", "list"]).splitlines()}
    for name in sorted(_owned_netns):
        if name not in current and name in _owned_dhcp:
            mac, hostname = _owned_dhcp[name]
            if _has_lease(mac):
                raise Fail(
                    f"owned namespace/client absent but lease remains: {name} {mac} {hostname}"
                )
            del _owned_dhcp[name]
            _release_attempts.pop(name, None)
        if name in current:
            if name in _owned_dhcp:
                pids = _owned_dhcp_pids(name)
                mac, hostname = _owned_dhcp[name]
                if _has_lease(mac):
                    print(
                        f"DHCP release: ns={name} mac={mac} pids={pids} "
                        f"dnsmasq={sh(['pidof', 'dnsmasq'], check_status=False).split()}"
                    )
                    if not pids:
                        raise Fail(f"owned lease remains without client: {name} {mac} {hostname}")
                    for pid in pids:
                        if pid in _release_attempts.setdefault(name, set()):
                            raise Fail(
                                f"release unconfirmed; reacquire exact owned client: {name} {mac}"
                            )
                        _release_attempts[name].add(pid)
                        sh(["kill", "-USR2", pid])
                deadline = time.monotonic() + E2E_NETWORK_TIMEOUT_S
                while _has_lease(mac):
                    if time.monotonic() >= deadline:
                        raise Fail(f"owned DHCP release deadline: {name} {mac} pids={pids}")
                    time.sleep(0.1)
                print(
                    f"ok DHCP lease absent: ns={name} mac={mac} "
                    f"dnsmasq={sh(['pidof', 'dnsmasq'], check_status=False).split()}"
                )
                Path(f"/tmp/run/dnsmasq/ezui-dhcp-vendor.{mac.replace(':', '')}").unlink(
                    missing_ok=True
                )
                for pid in _owned_dhcp_pids(name):
                    sh(["kill", "-TERM", pid])
                deadline = time.monotonic() + E2E_NETWORK_TIMEOUT_S
                while sh(["ip", "netns", "pids", name]).split():
                    if time.monotonic() >= deadline:
                        raise Fail(f"owned namespace process drain deadline: {name} {mac}")
                    time.sleep(0.05)
                del _owned_dhcp[name]
                _release_attempts.pop(name, None)
            sh(delete_client_commands(name)[0])
        link = client_peer(name)
        try:
            sh(delete_client_commands(name)[1])
        except Fail:
            # Namespace teardown can remove the peer after our last observation.
            # A checked complete inventory must confirm absence; retain ownership
            # and the original failure if the link remains or inventory is unclear.
            inventory = sh(["ip", "link", "show"])
            links = set(re.findall(r"^\d+: ([^:@ ]+)(?:@[^: ]+)?:", inventory, re.M))
            if not links or link in links:
                raise
        _owned_netns.remove(name)


def cleanup_seen_sample() -> None:
    global _seen_baseline
    if _seen_baseline is None:
        return
    path = Path("/tmp/ezui-seen.json")
    data = json.loads(path.read_text()) if path.exists() else {}
    before = dict(data)
    for mac in DISCOVER_MACS:
        if mac in _seen_baseline:
            data[mac] = _seen_baseline[mac]
        else:
            data.pop(mac, None)
    if data != before:
        path.write_text(json.dumps(data), encoding="utf-8")
    _seen_baseline = None


def shell(http: Client) -> None:
    home = http.get("/")
    for label in (
        "Dashboard",
        "Networks",
        "Firewall",
        "Ad blocking",
        "Parental controls",
        "Settings",
    ):
        check(label in home, f"nav has {label}")
    check("Expert mode" in home, "nav has Expert mode")
    status, location, text = http.open("/login", follow=False)
    if status == 303:
        check(location.endswith("/setup"), f"login without a password goes to setup ({location})")
        text = http.get("/setup")
    check("nav-desktop" not in text, "sign-in page has no navigation")
    settings = http.get("/settings")
    check("General" in settings and "Backup and restart" in settings, "settings page is not a stub")
    check(
        "data-ssh-keys" in settings and "data-ssh-add-open" in settings,
        "settings SSH keys use list UI",
    )
    check(
        "Time settings" in settings and ">Timezone</span>" in settings,
        "settings has time settings and timezone",
    )
    dash = http.get("/")
    check("data-dash" in dash, "dashboard has the devices table")
    check("data-drag" in dash, "dashboard panels can be reordered")
    has_adblock = 'data-box="adblock"' in dash or "data-box='adblock'" in dash
    check(has_adblock, "dashboard has adblock panel")


def forwarding(http: Client, clean: Cleanup) -> None:
    saved = lan_post_fields()
    saved_inet = lan_wan_count() > 0

    def undo() -> None:
        http.post("/network/lan", saved)
        if (lan_wan_count() > 0) != saved_inet:
            set_lan_internet(http, saved_inet)

    clean.defer(undo)
    http.post("/network/lan", saved)
    check(lan_wan_count() == 0, "networks turns internet off and leaves no lan to wan forwarding")
    fw = http.get("/firewall")
    card = form_by_id(fw, "lan")
    check(not internet_checked(card), "firewall shows internet off")
    action = card.split('action="', 1)[1].split('"', 1)[0]
    zone_id = urllib.parse.unquote(action.rsplit("/", 1)[-1])
    section, zone = firewall_zone(zone_id)
    network = zone.get("network") or "lan"
    if isinstance(network, list):
        network = " ".join(network)
    http.post(
        action,
        {
            "csrf": "dev",
            "input": str(zone.get("input") or "ACCEPT"),
            "output": str(zone.get("output") or "ACCEPT"),
            "forward": str(zone.get("forward") or "ACCEPT"),
            "network": network,
            "masq": "1" if str(zone.get("masq") or "") == "1" else "0",
            "internet_set": "1",
            "internet": "1",
        },
    )
    check(lan_wan_count() == 1, "firewall turns internet on and leaves one lan to wan forwarding")
    again = form_by_id(http.get("/network"), "lan")
    check(internet_checked(again), "networks shows internet on")


def fixed_host(http: Client, clean: Cleanup) -> None:
    host_ip = lan_host(231)
    check(
        not any(
            str(body.get("mac", "")).lower() == HOST_MAC or body.get("name") == "ezui-e2e"
            for body in uci_show("dhcp").values()
        ),
        "fixed host identity is unused",
    )

    def drop_host():
        for section, body in uci_show("dhcp").items():
            if str(body.get("mac", "")).lower() == HOST_MAC:
                check(
                    body.get("name") == "ezui-e2e" and body.get("ip") == host_ip,
                    "owned fixed-host identity unchanged",
                )
                http.post("/network/hosts/unpin", {"csrf": "dev", "ip": host_ip})

    clean.defer(drop_host)
    http.post(
        "/network/hosts",
        {"csrf": "dev", "hostname": "ezui-e2e", "mac": HOST_MAC, "ip": host_ip},
    )
    dhcp = uci_show("dhcp")
    section = ""
    for name, body in dhcp.items():
        if body.get(".type") == "host" and str(body.get("mac") or "").lower() == HOST_MAC:
            section = name
            check(str(body.get("ip") or "") == host_ip, "fixed host uci has the posted ip")
    check(bool(section), "fixed host is in dhcp")
    http.post("/network/hosts/unpin", {"csrf": "dev", "ip": host_ip})
    gone = uci_show("dhcp")
    check(
        all(str(body.get("mac") or "").lower() != HOST_MAC for body in gone.values()),
        "deleting the fixed host removes it from dhcp",
    )


def require_lab_devel() -> None:
    """Router integ posts use csrf=dev; that only works with devel_unauth."""
    from ezui.config import load

    check(load().devel_unauth, "config.devel_unauth is on (E2E test config)")


def bad_lan_save(http: Client) -> None:
    """Invalid LAN post must leave UCI untouched."""
    before_net = sh(["uci", "-X", "show", "network"])
    before_dhcp = sh(["uci", "-X", "show", "dhcp"])
    fields = lan_post_fields()
    fields["ipaddr"] = "999.999.999.999"
    status, _loc, text = http.open("/network/lan", fields, follow=False)
    check(status == 400, f"bad lan save returns 400 ({status})")
    lowered = text.lower()
    check(
        "999.999.999.999" in lowered or "invalid" in lowered or "address" in lowered,
        "bad lan save surfaces a form error about the address",
    )
    check(
        "999.999.999.999" not in sh(["uci", "-X", "show", "network"]),
        "bad lan ip never lands in network uci",
    )
    check(
        sh(["uci", "-X", "show", "network"]) == before_net,
        "bad lan save leaves network uci unchanged",
    )
    check(
        sh(["uci", "-X", "show", "dhcp"]) == before_dhcp,
        "bad lan save leaves dhcp uci unchanged",
    )


def weak_password_rejected(http: Client) -> None:
    """Weak first-run or settings password must not change /etc/shadow."""
    shadow_before = Path("/etc/shadow").read_text(encoding="utf-8")
    status, _location, _text = http.open("/setup", follow=False)
    if status == 404:
        # Password already set — install a known strong password, then reject a weak new.
        from ezui.core.auth import set_root_password

        known = "LabPass1!"
        set_root_password(known)
        try:
            after_set = Path("/etc/shadow").read_text(encoding="utf-8")
            status, _loc, text = http.open(
                "/settings/password",
                {"csrf": "dev", "current": known, "new": "abcdefgh"},
                follow=False,
            )
            check(status == 400, f"weak settings password is rejected ({status})")
            check(
                "password" in text.lower() or "meet" in text.lower() or "rules" in text.lower(),
                "settings surfaces a password-rules error",
            )
            check(
                Path("/etc/shadow").read_text(encoding="utf-8") == after_set,
                "weak settings change leaves shadow unchanged",
            )
        finally:
            sh(["passwd", "-d", "root"])
        return
    check(status == 200, f"setup is available when passwordless ({status})")
    status, _loc, text = http.open(
        "/setup",
        {"csrf": "dev", "password": "abcdefgh", "confirm": "abcdefgh"},
        follow=False,
    )
    check(status == 400, f"weak setup password is rejected ({status})")
    check(
        Path("/etc/shadow").read_text(encoding="utf-8") == shadow_before,
        "weak setup leaves shadow unchanged",
    )
    check("password" in text.lower() or "meet" in text.lower(), "setup surfaces a password error")


def wan_input_accept_allowed(http: Client) -> None:
    """WAN zone card can allow router access through the policy toggle."""
    before = sh(["uci", "-X", "show", "firewall"])
    fw = http.get("/firewall")
    check(
        "data-policy-toggle" in fw and 'name="input"' in fw,
        "firewall policy controls are toggles with hidden state",
    )
    card = form_by_id(fw, "wan")
    check('id="wan"' in fw, "lab firewall page has no wan zone card")

    action = card.split('action="', 1)[1].split('"', 1)[0]
    zone_id = urllib.parse.unquote(action.rsplit("/", 1)[-1])
    _section, zone = firewall_zone(zone_id)
    original = str(zone.get("input") or "REJECT")

    def payload(value: str) -> dict[str, str]:
        return {
            "csrf": "dev",
            "input": value,
            "output": str(zone.get("output") or "ACCEPT"),
            "masq": "1" if str(zone.get("masq") or "") == "1" else "0",
        }

    status, _loc, _text = http.open(action, payload("ACCEPT"), follow=False)
    check(status in {200, 303}, f"wan input ACCEPT is saved ({status})")
    _section, saved = firewall_zone(zone_id)
    check(saved.get("input") == "ACCEPT", "wan input ACCEPT is stored")
    status, _loc, _text = http.open(action, payload(original), follow=False)
    check(status in {200, 303}, f"wan input is restored ({status})")
    _section, restored = firewall_zone(zone_id)
    check(restored.get("input") == original, "wan input original value is restored")
    check(sh(["uci", "-X", "show", "firewall"]) == before, "wan input test leaves uci unchanged")


def firewall_policy_topology(http: Client) -> None:
    """The policy card cannot change zone membership or target an unknown section."""
    before = sh(["uci", "-X", "show", "firewall"])
    page = http.get("/firewall")
    check('name="network"' not in page, "firewall cards do not round-trip topology")
    card = form_by_id(page, "lan")
    action = card.split('action="', 1)[1].split('"', 1)[0]
    zone_id = urllib.parse.unquote(action.rsplit("/", 1)[-1])
    section, zone = firewall_zone(zone_id)
    fields = {
        "csrf": "dev",
        "input": str(zone.get("input") or "ACCEPT"),
        "output": str(zone.get("output") or "ACCEPT"),
        "forward": str(zone.get("forward") or ""),
        "masq": "1" if str(zone.get("masq") or "") == "1" else "0",
        "network": "wan",
    }
    status, _location, _text = http.open(action, fields, follow=False)
    check(status in {200, 303}, f"stale hidden membership is ignored ({status})")
    check(
        sh(["uci", "-X", "show", "firewall"]) == before,
        "stale hidden membership leaves firewall uci unchanged",
    )

    status, _location, text = http.open("/firewall/zones/ezui_missing_zone", fields, follow=False)
    check(status == 400, f"unknown firewall zone is refused ({status})")
    check("firewall zone" in text.lower(), "unknown firewall zone surfaces its error")
    check(
        sh(["uci", "-X", "show", "firewall"]) == before,
        "unknown firewall zone leaves firewall uci unchanged",
    )


def vlans(http: Client, clean: Cleanup) -> None:
    def refs(value, name: str) -> bool:
        values = value if isinstance(value, list) else [value] if value else []
        return name in values

    network = uci_show("network")
    check(VLAN_NAME not in network, "e2e vlan is not present before create")
    check(
        not any(
            body.get(".type") == "device"
            and body.get("type") == "bridge"
            and body.get("name") == f"br_{VLAN_NAME}"
            for body in network.values()
        ),
        "e2e vlan bridge is not present before create",
    )
    check(RENAMED_VLAN_NAME not in network, "rename destination is unused")

    def drop_vlan() -> None:
        for name in (VLAN_NAME, RENAMED_VLAN_NAME):
            if name in uci_show("network"):
                http.post(f"/network/{name}/delete", {"csrf": "dev"})

    clean.defer(drop_vlan)
    http.post(
        "/network/add",
        {
            "csrf": "dev",
            "name": VLAN_NAME,
            "port_tagged": VLAN_PARENT,
            "vid": str(VLAN_VID),
            "ipaddr": VLAN_IP,
            "prefix": "24",
            "ignore": "0",
        },
    )
    network = uci_show("network")
    check(VLAN_NAME in network, "create adds the vlan interface section")
    bd = next(
        (
            body
            for body in network.values()
            if body.get(".type") == "device"
            and body.get("type") == "bridge"
            and body.get("name") == f"br_{VLAN_NAME}"
        ),
        None,
    )
    check(bd is not None, "create adds the vlan bridge section")
    iface = network[VLAN_NAME]
    check(
        str(iface.get("ezui_vid") or "") == str(VLAN_VID),
        "vlan interface has the expected id",
    )
    check(str(bd.get("name") or "") == f"br_{VLAN_NAME}", "vlan interface uses the bridge device")
    ports = bd.get("ports")
    if isinstance(ports, str):
        ports = ports.split()
    check(
        f"{VLAN_PARENT}.{VLAN_VID}" in list(ports or []),
        "vlan bridge includes the tagged device",
    )
    _vd_section, vd = vlan_device(network, f"{VLAN_PARENT}.{VLAN_VID}")
    check(bool(vd), "vlan device exists")
    check(str(vd.get("vid") or "") == str(VLAN_VID), "vlan device has the expected id")
    check(str(vd.get("ifname") or "") == VLAN_PARENT, "vlan device uses the chosen tagged port")
    iface_ip = str(network[VLAN_NAME].get("ipaddr") or "")
    check(iface_ip == VLAN_IP, "vlan interface has the expected ip")
    check(
        str(network[VLAN_NAME].get("device") or "") == f"br_{VLAN_NAME}",
        "iface sits on the bridge",
    )

    dhcp = uci_show("dhcp")
    check(VLAN_NAME in dhcp, "create adds a dhcp section for the vlan")
    check(str(dhcp[VLAN_NAME].get("ignore") or "") != "1", "vlan dhcp is on when requested")

    firewall = uci_show("firewall")
    check(
        any(
            body.get(".type") == "zone" and body.get("name") == VLAN_NAME
            for body in firewall.values()
        ),
        "create adds a firewall zone for the vlan",
    )
    check(
        forwarding_body(firewall, VLAN_NAME, "wan") is None,
        "isolated vlan has no wan forwarding until internet is turned on",
    )

    page = http.get("/network")
    check(f'id="{VLAN_NAME}"' in page, "network page shows the new vlan card")

    http.post(
        f"/network/{VLAN_NAME}",
        {
            "csrf": "dev",
            "ipaddr": VLAN_IP,
            "prefix": "24",
            "start": "110",
            "limit": "40",
            "leasetime": "12h",
            "internet": "1",
        },
    )
    dhcp = uci_show("dhcp")[VLAN_NAME]
    check(str(dhcp.get("start") or "") == "110", "vlan save updates dhcp pool start")
    check(str(dhcp.get("limit") or "") == "40", "vlan save updates dhcp pool size")
    check(
        forwarding_body(uci_show("firewall"), VLAN_NAME, "wan") is not None,
        "vlan save turns internet on",
    )

    card = form_by_id(http.get("/network"), VLAN_NAME)
    check(internet_checked(card), "vlan card shows internet on after save")

    fields = {
        "csrf": "dev",
        "ipaddr": VLAN_IP,
        "prefix": "24",
        "start": "110",
        "limit": "40",
        "leasetime": "12h",
        "internet": "1",
    }
    http.post(f"/network/{VLAN_NAME}", {**fields, "ignore": "1"})
    check(
        uci_show("dhcp")[VLAN_NAME].get("dhcpv4") == "disabled",
        "DHCP off disables dynamic allocation",
    )
    http.post(f"/network/{VLAN_NAME}", fields)
    check(
        uci_show("dhcp")[VLAN_NAME].get("dhcpv4") == "server", "DHCP on restores dynamic allocation"
    )
    http.post(f"/network/bounce/{VLAN_NAME}", {"csrf": "dev"})
    state = sh(["ip", "addr", "show", "dev", f"br_{VLAN_NAME}"])
    flags = state.splitlines()[0].split("<", 1)[1].split(">", 1)[0].split(",")
    check(
        "UP" in flags and f"inet {VLAN_IP}/24" in state,
        "disposable interface is up with expected address after real bounce",
    )
    for old, new in ((VLAN_NAME, RENAMED_VLAN_NAME), (RENAMED_VLAN_NAME, VLAN_NAME)):
        http.post(f"/network/{old}", {**fields, "iface_name": new})
        network = uci_show("network")
        check(old not in network and new in network, "rename moves interface")
        check(network[new]["device"] == f"br_{new}", "rename updates bridge reference")
        dhcp = uci_show("dhcp")
        check(
            any(
                body.get(".type") == "dhcp" and refs(body.get("interface"), new)
                for body in dhcp.values()
            ),
            "rename preserves DHCP reference",
        )
        firewall = uci_show("firewall")
        check(
            any(
                body.get(".type") == "zone" and body.get("name") == new
                for body in firewall.values()
            ),
            "rename preserves zone",
        )
        check(forwarding_body(firewall, new, "wan") is not None, "rename preserves WAN reach")
        check(forwarding_body(firewall, old, "wan") is None, "rename moves the old WAN reach")
        check(
            any(
                body.get(".type") == "rule"
                and body.get("ezui_type") == "service"
                and body.get("src") == new
                for body in firewall.values()
            ),
            "rename preserves service rule",
        )

    http.post(f"/network/{VLAN_NAME}/delete", {"csrf": "dev"})
    network = uci_show("network")
    dhcp = uci_show("dhcp")
    firewall = uci_show("firewall")
    check(VLAN_NAME not in network, "delete removes the vlan interface")
    check(
        not any(
            body.get(".type") == "device"
            and body.get("type") == "bridge"
            and body.get("name") == f"br_{VLAN_NAME}"
            for body in network.values()
        ),
        "delete removes the vlan bridge",
    )
    check(
        vlan_device(network, f"{VLAN_PARENT}.{VLAN_VID}")[0] is None,
        "delete removes the tagged vlan device",
    )
    check(
        not any(
            body.get(".type") == "dhcp" and refs(body.get("interface"), VLAN_NAME)
            for body in dhcp.values()
        ),
        "delete removes the vlan dhcp section",
    )
    check(
        not any(
            body.get(".type") == "zone" and body.get("name") == VLAN_NAME
            for body in firewall.values()
        ),
        "delete removes the vlan firewall zone",
    )
    check(
        forwarding_body(firewall, VLAN_NAME, "wan") is None,
        "delete removes vlan wan forwarding",
    )
    gone = http.get("/network")
    check(f'id="{VLAN_NAME}"' not in gone, "network page hides the vlan after delete")


def vlan_identity_pair(http: Client, clean: Cleanup) -> None:
    """Underscored VLAN names own only their bridge's tagged devices."""

    def add(name: str, vid: int, ip: str) -> None:
        http.post(
            "/network/add",
            {
                "csrf": "dev",
                "name": name,
                "port_tagged": VLAN_PARENT,
                "vid": str(vid),
                "ipaddr": ip,
                "prefix": "24",
                "ignore": "0",
            },
        )
        network = uci_show("network")
        check(name in network, f"{name} is created")
        check(
            vlan_device(network, f"{VLAN_PARENT}.{vid}")[0] is not None,
            f"{name} has its tagged device",
        )

    def drop() -> None:
        for name in (PAIR_NAME, PAIR_PREFIXED_NAME):
            if name in uci_show("network"):
                http.post(f"/network/{name}/delete", {"csrf": "dev"})

    clean.defer(drop)
    for name in (PAIR_NAME, PAIR_PREFIXED_NAME):
        check(name not in uci_show("network"), f"{name} is absent before pair test")

    add(PAIR_NAME, PAIR_VID, "10.86.0.1")
    add(PAIR_PREFIXED_NAME, PAIR_PREFIXED_VID, "10.85.0.1")
    prefixed_section, _prefixed_body = vlan_device(
        uci_show("network"), f"{VLAN_PARENT}.{PAIR_PREFIXED_VID}"
    )
    sh(["uci", "set", f"network.{prefixed_section}.ezui_extra=keep"])
    sh(["uci", "commit", "network"])
    http.post(f"/network/{PAIR_NAME}/delete", {"csrf": "dev"})
    network = uci_show("network")
    check(PAIR_NAME not in network, "deleting the shorter name removes its interface")
    prefixed_section, prefixed_body = vlan_device(network, f"{VLAN_PARENT}.{PAIR_PREFIXED_VID}")
    check(
        prefixed_section is not None,
        "deleting the shorter name preserves the longer name's tagged device",
    )
    check(
        prefixed_body.get("ezui_extra") == "keep",
        "preserved sibling tagged device keeps its unknown option",
    )
    http.post(f"/network/{PAIR_PREFIXED_NAME}/delete", {"csrf": "dev"})

    add(PAIR_PREFIXED_NAME, PAIR_PREFIXED_VID, "10.85.0.1")
    add(PAIR_NAME, PAIR_VID, "10.86.0.1")
    network = uci_show("network")
    check(
        vlan_device(network, f"{VLAN_PARENT}.{PAIR_VID}")[0] is not None,
        "shorter name is created after",
    )
    prefixed_section, _prefixed_body = vlan_device(network, f"{VLAN_PARENT}.{PAIR_PREFIXED_VID}")
    check(prefixed_section is not None, "longer name survives shorter-name creation")
    sh(["uci", "set", f"network.{prefixed_section}.ezui_extra=keep"])
    sh(["uci", "commit", "network"])
    http.post(f"/network/{PAIR_NAME}/delete", {"csrf": "dev"})
    network = uci_show("network")
    prefixed_section, prefixed_body = vlan_device(network, f"{VLAN_PARENT}.{PAIR_PREFIXED_VID}")
    check(prefixed_section is not None, "longer tagged device survives reverse-order delete")
    check(
        prefixed_body.get("ezui_extra") == "keep",
        "reverse-order delete preserves the sibling's unknown option",
    )
    http.post(f"/network/{PAIR_PREFIXED_NAME}/delete", {"csrf": "dev"})
    check(
        PAIR_NAME not in uci_show("network") and PAIR_PREFIXED_NAME not in uci_show("network"),
        "VLAN identity pair cleanup is complete",
    )


def parental(http: Client, clean: Cleanup) -> None:
    check(
        'data-tri-action="/parental/mode"' in http.get("/parental"),
        "all-children control is present without mutating unrelated children",
    )
    before = set(uci_show("firewall"))
    children_dir = Path("/etc/ezui/profiles")
    had = set(os.listdir(children_dir)) if children_dir.exists() else set()
    http.post("/parental", {"csrf": "dev", "name": "E2E Kid"})
    created = set(os.listdir(children_dir)) - had
    check(len(created) == 1, "one child file was added")
    child_id = created.pop().removesuffix(".yaml")

    def drop_child() -> None:
        if (children_dir / f"{child_id}.yaml").exists():
            http.post(f"/parental/{child_id}/delete", {"csrf": "dev"})

    clean.defer(drop_child)
    http.post(
        f"/parental/{child_id}",
        {
            "csrf": "dev",
            "name": "E2E Kid",
            "devices_json": json.dumps(
                [
                    {
                        "label": "e2e-laptop",
                        "match": "mac",
                        "mac": CHILD_MAC,
                        "hostname": "e2e-laptop",
                    }
                ]
            ),
        },
    )
    http.post("/parental/mode", {"csrf": "dev", "ids": child_id, "mode": "deny"})
    fw = uci_show("firewall")
    added = [name for name in fw if name not in before]
    check(
        bool(added)
        and all(
            name == f"ezui_pc_block_{child_id}" or name.startswith(f"ezui_pc_schedule_{child_id}_")
            for name in added
        ),
        f"new firewall sections are parental rules got {added}",
    )
    block = next((fw[name] for name in added if name == f"ezui_pc_block_{child_id}"), None)
    check(block is not None, "block mode adds a parental block rule")
    assert block is not None
    macs = block.get("src_mac")
    if isinstance(macs, str):
        macs = [macs]
    check(CHILD_MAC in list(macs or []), "parental block rule matches the device mac")
    check(str(block.get("target") or "") == "REJECT", "parental block rule rejects")
    page = http.get("/firewall")
    check("ezui_pc_" not in page, "firewall page hides parental sections")
    html = http.get("/parental")
    check(
        "Settings for all children" in html and 'data-mode="block"' in html,
        "parental page has the tri control",
    )
    check(
        "time-table" in html and "data-kid-edit" in html,
        "parental page has inline schedule editor",
    )
    net = http.get("/network")
    check("data-picker" in net, "network cards expose the address picker")
    check("feed-bundles" in http.get("/adblock"), "adblock page has feed bundles")
    fw = http.get("/firewall")
    check(
        "data-draft" in fw and "global-rules" in fw,
        "firewall exposes draft rows for rules",
    )
    check(
        'data-note="wan-rules"' in fw or 'data-note="lan-rules"' in fw,
        "firewall rules have inline help",
    )
    check("data-ip" in fw, "firewall rule drafts use pinned device pickers")
    check(
        "WAN (Internet)" in fw or "LAN (Your network)" in fw,
        "firewall reach switches use network titles",
    )
    check(
        'data-k="advanced"' in fw and "Allow access to other networks" in fw,
        "firewall keeps reach help inside advanced panel",
    )


def adblock(http: Client, clean: Cleanup) -> None:
    from ezui.config import load

    ai_descriptions = "1" if load().ai_descriptions else "0"
    page = http.get("/adblock")
    check("adguard" in page, "adblock page lists a real feed")
    check("HaGeZi" in page or "Steven Black" in page, "adblock groups use source families")
    check("feed-cat" in page and "data-source" in page, "adblock feed categories are grouped")
    check(
        "Built-in block lists" in page and "feed-built-in" in page,
        "adblock shows built-in lists before source families",
    )
    check(
        "Use this router's DNS on all devices" in html.unescape(page),
        "adblock global settings include router DNS for all devices",
    )
    global_cfg = uci_show("adblock").get("global", {})
    before_force = global_cfg.get("adb_nftforce")
    before_safe = global_cfg.get("adb_safesearch")

    def undo_adblock() -> None:
        now = uci_show("adblock").get("global", {})
        if now.get("adb_nftforce") == before_force and now.get("adb_safesearch") == before_safe:
            return
        http.post(
            "/adblock/global",
            {
                "csrf": "dev",
                "nftforce": before_force or "0",
                "safesearch": before_safe or "0",
                "ai_descriptions": ai_descriptions,
                "pollinations_key": "",
            },
        )

    clean.defer(undo_adblock)
    http.post(
        "/adblock/global",
        {
            "csrf": "dev",
            "nftforce": "1",
            "safesearch": "1",
            "ai_descriptions": ai_descriptions,
            "pollinations_key": "",
        },
    )
    global_after = uci_show("adblock")["global"]
    check(global_after.get("adb_safesearch") == "1", "global save persists safesearch")
    http.post(
        "/adblock/global",
        {
            "csrf": "dev",
            "nftforce": "1",
            "safesearch": "1",
            "ai_descriptions": ai_descriptions,
            "pollinations_key": "",
        },
    )
    check(uci_show("adblock")["global"] == global_after, "repeat global save is no-op")
    after = uci_show("adblock").get("global", {}).get("adb_nftforce")
    check(after == "1", "adblock global save turns on adb_nftforce")
    undo_adblock()
    status, _url, text = http.open("/adblock/status.json")
    check(status == 200 and "domains" in text, "adblock status is the package count")

    def settle() -> None:
        deadline = time.time() + E2E_SERVICE_TIMEOUT_S * 3
        while time.time() < deadline:
            status, _url, text = http.open("/adblock/status.json")
            if status == 200:
                view = json.loads(text)
                if (
                    view.get("restarting") is False
                    and view.get("runtime") != "loading"
                    and view.get("application", {}).get("state") != "pending"
                ):
                    return
            time.sleep(1)
        raise Fail("adblock restart did not settle")

    list_path = Path("/etc/adblock/adblock.allowlist")
    before_list = list_path.read_text() if list_path.exists() else None

    def undo_list() -> None:
        if before_list is None:
            list_path.unlink(missing_ok=True)
        else:
            list_path.write_text(before_list)

    clean.defer(undo_list)
    settle()
    names = [f"ezui-domain-{index:02d}.example" for index in range(55)]
    posted = [("csrf", "dev"), ("domains_save", "1")]
    posted.extend(("domains", name) for name in names)
    status, _url, text = http.open("/adblock/names/allow", posted)
    check(status == 200, f"custom allow list saves more than 50 domains ({status})")
    settle()
    written = list_path.read_text().splitlines()
    check(all(written.count(name) == 1 for name in names), "custom allow list keeps all 55 domains")
    before_repeat = list_path.read_bytes()
    status, _url, _text = http.open("/adblock/names/allow", posted)
    check(status == 200, f"repeated custom list save is accepted ({status})")
    check(list_path.read_bytes() == before_repeat, "repeated custom list save is a no-op")
    before_invalid = list_path.read_bytes()
    status, _url, _text = http.open(
        "/adblock/names/allow",
        [("csrf", "dev"), ("domains_save", "1"), ("domains", "bad domain")],
        headers={"X-EZUI-Submit": "1"},
    )
    check(status == 400, f"invalid custom domain is rejected ({status})")
    check(list_path.read_bytes() == before_invalid, "invalid custom domain preserves list bytes")


def timezone_settings(http: Client, clean: Cleanup) -> None:
    from ezui.config import load

    system = uci_show("system")
    section = next(name for name, body in system.items() if body.get(".type") == "system")
    original = dict(system[section])
    week_start = load().week_start
    zone = str(original.get("zonename") or "UTC")

    def local_clock(posix: str) -> tuple[int, int]:
        import ctypes

        original_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = posix
            ctypes.CDLL(None).tzset()
            now = time.localtime()
            return now.tm_wday, now.tm_hour
        finally:
            if original_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = original_tz
            ctypes.CDLL(None).tzset()

    def restore():
        http.post("/settings/time", {"csrf": "dev", "timezone": zone, "week_start": week_start})
        for option in ("zonename", "timezone"):
            if option not in original:
                sh(["uci", "-q", "delete", f"system.{section}.{option}"], check_status=False)
        sh(["uci", "commit", "system"])

    clean.defer(restore)
    original_posix = str(original.get("timezone") or Path("/etc/TZ").read_text().strip() or "GMT0")
    # Establish a known starting clock zone; restoring the original zone may
    # itself change the expected status.
    http.post("/settings/time", {"csrf": "dev", "timezone": "UTC", "week_start": week_start})
    day, hour = local_clock("GMT0")
    start = f"{hour:02d}:00"
    end = "24:00" if hour == 23 else f"{hour + 1:02d}:00"
    name = f"tz {secrets.token_hex(3)}"
    status_code, location, _text = http.open(
        "/parental",
        {
            "csrf": "dev",
            "name": name,
            "schedule_json": json.dumps([{"days": [day], "start": start, "end": end}]),
            "devices_json": "[]",
            "mode": "schedule",
        },
        follow=False,
    )
    check(status_code == 303, f"timezone status child create ({status_code})")
    identity = location.rsplit("/", 1)[-1]
    clean.defer(lambda: http.post(f"/parental/{identity}/delete", {"csrf": "dev"}))

    def child_status() -> dict:
        payload = json.loads(http.get("/api/parental/status"))
        return next(kid for kid in payload["children"] if kid["id"] == identity)

    def expected_blocked(posix: str) -> bool:
        local_day, local_hour = local_clock(posix)
        return local_day != day or not hour <= local_hour < (hour + 1)

    check(child_status()["blocked"] is False, "parental status uses the running process timezone")
    http.post(
        "/settings/time", {"csrf": "dev", "timezone": "Europe/Berlin", "week_start": week_start}
    )
    saved = uci_show("system")[section]
    check(
        saved["zonename"] == "Europe/Berlin" and str(saved["timezone"]).startswith("CET"),
        "timezone save persists named and POSIX values",
    )
    check(Path("/etc/TZ").read_text().startswith("CET"), "timezone save updates runtime TZ")
    check(
        child_status()["blocked"] is True,
        "timezone save updates parental status in the running process",
    )
    http.post(
        "/settings/time", {"csrf": "dev", "timezone": "Europe/Berlin", "week_start": week_start}
    )
    check(uci_show("system")[section] == saved, "repeat timezone save is no-op")
    restore()
    check(
        child_status()["blocked"] is expected_blocked(original_posix),
        "timezone restore updates parental status",
    )


def _client(name: str, mac: str) -> None:
    for argv in create_client_commands(name, mac):
        sh(argv)
    _owned_netns.add(name)


def _dhcp(name: str, hostname: str) -> None:
    _owned_dhcp[name] = (DISCOVER_MACS[DISCOVER_NETS.index(name)], hostname)
    _release_attempts[name] = set()
    sh(dhcp_client_commands(name, hostname)[0])


def _ns(name: str, *args: str, check_status: bool = True) -> str:
    return sh(["ip", "netns", "exec", name, *args], check_status=check_status)


def _forget_neighbors(*ips: str) -> None:
    for ip in ips:
        sh(["ip", "neigh", "del", ip, "dev", "br-lan"], check_status=False)


def _cleanup_discovery(drop_reservation, *ips: str) -> None:
    cleanup_netns()
    drop_reservation()
    _forget_neighbors(*ips)
    cleanup_seen_sample()


def discover_clients(clean: Cleanup | None = None, *, fail_after_dhcp: bool = False) -> None:
    """DHCP dynamic, DHCP reserved, and static addresses in and out of the LAN."""
    global _seen_baseline
    current = {line.split()[0] for line in sh(["ip", "netns", "list"]).splitlines()}
    check(not current.intersection(DISCOVER_NETS), "discovery namespace names are unused")
    for name in DISCOVER_NETS:
        check(
            not sh(["ip", "link", "show", f"{name}-br"], check_status=False),
            f"discovery peer {name}-br is unused",
        )
    lease_file = Path("/tmp/dhcp.leases")
    baseline_leases = {
        fields[1]: fields[1:]
        for line in lease_file.read_text().splitlines()
        if len(fields := line.split()) >= 4 and fields[1] not in DISCOVER_MACS
    }
    gateway = lan_ipv4()
    reserved_ip = lan_host(61)
    inside_ip = lan_host(71)
    prefix = lan_network().prefixlen
    section = "e2e_reserved"
    dhcp = uci_show("dhcp")
    check(
        section not in dhcp
        and not any(body.get("name") == "e2e-reserved" for body in dhcp.values()),
        "reserved discovery host identity is unused",
    )
    seen_path = Path("/tmp/ezui-seen.json")
    _seen_baseline = json.loads(seen_path.read_text()) if seen_path.exists() else {}
    try:
        sh(["uci", "set", f"dhcp.{section}=host"])
        sh(["uci", "set", f"dhcp.{section}.name=e2e-reserved"])
        sh(["uci", "set", f"dhcp.{section}.mac=52:54:00:e2:e2:11"])
        sh(["uci", "set", f"dhcp.{section}.ip={reserved_ip}"])
        sh(["uci", "commit", "dhcp"])
        sh(["/etc/init.d/dnsmasq", "reload"])
        _client("ezui-dyn", "52:54:00:11:22:33")
        _dhcp("ezui-dyn", "e2e-dynamic")
        if fail_after_dhcp:
            raise Fail("intentional failure after DHCP acquisition")
        _client("ezui-res", "52:54:00:e2:e2:11")
        _dhcp("ezui-res", "e2e-reserved")
        _client("ezui-in", "20:a6:0c:00:00:71")
        _ns("ezui-in", "ip", "addr", "add", f"{inside_ip}/{prefix}", "dev", "ezui-in")
        _ns("ezui-in", "ping", "-c", "1", "-W", "1", gateway)
        _client("ezui-out", "20:a6:0c:00:00:72")
        _ns("ezui-out", "ip", "addr", "add", f"{OUTSIDE_IP}/24", "dev", "ezui-out")
        _ns("ezui-out", "ip", "route", "add", f"{gateway}/32", "dev", "ezui-out")
        _ns(
            "ezui-out",
            "ping",
            "-c",
            "1",
            "-W",
            "1",
            "-I",
            OUTSIDE_IP,
            gateway,
            check_status=False,
        )
        from ezui.core.seen import sample

        seen = sample()
        dynamic = seen["52:54:00:11:22:33"]
        check(dynamic["managed"] is True, "dynamic dhcp client is seen")
        check(dynamic["hostname"] == "e2e-dynamic", "dynamic client keeps its hostname")
        check(dynamic["in_range"] is True and dynamic["iface"] == "lan", "dynamic client is on lan")
        reserved = seen["52:54:00:e2:e2:11"]
        check(reserved["managed"] is True, "reserved client is served by dhcp")
        check(reserved["ip"] == reserved_ip, f"reserved client keeps {reserved_ip}")
        check(reserved["hostname"] == "e2e-reserved", "reserved client keeps its hostname")
        inside = seen["20:a6:0c:00:00:71"]
        check(inside["managed"] is False, "static lan address is not a lease")
        check(inside["ip"] == inside_ip, "static lan address is seen")
        check(inside["in_range"] is True, "static lan address is in range")
        outside = seen["20:a6:0c:00:00:72"]
        check(outside["managed"] is False, "off-subnet host is not a lease")
        check(outside["iface"] == "lan", "off-subnet host is seen on lan")
        check(outside["in_range"] is False, "off-subnet host is marked outside")
        dash = Client().get("/")
        net = Client().get("/network")
        for ip in (inside_ip, OUTSIDE_IP):
            check(ip in dash and ip in net, f"{ip} is listed")
        check("outside subnet" in dash and "outside subnet" in net, "outside address is marked")
        check(f'data-pin="{OUTSIDE_IP}"' not in dash, "outside address cannot be pinned")
        check(f'data-pin="{inside_ip}"' in dash, "in-range static address can be pinned")
    finally:
        reservation_pending = False

        def drop_reservation():
            nonlocal reservation_pending
            check(not _owned_dhcp, "owned DHCP clients released before reservation teardown")
            print(
                f"DHCP reservation teardown: dnsmasq="
                f"{sh(['pidof', 'dnsmasq'], check_status=False).split()}"
            )
            body = uci_show("dhcp").get(section)
            if body is not None:
                check(
                    body.get("name") in {None, "e2e-reserved"},
                    "reserved discovery host identity unchanged",
                )
                reservation_pending = True
                sh(["uci", "delete", f"dhcp.{section}"])
            if reservation_pending:
                sh(["uci", "commit", "dhcp"])
                sh(["/etc/init.d/dnsmasq", "reload"])
                reservation_pending = False

        cleanup = clean if clean is not None else Cleanup()
        cleanup.defer(lambda: _cleanup_discovery(drop_reservation, inside_ip, OUTSIDE_IP))
        acquired_macs = {value[0] for value in _owned_dhcp.values()}
        cleanup.run()
        after_leases = {
            fields[1]: fields[1:]
            for line in lease_file.read_text().splitlines()
            if len(fields := line.split()) >= 4
        }
        check(
            all(after_leases.get(mac) == values for mac, values in baseline_leases.items()),
            "unrelated baseline leases preserved",
        )
        check(not set(after_leases).intersection(acquired_macs), "owned DHCP leases cleaned")


def main() -> None:
    clean = Cleanup()
    try:
        http = Client()
        shell(http)
        bad_lan_save(http)
        weak_password_rejected(http)
        wan_input_accept_allowed(http)
        firewall_policy_topology(http)
        forwarding(http, clean)
        fixed_host(http, clean)
        vlans(http, clean)
        vlan_identity_pair(http, clean)
        parental(http, clean)
        adblock(http, clean)
        timezone_settings(http, clean)
        discover_clients(clean)
        service_restart(http)
        print("router integ passed")
    finally:
        try:
            clean.run()
        finally:
            try:
                cleanup_netns()
                cleanup_seen_sample()
            finally:
                sh(["passwd", "-d", "root"])
        print("router integ cleanup done")


if __name__ == "__main__":
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    receipt = None
    receipt_path = None
    try:
        require_lab_devel()
        receipt, receipt_path = acquire_lock()
        try:
            if len(sys.argv) > 1 and sys.argv[1] == "discover":
                discover_clients()
            elif len(sys.argv) > 1 and sys.argv[1] == "discover-failure":
                try:
                    discover_clients(fail_after_dhcp=True)
                except Fail as exc:
                    if str(exc) != "intentional failure after DHCP acquisition":
                        raise
                    print("ok intentional DHCP failure cleaned safely")
                else:
                    raise Fail("intentional DHCP failure did not run")
            else:
                main()
        finally:
            if receipt is not None and receipt_path is not None:
                release_lock(receipt, receipt_path)
    except Fail as exc:
        print(f"FAIL {exc}")
        raise SystemExit(1) from exc
