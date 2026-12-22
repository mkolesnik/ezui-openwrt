from ezui.web.common import zone_display_name


def test_zone_display_name():
    assert zone_display_name("wan") == "WAN (Internet)"
    assert zone_display_name("lan") == "LAN (Your network)"
    assert zone_display_name("tailscale") == "Tailscale (VPN)"
    assert zone_display_name("kids") == "kids"
