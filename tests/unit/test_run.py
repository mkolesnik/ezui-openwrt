"""Isolated contracts for host installer execution and unchanged runtime restrictions."""

import os
import subprocess

import pytest
from ezui.core import run


@pytest.mark.parametrize(
    "argv",
    ["dd", (), [], [""], ["dd", ""], ["dd", 1], ["dd", "bad\0arg"], ["uci"], ["/bin/sh"]],
    ids=[
        "string",
        "tuple",
        "empty",
        "empty-command",
        "empty-argument",
        "non-string",
        "nul",
        "runtime-only",
        "shell",
    ],
)
def test_installer_rejects_invalid_or_unapproved_argv(argv):
    with pytest.raises(run.CommandError):
        run.run_installer(argv)


@pytest.mark.parametrize(
    "timeout",
    [0, True, float("nan"), 301],
    ids=["lower-boundary", "wrong-type", "non-finite", "upper-boundary"],
)
def test_installer_rejects_unbounded_timeouts(timeout):
    with pytest.raises(run.CommandError, match="timeout"):
        run.run_installer(["dd"], timeout=timeout)


@pytest.mark.parametrize("descriptor", [-1, True, "1"], ids=["negative", "boolean", "string"])
def test_installer_rejects_invalid_output_descriptor(descriptor):
    with pytest.raises(run.CommandError, match="descriptor"):
        run.run_installer(["dd"], output=descriptor)


def test_installer_preserves_status_stdout_stderr_and_input(monkeypatch):
    def execute(argv, **kwargs):
        assert kwargs["input"] == ",+\n"
        assert kwargs["timeout"] == 12.5
        assert kwargs["text"] is True
        assert kwargs["check"] is False
        return subprocess.CompletedProcess(argv, 4, "geometry", "inspection failure")

    monkeypatch.setattr(run.subprocess, "run", execute)
    result = run.run_installer(["sfdisk", "-N", "2", "owned.img"], input=",+\n", timeout=12.5)
    assert (result.returncode, result.stdout, result.stderr) == (
        4,
        "geometry",
        "inspection failure",
    )


def test_installer_output_descriptor_remains_open_and_receives_bytes(tmp_path, monkeypatch):
    output = tmp_path / "output"
    with output.open("wb") as stream:
        descriptor = stream.fileno()

        def execute(argv, **kwargs):
            os.write(kwargs["stdout"], b"complete image bytes")
            return subprocess.CompletedProcess(argv, 0, None, "")

        monkeypatch.setattr(run.subprocess, "run", execute)
        result = run.run_installer(["dd", "if=owned.img"], output=descriptor)
        assert result.returncode == 0
        assert os.fstat(descriptor).st_ino == output.stat().st_ino
    assert output.read_bytes() == b"complete image bytes"


@pytest.mark.parametrize(
    "failure,code",
    [("timeout", 124), ("missing", 127), ("permission", 127)],
    ids=["timeout", "missing-tool", "permission-denied"],
)
def test_installer_failure_classification_preserves_cause(monkeypatch, failure, code):
    cause = (
        subprocess.TimeoutExpired(["dd"], 300)
        if failure == "timeout"
        else FileNotFoundError("missing")
        if failure == "missing"
        else PermissionError("denied")
    )

    def execute(*args, **kwargs):
        raise cause

    monkeypatch.setattr(run.subprocess, "run", execute)
    with pytest.raises(run.CommandError) as caught:
        run.run_installer(["dd"])
    assert caught.value.returncode == code
    assert caught.value.__cause__ is cause


def test_installer_allows_xorriso(monkeypatch):
    def execute(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, "xorriso 1", "")

    monkeypatch.setattr(run.subprocess, "run", execute)
    result = run.run_installer(["xorriso", "--version"])
    assert result.stdout == "xorriso 1"


def test_runtime_runner_still_rejects_installer_only_command():
    with pytest.raises(run.CommandError, match="command not allowed"):
        run.run(["chroot", "/owned", "/usr/bin/apk"])


def test_runtime_runner_merges_explicit_environment(monkeypatch):
    captured = {}

    def execute(argv, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, "ok", "")

    monkeypatch.setattr(run.subprocess, "run", execute)
    monkeypatch.setenv("EZUI_TEST_KEEP", "yes")
    assert run.run(["uci", "show", "network"], env={"PYTHONPATH": "/new:/new/site"}) == "ok"
    assert captured["env"]["EZUI_TEST_KEEP"] == "yes"
    assert captured["env"]["PYTHONPATH"] == "/new:/new/site"
    with pytest.raises(run.CommandError, match="environment"):
        run.run(["uci"], env={"BAD=KEY": "x"})


def test_detached_runtime_worker_has_no_request_lifetime_resources(monkeypatch):
    captured = {}

    class Process:
        pid = 123

    def launch(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return Process()

    monkeypatch.setattr(run.subprocess, "Popen", launch)
    assert (
        run.run_detached(["/usr/bin/python3", "-m", "ezui.core.service_restart", "a" * 32]) == 123
    )
    assert captured["kwargs"] == {
        "stdin": run.subprocess.DEVNULL,
        "stdout": run.subprocess.DEVNULL,
        "stderr": run.subprocess.DEVNULL,
        "close_fds": True,
        "start_new_session": True,
    }


def test_installer_rejects_closed_output_descriptor(tmp_path, monkeypatch):
    with (tmp_path / "output").open("wb") as stream:
        descriptor = stream.fileno()

    def forbidden(*args, **kwargs):
        raise AssertionError("closed descriptor reached process launch")

    monkeypatch.setattr(run.subprocess, "run", forbidden)
    with pytest.raises(run.CommandError, match="descriptor"):
        run.run_installer(["dd"], output=descriptor)
