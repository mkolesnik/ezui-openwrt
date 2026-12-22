import pytest
from ezui.core import application, pending, uci
from ezui.core.files import write_atomic
from ezui.core.run import CommandError


def test_committed_state_survives_application_failure_and_current_retry_converges(
    tmp_path, monkeypatch
):
    directory = tmp_path / "etc/config"
    directory.mkdir(parents=True)
    config = directory / "network"
    config.write_text("old")
    runtime = {"network": "old"}
    state = {"fail": True}
    monkeypatch.setattr(uci, "run", lambda *_args, **_kwargs: "")

    def command(argv, **kwargs):
        if state["fail"]:
            if not kwargs.get("check", True):
                return ""
            raise CommandError(argv[0], 124, "private command diagnostic")
        runtime["network"] = config.read_text()
        return ""

    monkeypatch.setattr(application, "run", command)

    def mutate():
        write_atomic(config, "saved")
        return {"network"}

    with pytest.raises(application.ApplicationError) as error:
        pending.commit_now(["network"], mutate)
    assert error.value.saved is True
    assert error.value.__cause__.returncode == 124
    assert "private" not in str(error.value)
    assert config.read_text() == "saved" and runtime == {"network": "old"}
    # Apply retry intentionally uses latest saved state, never stale mutation.
    write_atomic(config, "later saved state")
    state["fail"] = False
    pending.apply_current(["network"])
    assert runtime == {"network": "later saved state"}
    assert config.read_text() == "later saved state"


def test_precommit_operational_failure_rolls_back_and_never_claims_saved(tmp_path, monkeypatch):
    directory = tmp_path / "etc/config"
    directory.mkdir(parents=True)
    config = directory / "network"
    config.write_text("original")
    monkeypatch.setattr(uci, "run", lambda *_args, **_kwargs: "")
    cause = CommandError("uci", 1, "private failure")

    def mutate():
        write_atomic(config, "partial committed value")
        raise cause

    with pytest.raises(application.ApplicationError) as error:
        pending.commit_now(["network"], mutate)
    assert error.value.saved is False
    assert error.value.__cause__ is cause
    assert config.read_text() == "original"
    assert "private" not in str(error.value)


def test_dhcp_reload_runs_dnsmasq_and_odhcpd(monkeypatch):
    commands = []
    monkeypatch.setattr(
        pending.application,
        "apply_command",
        lambda argv, action: commands.append((list(argv), action)),
    )

    pending._reload(["dhcp"])

    assert commands == [
        (["/etc/init.d/dnsmasq", "reload"], "dhcp application"),
        (["/etc/init.d/odhcpd", "reload"], "dhcp application"),
    ]


def test_apply_validation_failure_preserves_saved_state_and_existing_runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(uci, "run", lambda *_args, **_kwargs: "")
    config = tmp_path / "saved-firewall"
    config.write_text("current saved policy")
    runtime = {"policy": "old effective policy"}

    def command(argv, **kwargs):
        if argv == ["fw4", "check"]:
            raise CommandError("fw4", 1, "private compile detail")
        runtime["policy"] = config.read_text()
        return ""

    monkeypatch.setattr(application, "run", command)
    with pytest.raises(application.ApplicationError) as error:
        pending.apply_current(["firewall"])
    assert error.value.saved is True
    assert config.read_text() == "current saved policy"
    assert runtime == {"policy": "old effective policy"}
