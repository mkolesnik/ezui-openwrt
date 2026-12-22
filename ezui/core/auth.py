"""Router password check and in-memory sessions."""

import ctypes
import ctypes.util
import hmac
import logging
import re
import secrets
import threading
import time
from dataclasses import dataclass, field

from ezui import config as config_module
from ezui import paths
from ezui.core.run import run
from ezui.core.text import has_control

_PW_DIGIT = re.compile(r"\d")
_PW_SPECIAL = re.compile(r"[^A-Za-z0-9]")

_CRYPT_LOCK = threading.Lock()
_SESSIONS: dict[str, "Session"] = {}
_SESSIONS_LOCK = threading.Lock()
_FAILS: dict[str, list[float]] = {}
_FAILS_LOCK = threading.Lock()
_WINDOW = 300
_MAX_FAILS = 5
log = logging.getLogger(__name__)


def _libcrypt():
    libc = ctypes.CDLL(None)
    if hasattr(libc, "crypt"):
        return libc
    name = ctypes.util.find_library("crypt")
    if not name:
        raise OSError("crypt() not found")
    return ctypes.CDLL(name)


def _crypt(password: str, setting: str) -> str | None:
    lib = _libcrypt()
    lib.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    lib.crypt.restype = ctypes.c_char_p
    with _CRYPT_LOCK:
        out = lib.crypt(password.encode(), setting.encode())
    if not out:
        return None
    return out.decode()


def shadow_hash(user: str) -> str | None:
    path = paths.shadow()
    if not path.exists():
        return None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split(":")
        if parts and parts[0] == user and len(parts) > 1:
            return parts[1]
    return None


def password_is_set(user: str = "root") -> bool:
    hashed = shadow_hash(user)
    return bool(hashed)


def verify(user: str, password: str) -> bool:
    if has_control(password) or len(password) > 128:
        return False
    cfg = config_module.load()
    if user not in cfg.admin_users:
        return False
    hashed = shadow_hash(user)
    if not hashed or hashed[0] in "!*":
        return False
    got = _crypt(password, hashed)
    if got is None:
        return False
    return hmac.compare_digest(got, hashed)


def validate_new_password(password: str) -> None:
    """Shared strength rules for first-run setup and Settings change."""
    if has_control(password):
        raise ValueError("password contains forbidden control characters")
    if (
        len(password) < 8
        or len(password) > 128
        or not _PW_DIGIT.search(password)
        or not _PW_SPECIAL.search(password)
    ):
        raise ValueError("password does not meet the rules")


def set_root_password(password: str) -> None:
    if has_control(password):
        log.warning("config save failed: root password change (invalid control character)")
        raise ValueError("password contains forbidden control characters")
    try:
        run(["passwd", "root"], input=f"{password}\n{password}\n")
    except Exception as exc:
        log.warning("config save failed: root password change (%s)", type(exc).__name__)
        raise
    log.info("config saved: root password changed")


@dataclass
class Session:
    csrf: str
    user: str | None = None
    last_seen: float = field(default_factory=time.monotonic)
    flash: str | None = None


def create(user: str | None = None) -> str:
    token = secrets.token_urlsafe(32)
    sess = Session(csrf=secrets.token_urlsafe(32), user=user)
    with _SESSIONS_LOCK:
        _SESSIONS[token] = sess
    return token


def get(token: str | None) -> Session | None:
    if not token:
        return None
    limit = config_module.load().session_minutes * 60
    now = time.monotonic()
    with _SESSIONS_LOCK:
        sess = _SESSIONS.get(token)
        if sess is None:
            return None
        if now - sess.last_seen > limit:
            del _SESSIONS[token]
            return None
        sess.last_seen = now
        return sess


def destroy(token: str | None) -> None:
    if not token:
        return
    with _SESSIONS_LOCK:
        _SESSIONS.pop(token, None)


def login_blocked(ip: str) -> bool:
    now = time.monotonic()
    with _FAILS_LOCK:
        recent = [t for t in _FAILS.get(ip, []) if now - t < _WINDOW]
        _FAILS[ip] = recent
        return len(recent) >= _MAX_FAILS


def login_failed(ip: str) -> None:
    now = time.monotonic()
    with _FAILS_LOCK:
        recent = [t for t in _FAILS.get(ip, []) if now - t < _WINDOW]
        recent.append(now)
        _FAILS[ip] = recent
