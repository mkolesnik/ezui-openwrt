"""Test-only reset of in-process authentication state."""

from ezui.core import auth


def reset_auth_state() -> None:
    with auth._SESSIONS_LOCK:
        auth._SESSIONS.clear()
    with auth._FAILS_LOCK:
        auth._FAILS.clear()
