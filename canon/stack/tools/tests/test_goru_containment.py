"""Native limits and the real contained code-mode worker."""
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import frostline_run as run

TOOLS = Path(run.__file__).parent


def ok_cli(argv, _run_id):
    return {'ok': True, 'nodes': [], 'truncated': False}


def _worker():
    given = os.environ.get('FROSTLINE_TEST_GORU') or ''
    binary = Path(given) if os.sep in given else TOOLS / 'frostline-goru'
    return binary if binary.is_file() and Path(str(binary) + '.sha256').exists() else None


@unittest.skipUnless(os.getenv('FROSTLINE_TEST_GORU') and _worker(), 'requires a built frostline-goru worker')
class ContainedWorker(unittest.TestCase):
    def setUp(self):
        self.state = self.enterContext(tempfile.TemporaryDirectory(prefix='fl-gw-'))
        self.enterContext(patch.dict(os.environ, {'XDG_STATE_HOME': self.state}))

    def js(self, script, timeout=10, cli=ok_cli, **options):
        return run.run_script(script, cli, device='fake', journal=False, timeout=timeout,
                              goru_bin=str(_worker()), **options)

    def test_a_bridge_failure_fails_the_run(self):
        def cli(argv, _run_id):
            return {'ok': True, 'blob': 'x' * (run.MAX_REPLY_BYTES + 10)}

        out = self.js('try { call("look", {}) } catch (e) {} try { call("look", {}) } catch (e) {} console.log("done")', cli=cli)
        self.assertFalse(out['ok'], out)

    def test_a_refused_call_fails_the_run_with_no_broker_call(self):
        out = self.js('try { call("svc_up", {}) } catch (e) {} console.log("continued")')
        self.assertEqual((out['ok'], out['error'], out['calls']), (False, 'bridge-error', 0), out)

    def test_typescript_is_stripped_inside_the_worker(self):
        out = self.js('const n: number = 6 * 7;\nconsole.log(n)', lang='ts')
        self.assertEqual((out['ok'], out['stdout'].strip()), (True, '42'), out)
        out = self.js('const n: = 1', lang='ts')
        self.assertEqual(out['error'], 'script-error', out)

    def test_guest_has_no_file_env_exec_or_network(self):
        out = self.js('console.log(JSON.stringify([typeof std.open, typeof std.getenv, typeof os, typeof fetch,'
                      ' typeof require, typeof process, typeof eval]))')
        self.assertTrue(out['ok'], out)
        self.assertEqual(json.loads(out['stdout']), ['undefined'] * 7)
        out = self.js('import("qjs:os").then(m => console.log(typeof m.exec))')
        self.assertFalse(out['ok'])
        self.assertIn('import is not available', out['message'])

    def test_worker_cpu_and_wall_limits_are_reported(self):
        cpu = self.js('while (true) {}', cpu_s=1)
        self.assertEqual(cpu['error'], 'cpu-limit', cpu)
        wall = self.js('while (true) {}', timeout=1.5)
        self.assertEqual(wall['error'], 'timeout', wall)
        self.assertTrue(self.js('console.log(42)')['ok'])


class KernelCanary(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cc = shutil.which('cc')
        if not cc or not os.access(run.BWRAP, os.X_OK) or not run.scope_probe()['ok']:
            raise unittest.SkipTest('needs bubblewrap, cgroups and a native compiler')
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory(prefix='fl-goru-canary-')))
        fixture = Path(__file__).with_name('fixtures') / 'goru_namespace.c'
        cls.native = root / 'probe'
        subprocess.run([cc, '-static', '-O2', str(fixture), '-o', str(cls.native)], check=True)
        cls.host_fixture = root / 'host-only'
        cls.host_fixture.write_text('canary fixture')

    def launch(self, wall, cpu: int, *args: str):
        with self.native.open('rb') as f:
            argv = run.worker_argv('test-' + os.urandom(4).hex(), f.fileno(), wall, cpu, 500)
            inner = argv.index('/goru', argv.index('--chdir'))
            return subprocess.run([*argv[:inner + 1], *args], pass_fds=(f.fileno(),), capture_output=True,
                                  text=True, timeout=wall / 1000 + 5)

    def test_host_stat_refused_and_namespaces_are_private(self):
        result = self.launch(3000, 2, 'inspect', str(self.host_fixture))
        self.assertEqual(result.returncode, 0, result.stderr)
        actual = dict(row.split(' ', 1) for row in result.stdout.splitlines())
        for ns in ('mnt', 'pid', 'net', 'ipc', 'uts', 'user'):
            self.assertNotEqual(actual[ns], os.readlink('/proc/self/ns/' + ns))

    def test_kernel_cpu_limit_without_a_watchdog(self):
        started = time.monotonic()
        result = self.launch(7000, 1, 'spin')
        self.assertIn(result.returncode, (-9, 137), result.stderr)
        self.assertLess(time.monotonic() - started, 6)

    def test_systemd_wall_limit_without_a_cooperative_worker(self):
        started = time.monotonic()
        result = self.launch(500, 6, 'block')
        self.assertIn(result.returncode, (-9, 137), result.stderr)
        self.assertLess(time.monotonic() - started, 4)


class FailClosed(unittest.TestCase):
    def test_mismatched_worker_digest_and_unavailable_namespaces_refuse(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='fl-goru-refused-')))
        self.enterContext(patch.dict(os.environ, {'XDG_STATE_HOME': str(root)}))
        worker = root / 'worker'
        worker.write_bytes(b'not executable code')
        worker.chmod(0o755)
        worker.with_suffix('.sha256').write_text('0' * 64)
        common = dict(device='fake', journal=False, goru_bin=str(worker))
        with patch.object(run, 'BWRAP', str(root / 'missing')):
            refused = run.run_script('console.log(1)', ok_cli, **common)
        self.assertEqual(refused['error'], 'sandbox-unavailable')
        with patch.object(run, 'scope_probe', return_value={'ok': True}):
            refused = run.run_script('console.log(1)', ok_cli, **common)
        self.assertEqual(refused['error'], 'sandbox-unavailable')
        self.assertIn('digest', refused['message'])

    def test_recognized_policy_and_security_guide(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='fl-goru-policy-')))
        policy = state / 'policy'
        security = (TOOLS.parents[2] / 'SECURITY.md').read_text()
        self.assertIn('frostline run', security)
        self.assertIn('`on goru`', security)
        self.assertNotIn('sandbox install', security)
        policy.touch(mode=0o600)
        lstat = Path.lstat

        def protected(path: Path):
            info = lstat(path)
            return SimpleNamespace(st_mode=info.st_mode, st_uid=0)

        with patch.object(Path, 'lstat', protected):
            for value, allowed in (('on', False), ('on goru', True), ('off', False)):
                policy.write_text(value)
                self.assertEqual(run.policy_status(True, policy)[0], allowed)
        from test_flow_maestro import F
        args = F.parser().parse_args(['run', '-c', 'console.log(1)', '--lang', 'js'])
        self.assertEqual((args.cmd, args.lang), ('run', 'js'))
