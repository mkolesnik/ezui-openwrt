import ipaddress
import socket

from ezui.core import iot
from ezui.core.iot import (
    classify,
    hits_in,
    hostname_hits,
    hostnames_in,
    mdns_lookup,
    service_hits,
    ssdp_hits,
)
from ezui.core.leases import Lease
from ezui.core.network.logic import interface_for_ip
from ezui.core.seen import conntrack_bytes_by_ip, neighbor_rows, observe

LAN = (
    "lan",
    "br-lan",
    ipaddress.IPv4Network("10.0.0.0/24"),
    ipaddress.IPv4Address("10.0.0.1"),
)
KIDS = (
    "kids",
    "br-kids",
    ipaddress.IPv4Network("10.10.0.0/24"),
    ipaddress.IPv4Address("10.10.0.1"),
)
IFACES = [LAN, KIDS]


def test_arp_discovers_leased_and_static_hosts():
    leases = [
        Lease(1, "52:54:00:11:22:33", "10.0.0.50", "kids-laptop"),
        Lease(1, "52:54:00:e2:e2:11", "10.0.0.61", "reserved-phone"),
    ]
    neighbors = [
        ("10.0.0.50", "52:54:00:11:22:33", "br-lan", "REACHABLE"),
        ("10.0.0.61", "52:54:00:e2:e2:11", "br-lan", "DELAY"),
        ("10.0.0.71", "20:a6:0c:00:00:71", "br-lan", "REACHABLE"),
        ("10.50.0.72", "20:a6:0c:00:00:72", "br-lan", "STALE"),
        ("10.0.0.1", "52:54:00:00:00:3d", "br-lan", "PERMANENT"),
        ("169.254.1.1", "20:a6:0c:00:00:99", "br-lan", "REACHABLE"),
        ("192.168.0.1", "aa:bb:cc:dd:ee:01", "eth1", "REACHABLE"),
        ("10.0.0.80", "20:a6:0c:00:00:80", "br-lan", "FAILED"),
    ]
    seen = observe({}, leases, neighbors, IFACES, now=1_000_000)
    dynamic = seen["52:54:00:11:22:33"]
    assert dynamic["managed"] is True and dynamic["ip"] == "10.0.0.50"
    assert dynamic["hostname"] == "kids-laptop" and dynamic["in_range"] is True
    assert dynamic["iface"] == "lan" and dynamic["last_seen"] == 1_000_000
    reserved = seen["52:54:00:e2:e2:11"]
    assert reserved["managed"] is True and reserved["hostname"] == "reserved-phone"
    static = seen["20:a6:0c:00:00:71"]
    assert static["managed"] is False
    assert static["in_range"] is True and static["iface"] == "lan"
    outside = seen["20:a6:0c:00:00:72"]
    assert outside["managed"] is False
    assert outside["in_range"] is False and outside["iface"] == "lan"
    assert "52:54:00:00:00:3d" not in seen
    assert "20:a6:0c:00:00:99" not in seen
    assert "aa:bb:cc:dd:ee:01" not in seen
    assert "20:a6:0c:00:00:80" not in seen


def test_sighting_is_kept_for_a_day_after_arp_drops_it():
    leases = [Lease(1, "52:54:00:11:22:33", "10.0.0.50", "kids-laptop")]
    first = observe(
        {},
        leases,
        [("10.0.0.50", "52:54:00:11:22:33", "br-lan", "REACHABLE")],
        IFACES,
        now=1_000,
    )
    quiet = observe(first, [], [], IFACES, now=1_000 + 86399)
    assert quiet["52:54:00:11:22:33"]["last_seen"] == 1_000
    assert quiet["52:54:00:11:22:33"]["hostname"] == ""
    gone = observe(quiet, [], [], IFACES, now=1_000 + 86401)
    assert gone == {}


def test_neighbor_line_parses_device_and_state():
    text = (
        "10.50.0.72 dev br-lan lladdr 20:a6:0c:00:00:72 STALE\n"
        "fe80::1 dev br-lan lladdr aa:bb:cc:dd:ee:ff STALE\n"
    )
    assert neighbor_rows(text) == [("10.50.0.72", "20:a6:0c:00:00:72", "br-lan", "STALE")]


def test_mdns_query_requests_unicast_response():
    from ezui.core.iot import _query

    packet = _query("_googlecast._tcp.local")
    assert packet.endswith(b"\x00\x0c\x80\x01")
    assert b"_googlecast" in packet


def test_mdns_lookup_marks_answers_and_hostname(monkeypatch):
    packets = [
        b"\x00" * 12 + _dns_name("_googlecast._tcp.local"),
        b"\x00" * 12 + _dns_name("LivingRoom.local"),
    ]

    class FakeSocket:
        def __init__(self):
            self.sent = []
            self.timeout = None
            self.closed = False

        def settimeout(self, value):
            self.timeout = value

        def sendto(self, data, address):
            self.sent.append((data, address))

        def recvfrom(self, _size):
            if packets:
                return packets.pop(0), ("10.0.0.5", 5353)
            raise TimeoutError

        def close(self):
            self.closed = True

    fake = FakeSocket()
    monkeypatch.setattr(iot.socket, "socket", lambda *_args: fake)

    result = mdns_lookup("10.0.0.5")
    assert result.services == ("_googlecast._tcp",)
    assert result.hosts == ("livingroom",)
    assert result.cast_name == ""
    assert result.answered is True
    assert fake.sent
    assert all(packet.endswith(b"\x00\x0c\x80\x01") for packet, _addr in fake.sent)
    assert all(address == ("10.0.0.5", 5353) for _packet, address in fake.sent)
    assert any(_dns_name("5.0.0.10.in-addr.arpa") in packet for packet, _addr in fake.sent)
    assert fake.closed


def _dns_name(name: str) -> bytes:
    return b"".join(bytes([len(part)]) + part.encode() for part in name.split(".")) + b"\x00"


def _dns_txt_packet(owner: str, items: list[bytes]) -> bytes:
    rdata = b"".join(bytes([len(item)]) + item for item in items)
    return (
        b"\x00\x00\x84\x00\x00\x00\x00\x01\x00\x00\x00\x00"
        + _dns_name(owner)
        + b"\x00\x10\x00\x01\x00\x00\x00\x78"
        + len(rdata).to_bytes(2, "big")
        + rdata
    )


def test_mdns_lookup_reads_cast_txt_friendly_name(monkeypatch):
    packet = _dns_txt_packet(
        "synthetic-device-00000000._googlecast._tcp.local",
        [b"md=Synthetic Cast", "fn=LivingRoom".encode(), b"fn=bad\x01name"],
    )
    packets = [packet]

    class FakeSocket:
        def settimeout(self, _value):
            pass

        def sendto(self, _data, _address):
            pass

        def recvfrom(self, _size):
            if packets:
                return packets.pop(0), ("10.0.0.5", 5353)
            raise TimeoutError

        def close(self):
            pass

    monkeypatch.setattr(iot.socket, "socket", lambda *_args: FakeSocket())
    result = mdns_lookup("10.0.0.5")
    assert result.cast_name == "LivingRoom"
    assert result.answered is True
    assert "_googlecast._tcp" in result.services


def test_probe_label_rejects_control_and_oversized_names():
    from ezui.core.iot import probe_label

    assert probe_label(" Pi-hole ") == "Pi-hole"
    assert probe_label("bad\nname") == ""
    assert probe_label("x" * 65) == ""


def test_http_app_name_uses_manifest_short_name(monkeypatch):
    page = b'<html><head><link rel="manifest" href="/icon/site.webmanifest"></head></html>'

    def fake_get(_ip, port, path, *, tls=False):
        if port == 80 and path == "/":
            return 404, page
        if port == 80 and path == "/icon/site.webmanifest":
            return 200, b'{"name": "Long App", "short_name": "OPL"}'
        return None, b""

    monkeypatch.setattr(iot, "_http_get", fake_get)
    assert iot.http_app_name("192.168.0.98") == ("OPL", True)

    def invalid_get(_ip, _port, path, *, tls=False):
        if path == "/":
            return 200, b'<link rel="manifest" href="https://other.example/app.json">'
        return 200, b'{"short_name": "unused"}'

    monkeypatch.setattr(iot, "_http_get", invalid_get)
    assert iot.http_app_name("192.168.0.98") == ("", True)


def test_mdns_names_are_read_from_dns_labels():
    assert service_hits(b"_googlecast._tcp") == ()
    assert service_hits(_dns_name("_googlecast._tcp.local")) == ("_googlecast._tcp",)
    tail = _dns_name("_tcp.local")
    packed = tail + bytes([len("_googlecast")]) + b"_googlecast" + b"\xc0\x00"
    assert "_googlecast._tcp" in service_hits(packed)
    assert service_hits(_dns_name("_printer._tcp.local")) == ()
    hap = b"\x00" * 12 + _dns_name("_hap._tcp.local")
    cast = _dns_name("_tcp.local") + bytes([len("_googlecast")]) + b"_googlecast" + b"\xc0\x00"
    assert "_googlecast._tcp" in service_hits(cast)
    assert "_googlecast._tcp" not in service_hits(hap + cast)
    assert "_hap._tcp" in hits_in([hap, cast])
    assert "_googlecast._tcp" in hits_in([hap, cast])


def test_category_stops_at_the_first_confident_check():
    assert classify("02:42:c0:a8:00:62") == ("container", "oui")
    assert classify("52:54:00:00:00:61") == ("vm", "oui")
    assert classify("84:00:ec:00:00:01")[0] == "smart-home"
    assert classify("b0:4a:39:00:00:01")[0] == "smart-home"
    assert classify("b4:0f:3b:00:00:01")[0] == "network"
    assert classify("04:95:e6:00:00:01")[0] == "network"
    assert classify("20:a6:0c:00:00:87")[0] == "general"
    assert classify("00:0b:86:00:00:01")[0] == "general"
    assert classify("02:11:22:33:44:55", "phone")[0] == "general"
    assert classify("02:11:22:33:44:55", "shelly-aabb")[0] == "smart-home"
    assert classify("00:11:22:33:44:55", "shellyplus1-aabb")[0] == "smart-home"
    assert classify("24:5a:4c:00:00:01")[0] == "network"
    apple = classify("f0:18:98:11:22:33", services=["_androidtvremote2._tcp"])
    assert apple[0] == "streaming"
    assert classify("f0:18:98:11:22:33", services=["_printer._tcp"])[0] == "general"
    assert classify("00:11:22:33:44:66", ports=[554])[0] == "smart-home"
    assert classify("00:11:22:33:44:66", ports=[80])[0] == "general"
    assert classify("00:11:22:33:44:66", "espresso")[0] == "general"


def test_fixed_address_belongs_to_its_subnet():
    network = {
        "lan": {".type": "interface", "ipaddr": "10.0.0.1", "netmask": "255.255.255.0"},
        "kids": {".type": "interface", "ipaddr": "10.10.0.1", "netmask": "255.255.255.0"},
    }
    assert interface_for_ip("10.10.0.20", network) == "kids"
    try:
        interface_for_ip("10.0.0.1", network)
    except ValueError as exc:
        assert "router" in str(exc)
    else:
        raise AssertionError("router address was accepted")


def test_conntrack_bytes_attribute_dnat_traffic_to_internal_device():
    text = (
        "ipv4 2 tcp 6 300 ESTABLISHED src=203.0.113.5 dst=192.0.2.1 "
        "sport=50000 dport=443 packets=2 bytes=100 "
        "src=10.0.0.50 dst=203.0.113.5 sport=443 dport=50000 packets=3 bytes=900 "
        "mark=0 use=1\n"
    )
    upload, download = conntrack_bytes_by_ip(text)
    assert download["10.0.0.50"] == 100
    assert upload["10.0.0.50"] == 900


def test_conntrack_bytes_do_not_double_count_untranslated_endpoints():
    text = (
        "ipv4 2 tcp 6 300 ESTABLISHED src=10.0.0.50 dst=10.0.0.60 "
        "sport=50000 dport=443 packets=2 bytes=100 "
        "src=10.0.0.60 dst=10.0.0.50 sport=443 dport=50000 packets=3 bytes=900 "
        "mark=0 use=1\n"
    )
    upload, download = conntrack_bytes_by_ip(text)
    assert upload["10.0.0.50"] == 100 and download["10.0.0.50"] == 900
    assert upload["10.0.0.60"] == 900 and download["10.0.0.60"] == 100


def test_conntrack_bytes_attribute_snat_download_to_original_client():
    text = (
        "ipv4 2 tcp 6 300 ESTABLISHED src=10.0.0.50 dst=1.1.1.1 "
        "sport=50000 dport=443 packets=2 bytes=100 "
        "src=1.1.1.1 dst=192.168.0.226 sport=443 dport=50000 packets=3 bytes=900 "
        "mark=0 use=1\n"
    )
    upload, download = conntrack_bytes_by_ip(text)
    assert upload["10.0.0.50"] == 100
    assert download["10.0.0.50"] == 900


def test_observe_reports_directional_rates_and_clears_fallen_counters():
    lease = Lease(1, "52:54:00:11:22:33", "10.0.0.50", "kids-laptop")
    neighbors = [("10.0.0.50", "52:54:00:11:22:33", "br-lan", "REACHABLE")]
    first = observe(
        {},
        [lease],
        neighbors,
        IFACES,
        now=100,
        bytes_by_ip=({"10.0.0.50": 1000}, {"10.0.0.50": 2000}),
    )
    row = first["52:54:00:11:22:33"]
    assert row["up_bps"] == 0 and row["down_bps"] == 0

    second = observe(
        first,
        [lease],
        neighbors,
        IFACES,
        now=102,
        bytes_by_ip=({"10.0.0.50": 3000}, {"10.0.0.50": 5000}),
    )
    row = second["52:54:00:11:22:33"]
    assert row["up_bps"] == 1000 and row["down_bps"] == 1500

    third = observe(
        second,
        [lease],
        neighbors,
        IFACES,
        now=104,
        bytes_by_ip=({"10.0.0.50": 100}, {"10.0.0.50": 200}),
    )
    row = third["52:54:00:11:22:33"]
    assert row["up_bps"] == 0 and row["down_bps"] == 0


def test_offline_device_clears_stale_rates():
    lease = Lease(1, "52:54:00:11:22:33", "10.0.0.50", "kids-laptop")
    neighbors = [("10.0.0.50", "52:54:00:11:22:33", "br-lan", "REACHABLE")]
    first = observe(
        {},
        [lease],
        neighbors,
        IFACES,
        now=100,
        bytes_by_ip=({"10.0.0.50": 1000}, {"10.0.0.50": 2000}),
    )
    second = observe(
        first,
        [lease],
        [],
        IFACES,
        now=102,
        bytes_by_ip=({"10.0.0.50": 3000}, {"10.0.0.50": 5000}),
    )
    row = second["52:54:00:11:22:33"]
    assert row["up_bps"] == 0 and row["down_bps"] == 0
    assert "ct_up_bytes" not in row and "ct_down_bytes" not in row and "ct_at" not in row


def test_mdns_hostname_hits_strip_local_and_ignore_service_labels():
    from ezui.core.iot import hostname_label

    service = _dns_name("_googlecast._tcp.local")
    discovery = _dns_name("_services._dns-sd._udp.local")
    instance = _dns_name("LivingRoom._googlecast._tcp.local")
    hostname = _dns_name("ce0b1a2d3e4f.local")
    assert hostname_hits(service) == ()
    assert hostname_hits(discovery) == ()
    assert hostname_hits(instance) == ()
    assert hostname_hits(hostname) == ("ce0b1a2d3e4f",)
    assert hostnames_in([service, instance, hostname]) == ("ce0b1a2d3e4f",)
    assert hostname_label("media.local") == "media"
    assert hostname_label("_services._dns-sd._udp.local") == ""
    assert hostname_label("media") == ""


def test_category_stops_at_extended_oui_and_ambiguity_policy():
    assert classify("00:33:7a:00:00:01") == ("smart-home", "oui")
    assert classify("10:5a:17:00:00:01") == ("smart-home", "oui")
    assert classify("04:d6:f4:00:00:01") == ("smart-home", "oui")
    assert classify("40:24:b2:00:00:01") == ("streaming", "oui")
    assert classify("00:0d:4b:00:00:01") == ("streaming", "oui")
    # Phone/laptop vendors stay unclassified by OUI, even with a generic hostname.
    assert classify("28:6c:07:00:00:01", "mi-phone")[0] == "general"
    assert classify("10:c5:95:00:00:01", "thinkpad")[0] == "general"


def test_mdns_hostname_ssdp_dhcp_hint_priority():
    assert classify("00:11:22:33:44:66", mdns_host="shellyplus1-aabb") == (
        "smart-home",
        "mdns",
    )
    assert classify("00:11:22:33:44:66", "phone", mdns_host="shellyplus1-aabb")[0] == "general"
    assert classify("00:11:22:33:44:66", ssdp=["urn:dial-multiscreen-org:service:dial:1"]) == (
        "streaming",
        "ssdp",
    )
    assert classify("00:11:22:33:44:66", dhcp_vendor="Roku/DVP-12") == (
        "streaming",
        "dhcp",
    )
    assert classify("00:11:22:33:44:66", dhcp_vendor="Gree") == ("smart-home", "dhcp")
    assert classify("00:11:22:33:44:66", dhcp_vendor="android-dhcp-14") == (
        "general",
        "none",
    )
    assert classify("00:11:22:33:44:66", "shelly-aabb", dhcp_vendor="Roku/DVP") == (
        "smart-home",
        "name",
    )
    assert (
        classify("00:11:22:33:44:66", services=["_googlecast._tcp"], dhcp_vendor="Shelly")[0]
        == "streaming"
    )
    assert classify(
        "00:11:22:33:44:66", mdns_host="shellyplus1", services=["_googlecast._tcp"]
    ) == ("streaming", "mdns")
    assert classify("00:11:22:33:44:66", dhcp_vendor="Shelly", ssdp=["roku:ecp"]) == (
        "streaming",
        "ssdp",
    )
    assert classify("84:00:ec:00:00:01", dhcp_vendor="Roku") == ("smart-home", "oui")


def test_ssdp_hits_targets_and_sweep_source_matching(monkeypatch):
    for target in (
        "urn:dial-multiscreen-org:service:dial:1",
        "urn:schemas-upnp-org:device:MediaRenderer:1",
        "roku:ecp",
    ):
        assert target in ssdp_hits(f"HTTP/1.1 200 OK\r\nST: {target}\r\n\r\n".encode())
    assert ssdp_hits(b"HTTP/1.1 200 OK\r\nST: upnp:rootdevice\r\n\r\n") == ()

    class FakeSocket:
        def __init__(self):
            self.options = {}
            self.sent = []
            self.bound = None
            self.closed = False
            self.replies = [
                (b"ST: urn:dial-multiscreen-org:service:dial:1\r\n", ("10.0.0.10", 1900)),
                (b"ST: roku:ecp\r\n", ("10.0.0.11", 1900)),
            ]

        def setsockopt(self, level, option, value):
            self.options[(level, option)] = value

        def bind(self, address):
            self.bound = address

        def sendto(self, data, address):
            self.sent.append((data, address))

        def settimeout(self, value):
            pass

        def recvfrom(self, _size):
            if self.replies:
                return self.replies.pop(0)
            raise TimeoutError

        def close(self):
            self.closed = True

    fake = FakeSocket()
    monkeypatch.setattr(iot.socket, "socket", lambda *_args: fake)
    results = iot.ssdp_sweep("br-lan", "10.0.0.1")
    assert results == {
        "10.0.0.10": ("urn:dial-multiscreen-org:service:dial:1",),
        "10.0.0.11": ("roku:ecp",),
    }
    assert fake.bound == ("10.0.0.1", 0)
    assert fake.options[(socket.IPPROTO_IP, socket.IP_MULTICAST_IF)] == socket.inet_aton("10.0.0.1")
    assert len(fake.sent) == 3
    assert all(address == ("239.255.255.250", 1900) for _data, address in fake.sent)
    assert fake.closed


def test_open_service_ports_probes_bounded_service_ports(monkeypatch):
    opened = []

    class Connection:
        def __init__(self, port):
            self.port = port

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def connect(address, timeout):
        _ip, port = address
        opened.append((port, timeout))
        if port in {22, 80, 1883}:
            return Connection(port)
        raise OSError("closed")

    monkeypatch.setattr(iot.socket, "create_connection", connect)
    assert iot.open_service_ports("10.0.0.5") == (22, 80, 1883)
    assert {port for port, _timeout in opened} >= {22, 80, 443, 1883}
    assert all(timeout == 0.2 for _port, timeout in opened)
