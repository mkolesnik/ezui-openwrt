import pytest
from ezui.core.system import (
    iface_detail,
    parse_ifstatus_uptime,
    parse_ipv4,
    parse_meminfo,
)


def test_sample_rates_reuses_recent_values_without_sleep(monkeypatch):
    from ezui.core import system

    clock = {"now": 100.0}
    samples = {
        "cpu": (100, 50),
        "dev": {"eth0": (1000, 2000)},
    }
    monkeypatch.setattr(system.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(system.time, "sleep", lambda _seconds: pytest.fail("sample slept"))
    monkeypatch.setattr(system, "_read_cpu", lambda: samples["cpu"])
    monkeypatch.setattr(system, "_read_dev", lambda: samples["dev"])
    monkeypatch.setattr(
        system,
        "_RATE_STATE",
        {"at": None, "counters": None, "rates": {"cpu": None, "ifaces": []}, "rates_at": None},
    )

    assert system.sample_rates() == {"cpu": None, "ifaces": []}

    clock["now"] = 101.0
    samples.update(cpu=(200, 100), dev={"eth0": (1800, 2400)})
    first = system.sample_rates()
    assert first["cpu"] == 50
    assert first["ifaces"] == [{"name": "eth0", "down": 6400, "up": 3200}]

    clock["now"] = 101.1
    assert system.sample_rates() == first

    clock["now"] = 131.0
    monkeypatch.setattr(system, "_read_cpu", lambda: None)
    assert system.sample_rates() == first

    clock["now"] = 162.0
    assert system.sample_rates() == {"cpu": None, "ifaces": []}


def test_parse_meminfo():
    text = "MemTotal:        1024000 kB\nMemFree:          100000 kB\nMemAvailable:     400000 kB\n"
    assert parse_meminfo(text) == (1024000, 400000)


@pytest.mark.parametrize(
    "text,total,free,percent",
    [
        ("MemTotal: 1000 kB\nMemFree: 100 kB\nMemAvailable: 400 kB\n", 1000, 400, 60),
        ("MemTotal: 1000 kB\nMemFree: 100 kB\n", 1000, 100, 90),
        ("MemTotal: 1000 kB\nMemFree: 100 kB\nMemAvailable: 0 kB\n", 1000, 0, 100),
        ("MemTotal: 300 kB\nMemAvailable: 100 kB\n", 300, 100, 67),
        ("MemTotal: 0 kB\nMemFree: 0 kB\n", 0, 0, 0),
        ("", 0, 0, 0),
    ],
)
def test_snapshot_memory_uses_proc_available_and_independent_percentage(
    tmp_path, monkeypatch, text, total, free, percent
):
    from ezui.core import system

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    proc = tmp_path / "proc"
    proc.mkdir(exist_ok=True)
    (proc / "meminfo").write_text(text)
    monkeypatch.setattr("ezui.core.uci.show_section", lambda _config, _section: {})
    monkeypatch.setattr(system, "run", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(system, "disk_usage", lambda: None)
    state = system.snapshot()
    if total:
        assert state["memory"] == {"used": (total - free) * 1024, "total": total * 1024}
    else:
        assert state["memory"] is None


def test_snapshot_reads_only_needed_router_state(tmp_path, monkeypatch):
    from ezui.core import system

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    shown = []
    commands = []
    paths_read = []
    real_p = system.paths.p

    def tracked_p(path):
        paths_read.append(path)
        return real_p(path)

    monkeypatch.setattr(
        "ezui.core.uci.show_section",
        lambda config, section: shown.append((config, section)) or {"device": "eth1"},
    )
    monkeypatch.setattr(
        "ezui.core.uci.show", lambda _config: pytest.fail("full network package read")
    )
    monkeypatch.setattr(system.paths, "p", tracked_p)
    monkeypatch.setattr(system.paths, "leases", lambda: pytest.fail("lease scan"))
    monkeypatch.setattr(system, "run", lambda argv, **_kwargs: commands.append(argv) or "")
    monkeypatch.setattr(system, "disk_usage", lambda: None)
    monkeypatch.setattr(system, "cpu_temp", lambda: None)
    monkeypatch.setattr(system, "conntrack", lambda: (0, 0))
    monkeypatch.setattr(system, "sample_rates", lambda: {"cpu": None, "ifaces": []})

    system.snapshot()

    assert shown == [("network", "wan")]
    assert commands == [["ip", "-4", "addr", "show", "dev", "eth1"]]
    assert "/etc/openwrt_release" not in paths_read
    assert "/proc/loadavg" not in paths_read


def test_cpu_temperature_uses_lm_sensors_fallback(tmp_path, monkeypatch):
    from ezui.core import run as command
    from ezui.core import system

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    calls = []

    def sensors(argv, **kwargs):
        calls.append((argv, kwargs))
        return (
            "coretemp-isa-0000\n"
            "Adapter: ISA adapter\n"
            "Package id 0:  +45.0°C  (high = +80.0°C, crit = +100.0°C)\n"
            "Core 0:        +43.0°C  (high = +80.0°C, crit = +100.0°C)\n"
        )

    monkeypatch.setattr(system, "run", sensors)
    assert system.cpu_temp() == 45.0
    assert calls == [(["sensors"], {"timeout": 15})]
    assert "sensors" in command.ALLOWED


def test_cpu_temperature_prefers_thermal_zone(tmp_path, monkeypatch):
    from ezui.core import system

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    zone = tmp_path / "sys/class/thermal/thermal_zone0/temp"
    zone.parent.mkdir(parents=True)
    zone.write_text("42000\n")
    monkeypatch.setattr(system, "run", lambda *_args, **_kwargs: pytest.fail("ran sensors"))
    assert system.cpu_temp() == 42.0


def test_cpu_temperature_falls_back_when_thermal_read_fails(tmp_path, monkeypatch):
    from pathlib import Path

    from ezui.core import system

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    zone = tmp_path / "sys/class/thermal/thermal_zone0/temp"
    zone.parent.mkdir(parents=True)
    zone.write_text("42000\n")
    original = Path.read_text

    def read(path, *args, **kwargs):
        if path == zone:
            raise OSError("thermal source unavailable")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(
        system,
        "run",
        lambda *_args, **_kwargs: "Package id 0:  +45.0°C  (high = +80.0°C)\n",
    )
    assert system.cpu_temp() == 45.0


def test_cpu_temperature_is_none_without_supported_sensor(tmp_path, monkeypatch):
    from ezui.core import system
    from ezui.core.run import CommandError

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))

    def missing(_argv, **_kwargs):
        raise CommandError("sensors", 127, "not found")

    monkeypatch.setattr(system, "run", missing)
    assert system.cpu_temp() is None


def test_parse_ipv4_picks_device():
    text = "\n".join(
        [
            "1: lo: <LOOPBACK>",
            "    inet 127.0.0.1/8 scope host lo",
            "3: eth1: <BROADCAST>",
            "    inet 192.168.0.2/24 brd 192.168.0.255 scope global eth1",
        ]
    )
    assert parse_ipv4(text, "eth1") == "192.168.0.2"
    assert parse_ipv4(text, "missing") is None


def test_snapshot_returns_numeric_observation(tmp_path, monkeypatch):
    from ezui.core import system

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "meminfo").write_text("MemTotal: 1000 kB\nMemAvailable: 400 kB\n")
    monkeypatch.setattr("ezui.core.uci.show_section", lambda _config, _section: {})
    monkeypatch.setattr(system, "run", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(system, "disk_usage", lambda: (400, 1000))
    monkeypatch.setattr(system, "cpu_temp", lambda: 42.5)
    monkeypatch.setattr(system, "conntrack", lambda: (25, 100))
    monkeypatch.setattr(system, "sample_rates", lambda: {"cpu": 10, "ifaces": []})

    state = system.snapshot()

    assert state["cpu"] == {"pct": 10, "temp_c": 42.5}
    assert state["memory"] == {"used": 600 * 1024, "total": 1000 * 1024}
    assert state["disk"] == {"used": 400, "total": 1000}
    assert state["connections"] == {"count": 25, "max": 100}
    assert isinstance(state["now"], int)


def test_iface_detail_returns_numeric_counters_and_carriers(tmp_path, monkeypatch):

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "net").mkdir()
    (proc / "net" / "dev").write_text(
        "Inter-|   Receive                                                |  Transmit\n"
        " face |bytes    packets errs drop fifo frame compressed multicast"
        "|bytes    packets errs drop fifo colls carrier compressed\n"
        "br-lan: 100 2 0 0 0 0 0 0 200 3 0 0 0 0 0 0\n"
    )
    address = tmp_path / "sys/class/net/br-lan/address"
    address.parent.mkdir(parents=True)
    address.write_text("02:00:00:00:00:01\n")
    up = tmp_path / "sys/class/net/eth0/carrier"
    down = tmp_path / "sys/class/net/eth1/carrier"
    up.parent.mkdir(parents=True)
    down.parent.mkdir(parents=True)
    up.write_text("1\n")
    down.write_text("0\n")

    assert iface_detail("br-lan", ports=["eth0", "eth1"]) == {
        "mac": "02:00:00:00:00:01",
        "ports": {"eth0": True, "eth1": False},
        "rx_bytes": 100,
        "rx_packets": 2,
        "tx_bytes": 200,
        "tx_packets": 3,
    }


def test_lab_install_sets_debug_log():
    from ezui.setup import with_debug_log

    init = 'procd_set_param env PYTHONPATH=/usr/lib/ezui TZ="$(cat /etc/TZ 2>/dev/null)"\n'
    got = with_debug_log(init)
    assert "EZUI_LOG_LEVEL=DEBUG" in got
    assert with_debug_log(got) == got


def test_setup_preloads_lan_transition_before_bundle_move():
    import ezui.setup as setup

    assert setup._PRELOADED_LAN_TRANSITION is setup.lan_transition


def test_ifstatus_uptime_is_the_luci_field():
    assert parse_ifstatus_uptime('{"up": true, "uptime": 108567}') == 108567
    assert parse_ifstatus_uptime('{"up": false}') is None
    assert parse_ifstatus_uptime("not json") is None
