import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from ezui.core import files


@pytest.mark.parametrize("mode", [0o600, 0o644])
def test_atomic_publish_has_intended_bytes_and_mode(tmp_path, monkeypatch, mode):
    target = tmp_path / "config"
    target.write_text("old")
    target.chmod(0o666)
    replace = files.os.replace
    intended_modes = {}

    def set_mode(fd, value):
        intended_modes[fd] = value

    monkeypatch.setattr(files.os, "fchmod", set_mode)

    def publish(source, destination):
        assert Path(source).read_text() == "new"
        # CIFS development scratch has fixed modes; real POSIX publication is
        # covered by router integration. Here mode must precede publication.
        assert list(intended_modes.values()) == [mode]
        assert target.read_text() == "old"
        replace(source, destination)

    monkeypatch.setattr(files.os, "replace", publish)
    files.write_atomic(target, "new", mode)
    assert target.read_text() == "new"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("boundary", ["fchmod", "fsync", "replace"])
def test_atomic_failure_preserves_old_bytes_and_mode(tmp_path, monkeypatch, boundary):
    target = tmp_path / "config"
    target.write_text("old")
    target.chmod(0o640)
    original_mode = target.stat().st_mode

    def fail(*args):
        raise OSError("publication failed")

    monkeypatch.setattr(files.os, boundary, fail)
    with pytest.raises(OSError, match="publication failed"):
        files.write_atomic(target, "new")
    assert target.read_text() == "old"
    assert target.stat().st_mode == original_mode
    assert list(tmp_path.iterdir()) == [target]


def test_atomic_cleanup_keeps_primary_error(tmp_path, monkeypatch):
    target = tmp_path / "config"
    target.write_text("old")
    primary = OSError("replace failed")

    def fail_replace(*args):
        raise primary

    def fail_cleanup(*args, **kwargs):
        raise OSError("cleanup failed")

    with monkeypatch.context() as patch:
        patch.setattr(files.os, "replace", fail_replace)
        patch.setattr(Path, "unlink", fail_cleanup)
        with pytest.raises(OSError) as error:
            files.write_atomic(target, "new")
        assert error.value is primary
        assert error.value.__notes__ == ["Atomic-write temporary file cleanup failed"]
    assert target.read_text() == "old"
    for temp in tmp_path.glob(".config.*"):
        temp.unlink()


def test_concurrent_atomic_writers_own_distinct_temps(tmp_path, monkeypatch):
    target = tmp_path / "config"
    target.write_text("old")
    barrier = threading.Barrier(2)
    replace = files.os.replace

    def publish(source, destination):
        barrier.wait(timeout=5)
        assert len(list(tmp_path.glob(".config.*"))) == 2
        barrier.wait(timeout=5)
        replace(source, destination)

    monkeypatch.setattr(files.os, "replace", publish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(files.write_atomic, target, text) for text in ("a" * 4096, "b" * 4096)]
        for job in jobs:
            job.result(timeout=10)
    assert target.read_text() in {"a" * 4096, "b" * 4096}
    assert list(tmp_path.iterdir()) == [target]


def test_file_lock_preserves_read_modify_write_updates(tmp_path):
    target = tmp_path / "counter"
    target.write_text("0")
    first_loaded = threading.Event()
    second_attempted = threading.Event()

    def increment_first():
        with files.file_lock(target):
            value = int(target.read_text())
            first_loaded.set()
            assert second_attempted.wait(timeout=5)
            files.write_atomic(target, str(value + 1))

    def increment_second():
        assert first_loaded.wait(timeout=5)
        second_attempted.set()
        with files.file_lock(target):
            value = int(target.read_text())
            files.write_atomic(target, str(value + 1))

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_job = pool.submit(increment_first)
        second_job = pool.submit(increment_second)
        first_job.result(timeout=5)
        second_job.result(timeout=5)
    assert target.read_text() == "2"
