"""Firewall rollback, application, and runtime recovery."""

import logging
from contextlib import contextmanager

from ezui.core import uci
from ezui.core.application import ApplicationError
from ezui.core.run import run

log = logging.getLogger(__name__)


def _reapply_firewall() -> None:
    """Apply the committed firewall files after a failed runtime reload."""
    with uci.application_guard(["firewall"], applying=True):
        run(["fw4", "check"])
        run(["/etc/init.d/firewall", "reload"])


class FirewallChange:
    """Mutable outcome of one firewall transaction; unchanged saves skip application."""

    def __init__(self) -> None:
        self.changed = True


@contextmanager
def firewall_transaction():
    """Stage, validate, commit, then reload the committed firewall.

    A reload failure rolls the saved files back. Runtime may already have moved,
    so reapply the rolled-back configuration before returning the error. If that
    recovery also fails, report incomplete recovery explicitly.
    """
    change = FirewallChange()
    reloading = False
    try:
        with uci.transaction(["firewall"]):
            yield change
            if not change.changed:
                return
            run(["fw4", "check"])
            uci.commit("firewall")
            reloading = True
            run(["/etc/init.d/firewall", "reload"])
            log.info("config applied: firewall")
    except Exception as exc:
        if not reloading or getattr(exc, "recovery_incomplete", False):
            log.warning("config apply failed: firewall (%s)", type(exc).__name__)
            raise
        try:
            _reapply_firewall()
        except Exception as recovery:
            log.error(
                "config apply failed: firewall rollback runtime recovery (%s)",
                type(recovery).__name__,
            )
            failure = ApplicationError("firewall runtime recovery", saved=False)
            failure.recovery_incomplete = True
            failure.add_context(
                "Settings were rolled back, but the previous firewall could not be restored"
            )
            failure.add_note(f"Runtime recovery failed: {recovery}")
            raise failure from recovery
        log.warning(
            "config apply failed: firewall reload rolled back to previous firewall (%s)",
            type(exc).__name__,
        )
        failure = ApplicationError("firewall application", saved=False)
        failure.add_context("Previous firewall configuration restored")
        raise failure from exc
