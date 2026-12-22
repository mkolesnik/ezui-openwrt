"""Owned overlay publication and all-path recovery state."""

import copy
from pathlib import Path

import pytest
from ezui.core import restore, uci
from ezui.core.application import ApplicationError


@pytest.fixture
def overlay(tmp_path, monkeypatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path / "root"))
    monkeypatch.setattr(uci, "run", lambda *_a, **_k: "")
    root = tmp_path / "root"
    (root / "etc/ezui").mkdir(parents=True)
    first = root / "etc/ezui/config.yaml"
    first.write_bytes(b"original")
    stage = tmp_path / "stage"
    stage.mkdir()
    entries = []
    for name, data in [("etc/ezui/config.yaml", b"new"), ("etc/config/owned", b"created")]:
        source = stage / str(len(entries))
        source.write_bytes(data)
        entries.append((name, source))
    return root, entries


def test_overlay_publishes_exact_bytes_and_preserves_unmentioned(overlay):
    root, entries = overlay
    untouched = root / "etc/ezui/untouched"
    untouched.write_bytes(b"leave")
    restore.publish(entries, ["owned"], lambda: None)
    assert (root / entries[0][0]).read_bytes() == b"new"
    assert (root / entries[1][0]).read_bytes() == b"created"
    assert untouched.read_bytes() == b"leave"
    assert not uci.recovery_required()


def test_late_publish_failure_restores_original_and_original_absence(overlay, monkeypatch):
    root, entries = overlay
    late = entries[0][1].parent / "late"
    late.write_bytes(b"last replacement")
    entries = [*entries, ("etc/ezui/profiles/deadbeef.yaml", late)]
    original = restore.os.replace

    def replace(source, target):
        if Path(target).name == "deadbeef.yaml":
            raise OSError("owned injected replacement failure")
        return original(source, target)

    monkeypatch.setattr(restore.os, "replace", replace)
    with pytest.raises(ApplicationError) as caught:
        restore.publish(entries, ["owned"], lambda: None)
    assert caught.value.saved is False
    assert (root / entries[0][0]).read_bytes() == b"original"
    assert not (root / entries[1][0]).exists()
    assert not (root / "etc/config").exists()
    assert not (root / "etc/ezui/profiles").exists()
    assert not uci.recovery_required()
    assert list((root / "etc/ezui").iterdir()) == [root / entries[0][0]]


def test_incomplete_recovery_retains_all_path_evidence_and_blocks_next_write(overlay, monkeypatch):
    root, entries = overlay
    original = restore.os.replace

    def replace(source, target):
        if Path(target).name == "owned" or (
            Path(target).name == "config.yaml" and Path(source).read_bytes() == b"original"
        ):
            raise OSError("owned injected failure")
        return original(source, target)

    monkeypatch.setattr(restore.os, "replace", replace)
    with pytest.raises(uci.RecoveryError) as caught:
        restore.publish(entries, ["owned"], lambda: None)
    evidence = caught.value.backup
    assert caught.value.saved is True
    assert caught.value.recovery_uncertain is False
    assert (evidence / "0").read_bytes() == b"original"
    assert "etc/config/owned" in (evidence / "manifest.json").read_text()
    assert uci.recovery_required()
    assert not (root / entries[1][0]).exists()
    with pytest.raises(ApplicationError) as refused:
        restore.publish(entries, ["owned"], lambda: None)
    assert refused.value.recovery_incomplete


def test_destination_symlink_cannot_redirect_publication(overlay, monkeypatch):
    root, entries = overlay
    external = root.parent / "external"
    external.mkdir()
    # CIFS workspace cannot create symlinks; exercise the inspection boundary.
    # Native private-root integration supplies real kernel symlink proof.
    original = Path.is_symlink
    monkeypatch.setattr(
        Path, "is_symlink", lambda path: path == root / "etc/config" or original(path)
    )
    with pytest.raises(ValueError, match="link"):
        restore.publish(entries, ["owned"], lambda: None)
    assert list(external.iterdir()) == []
    assert (root / entries[0][0]).read_bytes() == b"original"


@pytest.fixture
def management(tmp_path, monkeypatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    state = {
        "network": {"lan": {".type": "interface", "device": "br-lan", "ipaddr": "10.0.0.1"}},
        "wireless": {"radio": {".type": "wifi-device", "disabled": "0"}},
        "firewall": {"wan": {".type": "zone", "name": "wan", "network": "wan"}},
        "system": {"main": {".type": "system", "timezone": "GMT0", "zonename": "UTC"}},
        "dhcp": {},
        "dropbear": {},
        "uhttpd": {},
        "adblock": {},
    }
    monkeypatch.setattr(uci, "show", lambda name: copy.deepcopy(state[name]))
    return state


def test_product_firewall_policy_restore_is_not_frozen(management):
    state = management
    candidate = copy.deepcopy(state["firewall"])
    candidate["owned"] = {".type": "rule", "target": "DROP", "src": "guest"}
    restore.check_policy([], {"firewall": candidate})
    assert "owned" not in state["firewall"]


def test_product_lan_change_is_refused_before_publication(management):
    state = management
    candidate = copy.deepcopy(state["network"])
    candidate["lan"]["ipaddr"] = ["10.0.0.1", "10.0.0.2"]
    with pytest.raises(ValueError, match="Network/Wi-Fi"):
        restore.check_policy([], {"network": candidate})
    assert state["network"]["lan"]["ipaddr"] == "10.0.0.1"


def test_temporary_network_guard_refuses_bridge_vlan_change(management):
    state = management
    state["network"].update(
        {
            "bridge": {".type": "device", "name": "br-lan", "ports": ["eth0.10"]},
            "vlan": {".type": "device", "name": "eth0.10", "ifname": "eth0", "vid": "10"},
        }
    )
    candidate = copy.deepcopy(state["network"])
    candidate["vlan"]["vid"] = "20"
    with pytest.raises(ValueError, match="Network/Wi-Fi"):
        restore.check_policy([], {"network": candidate})
    assert state["network"]["vlan"]["vid"] == "10"


@pytest.mark.parametrize("change", ["change", "remove", "mixed"], ids=str)
def test_temporary_network_guard_refuses_interface_backing_and_mixed_changes(management, change):
    state = management
    state["network"] = {
        "lan": {".type": "interface", "device": "uplink", "ipaddr": "10.0.0.1"},
        "uplink": {".type": "interface", "device": "br-lan"},
        "bridge": {".type": "device", "name": "br-lan", "ports": ["eth0.10"]},
        "vlan": {".type": "device", "name": "eth0.10", "ifname": "physical", "vid": "10"},
        "physical": {".type": "interface", "device": "eth0"},
    }
    candidate = copy.deepcopy(state["network"])
    if change == "remove":
        del candidate["uplink"]
    elif change == "mixed":
        candidate["physical"]["device"] = "eth1"
    else:
        candidate["uplink"]["device"] = "eth1"
    with pytest.raises(ValueError, match="Network/Wi-Fi"):
        restore.check_policy([], {"network": candidate})
    assert state["network"]["uplink"]["device"] == "br-lan"
    assert state["network"]["physical"]["device"] == "eth0"


def test_temporary_network_guard_accepts_equal_cycle_refuses_changed_package(management):
    state = management
    state["network"] = {
        "lan": {".type": "interface", "device": "uplink"},
        "uplink": {".type": "interface", "device": "lan"},
    }
    restore.check_policy([], {"network": copy.deepcopy(state["network"])})
    candidate = copy.deepcopy(state["network"])
    candidate["uplink"]["device"] = "eth1"
    with pytest.raises(ValueError, match="Network/Wi-Fi"):
        restore.check_policy([], {"network": candidate})


def test_temporary_network_guard_refuses_implicit_vlan_parent_change(management):
    state = management
    state["network"] = {
        "lan": {".type": "interface", "device": "uplink"},
        "uplink": {".type": "interface", "device": "br-lan"},
        "bridge": {".type": "device", "name": "br-lan", "ports": ["eth0.10.20"]},
        "physical": {".type": "device", "name": "eth0", "mtu": "1500"},
    }
    candidate = copy.deepcopy(state["network"])
    candidate["physical"]["mtu"] = "100"
    with pytest.raises(ValueError, match="Network/Wi-Fi"):
        restore.check_policy([], {"network": candidate})
    assert state["network"]["physical"]["mtu"] == "1500"


@pytest.mark.parametrize("bridged", [False, True], ids=["direct-peer", "bridged-peer"])
@pytest.mark.parametrize("remove", [False, True], ids=["change-producer", "remove-producer"])
def test_veth_peer_producer_changes_cannot_bypass_temporary_package_guard(
    management, bridged, remove
):
    state = management
    state["network"] = {
        "lan": {".type": "interface", "device": "br-lan" if bridged else "veth1"},
        "producer": {".type": "device", "type": "veth", "name": "veth0", "peer_name": "veth1"},
    }
    if bridged:
        state["network"]["bridge"] = {".type": "device", "name": "br-lan", "ports": ["veth1"]}
    candidate = copy.deepcopy(state["network"])
    if remove:
        del candidate["producer"]
    else:
        candidate["producer"]["peer_name"] = "other"
    with pytest.raises(ValueError, match="Network/Wi-Fi"):
        restore.check_policy([], {"network": candidate})
    assert state["network"]["producer"]["peer_name"] == "veth1"


def test_wireless_and_unrelated_guest_changes_are_temporarily_refused(management):
    state = management
    for config, candidate in (
        ("wireless", {"radio": {".type": "wifi-device", "disabled": "1"}}),
        ("network", {**state["network"], "guest": {".type": "interface", "proto": "none"}}),
    ):
        with pytest.raises(ValueError, match="Network/Wi-Fi"):
            restore.check_policy([], {config: candidate})
    restore.check_policy([], {})  # Overlay omission leaves both packages untouched.
    restore.check_policy([], {name: copy.deepcopy(state[name]) for name in ("network", "wireless")})
    assert state["wireless"]["radio"]["disabled"] == "0"


def test_local_lab_marker_is_not_product_restore_policy(management):
    state = management
    candidate = {"shadow": {".type": "rule", "src": "wan", "target": "DROP"}, **state["firewall"]}
    restore.check_policy([], {"firewall": candidate})
    changed = copy.deepcopy(state["system"])
    changed["main"]["timezone"] = "CET-1CEST"
    restore.check_policy([], {"system": changed})
    assert list(state["firewall"]) == ["wan"]
    assert state["system"]["main"]["timezone"] == "GMT0"


@pytest.mark.parametrize("phase", ["allocation", "snapshot", "fsync"], ids=str)
def test_preparation_failure_preserves_all_state_and_releases_owner_for_retry(
    overlay, monkeypatch, phase
):
    root, entries = overlay

    def fail(*_args, **_kwargs):
        raise PermissionError("owned preparation failure")

    with monkeypatch.context() as patch:
        if phase == "allocation":
            patch.setattr(restore.tempfile, "mkdtemp", fail)
        elif phase == "snapshot":
            patch.setattr(restore.shutil, "copyfile", fail)
        else:
            patch.setattr(restore.os, "fsync", fail)
        with pytest.raises(ApplicationError) as caught:
            restore.publish(entries, ["owned"], lambda: None)
    assert caught.value.saved is False
    assert (root / entries[0][0]).read_bytes() == b"original"
    assert not (root / entries[1][0]).exists()
    assert not (root / "etc/config").exists()
    assert not uci.recovery_required()
    restore.publish(entries, ["owned"], lambda: None)
    assert (root / entries[0][0]).read_bytes() == b"new"
    assert (root / entries[1][0]).read_bytes() == b"created"


def test_config_and_child_writers_preserve_state_until_deliberate_recovery_resolution(
    tmp_path, monkeypatch
):
    from dataclasses import replace

    from ezui import config
    from ezui.core import parental
    from ezui.core.files import write_yaml_atomic

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    cfg = config.Config()
    write_yaml_atomic(config.config_path(), cfg.model_dump())
    child = parental.Child.new("Original")
    child.id = "deadbeef"
    child._save_to_disk()
    unrelated = parental.Child.new("Unrelated")
    unrelated.id = "cafebabe"
    unrelated._save_to_disk()
    parental.control.load()
    original_config = config.config_path().read_bytes()
    original_other = parental.child_path(unrelated.id).read_bytes()
    uci.recovery_marker().parent.mkdir(parents=True)
    uci.recovery_marker().write_text("owned recovery evidence")
    cfg.session_minutes = 90
    updated = replace(parental.control.children[child.id], name="Updated")
    with pytest.raises(ApplicationError) as caught:
        config.save(cfg)
    assert caught.value.recovery_incomplete and caught.value.saved is False
    assert config.config_path().read_bytes() == original_config

    with pytest.raises(parental.PolicyApplyError) as caught:
        parental.control.save_child(updated)
    assert caught.value.recovery_incomplete and caught.value.saved is True
    assert parental.Child.load(parental.child_path(child.id)).name == "Updated"
    assert parental.child_path(unrelated.id).read_bytes() == original_other

    with pytest.raises(parental.PolicyApplyError) as caught:
        parental.control.delete_child(child.id)
    assert caught.value.recovery_incomplete and caught.value.saved is False
    assert parental.child_path(child.id).exists()
    assert parental.child_path(unrelated.id).read_bytes() == original_other
    uci.recovery_marker().unlink()  # Deliberate owned-root inspection/resolution.
    config.save(cfg)

    from contextlib import contextmanager

    @contextmanager
    def transaction():
        yield

    monkeypatch.setattr(parental, "firewall_transaction", transaction)
    monkeypatch.setattr(parental, "_replace_sections", lambda *args, **kwargs: None)
    parental.control.save_child(updated)
    assert config.load().session_minutes == 90
    assert parental.Child.load(parental.child_path(child.id)).name == "Updated"
    assert parental.child_path(unrelated.id).read_bytes() == original_other
