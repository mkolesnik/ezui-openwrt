"""Lab cleanup ownership helpers."""

from tests.browser.support import lab_router


def test_cleanup_recognizes_random_bridge_and_vlan_keys():
    sections = {
        "ezui_bd_ab12cd34": {
            ".type": "device",
            "type": "bridge",
            "name": "br_btestnet",
            "ports": ["eth0.77"],
        },
        "ezui_vd_ef56ab78": {
            ".type": "device",
            "type": "8021q",
            "name": "eth0.77",
        },
    }
    owned = lab_router.owned_sections("network", sections)
    assert set(owned) == {"ezui_bd_ab12cd34", "ezui_vd_ef56ab78"}
    captured = {
        name
        for name in owned
        if sections[name].get(".type") == "device" and sections[name].get("type") == "8021q"
    }

    del sections["ezui_bd_ab12cd34"]

    assert lab_router.owned_cleanup_names("network", sections, captured) == ["ezui_vd_ef56ab78"]


def test_cleanup_recognizes_pool_by_interface_association():
    sections = {"pool_a": {".type": "dhcp", "interface": "btestnet", "start": "100"}}

    assert lab_router.owned_sections("dhcp", sections) == ["pool_a"]
