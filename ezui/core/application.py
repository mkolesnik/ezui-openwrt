"""Safe failure context for required application actions."""

import logging

from ezui.core.run import CommandError, run

log = logging.getLogger(__name__)


class ApplicationError(RuntimeError):
    def __init__(self, action: str, *, saved: bool = True):
        self.action = action
        self.saved = saved
        self.recovery_incomplete = False
        self.recovery_uncertain = False
        message = (
            f"Configuration saved, but {action} failed. "
            "Retry application of current saved settings."
            if saved
            else f"Action failed: {action}."
        )
        super().__init__(message)

    def add_context(self, text: str) -> None:
        """Keep failed component's classification and recovery metadata intact."""
        self.args = (f"{text}. {self}",)


def apply_command(argv: list[str], action: str, *, saved: bool = True, timeout: int = 60) -> None:
    try:
        run(argv, timeout=timeout)
    except (CommandError, OSError) as exc:
        log.warning("config apply failed: %s (%s)", action, type(exc).__name__)
        raise ApplicationError(action, saved=saved) from exc
    log.info("config applied: %s", action)
