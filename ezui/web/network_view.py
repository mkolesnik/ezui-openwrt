"""Network page card presentation."""

from ezui.core import tailscale as tailscale_core
from ezui.core.network import logic as network_logic


def _picker(card: dict) -> dict | None:
    """Domain address and pool facts for a saved network card."""
    if card["name"] == "wan" or not card["ipaddr"]:
        return None
    return {
        "ipaddr": card["ipaddr"],
        "prefix": card["prefix"],
        "start": card["start"],
        "limit": card["limit"],
        "leasetime": card["leasetime"],
        "dhcp": card["pool"] is not None and not card["ignore"],
    }


def page() -> dict:
    data = network_logic.network_page()
    cards = data["networks"]
    for card in cards:
        card["picker"] = _picker(card)
    return {
        "cards": cards,
        "ports": data["ports"],
        "defaults": data["defaults"],
        "tailscale": tailscale_core.status(),
        "tailscale_zone_exists": tailscale_core.zone_exists(),
    }
