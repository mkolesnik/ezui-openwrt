"""Safe setup lifecycle failures using a temporary router-shaped root.

The real install command is intentionally not invoked against ``/`` here.
Absolute router paths are translated into a temporary tree and all command
boundaries are substituted, so the scenarios exercise rollback contracts
without changing a host or shared test router.
"""

from __future__ import annotations

import shutil
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest


def _build_info(tmp_path: Path, python: str) -> Path:
    from ezui import __version__

    bundle = tmp_path / "bundle-root"
    bundle.mkdir()
    (bundle / "build_info.json").write_text(
        f'{{"python": "{python}", "version": "{__version__}"}}\n', encoding="utf-8"
    )
    return bundle


def _router_paths(tmp_path: Path) -> dict[str, Path]:
    root = tmp_path / "router"
    paths = {
        "root": root,
        "config": root / "etc/ezui",
        "profiles": root / "etc/ezui/profiles",
        "backup": root / "etc/ezui/backup",
        "uci": root / "etc/config",
    }
    for path in paths.values():
        path.mkdir(parents=True, exist_ok=True)
    return paths


def _patch_router_paths(monkeypatch, setup, router: dict[str, Path]) -> None:
    for name, path in (
        ("config_dir", router["config"]),
        ("profiles_dir", router["profiles"]),
        ("backup_dir", router["backup"]),
        ("uci_config_dir", router["uci"]),
    ):
        monkeypatch.setattr(setup.paths, name, lambda path=path: path)


def _translate_router_absolute_paths(monkeypatch, setup, root: Path) -> None:
    real_path = Path

    def translated(value):
        text = str(value)
        if text.startswith(("/etc/", "/usr/")):
            return real_path(root / text.lstrip("/"))
        return real_path(value)

    monkeypatch.setattr(setup, "Path", translated)


def test_setup_rejects_python_mismatch_before_touching_router(tmp_path, monkeypatch):
    import ezui.setup as setup

    source = tmp_path / "bundle"
    source.mkdir()
    sentinel = source / "sentinel"
    sentinel.write_text("keep")
    monkeypatch.setattr(setup, "_bundle_root", lambda: _build_info(tmp_path, "99.99"))
    with pytest.raises(SystemExit, match="router Python"):
        setup.install(str(source), offline=True)
    assert sentinel.read_text() == "keep"


def test_setup_rejects_bundle_version_mismatch_before_touching_router(tmp_path, monkeypatch):
    import ezui.setup as setup

    source = tmp_path / "bundle"
    source.mkdir()
    sentinel = source / "sentinel"
    sentinel.write_text("keep")
    root = tmp_path / "bundle-root"
    root.mkdir()
    (root / "build_info.json").write_text(
        f'{{"python": "{setup.sys.version_info[0]}.{setup.sys.version_info[1]}", '
        f'"version": "99.99.99"}}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(setup, "_bundle_root", lambda: root)
    with pytest.raises(SystemExit, match="does not match"):
        setup.install(str(source), offline=True)
    assert sentinel.read_text() == "keep"


def test_setup_rejects_free_space_preflight_before_publishing_bundle(tmp_path, monkeypatch):
    import ezui.setup as setup

    source = tmp_path / "bundle"
    source.mkdir()
    sentinel = source / "sentinel"
    sentinel.write_text("keep")
    monkeypatch.setattr(
        setup,
        "_bundle_root",
        lambda: _build_info(tmp_path, f"{setup.sys.version_info[0]}.{setup.sys.version_info[1]}"),
    )
    monkeypatch.setattr(setup.shutil, "disk_usage", lambda _path: SimpleNamespace(free=0))
    with pytest.raises(SystemExit, match="150 MB"):
        setup.install(str(source), offline=True)
    assert sentinel.read_text() == "keep"


def test_luci_move_failure_restores_uhttpd_in_temporary_root(tmp_path, monkeypatch):
    import ezui.setup as setup

    router = _router_paths(tmp_path)
    config = router["uci"] / "uhttpd"
    original = b"config uhttpd 'main'\n\toption listen_http '192.0.2.1:80'\n"
    config.write_bytes(original)
    calls: list[list[str]] = []
    changed = b"config uhttpd 'main'\n\toption listen_http '192.0.2.1:8080'\n"

    def commit(_config):
        config.write_bytes(changed)

    def run(argv, **_kwargs):
        if not calls:
            assert config.read_bytes() == changed
        calls.append(argv)

    monkeypatch.setattr("ezui.core.uci.transaction", lambda _configs: nullcontext())
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *_args: None)
    monkeypatch.setattr("ezui.core.uci.delete", lambda *_args: None)
    monkeypatch.setattr("ezui.core.uci.commit", commit)
    monkeypatch.setattr(setup, "run", run)
    monkeypatch.setattr(setup, "_wait", lambda *_args: False)
    _patch_router_paths(monkeypatch, setup, router)

    with pytest.raises(RuntimeError, match="LuCI did not answer"):
        setup._move_luci(["192.0.2.1"], 8080)

    assert config.read_bytes() == original
    assert not (router["backup"] / "uhttpd").exists()
    assert calls == [["/etc/init.d/uhttpd", "restart"], ["/etc/init.d/uhttpd", "restart"]]


def test_luci_move_failure_preserves_existing_backup_and_restores_current_config(
    tmp_path, monkeypatch
):
    import ezui.setup as setup

    router = _router_paths(tmp_path)
    config = router["uci"] / "uhttpd"
    current = b"config uhttpd 'main'\n\toption listen_http '192.0.2.1:8080'\n"
    original = b"config uhttpd 'main'\n\toption listen_http '192.0.2.1:80'\n"
    config.write_bytes(current)
    backup = router["backup"] / "uhttpd"
    backup.write_bytes(original)
    calls: list[list[str]] = []

    def commit(_config):
        config.write_bytes(b"changed\n")

    monkeypatch.setattr("ezui.core.uci.transaction", lambda _configs: nullcontext())
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *_args: None)
    monkeypatch.setattr("ezui.core.uci.delete", lambda *_args: None)
    monkeypatch.setattr("ezui.core.uci.commit", commit)
    monkeypatch.setattr(setup, "run", lambda argv, **_kwargs: calls.append(argv))
    monkeypatch.setattr(setup, "_wait", lambda *_args: False)
    _patch_router_paths(monkeypatch, setup, router)

    with pytest.raises(RuntimeError, match="LuCI did not answer"):
        setup._move_luci(["192.0.2.1"], 8080)

    assert config.read_bytes() == current
    assert backup.read_bytes() == original
    assert calls == [["/etc/init.d/uhttpd", "restart"], ["/etc/init.d/uhttpd", "restart"]]


def test_failed_upgrade_restores_previous_install_and_preserves_config(tmp_path, monkeypatch):
    import ezui.setup as setup

    router = _router_paths(tmp_path)
    root = router["root"]
    (root / "usr/lib").mkdir(parents=True)
    live = root / "usr/lib/ezui"
    live.mkdir()
    (live / "previous").write_text("old ezui\n", encoding="utf-8")
    init = root / "etc/init.d/ezui"
    init.parent.mkdir(parents=True)
    init.write_text("#!/bin/sh\n# previous init\n", encoding="utf-8")
    (router["config"] / "config.yaml").write_text("listen_interfaces: [lan]\n", encoding="utf-8")
    uhttpd = router["uci"] / "uhttpd"
    original_uhttpd = b"original uhttpd\n"
    uhttpd.write_bytes(original_uhttpd)
    (router["backup"] / "uhttpd").write_bytes(b"installer original\n")
    sysupgrade = root / "etc/sysupgrade.conf"
    sysupgrade.write_text("/etc/ezui/\n", encoding="utf-8")
    source = tmp_path / "ezui.new"
    source.mkdir()
    (source / "ezui.init").write_text("#!/bin/sh\n", encoding="utf-8")
    (source / "sentinel").write_text("keep", encoding="utf-8")
    bundle_root = _build_info(tmp_path, f"{setup.sys.version_info[0]}.{setup.sys.version_info[1]}")
    calls: list[list[str]] = []

    def fake_move(_ips: list[str], _port: int) -> None:
        uhttpd.write_bytes(b"moved uhttpd\n")

    _translate_router_absolute_paths(monkeypatch, setup, root)
    _patch_router_paths(monkeypatch, setup, router)
    monkeypatch.setattr(setup, "_bundle_root", lambda: bundle_root)
    monkeypatch.setattr(setup, "_ensure_apk_packages", lambda: None)
    monkeypatch.setattr(
        setup.shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(free=setup.NEED_FREE + 1),
    )
    monkeypatch.setattr(setup, "_listen_ips", lambda: ["192.0.2.1"])
    monkeypatch.setattr(
        setup.config_module, "load", lambda: SimpleNamespace(port=80, luci_port=8080)
    )
    monkeypatch.setattr(setup, "_move_luci", fake_move)
    monkeypatch.setattr(setup, "_wait", lambda *_args: False)
    monkeypatch.setattr(setup, "run", lambda argv, **_kwargs: calls.append(argv))

    with pytest.raises(SystemExit, match="EZUI did not start"):
        setup.install(str(source), offline=True)

    assert (live / "previous").read_text(encoding="utf-8") == "old ezui\n"
    assert not (live / "sentinel").exists()
    assert not (root / "usr/lib/ezui.old").exists()
    assert init.read_text(encoding="utf-8") == "#!/bin/sh\n# previous init\n"
    assert (router["config"] / "config.yaml").read_text(encoding="utf-8") == (
        "listen_interfaces: [lan]\n"
    )
    assert uhttpd.read_bytes() == original_uhttpd
    assert (router["backup"] / "uhttpd").read_bytes() == b"installer original\n"
    assert sysupgrade.read_text(encoding="utf-8") == "/etc/ezui/\n"
    assert (source / "sentinel").read_text(encoding="utf-8") == "keep"
    assert calls == [
        ["/etc/init.d/ezui", "enable"],
        ["/etc/init.d/ezui", "restart"],
        ["/etc/init.d/ezui", "stop"],
        ["/etc/init.d/uhttpd", "restart"],
        ["/etc/init.d/ezui", "restart"],
    ]


def test_failed_first_boot_install_rolls_back_partial_state(tmp_path, monkeypatch):
    import ezui.setup as setup

    root = tmp_path / "router"
    (root / "usr/lib").mkdir(parents=True)
    (root / "etc/init.d").mkdir(parents=True)
    (root / "etc/config").mkdir(parents=True)
    router = {
        "root": root,
        "config": root / "etc/ezui",
        "profiles": root / "etc/ezui/profiles",
        "backup": root / "etc/ezui/backup",
        "uci": root / "etc/config",
    }
    uhttpd = router["uci"] / "uhttpd"
    original_uhttpd = b"original uhttpd\n"
    uhttpd.write_bytes(original_uhttpd)
    source = tmp_path / "ezui.new"
    source.mkdir()
    (source / "ezui.init").write_text("#!/bin/sh\n", encoding="utf-8")
    (source / "sentinel").write_text("keep", encoding="utf-8")
    bundle_root = _build_info(tmp_path, f"{setup.sys.version_info[0]}.{setup.sys.version_info[1]}")
    calls: list[list[str]] = []

    def fake_save(_cfg) -> None:
        (router["config"] / "config.yaml").write_text(
            "listen_interfaces: [lan]\n", encoding="utf-8"
        )

    def fake_move(_ips: list[str], _port: int) -> None:
        router["backup"].mkdir(parents=True, exist_ok=True)
        (router["backup"] / "uhttpd").write_bytes(original_uhttpd)
        uhttpd.write_bytes(b"moved uhttpd\n")

    _translate_router_absolute_paths(monkeypatch, setup, root)
    _patch_router_paths(monkeypatch, setup, router)
    monkeypatch.setattr(setup, "_bundle_root", lambda: bundle_root)
    monkeypatch.setattr(setup, "_ensure_apk_packages", lambda: None)
    monkeypatch.setattr(
        setup.shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(free=setup.NEED_FREE + 1),
    )
    monkeypatch.setattr(setup, "_listen_ips", lambda: ["192.0.2.1"])
    monkeypatch.setattr(setup, "_default_interfaces", lambda: ["lan"])
    monkeypatch.setattr(setup.config_module, "save", fake_save)
    monkeypatch.setattr(
        setup.config_module, "load", lambda: SimpleNamespace(port=80, luci_port=8080)
    )
    monkeypatch.setattr(setup, "_move_luci", fake_move)
    monkeypatch.setattr(setup, "_wait", lambda *_args: False)
    monkeypatch.setattr(setup, "run", lambda argv, **_kwargs: calls.append(argv))

    with pytest.raises(SystemExit, match="EZUI did not start"):
        setup.install(str(source), offline=True)

    assert not (root / "usr/lib/ezui").exists()
    assert not (root / "usr/lib/ezui.old").exists()
    assert not (root / "etc/init.d/ezui").exists()
    assert not router["config"].exists()
    assert not (root / "etc/sysupgrade.conf").exists()
    assert uhttpd.read_bytes() == original_uhttpd
    assert (source / "sentinel").read_text(encoding="utf-8") == "keep"
    assert calls == [
        ["/etc/init.d/ezui", "enable"],
        ["/etc/init.d/ezui", "restart"],
        ["/etc/init.d/ezui", "stop"],
        ["/etc/init.d/ezui", "disable"],
        ["/etc/init.d/uhttpd", "restart"],
    ]


def test_successful_install_keeps_source_during_setup_and_consumes_it_after(tmp_path, monkeypatch):
    import ezui.setup as setup

    router = _router_paths(tmp_path)
    root = router["root"]
    (root / "usr/lib").mkdir(parents=True)
    (root / "etc/init.d").mkdir(parents=True)
    uhttpd = router["uci"] / "uhttpd"
    uhttpd.write_bytes(b"original uhttpd\n")
    sysupgrade = root / "etc/sysupgrade.conf"
    sysupgrade.write_text("# keep custom\n/etc/other.conf", encoding="utf-8")
    source = tmp_path / "ezui.new"
    source.mkdir()
    (source / "ezui.init").write_text("#!/bin/sh\n", encoding="utf-8")
    (source / "sentinel").write_text("keep", encoding="utf-8")
    (source / "ezui").mkdir()
    hook = source / "ezui" / "dhcp_hook.sh"
    hook.write_text("#!/bin/sh\n", encoding="utf-8")
    hook.chmod(0o600)
    bundle_root = _build_info(tmp_path, f"{setup.sys.version_info[0]}.{setup.sys.version_info[1]}")
    calls: list[list[str]] = []
    source_seen: list[bool] = []

    def fake_save(_cfg) -> None:
        source_seen.append((source / "sentinel").exists())
        (router["config"] / "config.yaml").write_text(
            "listen_interfaces: [lan]\n", encoding="utf-8"
        )

    def fake_move(_ips: list[str], _port: int) -> None:
        source_seen.append((source / "sentinel").exists())
        router["backup"].mkdir(parents=True, exist_ok=True)
        shutil.copy2(uhttpd, router["backup"] / "uhttpd")
        uhttpd.write_bytes(b"moved uhttpd\n")

    _translate_router_absolute_paths(monkeypatch, setup, root)
    _patch_router_paths(monkeypatch, setup, router)
    monkeypatch.setattr(setup, "_bundle_root", lambda: bundle_root)
    monkeypatch.setattr(setup, "_ensure_apk_packages", lambda: None)
    monkeypatch.setattr(
        setup.shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(free=setup.NEED_FREE + 1),
    )
    monkeypatch.setattr(setup, "_listen_ips", lambda: ["192.0.2.1"])
    monkeypatch.setattr(setup, "_default_interfaces", lambda: ["lan"])
    monkeypatch.setattr(setup.config_module, "save", fake_save)
    monkeypatch.setattr(
        setup.config_module, "load", lambda: SimpleNamespace(port=80, luci_port=8080)
    )
    monkeypatch.setattr(setup, "_move_luci", fake_move)
    monkeypatch.setattr(setup, "_wait", lambda *_args: True)
    monkeypatch.setattr(setup, "run", lambda argv, **_kwargs: calls.append(argv))

    setup.install(str(source), offline=True)

    assert source_seen == [True, True]
    assert not source.exists()
    assert (root / "usr/lib/ezui/sentinel").read_text(encoding="utf-8") == "keep"
    assert (root / "etc/init.d/ezui").read_text(encoding="utf-8") == "#!/bin/sh\n"
    assert (root / "usr/lib/ezui/ezui/dhcp_hook.sh").stat().st_mode & 0o777 == 0o755
    assert (router["config"] / "config.yaml").exists()
    assert sysupgrade.read_text(encoding="utf-8") == (
        "# keep custom\n"
        "/etc/other.conf\n"
        "/etc/ezui/\n"
        "/usr/lib/ezui/\n"
        "/etc/init.d/ezui\n"
        "/etc/rc.d/S99ezui\n"
    )
    assert calls == [
        ["/etc/init.d/ezui", "enable"],
        ["/etc/init.d/ezui", "restart"],
    ]


def test_uninstall_without_purge_preserves_config_in_temporary_root(tmp_path, monkeypatch):
    import ezui.setup as setup

    router = _router_paths(tmp_path)
    root = router["root"]
    (root / "etc/init.d").mkdir(parents=True)
    (root / "usr/lib/ezui").mkdir(parents=True)
    (root / "usr/lib/ezui.old").mkdir(parents=True)
    (root / "etc/init.d/ezui").write_text("init\n", encoding="utf-8")
    (router["config"] / "config.yaml").write_text("preserve: true\n", encoding="utf-8")
    uhttpd = router["uci"] / "uhttpd"
    uhttpd.write_text("moved\n", encoding="utf-8")
    (router["backup"] / "uhttpd").write_text("original\n", encoding="utf-8")
    sysupgrade = root / "etc/sysupgrade.conf"
    sysupgrade.write_text(
        "# keep custom\n"
        "/etc/ezui/\n"
        "/usr/lib/ezui/\n"
        "/etc/init.d/ezui\n"
        "/etc/rc.d/S99ezui\n"
        "/custom/\n",
        encoding="utf-8",
    )
    calls: list[list[str]] = []
    _translate_router_absolute_paths(monkeypatch, setup, root)
    _patch_router_paths(monkeypatch, setup, router)
    monkeypatch.setattr(setup, "run", lambda argv, **_kwargs: calls.append(argv))
    monkeypatch.setattr(setup, "_drop_parental_rules", lambda: None)
    real_rmtree = shutil.rmtree

    def rooted_rmtree(path, *args, **kwargs):
        value = Path(path)
        if str(value).startswith(("/etc/", "/usr/")):
            value = root / str(value).lstrip("/")
        return real_rmtree(value, *args, **kwargs)

    monkeypatch.setattr(setup.shutil, "rmtree", rooted_rmtree)

    setup.uninstall(purge=False)

    assert (router["config"] / "config.yaml").read_text(encoding="utf-8") == "preserve: true\n"
    assert uhttpd.read_text(encoding="utf-8") == "original\n"
    assert (router["backup"] / "uhttpd").read_text(encoding="utf-8") == "original\n"
    assert not (root / "usr/lib/ezui").exists()
    assert not (root / "usr/lib/ezui.old").exists()
    assert sysupgrade.read_text(encoding="utf-8") == "# keep custom\n/etc/ezui/\n/custom/\n"
    assert calls[:2] == [["/etc/init.d/ezui", "stop"], ["/etc/init.d/ezui", "disable"]]
