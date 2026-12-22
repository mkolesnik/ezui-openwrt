"""Array-only command runner. The only module allowed to import subprocess."""

import math
import os
import signal
import subprocess
import threading
import time
from collections.abc import Sequence
from contextlib import contextmanager

_BUDGET = threading.local()


@contextmanager
def command_budget(deadline: float, *, recovery_deadline: float | None = None):
    """Bound all commands in this operation, including UCI inspection/commit."""
    previous = getattr(_BUDGET, "deadline", None)
    previous_recovery = getattr(_BUDGET, "recovery_deadline", None)
    if recovery_deadline is not None:
        if recovery_deadline < deadline or (previous is not None and recovery_deadline > previous):
            raise ValueError("Recovery reserve must remain inside enclosing operation deadline")
        _BUDGET.recovery_deadline = (
            min(recovery_deadline, previous_recovery)
            if previous_recovery is not None
            else recovery_deadline
        )
    _BUDGET.deadline = min(deadline, previous) if previous is not None else deadline
    try:
        yield
    finally:
        _BUDGET.deadline = previous
        _BUDGET.recovery_deadline = previous_recovery


@contextmanager
def recovery_commands():
    """Use explicitly reserved transaction-recovery time, never extend whole operation."""
    previous = getattr(_BUDGET, "deadline", None)
    reserve = getattr(_BUDGET, "recovery_deadline", None)
    if reserve is not None:
        _BUDGET.deadline = reserve
    try:
        yield
    finally:
        _BUDGET.deadline = previous


ALLOWED = frozenset(
    {
        "uci",
        "fw4",
        "passwd",
        "apk",
        "conntrack",
        "ip",
        "/etc/init.d/network",
        "/etc/init.d/firewall",
        "/etc/init.d/dnsmasq",
        "/etc/init.d/mdns-repeater",
        "/etc/init.d/odhcpd",
        "/etc/init.d/adblock",
        "/etc/init.d/uhttpd",
        "/etc/init.d/ezui",
        "/etc/init.d/dropbear",
        "/etc/init.d/system",
        "/etc/init.d/tailscale",
        "/usr/bin/python3",
        "/sbin/reboot",
        "date",
        "sensors",
        "ifstatus",
        "tailscale",
        "/sbin/ifdown",
        "/sbin/ifup",
        "owut",
        "openssl",
    }
)


class CommandError(Exception):
    def __init__(self, argv0: str, returncode: int, stderr: str, stdout: str = ""):
        self.argv0 = argv0
        self.returncode = returncode
        self.stderr = stderr[:500]
        self.stdout = stdout[:4000]
        super().__init__(f"{argv0} failed ({returncode}): {self.stderr}")


def _environment(argv0: str, env: dict[str, str] | None) -> dict[str, str] | None:
    if env is None:
        return None
    if not isinstance(env, dict) or any(
        not isinstance(key, str)
        or not key
        or "=" in key
        or "\0" in key
        or not isinstance(value, str)
        or "\0" in value
        for key, value in env.items()
    ):
        raise CommandError(argv0, 0, "invalid environment")
    merged = os.environ.copy()
    merged.update(env)
    return merged


def run(
    argv: Sequence[str],
    *,
    input: str | None = None,
    timeout: int = 30,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> str:
    if isinstance(argv, str) or not isinstance(argv, (list, tuple)) or not argv:
        raise CommandError("?", 0, "argv must be a non-empty list")
    if any(not isinstance(item, str) or "\0" in item for item in argv):
        raise CommandError(str(argv[0]), 0, "bad argv item")
    if argv[0] not in ALLOWED:
        raise CommandError(argv[0], 0, "command not allowed")
    environment = _environment(argv[0], env)
    deadline = getattr(_BUDGET, "deadline", None)
    if deadline is not None:
        remaining = deadline - time.clock_gettime(time.CLOCK_BOOTTIME)
        if remaining <= 0:
            raise CommandError(argv[0], 124, "operation deadline expired")
        timeout = min(timeout, remaining)
    try:
        if deadline is None:
            done = subprocess.run(
                list(argv),
                input=input,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                env=environment,
            )
        else:
            # Reap owned init descendants; netifd/procd convergence is checked separately.
            with subprocess.Popen(
                list(argv),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
                env=environment,
            ) as process:
                try:
                    stdout, stderr = process.communicate(input, timeout=timeout)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    try:
                        process.communicate(timeout=1)
                    except subprocess.TimeoutExpired:
                        # Detached daemon pipes do not establish owned-child liveness.
                        process.stdout.close()
                        process.stderr.close()
                        process.wait(timeout=1)
                    raise
                done = subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
    except subprocess.TimeoutExpired as exc:
        raise CommandError(argv[0], 124, "timeout") from exc
    except FileNotFoundError as exc:
        if not check:
            return ""
        raise CommandError(argv[0], 127, "not found") from exc
    if check and done.returncode != 0:
        raise CommandError(argv[0], done.returncode, done.stderr or "", done.stdout or "")
    return done.stdout


def run_detached(argv: Sequence[str]) -> int:
    """Start one bounded internal worker without waiting for its parent."""
    if isinstance(argv, str) or not isinstance(argv, (list, tuple)) or not argv:
        raise CommandError("?", 0, "argv must be a non-empty list")
    if any(not isinstance(item, str) or not item or "\0" in item for item in argv):
        raise CommandError(str(argv[0]), 0, "bad argv item")
    if argv[0] not in ALLOWED:
        raise CommandError(argv[0], 0, "command not allowed")
    try:
        process = subprocess.Popen(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise CommandError(argv[0], 127, "not found") from exc
    except OSError as exc:
        raise CommandError(argv[0], 127, "launch failed") from exc
    return process.pid


def run_installer(
    argv: list[str],
    *,
    input: str | None = None,
    timeout: int | float = 300,
    output: int | None = None,
) -> subprocess.CompletedProcess[str]:
    """Bound host image-tool execution, separately from router runtime commands."""
    allowed = {"sfdisk", "dd", "e2fsck", "resize2fs", "debugfs", "mkfs.ext4", "chroot", "xorriso"}
    if not isinstance(argv, list) or not argv:
        raise CommandError("?", 0, "argv must be a non-empty list")
    if any(not isinstance(item, str) or not item or "\0" in item for item in argv):
        raise CommandError("?", 0, "bad argv item")
    if argv[0] not in allowed:
        raise CommandError(argv[0], 0, "installer command not allowed")
    if type(timeout) not in (int, float) or not 0 < timeout <= 300 or not math.isfinite(timeout):
        raise CommandError(argv[0], 0, "timeout must be finite and between 0 and 300 seconds")
    if output is not None:
        if type(output) is not int or output < 0:
            raise CommandError(argv[0], 0, "invalid output descriptor")
        try:
            os.fstat(output)
        except OSError as exc:
            raise CommandError(argv[0], 0, "invalid output descriptor") from exc
    try:
        return subprocess.run(
            argv,
            input=input,
            text=True,
            stdout=output if output is not None else subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise CommandError(argv[0], 124, "timeout") from exc
    except OSError as exc:
        raise CommandError(argv[0], 127, str(exc)) from exc
