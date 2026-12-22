"""Interface bounce behavior."""

import pytest
from ezui.core.network.logic import bounce_interface, interface_names


def test_interface_names_wan_lan_then_sorted_extras(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda _cfg: {
            "zeta": {".type": "interface", "proto": "static"},
            "wan": {".type": "interface", "proto": "dhcp"},
            "alpha": {".type": "interface", "proto": "static"},
            "lan": {".type": "interface", "proto": "static"},
            "loopback": {".type": "interface", "proto": "static"},
        },
    )
    assert interface_names() == ["wan", "lan", "alpha", "zeta"]


def test_bounce_unknown(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("ezui.core.uci.show", lambda _cfg: {})
    with pytest.raises(ValueError, match="unknown"):
        bounce_interface("kids")


@pytest.mark.parametrize("name", ["", "bad;name", "bad/name"], ids=["empty", "semicolon", "slash"])
def test_bounce_rejects_invalid_name_before_effects(name):
    with pytest.raises(ValueError, match="bad interface"):
        bounce_interface(name)
