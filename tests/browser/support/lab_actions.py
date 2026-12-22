"""Small SSH helpers shared by product lab tests (not lab-harness tests)."""

import json
import shlex
import subprocess

from tests.browser.support import lab_router


def _python(source: str) -> str:
    guarded = "from ezui.config import load; assert load().devel_unauth; " + source
    return lab_router.ssh_run(
        "PYTHONPATH=/usr/lib/ezui:/usr/lib/ezui/site python3 -c " + shlex.quote(guarded)
    ).stdout


def _create_owned_child(child_id: str, name: str, mac: str) -> None:
    _python(
        "from ezui.core import parental as p; "
        f"assert not p.child_path({child_id!r}).exists(); "
        f"kid=p.Child.new({name!r}); kid.id={child_id!r}; kid.mode='deny'; "
        f"kid.devices=[p.Device(label='Sentinel', match='mac', mac={mac!r})]; "
        "p.control.save_child(kid)"
    )


def _delete_owned_child(child_id: str, expected_name: str) -> None:
    # The control owns rule removal, child file unlink, and cache removal.
    source = f"""
from ezui.core import parental as p
from pathlib import Path
import json
stage = 'lookup'
try:
    kid = p.Child.load(p.child_path({child_id!r}))
    stage = 'identity'
    assert kid is None or kid.name == {expected_name!r}
    stage = 'delete'
    p.control.load()
    p.control.delete_child({child_id!r})
except Exception as error:
    records = []
    seen = set()
    while error is not None and id(error) not in seen and len(records) < 8:
        seen.add(id(error))
        name = type(error).__name__
        if name not in {{'ApplicationError','RecoveryError','ConflictError','CommandError',
                         'PermissionError','OSError','ValueError','AssertionError','RuntimeError',
                         'FileNotFoundError','TimeoutExpired'}}:
            name = 'OtherException'
        command = Path(str(getattr(error, 'argv0', ''))).name
        if command not in {{'uci','fw4','firewall','conntrack'}}:
            command = None
        code = getattr(error, 'returncode', None)
        records.append({{'class':name, 'command':command,
                        'returncode':code if type(code) is int else None,
                        'timeout':code == 124 or name == 'TimeoutExpired',
                        'recovery_incomplete':bool(getattr(error,'recovery_incomplete',False))}})
        error = error.__cause__
    print('EZUI_PROFILE_CLEANUP=' + json.dumps({{'stage':stage,'errors':records}}), flush=True)
    raise
"""
    try:
        _python(source)
    except subprocess.CalledProcessError as exc:
        # Do not print raw command, stderr, or stdout: only our bounded schema.
        metadata = {"stage": "remote", "errors": []}
        for line in (exc.stdout or "").splitlines():
            if not line.startswith("EZUI_PROFILE_CLEANUP="):
                continue
            try:
                data = json.loads(line.removeprefix("EZUI_PROFILE_CLEANUP="))
                if data.get("stage") in {"lookup", "identity", "delete", "apply"}:
                    records = []
                    allowed = {
                        "ApplicationError",
                        "RecoveryError",
                        "ConflictError",
                        "CommandError",
                        "PermissionError",
                        "OSError",
                        "ValueError",
                        "AssertionError",
                        "RuntimeError",
                        "FileNotFoundError",
                        "TimeoutExpired",
                        "OtherException",
                    }
                    for record in data["errors"][:8]:
                        name = record.get("class")
                        command = record.get("command")
                        code = record.get("returncode")
                        records.append(
                            {
                                "class": name if name in allowed else "OtherException",
                                "command": command
                                if command in {"uci", "fw4", "firewall", "conntrack"}
                                else None,
                                "returncode": code if type(code) is int else None,
                                "timeout": record.get("timeout") is True,
                                "recovery_incomplete": record.get("recovery_incomplete") is True,
                            }
                        )
                    metadata = {"stage": data["stage"], "errors": records}
            except (ValueError, KeyError, TypeError, AttributeError):
                pass
        raise RuntimeError("Owned child cleanup failed: " + json.dumps(metadata)) from exc
