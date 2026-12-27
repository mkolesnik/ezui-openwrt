from ezui.web.firewall import (
    _classify,
    _pinned,
    _pinned_zones,
    display_port_list,
    layout,
)


def _owned(kind: str, **extra: str) -> dict:
    return {".type": "rule", "ezui_type": kind, **extra}


def test_each_object_has_one_page_category():
    assert _classify({".type": "zone"}) == "zone"
    assert _classify({".type": "forwarding", "src": "lan", "dest": "wan"}) == "forwarding"
    assert _classify({".type": "redirect"}) == "hidden"
    assert _classify({".type": "redirect", "ezui_type": "forward"}) == "redirect"
    assert _classify(_owned("rule", src="lan", dest="*", ezui_section="zone")) == "zone-rule"
    assert _classify(_owned("rule", src="lan", dest="*", ezui_section="global")) == "global"
    assert _classify(_owned("rule", src="lan", dest="*", ezui_section="device")) == "device"
    assert _classify(_owned("rule", ezui_section="zone")) == "hidden"
    assert _classify(_owned("rule", src="lan")) == "hidden"
    assert _classify(_owned("rule", src="lan", ezui_section="legacy")) == "hidden"
    assert _classify({".type": "rule", "ezui_type": "discovery"}) == "hidden"
    assert _classify({".type": "rule", "ezui_type": "parental"}) == "hidden"
    assert _classify({".type": "rule", "ezui_type": "service"}) == "hidden"
    assert _classify({".type": "rule", "src": "wan", "name": "Allow-Ping"}) == "hidden"


def test_layout_orders_zone_cards(monkeypatch):
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda cfg: (
            {
                "kids_z": {".type": "zone", "name": "kids", "network": "kids"},
                "lan_z": {".type": "zone", "name": "lan", "network": "lan"},
                "wan_z": {".type": "zone", "name": "wan", "network": "wan"},
            }
            if cfg == "firewall"
            else {}
        ),
    )
    page = layout("wan")
    names = [card["zone"]["name"] for card in page["cards"]]
    assert names == ["wan", "lan", "kids"]
    assert all("locked" not in card for card in page["cards"])
    kids = next(card for card in page["cards"] if card["zone"]["name"] == "kids")
    assert [item["name"] for item in kids["others"]] == ["wan", "lan"]
    lan = next(card for card in page["cards"] if card["zone"]["name"] == "lan")
    assert [item["name"] for item in lan["others"]] == ["wan", "kids"]
    assert all("cast" not in card for card in page["cards"])


def test_layout_includes_tailscale_zone_like_a_network(monkeypatch):
    firewall = {
        "wan_z": {".type": "zone", "name": "wan", "network": "wan"},
        "lan_z": {".type": "zone", "name": "lan", "network": "lan"},
        "ts_z": {".type": "zone", "name": "tailscale", "network": "tailscale"},
        "lan_wan": {".type": "forwarding", "src": "lan", "dest": "wan"},
        "ts_lan": {".type": "forwarding", "src": "tailscale", "dest": "lan"},
        "lan_ts": {".type": "forwarding", "src": "lan", "dest": "tailscale"},
    }
    monkeypatch.setattr("ezui.core.uci.show", lambda cfg: firewall if cfg == "firewall" else {})
    page = layout("wan")
    names = [card["zone"]["name"] for card in page["cards"]]
    assert names == ["wan", "tailscale", "lan"]
    lan = next(card for card in page["cards"] if card["zone"]["name"] == "lan")
    assert [item["name"] for item in lan["others"]] == ["wan", "tailscale"]
    assert next(item for item in lan["others"] if item["name"] == "tailscale")["on"] is True
    ts = next(card for card in page["cards"] if card["zone"]["name"] == "tailscale")
    assert [item["name"] for item in ts["others"]] == ["wan", "lan"]
    assert next(item for item in ts["others"] if item["name"] == "lan")["on"] is True


def test_layout_skips_rules_ezui_does_not_own(monkeypatch):
    firewall = {
        "wan_z": {".type": "zone", "name": "wan", "network": "wan"},
        "lan_z": {".type": "zone", "name": "lan", "network": "lan"},
        "lan_wan": {".type": "forwarding", "src": "lan", "dest": "wan"},
        "allow": {".type": "rule", "name": "Allow-Ping", "src": "wan", "proto": "icmp"},
        "svc": {
            ".type": "rule",
            "ezui_type": "service",
            "name": "EZUI kids DNS and DHCP",
            "src": "kids",
        },
        "pc": {".type": "rule", "ezui_type": "parental", "name": "EZUI Kid schedule", "src": "*"},
        "mine": {
            ".type": "rule",
            "ezui_type": "rule",
            "ezui_section": "zone",
            "name": "mine",
            "src": "wan",
            "dest": "*",
            "proto": "tcp",
            "target": "DROP",
        },
        "untagged": {
            ".type": "rule",
            "ezui_type": "rule",
            "name": "legacy shape",
            "src": "wan",
            "proto": "tcp",
            "target": "DROP",
        },
        "lab": {
            ".type": "redirect",
            "ezui_type": "forward",
            "name": "EZUI lab 80",
            "dest_ip": "10.0.0.1",
        },
    }
    monkeypatch.setattr("ezui.core.uci.show", lambda cfg: firewall if cfg == "firewall" else {})
    page = layout("wan")
    shown = [rule["name"] for card in page["cards"] for rule in card["rules"]]
    assert shown == ["mine"]
    assert [row["name"] for row in page["redirects"]] == ["EZUI lab 80"]
    assert "Allow-Ping" not in shown
    assert "EZUI kids DNS and DHCP" not in shown
    assert "legacy shape" not in shown
    lan = next(card for card in page["cards"] if card["zone"]["name"] == "lan")
    wan_reach = next(item for item in lan["others"] if item["name"] == "wan")
    assert wan_reach["label"] == "WAN (Internet)"
    assert wan_reach["on"] is True


def test_pinned_zones_build_labels_from_host_facts():
    facts = [
        {
            "mac": "02:00:00:00:00:09",
            "ip": "10.0.0.9",
            "hostname": "laptop",
            "network": "lan",
        },
        {
            "mac": "02:00:00:00:00:0a",
            "ip": "10.9.0.9",
            "hostname": "",
            "network": "",
        },
    ]
    zones = _pinned_zones(facts)
    assert zones["lan"] == ["10.0.0.9 (laptop)"]
    assert zones["*"] == ["10.0.0.9 (laptop)"]
    assert _pinned(facts) == [
        {"ip": "10.0.0.9", "label": "10.0.0.9 (laptop)", "zone": "lan"},
        {"ip": "10.9.0.9", "label": "10.9.0.9 (10.9.0.9)", "zone": ""},
    ]


def test_display_port_list():
    assert display_port_list("445 139") == "445, 139"
    assert display_port_list("8000-8010") == "8000-8010"
    assert display_port_list("") == ""
