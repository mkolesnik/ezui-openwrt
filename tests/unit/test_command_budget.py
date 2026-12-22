"""Bounded runner units fake processes AND signal delivery."""

import subprocess

import pytest
from ezui.core import run as runner


def test_expired_budget_does_not_launch_process(monkeypatch):
    monkeypatch.setattr(runner.time, "clock_gettime", lambda _clock: 10.0)
    monkeypatch.setattr(
        runner.subprocess, "Popen", lambda *_a, **_k: pytest.fail("process launched")
    )
    with runner.command_budget(10), pytest.raises(runner.CommandError, match="deadline expired"):
        runner.run(["uci", "show", "network"])


def test_budget_timeout_reaps_only_substituted_owned_group(monkeypatch):
    monkeypatch.setattr(runner.time, "clock_gettime", lambda _clock: 10.0)
    state = {"calls": [], "signals": [], "exited": False}

    class Process:
        pid = 123456
        returncode = -9

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            state["exited"] = True

        def communicate(self, input=None, timeout=None):
            state["calls"].append((input, timeout))
            if len(state["calls"]) == 1:
                raise subprocess.TimeoutExpired("uci", timeout)
            return "", ""

    def launch(argv, **kwargs):
        assert argv == ["uci", "show", "network"]
        assert kwargs["start_new_session"] is True
        return Process()

    monkeypatch.setattr(runner.subprocess, "Popen", launch)
    monkeypatch.setattr(
        runner.os, "killpg", lambda pid, signal: state["signals"].append((pid, signal))
    )
    with runner.command_budget(12), pytest.raises(runner.CommandError) as caught:
        runner.run(["uci", "show", "network"], timeout=30)
    assert caught.value.returncode == 124
    assert state == {
        "calls": [(None, 2.0), (None, 1)],
        "signals": [(123456, runner.signal.SIGKILL)],
        "exited": True,
    }
    assert runner._BUDGET.deadline is None


@pytest.mark.parametrize(
    "recovery_fails", [False, True], ids=["reserved-recovery", "retained-evidence"]
)
def test_expired_normal_budget_reserves_bounded_uci_recovery(tmp_path, monkeypatch, recovery_fails):
    from ezui.core import uci
    from ezui.core.application import ApplicationError

    clock = {"now": 10.0}
    launched = []
    monkeypatch.setattr(runner.time, "clock_gettime", lambda _clock: clock["now"])
    monkeypatch.setattr(runner.os, "killpg", lambda *_args: pytest.fail("unexpected signal"))

    class Process:
        def __init__(self, argv):
            self.argv = argv
            self.returncode = 1 if recovery_fails and argv[1] == "revert" else 0

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def communicate(self, input=None, timeout=None):
            launched.append((self.argv, timeout))
            return "", "recovery failed" if self.returncode else ""

    monkeypatch.setattr(runner.subprocess, "Popen", lambda argv, **_kwargs: Process(argv))
    directory = tmp_path / "etc/config"
    directory.mkdir(parents=True)
    config = directory / "network"
    config.write_text("original")
    with pytest.raises(ApplicationError) as caught:
        with runner.command_budget(26), runner.command_budget(14, recovery_deadline=16):
            with uci.transaction(["network"]):
                config.write_text("partially committed")
                clock["now"] = 14.0
                uci.commit("network")
    assert config.read_text() == "original"
    assert launched == [(["uci", "changes", "network"], 4.0), (["uci", "revert", "network"], 2.0)]
    assert uci.recovery_required() is recovery_fails
    assert caught.value.recovery_incomplete is recovery_fails
    if recovery_fails:
        assert (caught.value.backup / "network").read_text() == "original"
    assert runner._BUDGET.deadline is None
