"""Early unit regression guards. These are not an OS security sandbox."""

import os
import shutil
import socket
import stat
import sys
import tempfile
import threading
from pathlib import Path

import pytest

# Install before pytest imports test modules or evaluates fixtures.
_scratch = Path(__file__).resolve().parents[1] / ".local"
_scratch.mkdir(exist_ok=True)
_root = Path(tempfile.mkdtemp(prefix="unit-", dir=_scratch))
_previous_tempdir = tempfile.tempdir
_previous_bytecode = sys.dont_write_bytecode
_previous_root = os.environ.get("EZUI_ROOT")
os.environ["EZUI_ROOT"] = str(_root / "collection")
sys.dont_write_bytecode = True
tempfile.tempdir = str(_root)
enabled = True


class UnitEffectError(RuntimeError):
    """A unit attempted an external effect without substituting its boundary."""


def _check_path(path, dir_fd=-1):
    if isinstance(path, int):
        if stat.S_ISFIFO(os.fstat(path).st_mode):
            return
        path = os.readlink(f"/proc/self/fd/{path}")
    path = Path(os.fsdecode(path))
    if dir_fd != -1 and not path.is_absolute():
        path = Path(os.readlink(f"/proc/self/fd/{dir_fd}")) / path
    if not path.resolve().is_relative_to(_root):
        raise UnitEffectError(f"unit write outside temporary root: {path}")


def _audit(event, args):
    if not enabled:
        return
    if event in {"os.kill", "os.killpg"}:
        raise UnitEffectError(f"unit signal delivery blocked: {event}")
    if event == "subprocess.Popen" or event in {
        "os.system",
        "os.posix_spawn",
        "os.fork",
        "os.forkpty",
        "os.exec",
        "pty.spawn",
    }:
        raise UnitEffectError(f"unit process launch blocked: {event}")
    if event in {
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "socket.gethostbyaddr",
        "socket.getnameinfo",
        "socket.getservbyname",
        "socket.getservbyport",
        "socket.connect",
        "socket.sendto",
        "socket.sendmsg",
        "socket.bind",
    }:
        raise UnitEffectError(f"unit network operation blocked: {event}")
    if event == "socket.__new__" and args[1] != socket.AF_UNIX:
        raise UnitEffectError("unit network socket blocked")
    if event == "open":
        path, mode, flags = args
        if (mode and any(c in mode for c in "wax+")) or flags & (
            os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
        ):
            # The open audit event omits dir_fd; relative paths cannot be checked safely.
            if not isinstance(path, int) and not os.path.isabs(path):
                raise UnitEffectError("unit write requires absolute temporary path")
            _check_path(path)
    elif event in {"os.rename", "os.link"}:
        _check_path(args[0], args[2])
        _check_path(args[1], args[3])
    elif event in {
        "os.remove",
        "os.rmdir",
        "os.mkdir",
        "os.chmod",
        "os.chown",
        "os.utime",
        "os.truncate",
    }:
        fd_index = {
            "os.remove": 1,
            "os.rmdir": 1,
            "os.mkdir": 2,
            "os.chmod": 2,
            "os.chown": 3,
            "os.utime": 3,
        }.get(event)
        _check_path(args[0], args[fd_index] if fd_index is not None else -1)
    elif event == "os.symlink":
        _check_path(args[1], args[2])


sys.addaudithook(_audit)

_previous_thread_start = threading.Thread.start


def _start_thread(thread):
    target = getattr(thread, "_target", None)
    if enabled and getattr(target, "__module__", "").startswith("ezui."):
        raise UnitEffectError("unit production worker blocked")
    return _previous_thread_start(thread)


threading.Thread.start = _start_thread


def configure(config):
    global enabled
    external = [
        any(part in {"browser", "integration"} for part in Path(arg).parts) for arg in config.args
    ]
    if any(external) and not all(external):
        raise pytest.UsageError("run guarded units separately from browser/integration suites")
    enabled = not any(external)
    if not enabled:
        threading.Thread.start = _previous_thread_start
        _restore_root()
        tempfile.tempdir = _previous_tempdir
        sys.dont_write_bytecode = _previous_bytecode
    if enabled:
        if config.option.basetemp:
            raise pytest.UsageError("unit basetemp is managed by isolation guard")
        config.option.basetemp = str(_root / "pytest")
        config.option.log_file = str(_root / "pytest.log")
        config._inicache["cache_dir"] = str(_root / "cache")


def _restore_root():
    if _previous_root is None:
        os.environ.pop("EZUI_ROOT", None)
    else:
        os.environ["EZUI_ROOT"] = _previous_root


def cleanup():
    global enabled
    enabled = False
    threading.Thread.start = _previous_thread_start
    _restore_root()
    tempfile.tempdir = _previous_tempdir
    sys.dont_write_bytecode = _previous_bytecode
    shutil.rmtree(_root)
