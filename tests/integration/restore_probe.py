"""One unconsumed LAB restore file: verified completion, then exact cleanup only."""

import hashlib
import json
import re
import stat
import subprocess
from pathlib import Path

SYSTEM_ROOT = Path("/")


class InspectionRequired(RuntimeError):
    """Retain the benign owned file/evidence and stop later lab mutation."""


def target(spec):
    if type(spec) is not dict or type(spec.get("package")) is not str:
        raise InspectionRequired("invalid owned package")
    if not re.fullmatch(r"ezui_s5_[0-9a-f]{32}", spec["package"]):
        raise InspectionRequired("invalid owned package")
    if spec.get("original_absent") is not True:
        raise InspectionRequired("only original absence is supported")
    return SYSTEM_ROOT / "etc/config" / spec["package"]


def metadata(path):
    return path.lstat()


def check_payload(spec):
    path = target(spec)
    if any(parent.is_symlink() for parent in (path, *path.parents)):
        raise InspectionRequired("linked payload/ancestor")
    if not path.exists():
        return None
    info = metadata(path)
    if (
        not stat.S_ISREG(info.st_mode)
        or stat.S_IMODE(info.st_mode) != 0o644
        or info.st_uid != 0
        or info.st_nlink != 1
        or info.st_size > 4096
    ):
        raise InspectionRequired("payload ownership/type/mode mismatch")
    if hashlib.sha256(path.read_bytes()).hexdigest() != spec["payload_sha256"]:
        raise InspectionRequired("payload hash mismatch")
    after = metadata(path)
    if (after.st_dev, after.st_ino, after.st_size) != (info.st_dev, info.st_ino, info.st_size):
        raise InspectionRequired("payload identity changed while reading")
    return info.st_dev, info.st_ino


def process_identity(pid):
    try:
        root = SYSTEM_ROOT / "proc" / str(pid)
        argv = root.joinpath("cmdline").read_bytes().split(b"\0")
        if argv[1:3] != [b"-m", b"ezui.server"]:
            return None
        if root.joinpath("exe").resolve() != (SYSTEM_ROOT / "usr/bin/python3").resolve():
            return None
        return int(pid), int(root.joinpath("stat").read_text().rsplit(")", 1)[1].split()[19])
    except FileNotFoundError:
        return None


def incarnation_exists(identity):
    """Changed argv is not proof that a process and all its threads ceased."""
    try:
        fields = (
            (SYSTEM_ROOT / "proc" / str(identity[0]) / "stat").read_text().rsplit(")", 1)[1].split()
        )
        return int(fields[19]) == identity[1]
    except FileNotFoundError:
        # A vanished leader stat alone must not authorize cleanup while its
        # thread-group directory is still observable.
        return (SYSTEM_ROOT / "proc" / str(identity[0])).exists()


def servers():
    result = []
    for path in (SYSTEM_ROOT / "proc").iterdir():
        if path.name.isdigit():
            identity = process_identity(path.name)
            if identity is not None:
                result.append(identity)
    return sorted(result)


def _identity(value):
    return type(value) is list and len(value) == 2 and all(type(n) is int and n > 0 for n in value)


def preflight(spec):
    target(spec)
    verify_consumers(spec)
    if not _identity(spec.get("original_incarnation")):
        raise InspectionRequired("invalid original incarnation")
    for name in ("payload_sha256",):
        if type(spec.get(name)) is not str or not re.fullmatch(r"[0-9a-f]{64}", spec[name]):
            raise InspectionRequired("invalid payload identity")
    if (SYSTEM_ROOT / "proc/sys/kernel/random/boot_id").read_text().strip() != spec.get("boot"):
        raise InspectionRequired("machine identity changed")
    for path in (
        SYSTEM_ROOT / "tmp/ezui-uci-recovery.json",
        SYSTEM_ROOT / "tmp/.uci" / spec["package"],
        SYSTEM_ROOT / "var/run/uci" / spec["package"],
    ):
        if path.exists() or path.is_symlink():
            raise InspectionRequired("recovery/foreign state requires inspection")
    savedir = SYSTEM_ROOT / "tmp/.uci"
    if savedir.is_symlink():
        raise InspectionRequired("linked UCI savedir requires inspection")
    if savedir.exists():
        for entry in savedir.iterdir():
            info = metadata(entry)
            authoritative = SYSTEM_ROOT / "etc/config" / entry.name
            if (
                entry.is_symlink()
                or not stat.S_ISREG(info.st_mode)
                or info.st_uid != 0
                or info.st_nlink != 1
                or info.st_size != 0
                or stat.S_IMODE(info.st_mode) & 0o022
                or not re.fullmatch(r"[A-Za-z0-9_]+", entry.name)
                or authoritative.is_symlink()
                or not authoritative.is_file()
            ):
                raise InspectionRequired("foreign or unsafe UCI saved state requires inspection")
            if uci_changes(entry.name).strip():
                raise InspectionRequired("UCI has pending changes despite empty placeholder")
            after = metadata(entry)
            if (after.st_dev, after.st_ino, after.st_size, after.st_ctime_ns) != (
                info.st_dev,
                info.st_ino,
                info.st_size,
                info.st_ctime_ns,
            ):
                raise InspectionRequired("UCI saved state changed during inspection")
    overrides = SYSTEM_ROOT / "var/run/uci"
    if overrides.is_symlink() or (overrides.exists() and any(overrides.iterdir())):
        raise InspectionRequired("active UCI override requires inspection")
    hashes = spec.get("source_hashes")
    if type(hashes) is not dict or not hashes:
        raise InspectionRequired("missing deployed identities")
    for name, expected in hashes.items():
        if (
            type(name) is not str
            or not re.fullmatch(r"usr/lib/ezui/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+", name)
            or ".." in Path(name).parts
            or type(expected) is not str
            or not re.fullmatch(r"[0-9a-f]{64}", expected)
        ):
            raise InspectionRequired("invalid source identity")
        if hashlib.sha256((SYSTEM_ROOT / name).read_bytes()).hexdigest() != expected:
            raise InspectionRequired("deployed identity changed")


def uci_changes(config):
    from ezui.core.run import CommandError, run

    try:
        return run(["uci", "changes", config])
    except (CommandError, OSError) as error:
        raise InspectionRequired("UCI saved-state inspection failed") from error


def verify_consumers(spec):
    """Exact reviewed stock sources/hooks, plus checkout-derived repo sources."""
    expected = spec["consumers"]
    release = (SYSTEM_ROOT / "etc/openwrt_release").read_text()
    if f"DISTRIB_RELEASE='{expected['release']}'" not in release.splitlines():
        raise InspectionRequired("reviewed stock release changed")
    for folder, names in expected["directories"].items():
        root = SYSTEM_ROOT / folder.lstrip("/")
        entries = root.glob("*.sh") if folder == "/lib/functions" else root.rglob("*")
        actual = sorted(
            "/" + str(p.relative_to(SYSTEM_ROOT)) for p in entries if p.is_file() or p.is_symlink()
        )
        if actual != names:
            raise InspectionRequired("extra/missing installed consumer or hook")
    links = {
        p.name: str(p.readlink()) if p.is_symlink() else None
        for p in (SYSTEM_ROOT / "etc/rc.d").iterdir()
    }
    if links != expected["active_init_links"]:
        raise InspectionRequired("active service inventory changed")
    if sorted(p.name for p in (SYSTEM_ROOT / "etc/crontabs").iterdir()) != expected["cron_files"]:
        raise InspectionRequired("unreviewed active cron hook")
    if configured_extensions() != expected["configured_extensions"]:
        raise InspectionRequired("configured executable extensions changed")
    verify_dns_inputs(expected["dnsmasq_passive_inputs"])
    for name in expected["absent_sources"]:
        path = SYSTEM_ROOT / name.lstrip("/")
        if path.exists() or path.is_symlink():
            raise InspectionRequired("previously absent executable source appeared")
    for name, record in expected["files"].items():
        path = SYSTEM_ROOT / name.lstrip("/")
        linked = path.is_symlink()
        if (str(path.readlink()) if linked else None) != record.get("symlink"):
            raise InspectionRequired("reviewed source link changed")
        info = path.stat() if linked else metadata(path)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) != record["mode"]
            or hashlib.sha256(path.read_bytes()).hexdigest() != record["sha256"]
        ):
            raise InspectionRequired("reviewed installed consumer changed")
    for name, digest in spec["repo_hashes"].items():
        path = SYSTEM_ROOT / name.lstrip("/")
        info = metadata(path)
        if (
            path.is_symlink()
            or not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) != 0o755
            or hashlib.sha256(path.read_bytes()).hexdigest() != digest
        ):
            raise InspectionRequired("repo service source identity changed")


def admit(spec):
    """Call before POST: establish original absence, not authority to clean later."""
    preflight(spec)
    if check_payload(spec) is not None:
        raise InspectionRequired("refusing pre-existing selected file")
    original = tuple(spec["original_incarnation"])
    if servers() != [original] or not incarnation_exists(original):
        raise InspectionRequired("original server identity is uncertain")


def cleanup(spec, completion):
    """Never replay, stop/start a service, or delete while a selected writer may live."""
    if type(completion) is not dict or type(completion.get("status")) is not int:
        raise InspectionRequired("unknown HTTP completion")
    if completion["status"] != 202 or completion.get("ok") is not True:
        raise InspectionRequired("restore did not conclusively complete")
    if not _identity(completion.get("ready_incarnation")):
        raise InspectionRequired("invalid ready incarnation")
    if not all(
        completion.get(name) is True
        for name in (
            "ready_after_incarnation",
            "wan_ready",
            "protected_state_equal",
            "deployed_identity_equal",
        )
    ):
        raise InspectionRequired("readiness/identity evidence incomplete")
    preflight(spec)
    original = tuple(spec["original_incarnation"])
    current = tuple(completion["ready_incarnation"])
    if current == original or current[1] <= original[1] or incarnation_exists(original):
        raise InspectionRequired("original Python writer has not conclusively ceased")
    if servers() != [current] or not incarnation_exists(current):
        raise InspectionRequired("replacement identity is uncertain")
    expected = check_payload(spec)
    if expected is None:
        return {"removed": False}
    if check_payload(spec) != expected:
        raise InspectionRequired("selected inode changed")
    target(spec).unlink()
    if target(spec).exists() or target(spec).is_symlink():
        raise InspectionRequired("selected cleanup not confirmed")
    return {"removed": True}


def remote(function, spec, completion=None):
    """Stream the tracked helper; no remote script, daemon or long SSH command."""
    import subprocess

    from tests.browser.support import lab_router

    source = Path(__file__).read_text()
    invocation = f"\nresult={function}(json.loads({json.dumps(spec)!r})"
    if function == "cleanup":
        invocation += f", json.loads({json.dumps(completion)!r})"
    invocation += ")\nprint(json.dumps(result))\n"
    if function not in {"admit", "cleanup", "inspect_saved", "process_state"}:
        raise ValueError("invalid fixed probe operation")
    command = "PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/usr/lib/ezui:/usr/lib/ezui/site python3 -"
    result = subprocess.run(
        lab_router._ssh_argv(command),
        input=source + invocation,
        text=True,
        capture_output=True,
        timeout=30,
    )
    if result.returncode:
        # Raw traceback/command/output can contain config; keep only safe failure.
        raise InspectionRequired("owned restore probe failed; evidence retained")
    return json.loads(result.stdout)


def process_state(spec):
    return {
        "boot": (SYSTEM_ROOT / "proc/sys/kernel/random/boot_id").read_text().strip(),
        "servers": servers(),
        "old_alive": incarnation_exists(spec["original_incarnation"]),
    }


def maintenance_state():
    """Runtime reservation identity; non-None means uncertain lab state."""
    path = SYSTEM_ROOT / "tmp/ezui-maintenance.json"
    if not (path.exists() or path.is_symlink()):
        return None
    info = path.lstat()
    return [
        stat.S_IFMT(info.st_mode),
        stat.S_IMODE(info.st_mode),
        hashlib.sha256(path.read_bytes()).hexdigest() if stat.S_ISREG(info.st_mode) else None,
    ]


def inspect_saved(spec):
    """Read-only LAB admission/state; hashes and safe client identities only."""
    from ezui.config import load
    from ezui.core.run import run

    lab_path = Path("/etc/ezui-lab.json")
    if not load().devel_unauth or not lab_path.exists():
        raise InspectionRequired("explicit installer LAB identity required")
    if Path("/etc/shadow").read_text().splitlines()[0].split(":")[1] != "":
        raise InspectionRequired("passwordless designated LAB required")
    verify_consumers(spec)
    if not Path("/tmp/ezui-test-run.lock").is_dir():
        raise InspectionRequired("existing lab ownership required")
    if Path("/tmp/ezui-uci-recovery.json").exists():
        raise InspectionRequired("real recovery barrier present")
    for name, expected in spec["source_hashes"].items():
        if hashlib.sha256(Path("/" + name).read_bytes()).hexdigest() != expected:
            raise InspectionRequired("deployed checkout mismatch")
    identities = servers()
    if len(identities) != 1:
        raise InspectionRequired("ambiguous EZUI incarnation")
    files = {}
    for folder in ("/etc/config", "/tmp/.uci", "/var/run/uci", "/etc/ezui/profiles"):
        root = Path(folder)
        if root.is_symlink():
            raise InspectionRequired("linked baseline")
        if root.exists():
            for path in root.iterdir():
                if str(path) == str(target(spec)):
                    continue
                if path.is_symlink() or not path.is_file():
                    raise InspectionRequired("unknown baseline file type")
                files[str(path)] = [
                    hashlib.sha256(path.read_bytes()).hexdigest(),
                    stat.S_IMODE(path.stat().st_mode),
                ]
    for name in ("/etc/ezui/config.yaml", "/etc/ezui-lab.json", "/etc/TZ"):
        path = Path(name)
        if path.is_symlink():
            raise InspectionRequired("linked baseline")
        files[name] = [
            hashlib.sha256(path.read_bytes()).hexdigest(),
            stat.S_IMODE(path.stat().st_mode),
        ]
    clients = json.loads(Path("/etc/ezui-lab.json").read_text()).get("clients", [])
    leases = [line.split()[1:] for line in Path("/tmp/dhcp.leases").read_text().splitlines()]
    seen = json.loads(Path("/tmp/ezui-seen.json").read_text())
    client_state = {}
    for client in clients:
        mac = client["mac"]
        host = client["hostname"]
        matching = [line for line in leases if line[0].lower() == mac]
        if len(matching) != 1 or matching[0][2] != host or mac not in seen:
            raise InspectionRequired("baseline dummy lease/seen missing")
        client_state[mac] = {
            "lease": matching[0],
            "seen": {
                key: value for key, value in seen[mac].items() if key in {"ip", "hostname", "name"}
            },
        }
    namespaces = {}
    matched_clients = set()
    for line in run(["ip", "netns", "list"]).splitlines():
        name = line.split()[0]
        links = run(["ip", "-n", name, "link", "show"])
        addresses = [
            line.strip()
            for line in run(["ip", "-n", name, "addr", "show"]).splitlines()
            if line.strip().startswith("inet ")
        ]
        pids = []
        has_ping = False
        for pid in run(["ip", "netns", "pids", name]).split():
            try:
                root = Path("/proc") / pid
                argv = (root / "cmdline").read_bytes()
                has_ping |= b"/tmp/ezui-mock-ping" in argv.split(bytes([0]))
                for client in clients:
                    if (
                        client["mac"] in links.lower()
                        and b"udhcpc" in argv.split(bytes([0]))[0]
                        and ("hostname:" + client["hostname"]).encode() in argv.split(bytes([0]))
                    ):
                        matched_clients.add(client["mac"])
                fields = (root / "stat").read_text().rsplit(")", 1)[1].split()
                pids.append((int(pid), int(fields[1]), int(fields[19]), argv))
            except FileNotFoundError:
                continue
        if any(client["mac"] in links.lower() for client in clients) and not has_ping:
            raise InspectionRequired("baseline LAB ping loop missing")
        namespaces[name] = {
            "processes": _namespace_processes(pids),
            "links": links,
            "addresses": addresses,
        }
    if matched_clients != {client["mac"] for client in clients}:
        raise InspectionRequired("baseline dummy interface/process identity missing")
    runtime = {}
    for path in Path("/usr/lib/ezui/ezui").rglob("*"):
        if "__pycache__" in path.parts or not path.is_file():
            continue
        if path.is_symlink():
            raise InspectionRequired("linked runtime source/asset")
        runtime[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {
        "boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "incarnation": identities[0],
        "selected": check_payload(spec),
        "maintenance": maintenance_state(),
        "state": {
            "files": files,
            "clients": client_state,
            "namespaces": namespaces,
            "runtime": runtime,
            "fw4_policy": firewall_policy(),
        },
    }


def firewall_policy():
    """Fixed test-only read: production command permissions stay unchanged."""
    try:
        result = subprocess.run(
            ["nft", "-j", "list", "ruleset"], check=True, capture_output=True, timeout=10
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as error:
        raise InspectionRequired("read-only nft inspection failed") from error
    if len(result.stdout) > 8 * 1024 * 1024:
        raise InspectionRequired("nft inspection output exceeds admission limit")
    try:
        nft = json.loads(result.stdout)
    except (ValueError, UnicodeError) as error:
        raise InspectionRequired("nft inspection returned invalid JSON") from error
    if not isinstance(nft, dict) or not isinstance(nft.get("nftables"), list):
        raise InspectionRequired("nft inspection returned invalid policy shape")
    policy = {"chains": {}, "rules": {}}
    for item in nft["nftables"]:
        body = item.get("rule", item.get("chain", {}))
        if body.get("family") != "inet" or body.get("table") != "fw4":
            continue
        if "chain" in item:
            policy["chains"][body["name"]] = _policy_shape(body)
        elif "rule" in item:
            policy["rules"].setdefault(body["chain"], []).append(_policy_shape(body))
    return hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()


def _policy_shape(value):
    """Retain rule order/meaning, omit kernel handles and packet counters."""
    if isinstance(value, dict):
        return {
            key: _policy_shape(item)
            for key, item in value.items()
            if key not in {"handle", "packets", "bytes"}
        }
    if isinstance(value, list):
        return [_policy_shape(item) for item in value]
    return value


def _namespace_processes(records):
    """Preserve long-lived LAB clients, not their natural ping/sleep/hook churn."""
    candidates = {
        pid
        for pid, _, _, argv in records
        if b"/tmp/ezui-mock-ping" in argv.split(b"\0")
        or argv.split(b"\0")[0].rsplit(b"/", 1)[-1] == b"udhcpc"
    }
    owners = {
        pid for pid, parent, _, _ in records if pid in candidates and parent not in candidates
    }
    descendants = set(owners)
    while True:
        children = {pid for pid, parent, _, _ in records if parent in descendants} - descendants
        if not children:
            break
        descendants.update(children)
    return sorted(
        [pid, start, hashlib.sha256(argv).hexdigest()]
        for pid, _, start, argv in records
        if pid in owners or pid not in descendants
    )


_EXTENSION_FIELDS = {
    "network": {"proto", "script"},
    "uhttpd": {
        "home",
        "cgi_prefix",
        "lua_prefix",
        "lua_handler",
        "ucode_prefix",
        "json_script",
        "interpreter",
        "config",
    },
    "dhcp": {"dhcpscript", "confdir", "scriptarp"},
    "firewall": {"path", "type", "enabled", "fw4_compatible", "reload"},
}
_SCAN_BYTES = 64 * 1024 * 1024
_SCAN_LINE = 1024 * 1024


def configured_extensions():
    """Only executable-extension fields, never full UCI/secrets."""
    from ezui.core.uci import show

    result = {}
    for config, keys in _EXTENSION_FIELDS.items():
        selected = {}
        for name, row in show(config).items():
            if config == "firewall" and row.get(".type") != "include":
                continue
            record = {key: value for key, value in row.items() if key in keys}
            if config == "dhcp" and row.get("extraconftext"):
                record["extraconftext_sha256"] = hashlib.sha256(
                    str(row["extraconftext"]).encode()
                ).hexdigest()
            if record:
                selected[name] = record
        result[config] = selected
    return result


def verify_dns_inputs(expected):
    """Classify passive data in bounded space; never pin/cache domain payload."""
    names = set((SYSTEM_ROOT / "etc").glob("dnsmasq*.conf"))
    for directory in (SYSTEM_ROOT / "tmp").glob("dnsmasq*.d"):
        if directory.is_symlink():
            raise InspectionRequired("linked DNS input directory")
        names.update(p for p in directory.iterdir() if p.is_file() or p.is_symlink())
    observed = set()
    total = 0
    for path in sorted(names):
        if path.is_symlink():
            raise InspectionRequired("linked DNS input")
        name = "/" + str(path.relative_to(SYSTEM_ROOT))
        record = expected.get(name)
        if record is None:
            raise InspectionRequired("unreviewed DNS input path")
        observed.add(name)
        with path.open("rb") as source:
            for raw in iter(lambda: source.readline(_SCAN_LINE + 1), b""):
                total += len(raw)
                if len(raw) > _SCAN_LINE or total > _SCAN_BYTES:
                    raise InspectionRequired("DNS input exceeds admission byte budget")
                line = raw.decode(errors="strict").strip()
                if not line or line.startswith("#"):
                    continue
                key = line.partition("=")[0].strip()
                if key not in record["allowed_kinds"]:
                    raise InspectionRequired("unreviewed executable/control DNS directive")
    if any(name not in observed and not record["optional"] for name, record in expected.items()):
        raise InspectionRequired("reviewed DNS input missing")
