"""Actual deployed POSIX/UCI/cache foundations on privately owned lab state."""

import hashlib
import json
import os
import shlex
import subprocess
import uuid

from tests.browser.support import lab_router
from tests.browser.support.lab_actions import _python
from tests.integration.router import Client
from tests.timeouts import E2E_SERVICE_TIMEOUT_S


def _private_proof(source):
    payload = "from ezui.config import load; assert load().devel_unauth;\n" + source
    digest = hashlib.sha256(payload.encode()).hexdigest()
    wrapper = (
        "import hashlib,sys; data=sys.stdin.buffer.read(); "
        f"assert hashlib.sha256(data).hexdigest()=={digest!r}; "
        "exec(compile(data,'owned_storage_proof','exec'))"
    )
    command = "PYTHONPATH=/usr/lib/ezui:/usr/lib/ezui/site python3 -c " + shlex.quote(wrapper)
    print(f"Owned proof source SHA256 {digest}; short exec bytes {len(command.encode())}")
    try:
        result = subprocess.run(
            lab_router._ssh_argv(command),
            input=payload,
            text=True,
            capture_output=True,
            check=True,
            timeout=E2E_SERVICE_TIMEOUT_S,
        )
        return result.stdout
    except subprocess.CalledProcessError as exc:
        # This script uses only owned temporary data; stderr contains no auth
        # material. Expose its actual remote failure rather than SSH argv.
        raise AssertionError(f"Private storage proof failed:\n{exc.stdout}\n{exc.stderr}") from None


def test_private_posix_publication_uci_rollback_and_cache_roundtrip():
    lab_router.start_lab_run()
    try:
        result = _private_proof(r"""
import json, os, shutil, stat, tempfile, uuid
from pathlib import Path
def phase(name):
    rss = next(line.split()[1] for line in Path('/proc/self/status').read_text().splitlines()
               if line.startswith('VmRSS:'))
    print(json.dumps({'phase': name, 'rss_kb': int(rss)}), flush=True)
phase('start')
from ezui import paths
from ezui.core import application, files, feeds, uci
from ezui.core.run import CommandError, run
phase('imports_complete')

previous_root = os.environ.get('EZUI_ROOT')
real_uci_run = uci.run
replace = files.os.replace
present = 'ezui_h8_' + uuid.uuid4().hex[:10]
absent = present + '_new'
for directory in ('/etc/config', '/var/run/uci', '/tmp/.uci'):
    assert all(not (Path(directory) / key).exists() for key in (present, absent))
with tempfile.TemporaryDirectory(prefix='ezui-storage-') as name:
    root = Path(name)
    assert root.parent == Path('/tmp')
    os.environ['EZUI_ROOT'] = name
    assert paths.root() == root
    config = paths.uci_config_dir()
    savedir = paths.p('/tmp/.uci')
    override = paths.p('/var/run/uci')
    config.mkdir(parents=True)
    savedir.mkdir(parents=True)
    override.mkdir(parents=True)
    assert all(path.is_relative_to(root) for path in (config, savedir, override))

    def scoped(argv, **kwargs):
        assert argv[0] == 'uci'
        argv = ['uci', '-c', str(config), '-C', str(override), '-t', str(savedir), *argv[1:]]
        return run(argv, **kwargs)

    def assert_clean_absence():
        assert not (config / absent).exists()
        delta = savedir / absent
        assert not delta.exists() or delta.stat().st_size == 0
        try:
            output = scoped(['uci', 'changes', absent])
        except CommandError as exc:
            assert exc.returncode == 1 and exc.stderr.strip() == 'uci: Entry not found'
        else:
            assert output.strip() == ''

    uci.run = scoped
    try:
        target = root / 'atomic'
        files.write_atomic(target, 'old', 0o600)
        assert target.read_bytes() == b'old'
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
        replace = files.os.replace

        def publish(source, destination):
            assert Path(source).parent == root
            assert Path(source).read_bytes() == 'new Unicode café'.encode('utf-8')
            assert stat.S_IMODE(Path(source).stat().st_mode) == 0o644
            assert target.read_bytes() == b'old'
            replace(source, destination)

        files.os.replace = publish
        try:
            files.write_atomic(target, 'new Unicode café', 0o644)
        finally:
            files.os.replace = replace
        assert target.read_bytes() == 'new Unicode café'.encode('utf-8')
        assert stat.S_IMODE(target.stat().st_mode) == 0o644

        def fail_publish(*args):
            raise OSError('owned prepublication failure')

        files.os.replace = fail_publish
        try:
            try:
                files.write_atomic(target, 'must not publish', 0o600)
            except OSError as exc:
                assert str(exc) == 'owned prepublication failure'
            else:
                raise AssertionError('publication failure hidden')
        finally:
            files.os.replace = replace
        assert target.read_bytes() == 'new Unicode café'.encode('utf-8')
        assert stat.S_IMODE(target.stat().st_mode) == 0o644
        assert not list(root.glob('.atomic.*'))
        nonexecutable = root / 'uci'
        files.write_atomic(nonexecutable, '#!/bin/sh\nexit 0\n', mode=0o600)
        original_path = os.environ['PATH']
        try:
            # Resolve the existing allowed basename only to our private600 file.
            # Real UCI/init files and the runner allowlist remain unchanged.
            os.environ['PATH'] = str(root)
            application.apply_command(['uci'], 'owned permission probe')
        except application.ApplicationError as exc:
            assert exc.saved is True and isinstance(exc.__cause__, PermissionError)
            assert 'Permission denied' not in str(exc)
        else:
            raise AssertionError('nonexecutable command unexpectedly succeeded')
        finally:
            os.environ['PATH'] = original_path
        try:
            os.environ['PATH'] = str(root)
            with uci.application_guard([present], applying=True):
                raise AssertionError('guard accepted inaccessible UCI runner')
        except application.ApplicationError as exc:
            assert exc.saved is False and isinstance(exc.__cause__, PermissionError)
        finally:
            os.environ['PATH'] = original_path
        nonexecutable.unlink()
        phase('checked_kernel_permission_failure_complete')
        phase('posix_publication_complete')

        (config / present).touch()
        scoped(['uci', 'set', f'{present}.sample=sample'])
        scoped(['uci', 'set', f'{present}.sample.value=original'])
        scoped(['uci', 'commit', present])
        original = (config / present).read_bytes()
        assert b'original' in original
        phase('initial_private_commit_complete')
        original_mode = stat.S_IMODE((config / present).stat().st_mode)
        for commit_absent in (False, True):
            failure = ValueError('owned rollback trigger')
            try:
                with uci.transaction([present, absent]):
                    uci.set_option(present, 'sample', 'value', 'changed')
                    (config / absent).touch()
                    uci.write(absent, 'sample', 'sample')
                    uci.set_option(absent, 'sample', 'value', 'created')
                    uci.commit(present)
                    if commit_absent:
                        uci.commit(absent)
                        assert (config / absent).exists()
                    else:
                        assert 'created' in scoped(['uci', 'changes', absent])
                    assert uci.show(present)['sample']['value'] == 'changed'
                    raise failure
            except ValueError as exc:
                assert exc is failure
            assert (config / present).read_bytes() == original
            assert stat.S_IMODE((config / present).stat().st_mode) == original_mode
            assert not (config / absent).exists()
            assert scoped(['uci', 'changes', present]).strip() == ''
            assert_clean_absence()
            phase('rollback_complete_committed_new_' + str(commit_absent))

        scoped(['uci', 'set', f'{present}.sample.value=external'])
        staged = scoped(['uci', 'changes', present])
        assert 'external' in staged
        try:
            with uci.transaction([present]):
                raise AssertionError('foreign staged state was accepted')
        except uci.ConflictError:
            pass
        try:
            with uci.application_guard([present], applying=True):
                raise AssertionError('foreign staged state was applied')
        except Exception as exc:
            assert getattr(exc, 'saved', None) is False
        assert scoped(['uci', 'changes', present]) == staged
        assert (config / present).read_bytes() == original
        scoped(['uci', 'revert', present])
        assert scoped(['uci', 'changes', present]).strip() == ''
        phase('existing_staged_conflict_complete')

        # Orphan delta is foreign state even when its config file is absent.
        (config / absent).touch()
        scoped(['uci', 'set', f'{absent}.sample=sample'])
        scoped(['uci', 'set', f'{absent}.sample.value=external'])
        (config / absent).unlink()
        delta_before = (savedir / absent).read_bytes()
        try:
            with uci.transaction([absent]):
                raise AssertionError('orphan staged delta accepted')
        except uci.ConflictError:
            pass
        assert not (config / absent).exists()
        assert (savedir / absent).read_bytes() == delta_before
        (config / absent).touch()
        scoped(['uci', 'revert', absent])
        (config / absent).unlink()
        assert_clean_absence()
        phase('orphan_delta_conflict_complete')

        # Confirm override commit destination, then preserve it on refusal.
        override_file = override / present
        override_file.write_text("config sample 'sample'\n\toption value 'override'\n")
        assert scoped(['uci', 'get', f'{present}.sample.value']).strip() == 'override'
        scoped(['uci', 'set', f'{present}.sample.value=override_changed'])
        scoped(['uci', 'commit', present])
        override_before = override_file.read_bytes()
        assert b'override_changed' in override_before
        assert (config / present).read_bytes() == original
        try:
            with uci.transaction([present]):
                raise AssertionError('active override accepted')
        except uci.ConflictError:
            pass
        try:
            with uci.application_guard([present], applying=True):
                raise AssertionError('active override was applied')
        except Exception as exc:
            assert getattr(exc, 'saved', None) is False
        assert override_file.read_bytes() == override_before
        assert (config / present).read_bytes() == original
        override_file.unlink()
        assert scoped(['uci', 'get', f'{present}.sample.value']).strip() == 'original'
        phase('override_destination_and_conflict_complete')
        for directory in ('/etc/config', '/var/run/uci', '/tmp/.uci'):
            assert all(not (Path(directory) / key).exists() for key in (present, absent))

        # Own-only incomplete rollback proof; no service consumes this package.
        # Refuse one CLI recovery action to verify evidence/barrier semantics.
        retained = None
        def refuse_recovery(argv, **kwargs):
            if argv[1] == 'revert':
                raise PermissionError('owned injected recovery refusal')
            return scoped(argv, **kwargs)
        uci.run = refuse_recovery
        try:
            try:
                with uci.transaction([present]):
                    uci.set_option(present, 'sample', 'value', 'failed')
                    uci.commit(present)
                    raise ValueError('owned primary rollback trigger')
            except uci.RecoveryError as exc:
                retained = exc.backup
                assert isinstance(exc.__cause__, ValueError)
                assert any(isinstance(error, PermissionError) for error in exc.recovery_errors)
            assert retained is not None
            marker = uci.recovery_marker()
            assert marker.is_relative_to(root)
            assert stat.S_IMODE(marker.stat().st_mode) == 0o600
            evidence = marker.read_bytes()
            assert json.loads(evidence) == {'configs': [present], 'backup': str(retained)}
            assert (retained / present).read_bytes() == original
            for key in (present, absent):
                try:
                    with uci.application_guard([key], applying=True):
                        raise AssertionError('inspection barrier bypassed')
                except Exception as exc:
                    assert getattr(exc, 'recovery_incomplete', False)
            assert marker.read_bytes() == evidence
            # Deliberate scoped recovery, then removal; no automatic clear.
            files.write_atomic(config / present, original.decode(), mode=original_mode)
            scoped(['uci', 'revert', present])
            marker.unlink()
            uci.run = scoped
            with uci.application_guard([present], applying=True):
                assert (config / present).read_bytes() == original
            phase('private_inspection_barrier_resolution_complete')
        finally:
            uci.run = scoped
            if retained is not None:
                assert retained.parent == Path('/tmp') and retained.name.startswith('ezui-uci-')
                shutil.rmtree(retained)

        # Actual feed cache publisher only, without catalog/provider workers.
        cache = {'categories': {feeds.CATEGORY_ORDER[0]: {
            'owned': {'description': 'Unicode café שלום', 'state': 'ok'}
        }}, 'category_tags_key': {}}
        assert feeds._cache_path().is_relative_to(root)
        with feeds._lock:
            feeds._save(cache)
        cache_path = feeds._cache_path()
        before = cache_path.read_bytes()
        entry = json.loads(before)['categories'][feeds.CATEGORY_ORDER[0]]['owned']
        assert entry['description'] == 'Unicode café שלום'
        assert stat.S_IMODE(cache_path.stat().st_mode) == 0o600
        files.os.replace = fail_publish
        try:
            try:
                with feeds._lock:
                    feeds._save({'categories': {}, 'category_tags_key': {}})
            except OSError:
                pass
            else:
                raise AssertionError('cache publication failure hidden')
        finally:
            files.os.replace = replace
        assert cache_path.read_bytes() == before
        assert stat.S_IMODE(cache_path.stat().st_mode) == 0o600
        assert not list(cache_path.parent.glob('.' + cache_path.name + '.*'))
        phase('isolated_cache_complete')
        print(json.dumps({'uci_flags': ['-c', '-C', '-t'], 'owned_config': str(config),
            'owned_override': str(override), 'owned_delta': str(savedir),
            'override_destination_verified_and_preserved': True,
            'private_posix_bytes_modes_publish_failure': True,
            'actual_uci_partial_and_complete_commit_rollback': True,
            'original_absence_and_staged_delta_preserved': True,
            'isolated_feed_cache_unicode_0600_and_failure_preservation': True}))
    finally:
        files.os.replace = replace
        uci.run = real_uci_run
        if previous_root is None:
            os.environ.pop('EZUI_ROOT', None)
        else:
            os.environ['EZUI_ROOT'] = previous_root
phase('cleanup_complete')
""")
        assert '"actual_uci_partial_and_complete_commit_rollback": true' in result
        print(result)
    finally:
        lab_router.finish_lab_run()


def test_adblock_pending_marker_recovers_after_worker_loss():
    lab_router.start_lab_run()
    try:
        result = _python("""
import json, os, shutil, tempfile
from ezui import paths
from ezui.core import adblock, service_restart
from ezui.core.files import write_atomic
root = tempfile.mkdtemp(prefix='ezui-adblock-loss-')
os.environ['EZUI_ROOT'] = root
try:
    marker = paths.p('/tmp/ezui-adblock.restart')
    write_atomic(marker, '1')
    write_atomic(paths.p('/tmp/ezui-maintenance.json'), json.dumps({
        'version': 1, 'kind': 'adblock',
        'id': 'a' * 32, 'boot': 'old-boot',
        'state': 'pending', 'deadline': 0, 'error': ''
    }))
    service_restart.settle()
    recovered = adblock.settle()
    print(json.dumps({
        'recovered': recovered,
        'marker': marker.exists(),
        'maintenance': paths.p('/tmp/ezui-maintenance.json').exists(),
        'state': adblock.application_status()['state'],
    }))
finally:
    shutil.rmtree(root)
""")
        assert json.loads(result) == {
            "recovered": False,
            "marker": False,
            "maintenance": False,
            "state": "failed",
        }
    finally:
        lab_router.finish_lab_run()


def test_owned_firewall_reload_failure_restores_previous_runtime():
    lab_router.start_lab_run()
    section = "ezui_btest_h8_" + uuid.uuid4().hex[:8]
    title = "e2e recovery " + uuid.uuid4().hex[:8]
    try:
        _python(
            "from ezui.core.network.logic import create_bridge_network; "
            "create_bridge_network('btestnet', ports=[], ipaddr='10.96.0.1', "
            "prefix=24, dhcp_enabled=False)"
        )
        assert section not in lab_router.uci_sections("firewall")
        result = json.loads(
            _python(f"""
import json
from ezui.core.application import ApplicationError
from ezui.core.firewall import rules, transaction
from ezui.core.firewall.types import EzuiType
from ezui.core.run import CommandError
body = {{
    'name': {title!r},
    'src': 'btestnet',
    'dest': 'wan',
    'proto': 'tcp',
    'dest_port': '65534',
    'target': 'REJECT',
}}
section = {section!r}
real = transaction.run
state = {{'fault': True}}
def faulty(argv, **kwargs):
    if argv == ['/etc/init.d/firewall', 'reload'] and state['fault']:
        state['fault'] = False
        real(argv, **kwargs)
        raise CommandError(argv[0], 1, 'owned reload fault')
    return real(argv, **kwargs)
transaction.run = faulty
try:
    try:
        with transaction.firewall_transaction():
            rules.write(section, ezui_type=EzuiType.RULE, **body)
    except ApplicationError as exc:
        print(json.dumps({{'saved': exc.saved, 'recovery_incomplete': exc.recovery_incomplete}}))
    else:
        raise AssertionError('reload failure hidden')
finally:
    transaction.run = real
""")
        )
        assert result == {"saved": False, "recovery_incomplete": False}
        assert section not in lab_router.uci_sections("firewall")
        after = json.loads(lab_router.ssh_run("nft -j list table inet fw4").stdout)["nftables"]
        assert not any(row.get("rule", {}).get("comment") == "!fw4: " + title for row in after)
    finally:
        lab_router.finish_lab_run()


def test_owned_saved_firewall_application_failure_and_http_retry_converge():
    lab_router.start_lab_run()
    section = "ezui_btest_h7_" + uuid.uuid4().hex[:8]
    title = "e2e application " + uuid.uuid4().hex[:8]
    try:
        _python(
            "from ezui.core.network.logic import create_bridge_network; "
            "create_bridge_network('btestnet', ports=[], ipaddr='10.96.0.1', "
            "prefix=24, dhcp_enabled=False)"
        )
        expected = {
            ".type": "rule",
            "name": title,
            "src": "btestnet",
            "dest": "wan",
            "proto": "tcp",
            "dest_port": "65534",
            "target": "REJECT",
            "ezui_type": "rule",
        }
        assert section not in lab_router.uci_sections("firewall")
        failed = json.loads(
            _python(f"""
import json
from ezui.core import application, pending, uci
from ezui.core.run import CommandError, run
body = {expected!r}
section = {section!r}
real = application.run
def refuse(argv, **kwargs):
    if argv == ['/etc/init.d/firewall', 'reload']:
        raise CommandError(argv[0], 1, 'owned application fault')
    return real(argv, **kwargs)
def mutate():
    uci.write('firewall', section, 'rule')
    for key,value in body.items():
        if key != '.type':
            uci.set_option('firewall', section, key, value)
    uci.commit('firewall')
    run(['fw4', 'check'])
application.run = refuse
try:
    try:
        pending.commit_now(['firewall'], mutate)
    except application.ApplicationError as exc:
        print(json.dumps({{'saved':exc.saved, 'code':exc.__cause__.returncode}}))
    else:
        raise AssertionError('owned application failure hidden')
finally:
    application.run = real
""")
        )
        assert failed == {"saved": True, "code": 1}
        assert lab_router.uci_sections("firewall")[section] == expected
        before = json.loads(lab_router.ssh_run("nft -j list table inet fw4").stdout)["nftables"]
        assert not any(row.get("rule", {}).get("comment") == "!fw4: " + title for row in before)
        status, location, _body = Client(os.environ["EZUI_BASE_URL"]).open(
            "/firewall/apply", {"csrf": "dev"}, follow=False
        )
        assert status == 303 and location == "/firewall"
        after = json.loads(lab_router.ssh_run("nft -j list table inet fw4").stdout)["nftables"]
        rules = [
            row["rule"] for row in after if row.get("rule", {}).get("comment") == "!fw4: " + title
        ]
        assert len(rules) == 1 and rules[0]["chain"] == "forward_btestnet"
        assert {"jump": {"target": "reject_to_wan"}} in rules[0]["expr"]
        assert lab_router.uci_sections("firewall")[section] == expected
    finally:
        lab_router.finish_lab_run()
