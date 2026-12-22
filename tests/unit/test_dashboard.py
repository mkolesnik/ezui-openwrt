import json

from ezui.web import dashboard as web


def test_dashboard_device_inventory_is_requested_explicitly(monkeypatch):
    calls = []
    monkeypatch.setattr(web, "_payload", lambda: {"cpu": {"pct": 1}})

    def devices():
        calls.append(1)
        return [{"mac": "aa"}]

    monkeypatch.setattr(web, "_devices", devices)

    gauge_only = json.loads(web.dashboard_json(None).body)
    assert gauge_only == {"observation": {"cpu": {"pct": 1}}}
    assert calls == []

    with_devices = json.loads(web.dashboard_json(None, devices=True).body)
    assert with_devices["seen"] == [{"mac": "aa"}]
    assert calls == [1]


def test_dashboard_uptime_is_requested_explicitly(monkeypatch):
    calls = []
    monkeypatch.setattr(web, "_payload", lambda: {"cpu": {"pct": 1}})
    monkeypatch.setattr("ezui.web.dashboard.network_logic.interface_names", lambda: ["wan", "lan"])
    monkeypatch.setattr(web, "_devices", lambda: [{"mac": "aa"}])
    monkeypatch.setattr(web.tailscale_core, "enabled", lambda: False)

    def uptimes(names):
        calls.append(list(names))
        return {"wan": 5}

    monkeypatch.setattr(web, "iface_uptimes", uptimes)

    gauge_only = json.loads(web.dashboard_json(None).body)
    assert gauge_only == {"observation": {"cpu": {"pct": 1}}}
    assert calls == []

    with_uptime = json.loads(web.dashboard_json(None, uptime=True).body)
    assert with_uptime["iface_uptime"] == {"wan": 5}
    assert calls == [["wan", "lan"]]

    monkeypatch.setattr(web.tailscale_core, "enabled", lambda: True)
    web.dashboard_json(None, uptime=True)
    assert calls[-1] == ["wan", "lan", "tailscale"]


def test_dashboard_home_handles_unbound_wan_interface(monkeypatch):
    from types import SimpleNamespace

    from ezui.web import dashboard as dashboard_web

    card = {
        "name": "wan",
        "kind": "wan",
        "proto": "dhcp",
        "device": "",
        "member_ports": [],
        "tagged_ports": [],
        "ipaddr": "",
        "prefix": 24,
        "zone": "wan",
        "vid": "",
    }
    captured = {}
    monkeypatch.setattr(dashboard_web, "_payload", lambda: {"ifaces": []})
    monkeypatch.setattr(dashboard_web.network_logic, "network_cards", lambda: [dict(card)])
    monkeypatch.setattr(dashboard_web, "iface_uptimes", lambda _names: {})
    monkeypatch.setattr(
        dashboard_web.system,
        "iface_detail",
        lambda _dev, ports=None: {
            "mac": "-",
            "ports": {},
            "rx_bytes": None,
            "rx_packets": None,
            "tx_bytes": None,
            "tx_packets": None,
        },
    )
    monkeypatch.setattr(dashboard_web, "_devices", lambda: [])
    monkeypatch.setattr(dashboard_web.adblock_core, "live_view", lambda: {})
    monkeypatch.setattr(dashboard_web.settings_core, "current_timezone", lambda: "UTC")
    monkeypatch.setattr(dashboard_web.common, "pop_flash", lambda _sess: [])
    monkeypatch.setattr(
        dashboard_web.templates,
        "TemplateResponse",
        lambda _request, _name, context: captured.update(context) or context,
    )

    result = dashboard_web.home(None, SimpleNamespace(user="root", csrf="x"))

    assert result["cards"][0]["device"] == ""
    assert captured["cards"][0]["name"] == "wan"


def test_dashboard_home_inserts_tailscale_card_after_wan_only_when_enabled(monkeypatch):
    from types import SimpleNamespace

    from ezui.web import dashboard as dashboard_web

    base_cards = [
        {
            "name": "wan",
            "kind": "wan",
            "proto": "dhcp",
            "device": "eth1",
            "member_ports": ["eth1"],
            "tagged_ports": [],
            "ipaddr": "203.0.113.20",
            "prefix": 24,
            "zone": "wan",
            "vid": "",
        },
        {
            "name": "lan",
            "kind": "lan",
            "proto": "static",
            "device": "br-lan",
            "member_ports": ["eth0"],
            "tagged_ports": [],
            "ipaddr": "192.168.0.1",
            "prefix": 24,
            "zone": "lan",
            "vid": "",
        },
    ]
    captured = {}
    monkeypatch.setattr(dashboard_web, "_payload", lambda: {"ifaces": []})
    monkeypatch.setattr(
        dashboard_web.network_logic, "network_cards", lambda: [dict(row) for row in base_cards]
    )
    monkeypatch.setattr(dashboard_web, "iface_uptimes", lambda _names: {})
    monkeypatch.setattr(
        dashboard_web.system,
        "iface_detail",
        lambda _dev, ports=None: {
            "mac": "-",
            "ports": {},
            "rx_bytes": None,
            "rx_packets": None,
            "tx_bytes": None,
            "tx_packets": None,
        },
    )
    monkeypatch.setattr(dashboard_web, "_devices", lambda: [])
    monkeypatch.setattr(dashboard_web.adblock_core, "live_view", lambda: {})
    monkeypatch.setattr(dashboard_web.settings_core, "current_timezone", lambda: "UTC")
    monkeypatch.setattr(dashboard_web.common, "pop_flash", lambda _sess: [])
    monkeypatch.setattr(
        dashboard_web.templates,
        "TemplateResponse",
        lambda _request, _name, context: captured.update(context) or context,
    )
    monkeypatch.setattr(
        dashboard_web.tailscale_core,
        "status",
        lambda **_kwargs: {"enabled": False, "state": "disabled", "ip": "", "device": "tailscale0"},
    )

    dashboard_web.home(None, SimpleNamespace(user="root", csrf="x"))
    assert [row["name"] for row in captured["cards"]] == ["wan", "lan"]

    seen_timeouts = []

    def connected_status(**kwargs):
        seen_timeouts.append(kwargs.get("timeout"))
        return {
            "enabled": True,
            "state": "connected",
            "ip": "100.101.102.103",
            "device": "tailscale0",
        }

    monkeypatch.setattr(dashboard_web.tailscale_core, "status", connected_status)
    dashboard_web.home(None, SimpleNamespace(user="root", csrf="x"))
    assert seen_timeouts == [2]
    assert [row["name"] for row in captured["cards"]] == ["wan", "tailscale", "lan"]
    tailscale = captured["cards"][1]
    assert tailscale["kind"] == "tailscale"
    assert tailscale["ipaddr"] == "100.101.102.103"
    assert tailscale["zone"] == "tailscale"


def test_dashboard_devices_merge_pin_state(monkeypatch):
    monkeypatch.setattr("ezui.web.dashboard.devices_core.pinned_ips", lambda: {"10.0.0.5"})
    monkeypatch.setattr(
        "ezui.web.dashboard.devices_core.list_devices",
        lambda: [
            {"mac": "aa", "ip": "10.0.0.5", "in_range": True},
            {"mac": "bb", "ip": "10.0.0.5", "in_range": False},
            {"mac": "cc", "ip": "10.0.0.6", "in_range": True},
        ],
    )

    rows = web._devices()

    assert [row["pinned"] for row in rows] == [True, False, False]
