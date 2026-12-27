import copy
from contextlib import contextmanager
from datetime import datetime, time

import pytest
from ezui.core import parental, uci
from ezui.core.leases import Lease
from ezui.core.parental import Child, Device, Window, schedule_from_rows, schedule_to_rows


def freeze_clock(monkeypatch, value):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return value

    monkeypatch.setattr(parental, "datetime", Frozen)


def always():
    return {day: [Window.parse("00:00", "24:00")] for day in range(7)}


def never():
    return {}


def child(mode="schedule", schedule=None, devices=None):
    kid = Child.new("Kid")
    kid.mode = mode
    if schedule is not None:
        kid.schedule = schedule
    if devices is not None:
        kid.devices = devices
    return kid


def apply_child(kid, leases=None):
    macs = kid._resolved_device_macs(leases or [])
    kid._apply_policy(*kid._policy_sections(macs))
    return macs


@pytest.fixture
def firewall(monkeypatch, tmp_path):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    sections = {}

    @contextmanager
    def transaction():
        yield

    monkeypatch.setattr(parental, "firewall_transaction", transaction)
    monkeypatch.setattr(uci, "show", lambda config: copy.deepcopy(sections))
    monkeypatch.setattr("ezui.core.uci.show", lambda config: copy.deepcopy(sections))
    monkeypatch.setattr(
        "ezui.core.uci.show_section",
        lambda _config, section: copy.deepcopy(sections.get(section, {})),
    )
    monkeypatch.setattr(
        uci, "set_option", lambda *args: sections[args[1]].__setitem__(args[2], args[3])
    )
    monkeypatch.setattr(
        "ezui.core.uci.set_option",
        lambda *args: sections[args[1]].__setitem__(args[2], args[3]),
    )
    monkeypatch.setattr(
        "ezui.core.uci.write",
        lambda _config, name, type_: sections.setdefault(name, {}).__setitem__(".type", type_),
    )
    monkeypatch.setattr(
        uci,
        "delete",
        lambda *args: (
            sections[args[1]].pop(args[2], None) if len(args) > 2 else sections.pop(args[1], None)
        ),
    )
    monkeypatch.setattr(
        "ezui.core.uci.delete",
        lambda _config, name, option=None: (
            sections[name].pop(option, None) if option is not None else sections.pop(name, None)
        ),
    )

    def replace(config, prefix, desired, *, exact=False):
        for name in list(sections):
            if name == prefix if exact else name.startswith(prefix):
                del sections[name]
        sections.update(copy.deepcopy(desired))

    monkeypatch.setattr(parental, "_replace_sections", replace)
    monkeypatch.setattr(parental, "flush", lambda macs, leases: None)
    return sections


def test_window_handles_end_of_day_and_rejects_overnight():
    end = Window.parse("20:00", "24:00")
    assert end.wire() == ["20:00", "24:00"]
    assert end.allowed(time(20, 0)) and end.allowed(time(23, 59))
    assert not end.allowed(time(0, 0))
    assert end.rule_times() == ("20:00:00", "23:59:59")
    for start, finish in [
        ("07:00", "07:00"),
        ("23:00", "01:00"),
        ("24:00", "24:00"),
        ("24:00", "08:00"),
        ("08:00", "00:00"),
        ("24:01", "08:00"),
    ]:
        with pytest.raises(ValueError):
            Window.parse(start, finish)


def test_status_uses_allowed_windows_and_merges_overlaps(monkeypatch):
    kid = child(schedule={4: [Window.parse("08:00", "12:00"), Window.parse("11:00", "15:00")]})
    freeze_clock(monkeypatch, datetime(2026, 10, 9, 11, 30))
    current = kid.status()
    assert not current.blocked and current.until == 900
    freeze_clock(monkeypatch, datetime(2026, 10, 9, 7, 0))
    before = kid.status()
    assert before.blocked and before.reason == "schedule" and before.until == 480


def test_apply_full_day_schedule_allows_then_blocks(firewall):
    kid = child(
        schedule=always(),
        devices=[Device(label="Laptop", match="mac", mac="aa:bb:cc:dd:ee:ff")],
    )
    assert apply_child(kid) == {"aa:bb:cc:dd:ee:ff"}
    allow = firewall[f"ezui_pc_schedule_{kid.id}_s0"]
    assert allow["target"] == "ACCEPT"
    assert allow["weekdays"] == "Mon Tue Wed Thu Fri Sat Sun"
    assert "enabled" not in allow
    assert firewall[f"ezui_pc_block_{kid.id}"]["target"] == "REJECT"
    assert firewall[f"ezui_pc_block_{kid.id}"]["enabled"] == "1"


def test_apply_empty_schedule_has_only_active_block(firewall):
    kid = child(
        schedule=never(),
        devices=[Device(label="Laptop", match="mac", mac="aa:bb:cc:dd:ee:ff")],
    )
    apply_child(kid)
    assert set(firewall) == {f"ezui_pc_block_{kid.id}"}
    assert firewall[f"ezui_pc_block_{kid.id}"]["enabled"] == "1"


def test_apply_mode_controls_enabled_only(firewall):
    schedule = {0: [Window.parse("08:00", "09:00")]}
    kid = child(
        mode="allow",
        schedule=schedule,
        devices=[Device(label="Laptop", match="mac", mac="aa:bb:cc:dd:ee:ff")],
    )
    apply_child(kid)
    assert "enabled" not in firewall[f"ezui_pc_schedule_{kid.id}_s0"]
    assert firewall[f"ezui_pc_block_{kid.id}"]["enabled"] == "0"
    kid.mode = "schedule"
    apply_child(kid)
    assert "enabled" not in firewall[f"ezui_pc_schedule_{kid.id}_s0"]
    assert firewall[f"ezui_pc_block_{kid.id}"]["enabled"] == "1"
    kid.mode = "deny"
    apply_child(kid)
    assert firewall[f"ezui_pc_schedule_{kid.id}_s0"]["enabled"] == "0"
    assert firewall[f"ezui_pc_block_{kid.id}"]["enabled"] == "1"


def test_apply_groups_identical_windows_and_dedupes_days(firewall):
    window = Window.parse("08:00", "09:00")
    kid = child(
        schedule={0: [window, window], 1: [window]},
        devices=[Device(label="Laptop", match="mac", mac="aa:bb:cc:dd:ee:ff")],
    )
    apply_child(kid)
    allows = [name for name in firewall if name.startswith(kid._schedule_prefix)]
    assert allows == [f"{kid._schedule_prefix}s0"]
    assert firewall[allows[0]]["weekdays"] == "Mon Tue"


def test_apply_requires_resolved_macs(firewall):
    assert apply_child(child()) == set()
    assert firewall == {}


def test_unapplied_child_status_does_not_claim_saved_mode(monkeypatch):
    freeze_clock(monkeypatch, datetime(2026, 10, 9, 21, 0))
    kid = child(mode="deny")
    kid._policy_applied = False
    current = kid.status()
    assert current.blocked is False
    assert current.reason == "unapplied"
    assert current.until is None


def test_status_uses_mode_and_schedule(monkeypatch):
    freeze_clock(monkeypatch, datetime(2026, 10, 9, 21, 0))
    kid = child(schedule=never())
    assert kid.status().blocked and kid.status().reason == "schedule"
    kid.mode = "allow"
    assert not kid.status().blocked
    kid.mode = "deny"
    assert kid.status().blocked and kid.status().reason == "manual"


def test_resolved_device_macs_is_one_to_one_and_newest_hostname_lease():
    kid = child(
        devices=[
            Device(label="Laptop", match="mac", mac="02:00:00:00:00:01"),
            Device(label="Phone", match="hostname", hostname="phone"),
        ]
    )
    leases = [
        Lease(100, "02:00:00:00:00:02", "192.0.2.2", "phone"),
        Lease(200, "02:00:00:00:00:03", "192.0.2.3", "phone"),
    ]
    assert kid._resolved_device_macs(leases) == {
        "02:00:00:00:00:01",
        "02:00:00:00:00:03",
    }


def test_save_to_disk_skips_unchanged_and_writes_changed(tmp_path, monkeypatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    kid = Child.new("Kid")
    kid._save_to_disk()
    path = kid.path
    assert path.exists()
    before = path.stat().st_mtime_ns
    kid._save_to_disk()
    assert path.stat().st_mtime_ns == before
    kid.name = "Kid 2"
    kid._save_to_disk()
    assert path.stat().st_mtime_ns != before


def test_child_from_dict_rejects_day_outside_week():
    with pytest.raises(ValueError):
        Child.from_dict(
            {
                "id": "deadbeef",
                "name": "Kid",
                "mode": "schedule",
                "devices": [],
                "schedule": {7: [["08:00", "09:00"]]},
            }
        )


def test_child_name_over_display_limit_keeps_a_safe_generated_label():
    name = "A" * 32
    kid = Child.new(name)
    kid.devices = [Device(label="Laptop", match="mac", mac="aa:bb:cc:dd:ee:ff")]
    schedule, block = kid._policy_sections({"aa:bb:cc:dd:ee:ff"})
    assert not schedule
    assert block[f"ezui_pc_block_{kid.id}"]["name"] == f"EZUI {name} block"


def test_child_unicode_name_is_truncated_only_in_generated_label():
    name = "👨‍👩‍👧‍👦" * 4
    kid = Child.new(name)
    kid.devices = [Device(label="Laptop", match="mac", mac="aa:bb:cc:dd:ee:ff")]
    _, block = kid._policy_sections({"aa:bb:cc:dd:ee:ff"})
    label = block[f"ezui_pc_block_{kid.id}"]["name"]
    assert kid.name == name
    assert label.startswith("EZUI ")
    assert label.endswith(" block")
    assert len(label.encode()) <= 122


def test_child_name_limits_and_controls_are_rejected():
    assert Child.new("A" * 32).name == "A" * 32
    with pytest.raises(ValueError, match="bad child name"):
        Child.new("A" * 33)
    with pytest.raises(ValueError, match="bad child name"):
        Child.new("line\nbreak")
    with pytest.raises(ValueError, match="bad child name"):
        Child.new("tab\tname")
    with pytest.raises(ValueError, match="bad child name"):
        Child.new("name\n")
    with pytest.raises(ValueError, match="bad child name"):
        Child.new("   ")


def test_device_label_rejects_controls():
    for label in ("line\nbreak", "tab\tname", "name\u2028separator", "name\x7f"):
        with pytest.raises(ValueError, match="bad label"):
            Device(label=label, match="mac", mac="aa:bb:cc:dd:ee:ff")


def test_device_hostname_rejects_controls():
    for hostname in ("router\n", "router\t", "router\u2029"):
        with pytest.raises(ValueError, match="bad hostname"):
            Device(label="Laptop", match="hostname", hostname=hostname)


def test_device_label_over_display_limit_is_accepted():
    label = "a" * 40
    device = Device(label=label, match="hostname", hostname=label)
    assert device.label == label


def test_child_load_round_trips(tmp_path, monkeypatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    kid = child(
        mode="deny",
        schedule=never(),
        devices=[Device(label="Laptop", match="mac", mac="02:00:00:00:00:01")],
    )
    kid._save_to_disk()
    loaded = Child.load(kid.path)
    assert loaded is not None
    assert loaded.name == "Kid" and loaded.mode == "deny"
    assert loaded.schedule == kid.schedule
    assert loaded.devices == kid.devices
    assert loaded._device_macs == set()


def test_unapplied_state_survives_reload(tmp_path, monkeypatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    kid = child()
    kid._policy_applied = False
    kid._save_to_disk()
    loaded = Child.load(kid.path)
    assert loaded is not None and loaded.applied is False


def test_child_identity_must_match_its_filename(tmp_path, monkeypatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    kid = Child.new("Kid")
    kid._save_to_disk()
    renamed = kid.path.with_name("0badf00d.yaml")
    kid.path.rename(renamed)
    with pytest.raises(ValueError, match="does not match filename"):
        Child.load(renamed)

    data = {"id": "../escape", "name": "Kid", "mode": "schedule", "devices": []}
    with pytest.raises(ValueError, match="bad child id"):
        Child.from_dict(data)
    with pytest.raises(ValueError, match="bad child id"):
        parental.child_path("../escape")


def test_save_child_caches_after_apply(tmp_path, monkeypatch, firewall):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    kid = child(devices=[Device(label="Laptop", match="mac", mac="02:00:00:00:00:01")])
    control = parental.ParentalControl()
    control.save_child(kid)
    assert control.children[kid.id] is kid
    assert kid.path.exists()
    assert firewall[f"ezui_pc_block_{kid.id}"]["src_mac"] == ["02:00:00:00:00:01"]


def test_child_actions_update_only_their_target(firewall, monkeypatch):
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    device = Device(label="Laptop", match="mac", mac="02:00:00:00:00:01")
    kid = child(mode="deny", schedule=always(), devices=[device])
    control = parental.ParentalControl()
    control.children[kid.id] = kid

    renamed = control.rename_child(kid.id, "Renamed")
    assert renamed is not None and renamed.name == "Renamed"
    assert renamed.mode == "deny"
    assert renamed.schedule == kid.schedule
    assert renamed.devices == [device]
    assert control.children[kid.id] is renamed

    added = control.add_schedule_window(kid.id, [1], "07:00", "08:00")
    assert added is not None
    assert Window.parse("07:00", "08:00") in added.schedule[1]
    assert control.add_schedule_window(kid.id, [1], "07:00", "08:00") is control.children[kid.id]
    edited = control.update_schedule_window(kid.id, [1], "07:00", "08:00", [1, 2], "09:00", "10:00")
    assert edited is not None
    assert Window.parse("09:00", "10:00") in edited.schedule[1]
    assert Window.parse("09:00", "10:00") in edited.schedule[2]
    deleted = control.delete_schedule_window(kid.id, [1, 2], "09:00", "10:00")
    assert deleted is not None
    assert Window.parse("09:00", "10:00") not in deleted.schedule.get(1, [])
    assert (
        control.delete_schedule_window(kid.id, [1, 2], "09:00", "10:00") is control.children[kid.id]
    )

    phone = Device(label="Phone", match="mac", mac="02:00:00:00:00:02")
    control.add_device(kid.id, label="Phone", match="mac", mac="02:00:00:00:00:02")
    assert control.children[kid.id].devices == [device, phone]
    assert (
        control.add_device(kid.id, label="Phone", match="mac", mac="02:00:00:00:00:02")
        is control.children[kid.id]
    )
    control.remove_device(kid.id, label="Phone", match="mac", mac="02:00:00:00:00:02")
    assert control.children[kid.id].devices == [device]
    assert (
        control.remove_device(kid.id, label="Phone", match="mac", mac="02:00:00:00:00:02")
        is control.children[kid.id]
    )


def test_child_action_noop_does_not_reapply(firewall, monkeypatch):
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    kid = child(schedule=always())
    control = parental.ParentalControl()
    control.children[kid.id] = kid
    monkeypatch.setattr(control, "save_child", lambda _candidate: pytest.fail("reapplied"))

    assert control.rename_child(kid.id, kid.name) is kid
    assert control.rename_child("missing", "Name") is None


def test_set_mode_only_toggles_enabled(tmp_path, monkeypatch, firewall):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    kid = child(
        schedule={0: [Window.parse("08:00", "09:00")]},
        devices=[Device(label="Laptop", match="mac", mac="02:00:00:00:00:01")],
    )
    control = parental.ParentalControl()
    control.save_child(kid)
    schedule_name = f"ezui_pc_schedule_{kid.id}_s0"
    block_name = f"ezui_pc_block_{kid.id}"
    schedule_body = {
        name: value for name, value in firewall[schedule_name].items() if name != "enabled"
    }
    assert firewall[block_name]["enabled"] == "1"
    kid.set_mode("allow", [])
    assert kid.mode == "allow"
    assert "enabled" not in firewall[schedule_name]
    assert {
        name: value for name, value in firewall[schedule_name].items() if name != "enabled"
    } == schedule_body
    assert firewall[block_name]["enabled"] == "0"
    kid.set_mode("schedule", [])
    assert "enabled" not in firewall[schedule_name]
    assert firewall[block_name]["enabled"] == "1"
    kid.set_mode("deny", [])
    assert firewall[schedule_name]["enabled"] == "0"
    assert firewall[block_name]["enabled"] == "1"


def test_set_mode_validates_all_ids_before_changing_any(tmp_path, monkeypatch, firewall):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    kid = child(devices=[Device(label="Laptop", match="mac", mac="02:00:00:00:00:01")])
    control = parental.ParentalControl()
    control.save_child(kid)
    with pytest.raises(KeyError):
        control.set_mode([kid.id, "deadbeef"], "deny")
    assert kid.mode == "schedule"


def test_delete_child_removes_file_and_rules(tmp_path, monkeypatch, firewall):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    kid = child(devices=[Device(label="Laptop", match="mac", mac="02:00:00:00:00:01")])
    control = parental.ParentalControl()
    control.save_child(kid)
    control.delete_child(kid.id)
    assert kid.id not in control.children
    assert not kid.path.exists()
    assert not any(name.startswith("ezui_pc_") for name in firewall)


def test_delete_reports_removed_restrictions_when_profile_unlink_fails(
    tmp_path, monkeypatch, firewall
):
    from pathlib import Path

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    kid = child(devices=[Device(label="Laptop", match="mac", mac="02:00:00:00:00:01")])
    control = parental.ParentalControl()
    control.save_child(kid)
    real_unlink = Path.unlink

    def fail(self, *args, **kwargs):
        if self == kid.path:
            raise OSError("profile unlink failed")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail)
    with pytest.raises(parental.PolicyApplyError) as error:
        control.delete_child(kid.id)

    assert error.value.saved is True
    assert str(error.value) == (
        "Restrictions removed, but this child could not be deleted. Try Delete again."
    )
    assert kid.id in control.children
    assert kid.path.exists()
    assert kid.applied is False
    assert not any(name.startswith("ezui_pc_") for name in firewall)

    # An unchanged action must reapply the saved policy after rules were removed.
    updated = control.rename_child(kid.id, kid.name)
    assert updated is not None and updated.applied is True
    assert any(name.startswith("ezui_pc_") for name in firewall)

    monkeypatch.setattr(Path, "unlink", real_unlink)
    control.delete_child(kid.id)
    assert kid.id not in control.children
    assert not kid.path.exists()


def test_tick_applies_only_children_with_changed_macs(tmp_path, monkeypatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    changed = child(devices=[Device(label="Laptop", match="mac", mac="02:00:00:00:00:01")])
    unchanged = child(devices=[Device(label="Phone", match="mac", mac="02:00:00:00:00:02")])
    unchanged._device_macs = {"02:00:00:00:00:02"}
    control = parental.ParentalControl()
    control.children = {changed.id: changed, unchanged.id: unchanged}
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    monkeypatch.setattr(parental, "flush", lambda macs, leases: None)
    calls = []
    monkeypatch.setattr(Child, "save", lambda self, leases: calls.append(self.id))
    control.tick()
    assert calls == [changed.id]


def test_save_flushes_when_blocked_device_set_changes(tmp_path, monkeypatch, firewall):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    kid = child(
        mode="deny",
        devices=[Device(label="Laptop", match="mac", mac="02:00:00:00:00:01")],
    )
    control = parental.ParentalControl()
    control.save_child(kid)
    calls = []
    monkeypatch.setattr(parental, "flush", lambda macs, leases: calls.append(macs))
    kid.devices = [
        Device(label="Laptop", match="mac", mac="02:00:00:00:00:01"),
        Device(label="Phone", match="mac", mac="02:00:00:00:00:02"),
    ]
    kid.save([])
    assert calls == [{"02:00:00:00:00:01", "02:00:00:00:00:02"}]


def test_update_blocked_flushes_once_on_transition(monkeypatch):
    kid = child(
        mode="deny",
        devices=[Device(label="Laptop", match="mac", mac="aa:bb:cc:dd:ee:01")],
    )
    kid._device_macs = {"aa:bb:cc:dd:ee:01"}
    calls = []
    monkeypatch.setattr(parental, "flush", lambda macs, leases: calls.append(macs))
    kid._update_blocked([])
    kid._update_blocked([])
    assert calls == [{"aa:bb:cc:dd:ee:01"}]
    kid.mode = "allow"
    kid._update_blocked([])
    assert calls == [{"aa:bb:cc:dd:ee:01"}]


def test_all_mode_derives_presentation_state():
    control = parental.ParentalControl()
    assert control.all_mode == "schedule"
    first = child(mode="deny")
    second = child(mode="deny")
    control.children = {first.id: first, second.id: second}
    assert control.all_mode == "deny"
    second.mode = "allow"
    assert control.all_mode == ""


@pytest.mark.parametrize(
    "stderr,code,accepted",
    [
        ("conntrack v1.4.8 (conntrack-tools): 0 flow entries have been deleted.", 1, True),
        ("Operation not permitted", 1, False),
        ("conntrack v1.4.8 (conntrack-tools): 0 flow entries have been deleted.\nError", 1, False),
        ("conntrack v1.4.8 (conntrack-tools): 0 flow entries have been deleted.", 2, False),
        ("timeout", 124, False),
    ],
)
def test_flush_only_accepts_actual_zero_match(monkeypatch, stderr, code, accepted):
    from ezui.core.run import CommandError

    mac = "02:00:00:00:03:01"
    leases = [Lease(0, mac, "192.0.2.31", "owned")]
    monkeypatch.setattr("ezui.core.leases.neighbors", lambda: [])

    def run(argv, **kwargs):
        assert argv == ["conntrack", "-D", "-s", "192.0.2.31"]
        raise CommandError("conntrack", code, stderr)

    monkeypatch.setattr("ezui.core.run.run", run)
    if accepted:
        parental.flush({mac}, leases)
        return
    with pytest.raises(CommandError):
        parental.flush({mac}, leases)


def test_schedule_rows_roundtrip():
    schedule = {
        0: [],
        1: [Window.parse("15:00", "20:00")],
        2: [Window.parse("15:00", "20:00")],
        3: [],
        4: [],
        5: [Window.parse("22:00", "24:00")],
        6: [],
    }
    rows = schedule_to_rows(schedule)
    assert {"days": [1, 2], "start": "15:00", "end": "20:00"} in rows
    back = schedule_from_rows(rows)
    assert back[1] == [Window.parse("15:00", "20:00")]
    assert back[2] == [Window.parse("15:00", "20:00")]
    assert back[5] == [Window.parse("22:00", "24:00")]


def test_profile_write_failure_has_no_policy_effect(tmp_path, monkeypatch, firewall):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    kid = child(devices=[Device(label="Laptop", match="mac", mac="02:00:00:00:00:01")])
    control = parental.ParentalControl()
    control.save_child(kid)
    before = copy.deepcopy(firewall)
    changed = copy.copy(kid)
    changed.name = "Changed"
    changed.devices = [Device(label="Phone", match="mac", mac="02:00:00:00:00:02")]

    def fail():
        raise OSError("profile write failed")

    monkeypatch.setattr(changed, "_save_to_disk", fail)
    with pytest.raises(parental.PolicyApplyError) as error:
        control.save_child(changed)

    assert error.value.saved is False
    assert firewall == before
    assert control.children[kid.id] is kid


def test_save_application_failure_keeps_saved_child_and_retry_applies(
    tmp_path, monkeypatch, firewall
):
    from contextlib import contextmanager

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    kid = child(devices=[Device(label="Laptop", match="mac", mac="02:00:00:00:00:01")])
    control = parental.ParentalControl()
    control.save_child(kid)
    before = copy.deepcopy(firewall)
    calls = {"count": 0}

    @contextmanager
    def flaky():
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("controlled failure")
        yield

    monkeypatch.setattr(parental, "firewall_transaction", flaky)
    changed = copy.copy(kid)
    changed.name = "Changed"
    changed.devices = [Device(label="Phone", match="mac", mac="02:00:00:00:00:02")]
    with pytest.raises(parental.PolicyApplyError) as error:
        control.save_child(changed)
    assert error.value.saved is True
    assert "Child saved, but its restrictions could not be applied" in str(error)
    saved = Child.load(kid.path)
    assert saved is not None and saved.name == "Changed"
    assert control.children[kid.id] is changed
    assert firewall == before
    assert firewall[f"ezui_pc_block_{kid.id}"]["src_mac"] == ["02:00:00:00:00:01"]

    updated = control.rename_child(kid.id, changed.name)
    assert updated is control.children[kid.id]
    assert firewall[f"ezui_pc_block_{kid.id}"]["src_mac"] == ["02:00:00:00:00:02"]
    assert calls["count"] == 2


def test_mode_action_applies_complete_saved_policy_when_unapplied(tmp_path, monkeypatch, firewall):
    from contextlib import contextmanager

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    kid = child(
        schedule=always(),
        devices=[Device(label="Laptop", match="mac", mac="02:00:00:00:00:01")],
    )
    control = parental.ParentalControl()
    control.save_child(kid)
    assert f"ezui_pc_schedule_{kid.id}_s0" in firewall

    calls = {"count": 0}

    @contextmanager
    def flaky():
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("controlled failure")
        yield

    monkeypatch.setattr(parental, "firewall_transaction", flaky)
    changed = copy.copy(kid)
    changed.schedule = {}
    with pytest.raises(parental.PolicyApplyError):
        control.save_child(changed)
    assert changed.applied is False
    assert f"ezui_pc_schedule_{kid.id}_s0" in firewall

    assert changed.set_mode("schedule", []) is True
    assert changed.applied is True
    assert not any(name.startswith(f"ezui_pc_schedule_{kid.id}_") for name in firewall)
    assert firewall[f"ezui_pc_block_{kid.id}"]["enabled"] == "1"


def test_set_mode_profile_write_failure_leaves_policy_and_mode(tmp_path, monkeypatch, firewall):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    kid = child(devices=[Device(label="Laptop", match="mac", mac="02:00:00:00:00:01")])
    control = parental.ParentalControl()
    control.save_child(kid)
    before = copy.deepcopy(firewall)

    def fail():
        raise OSError("profile write failed")

    monkeypatch.setattr(kid, "_save_to_disk", fail)
    with pytest.raises(parental.PolicyApplyError) as error:
        kid.set_mode("deny", [])

    assert error.value.saved is False
    assert kid.mode == "schedule"
    assert firewall == before


def test_set_mode_application_failure_keeps_saved_mode_and_retry_applies(
    tmp_path, monkeypatch, firewall
):
    from contextlib import contextmanager

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    kid = child(
        mode="allow",
        devices=[Device(label="Laptop", match="mac", mac="02:00:00:00:00:01")],
    )
    control = parental.ParentalControl()
    control.save_child(kid)
    calls = {"count": 0}

    @contextmanager
    def flaky():
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("controlled failure")
        yield

    monkeypatch.setattr(parental, "firewall_transaction", flaky)
    with pytest.raises(parental.PolicyApplyError) as error:
        kid.set_mode("deny", [])

    assert error.value.saved is True
    assert "Mode saved, but its restrictions could not be applied" in str(error)
    assert kid.mode == "deny"
    saved = Child.load(kid.path)
    assert saved is not None and saved.mode == "deny"
    assert firewall[f"ezui_pc_block_{kid.id}"]["enabled"] == "0"

    assert kid.set_mode("deny", []) is True
    assert kid.mode == "deny"
    assert firewall[f"ezui_pc_block_{kid.id}"]["enabled"] == "1"
    assert calls["count"] == 2


def test_bulk_mode_reports_completed_children_when_later_child_fails(monkeypatch):
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    control = parental.ParentalControl()
    first = child()
    second = child()
    control.children = {first.id: first, second.id: second}
    calls = []
    monkeypatch.setattr(
        first, "set_mode", lambda mode, _leases: calls.append((first.id, mode)) or True
    )

    def fail(_mode, _leases):
        raise parental.PolicyApplyError(second.id, message="clean failure")

    monkeypatch.setattr(second, "set_mode", fail)
    with pytest.raises(parental.PolicyApplyError) as error:
        control.set_mode([first.id, second.id], "deny")

    assert error.value.saved is True
    assert error.value.recovery_incomplete is False
    assert "1 of 2 children" in str(error)
    assert calls == [(first.id, "deny")]


def test_bulk_mode_preserves_failure_when_only_noops_precede_it(monkeypatch):
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    control = parental.ParentalControl()
    first = child(mode="deny")
    second = child(mode="schedule")
    control.children = {first.id: first, second.id: second}

    def fail(_mode, _leases):
        raise parental.PolicyApplyError(second.id, message="clean failure")

    monkeypatch.setattr(second, "set_mode", fail)
    with pytest.raises(parental.PolicyApplyError) as error:
        control.set_mode([first.id, second.id], "deny")

    assert error.value.saved is False
    assert str(error.value) == "clean failure"


def test_policy_error_uses_incomplete_recovery_saved_state():
    from ezui.core.application import ApplicationError

    runtime = ApplicationError("firewall runtime recovery", saved=False)
    runtime.recovery_incomplete = True
    error = parental._policy_error(runtime, "kid", "default")
    assert error.saved is False and error.recovery_uncertain is False
    assert "running firewall could not be restored" in str(error)

    saved = ApplicationError("UCI recovery incomplete", saved=True)
    saved.recovery_incomplete = True
    error = parental._policy_error(saved, "kid", "default")
    assert error.saved is True
    assert "Some settings were saved" in str(error)

    uncertain = ApplicationError("UCI recovery incomplete", saved=False)
    uncertain.recovery_incomplete = True
    uncertain.recovery_uncertain = True
    error = parental._policy_error(uncertain, "kid", "default")
    assert error.recovery_uncertain is True
    assert "may have been saved" in str(error)


def test_schedule_from_multi_day_row():
    rows = [{"days": [3, 4], "start": "09:00", "end": "17:00"}]
    schedule = schedule_from_rows(rows)
    assert schedule[3] == [Window.parse("09:00", "17:00")]
    assert schedule[4] == [Window.parse("09:00", "17:00")]
