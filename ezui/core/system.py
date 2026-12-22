"""Read-only router status for the dashboard."""

import json
import os
import re
import threading
import time

from ezui import paths
from ezui.core import uci
from ezui.core.run import CommandError, run


def now_ms() -> int:
    """Current router wall-clock time without reading any router configuration."""
    return time.time_ns() // 1_000_000


def boot_id() -> str:
    """Return machine boot identity, or empty when the platform cannot expose it."""
    try:
        return paths.p("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def parse_meminfo(text: str) -> tuple[int, int]:
    values: dict[str, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].endswith(":"):
            key = parts[0][:-1]
            if parts[1].isdigit():
                values[key] = int(parts[1])
    total = values.get("MemTotal", 0)
    free = values.get("MemAvailable", values.get("MemFree", 0))
    return total, free


def parse_ipv4(text: str, device: str | None) -> str | None:
    current = ""
    for line in text.splitlines():
        if not line.startswith(" ") and line.split(":")[0].strip().isdigit():
            current = line.split(":")[1].strip().split()[0]
        if "inet " in line and (device is None or current == device):
            return line.split()[1].split("/")[0]
    return None


def snapshot() -> dict:
    uptime = 0
    uptime_path = paths.p("/proc/uptime")
    if uptime_path.exists():
        uptime = int(float(uptime_path.read_text().split()[0]))
    mem_total, mem_free = (0, 0)
    mem_path = paths.p("/proc/meminfo")
    if mem_path.exists():
        mem_total, mem_free = parse_meminfo(mem_path.read_text(encoding="utf-8", errors="replace"))
    network = uci.show_section("network", "wan")
    wan_dev = str(network.get("device") or "")
    wan = None
    try:
        argv = ["ip", "-4", "addr", "show"]
        if wan_dev:
            argv.extend(["dev", wan_dev])
        wan = parse_ipv4(run(argv), wan_dev or None)
    except CommandError:
        wan = None
    rates = sample_rates()
    used = mem_total - mem_free if mem_total else 0
    disk = disk_usage()
    flows, flow_max = conntrack()
    return {
        "now": now_ms(),
        "uptime": uptime,
        "wan": wan,
        "cpu": {"pct": rates["cpu"], "temp_c": cpu_temp()},
        "memory": {"used": used * 1024, "total": mem_total * 1024} if mem_total else None,
        "disk": {"used": disk[0], "total": disk[1]} if disk else None,
        "connections": {"count": flows, "max": flow_max},
        "ifaces": rates["ifaces"],
    }


def _read_cpu() -> tuple[int, int] | None:
    path = paths.p("/proc/stat")
    if not path.exists():
        return None
    parts = path.read_text().splitlines()[0].split()
    nums = [int(item) for item in parts[1:] if item.isdigit()]
    if len(nums) < 4:
        return None
    idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
    return sum(nums), idle


def _read_dev() -> dict[str, tuple[int, int]]:
    path = paths.p("/proc/net/dev")
    if not path.exists():
        return {}
    rows = {}
    for line in path.read_text().splitlines()[2:]:
        if ":" not in line:
            continue
        name, rest = line.split(":", 1)
        parts = rest.split()
        if len(parts) < 9:
            continue
        rows[name.strip()] = (int(parts[0]), int(parts[8]))
    return rows


_RATE_LOCK = threading.Lock()
_RATE_MAX_AGE_S = 60.0
_RATE_MIN_INTERVAL_S = 0.2
_RATE_STATE: dict = {
    "at": None,
    "counters": None,
    "rates": {"cpu": None, "ifaces": []},
    "rates_at": None,
}


def _recent_rates(now: float) -> dict:
    rates_at = _RATE_STATE["rates_at"]
    if rates_at is None or now - rates_at > _RATE_MAX_AGE_S:
        return {"cpu": None, "ifaces": []}
    return _RATE_STATE["rates"]


def _compute_rates(previous: tuple, current: tuple, now: float, elapsed: float) -> dict:
    cpu_prev, dev_prev = previous
    cpu_now, dev_now = current
    result: dict = {"cpu": None, "ifaces": []}
    if cpu_prev and cpu_now and cpu_now[0] > cpu_prev[0]:
        busy = (cpu_now[0] - cpu_prev[0]) - (cpu_now[1] - cpu_prev[1])
        result["cpu"] = min(100, round(100 * busy / (cpu_now[0] - cpu_prev[0])))
    for name, (rx, tx) in dev_now.items():
        old = dev_prev.get(name)
        if old is None or elapsed <= 0:
            continue
        result["ifaces"].append(
            {
                "name": name,
                "down": max(0, (rx - old[0]) * 8 / elapsed),
                "up": max(0, (tx - old[1]) * 8 / elapsed),
            }
        )
    _RATE_STATE.update(at=now, counters=current, rates=result, rates_at=now)
    return result


def sample_rates() -> dict:
    """CPU/interface rates from consecutive samples, reusing a recent result."""
    cpu = _read_cpu()
    dev = _read_dev()
    now = time.monotonic()
    with _RATE_LOCK:
        previous = _RATE_STATE["counters"]
        if cpu is None or dev is None:
            return _recent_rates(now)
        if previous is None or now - _RATE_STATE["at"] > _RATE_MAX_AGE_S:
            _RATE_STATE.update(at=now, counters=(cpu, dev))
            return _recent_rates(now)
        elapsed = now - _RATE_STATE["at"]
        if elapsed < _RATE_MIN_INTERVAL_S:
            return _recent_rates(now)
        return _compute_rates(previous, (cpu, dev), now, elapsed)


def disk_usage() -> tuple[int, int] | None:
    try:
        stat = os.statvfs("/")
    except OSError:
        return None
    total = stat.f_blocks * stat.f_frsize
    free = stat.f_bavail * stat.f_frsize
    if not total:
        return None
    return total - free, total


def _temp_from_sensors() -> float | None:
    import re

    try:
        text = run(["sensors"], timeout=15)
    except Exception:
        return None
    for line in text.splitlines():
        if "°C" not in line and " C" not in line:
            continue
        if not any(tag in line for tag in ("Core", "Tdie", "Package", "CPU", "temp")):
            continue
        match = re.search(r"\+?(-?\d+(?:\.\d+)?)\s*°?C", line)
        if match:
            return float(match.group(1))
    return None


def cpu_temp() -> float | None:
    try:
        root = paths.p("/sys/class/thermal")
        if root.exists():
            for path in sorted(root.glob("thermal_zone*/temp")):
                try:
                    raw = int(path.read_text().strip())
                except (ValueError, OSError):
                    continue
                if raw > 0:
                    return raw / 1000
    except OSError:
        pass
    return _temp_from_sensors()


def conntrack() -> tuple[int | None, int | None]:
    count = _proc_int("/proc/sys/net/netfilter/nf_conntrack_count")
    maximum = _proc_int("/proc/sys/net/netfilter/nf_conntrack_max")
    return count, maximum


def _proc_int(path: str) -> int | None:
    file = paths.p(path)
    if not file.exists():
        return None
    try:
        return int(file.read_text().strip())
    except ValueError:
        return None


def _dev_row(name: str) -> tuple[int, int, int, int] | None:
    path = paths.p("/proc/net/dev")
    if not path.exists():
        return None
    for line in path.read_text().splitlines()[2:]:
        if ":" not in line:
            continue
        iface, rest = line.split(":", 1)
        if iface.strip() != name:
            continue
        parts = rest.split()
        if len(parts) < 10:
            return None
        return int(parts[0]), int(parts[1]), int(parts[8]), int(parts[9])
    return None


_IFACE = re.compile(r"^[A-Za-z0-9_]+$")


def parse_ifstatus_uptime(text: str) -> int | None:
    """Seconds from `ifstatus <iface>`, the same uptime LuCI shows."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    uptime = data.get("uptime")
    if isinstance(uptime, bool) or not isinstance(uptime, (int, float)) or uptime < 0:
        return None
    return int(uptime)


def iface_uptime(name: str) -> int | None:
    if not _IFACE.fullmatch(name or ""):
        return None
    try:
        text = run(["ifstatus", name], check=False)
    except CommandError:
        return None
    if not text.strip():
        return None
    return parse_ifstatus_uptime(text)


def iface_detail(device: str, ports: list[str] | None = None) -> dict:
    """Numeric counters and carrier facts for one logical network device."""
    from ezui.core.network import ports as network_ports

    mac = ""
    addr_path = paths.p(f"/sys/class/net/{device}/address")
    if addr_path.exists():
        mac = addr_path.read_text(encoding="utf-8", errors="replace").strip().upper()
    members = [str(port) for port in (ports if ports is not None else [device]) if port]
    carriers = {port: network_ports.has_link(port) for port in members}
    counters = _dev_row(device)
    if counters:
        rx_bytes, rx_packets, tx_bytes, tx_packets = counters
    else:
        rx_bytes = rx_packets = tx_bytes = tx_packets = None
    return {
        "mac": mac or "-",
        "ports": carriers,
        "rx_bytes": rx_bytes,
        "rx_packets": rx_packets,
        "tx_bytes": tx_bytes,
        "tx_packets": tx_packets,
    }
