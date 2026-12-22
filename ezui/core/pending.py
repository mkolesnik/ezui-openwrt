"""Reload UCI after a save. A save stays saved."""

from collections.abc import Callable

from ezui.core import application

_RELOAD = {
    "network": [["/etc/init.d/network", "reload"]],
    "dhcp": [["/etc/init.d/dnsmasq", "reload"], ["/etc/init.d/odhcpd", "reload"]],
    "firewall": [["/etc/init.d/firewall", "reload"]],
    "uhttpd": [["/etc/init.d/uhttpd", "restart"]],
}


def _reload(configs: list[str]) -> None:
    for config in configs:
        for argv in _RELOAD.get(config, []):
            application.apply_command(argv, f"{config} application")


def apply_current(configs: list[str]) -> None:
    """Apply only fixed caller-selected saved subsystems, without mutation replay."""
    from ezui.core import lan_transition, uci

    with lan_transition.operation(configs):
        with uci.application_guard(configs, applying=True):
            pass
        if "firewall" in configs:
            application.apply_command(["fw4", "check"], "firewall validation")
        _reload(configs)


def commit_now(configs: list[str], mutate: Callable[[], bool | set[str] | None]):
    """Commit and reload.

    False means no mutation/application. A set reloads only those configs;
    True/None reload every configured subsystem. Callbacks own their commits.
    Returns the callback result.
    """
    from ezui.core import lan_transition, uci

    with lan_transition.operation(configs):
        with uci.transaction(configs):
            result = mutate()
            if result is False:
                return False
            if isinstance(result, set):
                configs = [name for name in configs if name in result]
        _reload(configs)
    return result
