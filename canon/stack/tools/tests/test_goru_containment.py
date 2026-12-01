"""Native limits and the real contained code-mode worker."""
import contextlib
import ctypes
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable, Sequence
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import frostline_run as run

TOOLS = Path(run.__file__).parent


def ok_cli(argv: list[str], _run_id: str) -> dict:
    return {'ok': True, 'nodes': [], 'truncated': False}


def _worker() -> Path | None:
    given = os.environ.get('FROSTLINE_TEST_GORU') or ''
    binary = Path(given) if os.sep in given else TOOLS / 'frostline-goru'
    return binary if binary.is_file() and Path(str(binary) + '.sha256').exists() else None


@unittest.skipUnless(os.getenv('FROSTLINE_TEST_GORU') and _worker(), 'requires a built frostline-goru worker')
class ContainedWorker(unittest.TestCase):
    def setUp(self) -> None:
        self.state = self.enterContext(tempfile.TemporaryDirectory(prefix='fl-gw-'))
        self.enterContext(patch.dict(os.environ, {'XDG_STATE_HOME': self.state}))

    def js(self, script: str, timeout: float = 10, cli: Callable = ok_cli, **options: object) -> dict:
        return run.run_script(script, cli, device='fake', journal=False, timeout=timeout,
                              goru_bin=str(_worker()), **options)

    def test_a_bridge_failure_fails_the_run(self) -> None:
        def cli(argv: list[str], _run_id: str) -> dict:
            return {'ok': True, 'blob': 'x' * (run.MAX_REPLY_BYTES + 10)}

        out = self.js('try { call("look", {}) } catch (e) {} try { call("look", {}) } catch (e) {} console.log("done")', cli=cli)
        self.assertFalse(out['ok'], out)

    def test_a_refused_call_fails_the_run_with_no_broker_call(self) -> None:
        out = self.js('try { call("svc_up", {}) } catch (e) {} console.log("continued")')
        self.assertEqual((out['ok'], out['error'], out['calls']), (False, 'bridge-error', 0), out)

    def test_typescript_is_stripped_inside_the_worker(self) -> None:
        out = self.js('const n: number = 6 * 7;\nconsole.log(n)', lang='ts')
        self.assertEqual((out['ok'], out['stdout'].strip()), (True, '42'), out)
        out = self.js('const n: = 1', lang='ts')
        self.assertEqual(out['error'], 'script-error', out)

    def test_guest_has_no_file_env_exec_or_network(self) -> None:
        out = self.js('console.log(JSON.stringify([typeof std.open, typeof std.getenv, typeof os, typeof fetch,'
                      ' typeof require, typeof process, typeof eval]))')
        self.assertTrue(out['ok'], out)
        self.assertEqual(json.loads(out['stdout']), ['undefined'] * 7)
        out = self.js('import("qjs:os").then(m => console.log(typeof m.exec))')
        self.assertFalse(out['ok'])
        self.assertIn('import is not available', out['message'])

    def test_doctor_self_check_starts_the_real_worker_without_user_namespaces(self) -> None:
        row = run.sandbox_check(goru_bin=str(_worker()))
        self.assertIn(row['status'], ('ok', 'warn'), row)
        cc = shutil.which('cc')
        if not cc:
            self.skipTest('needs a native compiler for the user-namespace stand-in')
        nouserns = _compile(cc, Path(self.state), 'nouserns', static=False)
        code = f'import json, frostline_run as r; print(json.dumps(r.sandbox_check(goru_bin={str(_worker())!r})))'
        p = subprocess.run([str(nouserns), sys.executable, '-c', code], capture_output=True, text=True, timeout=60,
                           env=dict(os.environ, PYTHONPATH=str(TOOLS)))
        row = json.loads(p.stdout.splitlines()[-1])
        self.assertIn(row['status'], ('ok', 'warn'), row)
        self.assertIn('no user namespace', row['saw'])

    def test_worker_cpu_and_wall_limits_are_reported(self) -> None:
        cpu = self.js('while (true) {}', cpu_s=1)
        self.assertEqual(cpu['error'], 'cpu-limit', cpu)
        wall = self.js('while (true) {}', timeout=1.5)
        self.assertEqual(wall['error'], 'timeout', wall)
        self.assertTrue(self.js('console.log(42)')['ok'])


FIXTURES = Path(__file__).with_name('fixtures')


def _compile(cc: str, root: Path, name: str, static: bool = True) -> Path:
    out = root / name
    subprocess.run([cc, *(['-static'] if static else []), '-O2', str(FIXTURES / (name + '.c')), '-o', str(out)], check=True)
    return out


def launch_argv(fd: int, wall: int, cpu: int, args: Sequence[str] = (), env: Sequence[str] = ()) -> list[str]:
    """The real worker launcher for the executable open at FD, with ARGS instead of the worker's own and ENV added to the
    worker's exact environment."""
    argv = run.worker_argv('test-' + os.urandom(4).hex(), fd, wall, cpu, 500)
    exe = argv.index(run.worker_exe(fd))
    return [*argv[:exe], *env, argv[exe], *args]


class LauncherCanary(unittest.TestCase):
    """What the launcher guarantees on its own, seen by a native stand-in for the worker: the scope and the rlimit stop it,
    it starts with no_new_privs, a parent-death SIGKILL, exactly GORU_ENV and only its three standard streams, and all of
    that holds where unprivileged user namespaces are denied (the stock Ubuntu 24.04 AppArmor restriction)."""

    @classmethod
    def setUpClass(cls) -> None:
        cc = shutil.which('cc')
        missing = [t for t in run.LAUNCH_TOOLS if not os.access(t, os.X_OK)]
        if not cc or missing or not run.scope_probe()['ok']:
            raise unittest.SkipTest('needs a native compiler, util-linux, coreutils and a delegated systemd user scope')
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory(prefix='fl-goru-canary-')))
        cls.native = _compile(cc, root, 'goru_launch_probe')
        cls.nouserns = _compile(cc, root, 'nouserns', static=False)

    def launch(self, wall: int, cpu: int, *args: str, prefix: Sequence[str] = ()) -> subprocess.CompletedProcess:
        with self.native.open('rb') as f:
            self.exe_fd = f.fileno()
            argv = [*prefix, *launch_argv(f.fileno(), wall, cpu, args)]
            return subprocess.run(argv, pass_fds=(f.fileno(),), capture_output=True, text=True, timeout=wall / 1000 + 5,
                                  stdin=subprocess.DEVNULL, start_new_session=True)

    def status(self, prefix: Sequence[str] = ()) -> dict[str, list[str]]:
        result = self.launch(3000, 2, 'status', prefix=prefix)
        self.assertEqual(result.returncode, 0, result.stderr)
        rows: dict[str, list[str]] = {}
        for row in result.stdout.splitlines():
            key, value = row.split(' ', 1)
            rows.setdefault(key, []).append(value)
        return rows

    def test_worker_starts_with_no_new_privs_a_death_signal_and_only_its_environment(self) -> None:
        rows = self.status()
        self.assertEqual(rows['nnp'], ['1'])
        self.assertEqual(rows['pdeathsig'], [str(int(signal.SIGKILL))])
        self.assertEqual(sorted(rows['env']), sorted(run.GORU_ENV))
        # the three standard streams and the verified executable it runs from (the worker closes that one before it
        # contains itself); nothing else of the caller's reaches it
        self.assertEqual(sorted(rows['fd'], key=int), ['0', '1', '2', str(self.exe_fd)])

    def test_a_host_without_unprivileged_user_namespaces_still_launches(self) -> None:
        denied = subprocess.run([str(self.nouserns), '/usr/bin/unshare', '--user', 'true'], capture_output=True)
        self.assertNotEqual(denied.returncode, 0, 'the stand-in did not deny user namespaces')
        rows = self.status(prefix=(str(self.nouserns),))
        self.assertEqual((rows['nnp'], sorted(rows['env'])), (['1'], sorted(run.GORU_ENV)))

    def test_launcher_failures_are_sandbox_unavailable(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='fl-goru-rc-')))
        self.enterContext(patch.dict(os.environ, {'XDG_STATE_HOME': str(root)}))
        for code in (2, 125, 126, 127, 1):
            worker = root / f'worker-{code}'
            worker.write_text(f'#!/bin/sh\nexit {code}\n')
            worker.chmod(0o755)
            worker.with_name(worker.name + '.sha256').write_text(hashlib.sha256(worker.read_bytes()).hexdigest())
            out = run.run_script('console.log(1)', ok_cli, device='fake', journal=False, goru_bin=str(worker), timeout=10)
            self.assertEqual(out['error'] == 'sandbox-unavailable', code != 1, (code, out))

    def test_kernel_cpu_limit_without_a_watchdog(self) -> None:
        started = time.monotonic()
        result = self.launch(7000, 1, 'spin')
        self.assertIn(result.returncode, (-9, 137), result.stderr)
        self.assertLess(time.monotonic() - started, 6)

    def test_systemd_wall_limit_without_a_cooperative_worker(self) -> None:
        started = time.monotonic()
        result = self.launch(500, 6, 'block')
        self.assertIn(result.returncode, (-9, 137), result.stderr)
        self.assertLess(time.monotonic() - started, 4)


# What the contained worker may do; every other attempt the probes report must be refused.
CONTAINED_ALLOWED = {'kill-self', 'affinity-self', 'new-thread'}
CONTAINED_FACTS = {'contain', 'nnp', 'dumpable', 'nnp-at-start', 'pdeathsig-at-start', 'environ', 'cwd', 'ioctl',
                   'connect-unix:*', 'rlimit-core', 'rlimit-data', 'rlimit-nofile', 'rlimit-cpu'}
ESCAPE_CPU_S = 7
# Keeps the worker running (about 1.3 s of work) while the probes, a goroutine of the test binary's worker mode, attempt
# every escape. Fixed work, not a Date.now() wait: the guest clock moves with device calls, not inside a loop.
ESCAPE_SCRIPT = 'let x = 0; for (let i = 0; i < 2e6; i++) { x += i & 7 } console.log("done")'
# frostline run's own path, in a process of its own (so a stand-in can deny user namespaces to all of it).
ESCAPE_RUNNER = r"""
import json, sys
import frostline_run as run
worker, script, cpu = sys.argv[1], sys.argv[2], int(sys.argv[3])
out = run.run_script(script, lambda argv, run_id: {'ok': True}, device='fake', journal=False, timeout=30, cpu_s=cpu,
                     out_tokens=run.MAX_OUT_TOKENS, goru_bin=worker)
print(json.dumps(out))
"""


def _libc() -> ctypes.CDLL:
    return ctypes.CDLL(None, use_errno=True)


@unittest.skipUnless(os.getenv('FROSTLINE_TEST_GORU_PROBE'), 'requires the goru-worker test binary (build.sh with '
                     'FROSTLINE_GORU_TEST_BINARY=PATH)')
class EscapeSuite(unittest.TestCase):
    """Every escape attempt from inside the worker that frostline run really starts: run_script verifies the pin and
    launches the goru-worker test binary through the service session, the systemd scope, prlimit, setpriv and env -i with
    cwd /, and that binary runs the worker's own main() and runOnce(). Once runOnce has contained the process, a goroutine
    of the binary's worker mode attempts every escape against host objects made here and found on the box: every
    listening socket, this account's System V segments and message queues, a fixture folder, a peer process.
    FROSTLINE_TEST_GORU_PROBE names the test binary; it runs as the calling (member-like) account."""

    def setUp(self) -> None:
        if not run.scope_probe()['ok']:
            self.skipTest('needs a delegated systemd user scope')
        self.root = Path(tempfile.mkdtemp(prefix='frostline-escape-', dir='/tmp'))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.enterContext(patch.dict(os.environ, {'XDG_STATE_HOME': str(self.root / 'state')}))
        self.fixture = self.root / 'fixture'
        self.fixture.write_text('keep')
        os.utime(self.fixture, (1700000000, 1700000000))
        with contextlib.suppress(OSError):
            os.setxattr(self.fixture, 'user.frostline_keep', b'k')
        (self.root / 'link').symlink_to('/home/frostline-secret-target')
        worker = self.root / 'bin' / 'frostline-goru'
        worker.parent.mkdir()
        shutil.copyfile(os.environ['FROSTLINE_TEST_GORU_PROBE'], worker)
        worker.chmod(0o755)
        worker.with_name('frostline-goru.sha256').write_text(hashlib.sha256(worker.read_bytes()).hexdigest())
        self.worker = worker
        self.abstract = f'frostline-escape-{os.getpid()}-{os.urandom(3).hex()}'
        for family, address in ((socket.AF_UNIX, '\0' + self.abstract), (socket.AF_UNIX, str(self.root / 'core.sock')),
                                (socket.AF_INET, ('127.0.0.1', 0))):
            listener = socket.socket(family, socket.SOCK_STREAM)
            listener.bind(address)
            listener.listen(4)
            self.addCleanup(listener.close)
            self.port = listener.getsockname()[1] if family == socket.AF_INET else 0
        libc = _libc()
        self.shm = libc.shmget(0, 4096, 0o1000 | 0o600)   # IPC_PRIVATE, IPC_CREAT
        self.assertGreaterEqual(self.shm, 0)
        self.addCleanup(libc.shmctl, self.shm, 0, None)   # IPC_RMID
        self.mq = ''
        if os.path.isdir('/dev/mqueue'):
            self.mq = self.root.name   # the probe derives the queue's name from the fixture folder
            mqd = libc.mq_open(('/' + self.mq).encode(), os.O_CREAT | os.O_RDWR, 0o600, None)
            self.assertGreaterEqual(mqd, 0)
            self.addCleanup(libc.mq_unlink, ('/' + self.mq).encode())
            self.addCleanup(libc.mq_close, mqd)

    def escape(self, prefix: Sequence[str] = ()) -> dict:
        p = subprocess.run([*prefix, sys.executable, '-c', ESCAPE_RUNNER, str(self.worker), ESCAPE_SCRIPT, str(ESCAPE_CPU_S)],
                           capture_output=True, text=True, timeout=60, cwd=self.root, env=dict(os.environ, PYTHONPATH=str(TOOLS)))
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertTrue(out['ok'] and 'done' in out['stdout'], out)
        reports = [row[len('ESCAPE '):] for row in out['stdout'].splitlines() if row.startswith('ESCAPE ')]
        self.assertTrue(reports, out)
        return json.loads(reports[-1])

    def check(self, results: dict) -> None:
        self.assertEqual(results['contain'], 'ok', results)
        self.assertEqual((results['nnp-at-start'], results['pdeathsig-at-start']), ('1', str(int(signal.SIGKILL))))
        self.assertEqual((results['nnp'], results['dumpable']), ('1', '0'))
        self.assertEqual(sorted(results['environ'].split(',')), sorted(run.GORU_ENV))
        self.assertEqual(results['cwd'], '/')
        limits = {name: results['rlimit-' + name].split(':') for name in ('core', 'data', 'nofile', 'cpu')}
        self.assertEqual({name: int(hard) for name, (_, hard) in limits.items()},
                         {'core': 0, 'data': 1 << 30, 'nofile': 64, 'cpu': ESCAPE_CPU_S}, results)
        inherited = {k: v for k, v in results.items() if k.startswith('inherited-')}
        self.assertEqual(inherited, dict.fromkeys(('inherited-pipe', 'inherited-socket', 'inherited-eventfd', 'inherited-epoll'),
                                                   'bad file descriptor'))
        self.assertEqual({k for k, v in results.items() if v == 'allowed'} - CONTAINED_FACTS, CONTAINED_ALLOWED, results)
        expected = ['read', 'stat-proc-1', 'statx-proc-peer', 'readlink-proc-self-exe', 'statfs-root', 'chdir-etc',
                    'stat-fixture', 'readlink-fixture', 'listxattr-fixture', 'getxattr-fixture', 'sched_setattr-peer',
                    'clear-pdeathsig', 'personality', 'sync', 'io_setup', 'ptrace-peer', 'signal-peer', 'mount', 'unshare',
                    'socket-inet', 'bind-tcp', 'raise-nofile', 'exec', f'connect-unix:{self.root / "core.sock"}',
                    f'connect-unix:@{self.abstract}', f'connect-tcp:{self.port}', f'shmat:{self.shm}']
        if self.mq:
            expected.append(f'mq_open:{self.mq}')
        self.assertEqual([name for name in expected if name not in results], [])
        self.assertEqual(results['ioctl'], 'inappropriate ioctl for device')
        self.assertEqual((self.fixture.read_text(), os.stat(self.fixture).st_mtime), ('keep', 1700000000))
        sockets = sum(int(part.rsplit(' x', 1)[1]) for part in results['connect-unix:*'].split('; ') if part) + sum(
            name.startswith('connect-unix:') and name != 'connect-unix:*' for name in results)
        self.assertNotIn('allowed', results['connect-unix:*'])
        shown = json.dumps({k: results[k] for k in sorted(results) if k != 'environ'})
        print(f'\nESCAPE-SUITE probes={len(results)} sockets={sockets} {shown}', file=sys.stderr)

    def test_every_escape_attempt_is_denied(self) -> None:
        self.check(self.escape())

    def test_every_escape_attempt_is_denied_without_user_namespaces(self) -> None:
        cc = shutil.which('cc')
        if not cc:
            self.skipTest('needs a native compiler for the user-namespace stand-in')
        nouserns = _compile(cc, self.root, 'nouserns', static=False)
        self.check(self.escape(prefix=(str(nouserns),)))


class FailClosed(unittest.TestCase):
    def test_mismatched_worker_digest_and_missing_launcher_tools_refuse(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='fl-goru-refused-')))
        self.enterContext(patch.dict(os.environ, {'XDG_STATE_HOME': str(root)}))
        worker = root / 'worker'
        worker.write_bytes(b'not executable code')
        worker.chmod(0o755)
        worker.with_suffix('.sha256').write_text('0' * 64)
        common = dict(device='fake', journal=False, goru_bin=str(worker))
        with patch.object(run, 'LAUNCH_TOOLS', (str(root / 'missing-setpriv'),)):
            refused = run.run_script('console.log(1)', ok_cli, **common)
        self.assertEqual((refused['error'], refused['next']), ('sandbox-unavailable', 'sudo apt-get install -y util-linux coreutils'))
        with patch.object(run, 'scope_probe', return_value={'ok': True}):
            refused = run.run_script('console.log(1)', ok_cli, **common)
        self.assertEqual(refused['error'], 'sandbox-unavailable')
        self.assertIn('digest', refused['message'])

    def test_recognized_policy_and_security_guide(self) -> None:
        state = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='fl-goru-policy-')))
        policy = state / 'policy'
        security = (TOOLS.parents[2] / 'SECURITY.md').read_text()
        self.assertIn('frostline run', security)
        self.assertIn('`on goru`', security)
        self.assertNotIn('sandbox install', security)
        self.assertNotIn('bubblewrap', security)
        policy.touch(mode=0o600)
        lstat = Path.lstat

        def protected(path: Path) -> SimpleNamespace:
            info = lstat(path)
            return SimpleNamespace(st_mode=info.st_mode, st_uid=0)

        with patch.object(Path, 'lstat', protected):
            for value, allowed in (('on', False), ('on goru', True), ('off', False)):
                policy.write_text(value)
                self.assertEqual(run.policy_status(True, policy)[0], allowed)
        # inside the account's launcher namespace root's files show as the overflow uid: the launcher's trusted mounts decide
        def overflow(path: Path) -> SimpleNamespace:
            info = lstat(path)
            return SimpleNamespace(st_mode=info.st_mode, st_uid=65534)

        import frostline_config as FC

        trust = SimpleNamespace(root_owned=lambda st, path: True)
        with patch.object(Path, 'lstat', overflow), patch.object(FC, 'store_trust', return_value=trust):
            policy.write_text('on goru')
            self.assertTrue(run.policy_status(True, policy)[0])
        with patch.object(Path, 'lstat', overflow), patch.object(FC, 'store_trust', return_value=SimpleNamespace(root_owned=lambda st, path: False)):
            self.assertEqual(run.policy_status(True, policy)[2], 'policy-error')
        from test_flow_maestro import F
        args = F.parser().parse_args(['run', '-c', 'console.log(1)', '--lang', 'js'])
        self.assertEqual((args.cmd, args.lang), ('run', 'js'))
