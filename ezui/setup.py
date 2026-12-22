"""Install and remove EZUI on the router. Run with python3 -m ezui.setup."""

import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from ezui import __version__, paths
from ezui import config as config_module
from ezui.config import Config
from ezui.core import lan_transition, uci
from ezui.core.firewall import rules, zones
from ezui.core.firewall.transaction import firewall_transaction
from ezui.core.firewall.types import EzuiType
from ezui.core.run import CommandError, run

NEED_FREE = 150 * 1024 * 1024
_LOG_ENV = 'TZ="$(cat /etc/TZ 2>/dev/null)"'
_PRELOADED_LAN_TRANSITION = lan_transition
_SYSUPGRADE_CONFIG_PATHS = ("/etc/ezui/",)
_SYSUPGRADE_PROGRAM_PATHS = ("/usr/lib/ezui/", "/etc/init.d/ezui", "/etc/rc.d/S99ezui")
_SYSUPGRADE_PATHS = _SYSUPGRADE_CONFIG_PATHS + _SYSUPGRADE_PROGRAM_PATHS
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")


def with_debug_log(text: str) -> str:
    """LAB=1: the service env is DEBUG. A normal install leaves the level alone."""
    if "EZUI_LOG_LEVEL=" in text:
        return text
    if _LOG_ENV not in text:
        raise SystemExit("ezui init has no env line to attach EZUI_LOG_LEVEL")
    return text.replace(_LOG_ENV, _LOG_ENV + " EZUI_LOG_LEVEL=DEBUG", 1)


def _bundle_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _http_status(url: str) -> int | None:
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except Exception:
        return None


def _health_ok(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            return response.status == 200 and b"ok" in response.read(32)
    except Exception:
        return False


def _default_interfaces() -> list[str]:
    try:
        wan = zones.networks("wan")
    except CommandError:
        wan = set()
    found: list[str] = []
    for name, body in uci.show("dhcp").items():
        if body.get(".type") != "dhcp":
            continue
        if body.get("ignore") == "1":
            continue
        iface = str(body.get("interface") or name)
        if iface in wan or iface in found:
            continue
        found.append(iface)
    return found or ["lan"]


def _listen_ips() -> list[str]:
    from ezui.core import uci

    cfg = config_module.load()
    ips = []
    for name in cfg.listen_interfaces:
        ip = uci.get_lan_ipv4(name)
        if ip:
            ips.append(ip)
    if not ips:
        raise SystemExit("no LAN IPv4 address for the listen interfaces")
    return ips


def _file_state(path: Path) -> tuple[bool, bytes, int]:
    try:
        mode = path.stat().st_mode & 0o7777
        return True, path.read_bytes(), mode
    except FileNotFoundError:
        return False, b"", 0


def _restore_file(path: Path, state: tuple[bool, bytes, int]) -> None:
    exists, data, mode = state
    if not exists:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)


def _prune_dir(path: Path) -> None:
    try:
        path.rmdir()
    except OSError:
        pass


def _move_luci(ips: list[str], luci_port: int) -> None:
    backup = paths.backup_dir() / "uhttpd"
    uhttpd = paths.uci_config_dir() / "uhttpd"
    original = _file_state(uhttpd)
    created_backup = not backup.exists()
    if created_backup:
        paths.backup_dir().mkdir(parents=True, exist_ok=True)
        shutil.copy2(uhttpd, backup)
    try:
        with uci.transaction(["uhttpd"]):
            uci.set_option("uhttpd", "main", "listen_http", [f"{ip}:{luci_port}" for ip in ips])
            uci.delete("uhttpd", "main", "listen_https")
            uci.set_option("uhttpd", "main", "redirect_https", "0")
            uci.commit("uhttpd")
            run(["/etc/init.d/uhttpd", "restart"])
            url = f"http://{ips[0]}:{luci_port}/cgi-bin/luci/"
            if not _wait(url, 10, _http_status):
                raise RuntimeError("LuCI did not answer on the backup port")
    except Exception:
        _restore_file(uhttpd, original)
        if created_backup:
            backup.unlink(missing_ok=True)
        run(["/etc/init.d/uhttpd", "restart"], check=False)
        raise


def _wait(url: str, seconds: int, check) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if check(url):
            return True
        time.sleep(1)
    return False


def _ensure_apk_packages() -> None:
    """Install the runtime packages EZUI owns, including adblock, discovery, and Tailscale."""
    for pkg in ("adblock", "conntrack", "lm-sensors", "mdns-repeater", "tailscale", "kmod-tun"):
        try:
            run(["apk", "info", "-e", pkg])
        except CommandError:
            run(["apk", "add", pkg], timeout=180)
    from ezui.core import adblock as adblock_core
    from ezui.core import tailscale as tailscale_core

    adblock_core.sync_wan_target()
    if Path("/etc/init.d/mdns-repeater").is_file():
        run(["/etc/init.d/mdns-repeater", "stop"], check=False)
        run(["/etc/init.d/mdns-repeater", "disable"], check=False)
    if Path("/etc/init.d/tailscale").is_file() and not tailscale_core.enabled():
        run(["/etc/init.d/tailscale", "stop"], check=False)
        run(["/etc/init.d/tailscale", "disable"], check=False)


def install(new_dir: str, *, offline: bool = False) -> None:
    if not offline:
        _ensure_apk_packages()
    info = json.loads((_bundle_root() / "build_info.json").read_text(encoding="utf-8"))
    version = info.get("version")
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise SystemExit("bundle has no valid version")
    if version != __version__:
        raise SystemExit(
            f"bundle version {version} does not match EZUI package version {__version__}"
        )
    want = tuple(int(part) for part in str(info["python"]).split("."))
    if sys.version_info[:2] != want:
        raise SystemExit(
            f"router Python is {sys.version_info[0]}.{sys.version_info[1]}, "
            f"bundle is {info['python']}. Rebuild with "
            f"make install PY_VER={sys.version_info[0]}.{sys.version_info[1]}"
        )
    if shutil.disk_usage("/").free < NEED_FREE:
        raise SystemExit("need about 150 MB free on /. See docs/install.md.")
    new = Path(new_dir)
    live = Path("/usr/lib/ezui")
    old = Path("/usr/lib/ezui.old")
    staging = Path("/usr/lib/ezui.new")
    init_dest = Path("/etc/init.d/ezui")
    uhttpd = paths.uci_config_dir() / "uhttpd"
    uhttpd_backup = paths.backup_dir() / "uhttpd"
    upgrade = Path("/etc/sysupgrade.conf")
    config_dir = paths.config_dir()
    profiles_dir = paths.profiles_dir()
    backup_dir = paths.backup_dir()
    config_file = config_dir / "config.yaml"
    before = {
        "live": live.exists(),
        "init": _file_state(init_dest),
        "uhttpd": _file_state(uhttpd),
        "uhttpd_backup": _file_state(uhttpd_backup),
        "upgrade": _file_state(upgrade),
        "config_file": _file_state(config_file),
        "config_dir": config_dir.exists(),
        "profiles_dir": profiles_dir.exists(),
        "backup_dir": backup_dir.exists(),
    }
    if staging.exists():
        shutil.rmtree(staging)
    staging.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copytree(new, staging, symlinks=True)
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging)
        raise
    moved_old = False
    published = False
    enable_called = False
    started = False

    def rollback() -> None:
        if started:
            run(["/etc/init.d/ezui", "stop"], check=False)
        if enable_called and not before["init"][0] and init_dest.exists():
            run(["/etc/init.d/ezui", "disable"], check=False)
        if published and live.exists():
            shutil.rmtree(live)
        if moved_old and old.exists():
            old.replace(live)
        if staging.exists():
            shutil.rmtree(staging)
        uhttpd_changed = (
            _file_state(uhttpd) != before["uhttpd"]
            or _file_state(uhttpd_backup) != before["uhttpd_backup"]
        )
        if uhttpd_changed:
            _restore_file(uhttpd_backup, before["uhttpd_backup"])
            _restore_file(uhttpd, before["uhttpd"])
            run(["/etc/init.d/uhttpd", "restart"], check=False)
        _restore_file(init_dest, before["init"])
        _restore_file(upgrade, before["upgrade"])
        if not before["config_dir"]:
            shutil.rmtree(config_dir, ignore_errors=True)
        else:
            _restore_file(config_file, before["config_file"])
            if not before["profiles_dir"]:
                _prune_dir(profiles_dir)
            if not before["backup_dir"]:
                _prune_dir(backup_dir)
        if before["live"] and started and init_dest.exists():
            run(["/etc/init.d/ezui", "restart"], check=False)

    try:
        if old.exists():
            shutil.rmtree(old)
        if live.exists():
            live.replace(old)
            moved_old = True
        staging.replace(live)
        published = True
        dhcp_hook = live / "ezui" / "dhcp_hook.sh"
        if dhcp_hook.is_file():
            dhcp_hook.chmod(0o755)
        init_src = live / "ezui.init"
        shutil.copy2(init_src, init_dest)
        if os.environ.get("EZUI_LAB") == "1":
            stamped = with_debug_log(init_dest.read_text(encoding="utf-8"))
            init_dest.write_text(stamped, encoding="utf-8")
        init_dest.chmod(0o755)
        for folder in (config_dir, profiles_dir, backup_dir):
            folder.mkdir(parents=True, exist_ok=True)
            folder.chmod(0o700)
        if not config_file.exists():
            config_module.save(Config(listen_interfaces=_default_interfaces()))
        current = upgrade.read_text(encoding="utf-8") if upgrade.exists() else ""
        present = {line.strip() for line in current.splitlines()}
        missing = [path for path in _SYSUPGRADE_PATHS if path not in present]
        if missing:
            prefix = current if not current or current.endswith("\n") else current + "\n"
            upgrade.write_text(prefix + "".join(f"{path}\n" for path in missing), encoding="utf-8")
        ips = _listen_ips()
        cfg = config_module.load()
        try:
            _move_luci(ips, cfg.luci_port)
        except Exception as exc:
            raise SystemExit(f"LuCI move failed, restored uhttpd: {exc}") from exc
        run(["/etc/init.d/ezui", "enable"], check=False)
        enable_called = True
        started = True
        run(["/etc/init.d/ezui", "restart"])
        url = f"http://{ips[0]}:{cfg.port}/healthz"
        if not _wait(url, 15, _health_ok):
            raise SystemExit("EZUI did not start. LuCI was restored. See logread -e ezui")
    except BaseException:
        rollback()
        raise
    print(f"EZUI: http://{ips[0]}/")
    print(f"LuCI backup: http://{ips[0]}:{cfg.luci_port}/cgi-bin/luci/")
    shutil.rmtree(new, ignore_errors=True)


def _drop_parental_rules() -> None:
    try:
        parental = rules.list(EzuiType.PARENTAL)
    except CommandError:
        return
    if not parental:
        return
    with firewall_transaction():
        for name in parental:
            rules.delete(name)


def uninstall(purge: bool = False) -> None:
    run(["/etc/init.d/ezui", "stop"], check=False)
    run(["/etc/init.d/ezui", "disable"], check=False)
    backup = paths.backup_dir() / "uhttpd"
    if backup.exists():
        shutil.copy2(backup, paths.uci_config_dir() / "uhttpd")
        run(["/etc/init.d/uhttpd", "restart"], check=False)
    Path("/etc/init.d/ezui").unlink(missing_ok=True)
    if Path("/etc/init.d/mdns-repeater").is_file():
        run(["/etc/init.d/mdns-repeater", "stop"], check=False)
        run(["/etc/init.d/mdns-repeater", "disable"], check=False)
    shutil.rmtree("/usr/lib/ezui", ignore_errors=True)
    shutil.rmtree("/usr/lib/ezui.old", ignore_errors=True)
    upgrade = Path("/etc/sysupgrade.conf")
    if upgrade.exists():
        lines = upgrade.read_text(encoding="utf-8").splitlines(keepends=True)
        kept = [line for line in lines if line.strip() not in _SYSUPGRADE_PROGRAM_PATHS]
        if kept != lines:
            upgrade.write_text("".join(kept), encoding="utf-8")
    _drop_parental_rules()
    if purge:
        shutil.rmtree(paths.config_dir(), ignore_errors=True)
    print("EZUI removed. LuCI is back on its previous port.")


def main() -> None:
    if len(sys.argv) >= 3 and sys.argv[1] == "install":
        install(sys.argv[2], offline="--offline" in sys.argv)
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "uninstall":
        uninstall(purge="--purge" in sys.argv)
        return
    raise SystemExit("usage: python3 -m ezui.setup install DIR [--offline] | uninstall [--purge]")


if __name__ == "__main__":
    main()
