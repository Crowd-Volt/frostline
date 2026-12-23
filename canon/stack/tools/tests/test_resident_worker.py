"""go-device-worker: the resident Go worker and its handoff (frostline_resident.py, resident-worker/).

The integration cases build the worker for this host with the local Go toolchain (skipped without `go`) and park a stand-in
supervisor named frostline.py into it: same PID, the device lock still held, steps for the app exit, the boot milestones
and the periodic save, the frame-log follower, and the exec back for the stop path and for a run.sh exit.
"""
from _scratch import scratch_dir
import ast
import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import random
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import textwrap
import time
import types
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
STACK = TOOLS.parent
WORKER_SRC = TOOLS / 'resident-worker'
sys.path.insert(0, str(TOOLS))
sys.dont_write_bytecode = True
os.environ.setdefault('FROSTLINE_HOME', str(STACK))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-resident-'))

import frostline_resident as FR   # noqa: E402
import session_store_fake as SSF  # noqa: E402

_BIN = {}


def worker_binary():
    """The worker built for this host (cached per test process), with its pin beside it; None without Go."""
    if 'path' in _BIN:
        return _BIN['path']
    _BIN['path'] = None
    if shutil.which('go') is None:
        return None
    d = Path(scratch_dir(prefix='fl-resident-bin-'))
    out = d / FR.NAME
    env = dict(os.environ, GOTOOLCHAIN='local', CGO_ENABLED='0', GOFLAGS='-mod=mod', GOPROXY='off', GOCACHE=str(d / 'cache'))
    p = subprocess.run(['go', 'build', '-trimpath', '-buildvcs=false', '-o', str(out), '.'], cwd=WORKER_SRC, env=env,
                       capture_output=True, text=True, timeout=300)
    if p.returncode:
        raise AssertionError('go build failed: ' + p.stderr[-2000:])
    shutil.rmtree(d / 'cache', ignore_errors=True)
    Path(str(out) + '.sha256').write_text(hashlib.sha256(out.read_bytes()).hexdigest() + '\n')
    _BIN['path'] = out
    return out


COMM = 'frostline-resid'   # the name the worker gives itself (resident-worker/main.go lean())


def comm(pid):
    """The process name. The worker is non-dumpable (#1449), so its /proc/PID/exe cannot be read even by its own user."""
    try:
        return Path('/proc/%s/comm' % pid).read_text().strip()
    except OSError:
        return ''


def state(pid: int) -> str | None:
    """the process's state letter; None: it is gone"""
    try:
        return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0]
    except OSError:
        return None


def saves_running(ppid: int) -> bool:
    """a periodic save PPID started (FAKE_SUPERVISOR's psave argv, which names saves.log) has not exited yet; a zombie has"""
    for p in Path('/proc').iterdir():
        try:
            fields = (p / 'stat').read_text().rpartition(') ')[2].split()
            if p.name.isdigit() and int(fields[1]) == ppid and fields[0] not in 'ZX' and b'saves.log' in (p / 'cmdline').read_bytes():
                return True
        except (OSError, ValueError):
            pass
    return False


def wait_for(pred, timeout=15.0, step=0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = pred()
        if v:
            return v
        time.sleep(step)
    return pred()


class SealedRecord(unittest.TestCase):
    def test_round_trip(self):
        fd, digest = FR.seal({'kind': 'supervise-resume', 'v': 1, 'event': 'stop'})
        self.assertTrue(os.get_inheritable(fd))
        self.assertEqual(FR.read_sealed(fd, digest, 'supervise-resume')['event'], 'stop')
        with self.assertRaises(OSError):
            os.fstat(fd)   # read_sealed closes it

    def test_refusals(self):
        fd, digest = FR.seal({'kind': 'supervise-resume', 'v': 1})
        with self.assertRaisesRegex(OSError, 'digest'):
            FR.read_sealed(fd, '0' * 64, 'supervise-resume')
        fd, digest = FR.seal({'kind': 'supervise-resume', 'v': 1})
        with self.assertRaisesRegex(OSError, 'kind'):
            FR.read_sealed(fd, digest, 'dnssd-hold-resume')
        raw = b'{"kind":"supervise-resume","v":1}'
        fd = os.memfd_create(FR.MEMFD_NAME, os.MFD_ALLOW_SEALING)
        os.write(fd, raw)
        with self.assertRaisesRegex(OSError, 'not sealed'):
            FR.read_sealed(fd, hashlib.sha256(raw).hexdigest(), 'supervise-resume')
        with tempfile.TemporaryFile() as f:
            f.write(raw)
            f.flush()
            with self.assertRaisesRegex(OSError, 'not a handoff memfd'):
                FR.read_sealed(os.dup(f.fileno()), hashlib.sha256(raw).hexdigest(), 'supervise-resume')


class ParkBoxSetting(unittest.TestCase):
    """the box admin's park switch (PARK_SETTING, copied into the core's namespace by nsd): absent or on parks; off, or a file
    that cannot be read or trusted or says anything else, is parking off with the reason"""
    def setUp(self) -> None:
        self.d = Path(tempfile.mkdtemp(dir=scratch_dir(prefix='fl-park-setting-')))
        self.addCleanup(shutil.rmtree, self.d, True)

    def setting(self, text: str, mode: int = 0o644) -> str:
        p = self.d / 'park'
        p.write_text(text)
        p.chmod(mode)
        return str(p)

    def off(self, path: str) -> str:
        said = FR.park_box_off(path)
        assert said is not None, path
        return said

    def test_absent_or_on_parks_and_off_says_admin(self) -> None:
        from unittest import mock
        with mock.patch.object(FR, '_root_owned', return_value=True):
            self.assertEqual([FR.park_box_off(str(self.d / 'none')), FR.park_box_off(self.setting('on\n')),
                              FR.park_box_off(self.setting('off\n'))], [None, None, 'parking off (admin)'])

    def test_a_file_that_cannot_be_trusted_or_read_is_parking_off_and_says_why(self) -> None:
        from unittest import mock
        with mock.patch.object(FR, '_root_owned', return_value=True):
            said = self.off(self.setting('maybe'))
            loose = self.off(self.setting('on', 0o666))
            os.symlink(self.setting('on'), self.d / 'link')
            link = self.off(str(self.d / 'link'))
            folder = self.off(str(self.d))
        self.assertIn("says 'maybe', not on or off", said)
        self.assertIn('closed to group/other writes', loose)
        self.assertIn('parking off (admin: ', link)   # O_NOFOLLOW: ELOOP
        self.assertIn('is not a regular file', folder)
        self.assertIn('is not root-owned', self.off(self.setting('on')))   # this test's own file: not root's


class VerifiedBinary(unittest.TestCase):
    def test_swapped_or_unpinned_binary_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            b = Path(d) / FR.NAME
            b.write_bytes(b'trusted')
            b.chmod(0o755)
            with self.assertRaisesRegex(OSError, 'no pin'):
                FR.verified_fd(b)
            Path(str(b) + '.sha256').write_text(hashlib.sha256(b'trusted').hexdigest())
            fd = FR.verified_fd(b)
            os.close(fd)
            b.write_bytes(b'replaced')
            with self.assertRaisesRegex(OSError, 'digest'):
                FR.verified_fd(b)

    def test_kit_ships_pinned_worker(self):
        mk = (STACK / 'kit/make_kit412.py').read_text()
        self.assertIn("'frostline_resident.py', 'frostline-resident'", mk)
        self.assertIn("put('stack/tools/frostline-resident.sha256', pin)", mk)
        self.assertEqual((WORKER_SRC / 'go.mod').read_text().count('require'), 0, 'standard library only')


def _launch_module():
    spec = importlib.util.spec_from_file_location('launch_resident_under_test', STACK / 'runner/launch.py')
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _python_worker_source():
    tree = ast.parse((STACK / 'runner/launch.py').read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', None) == 'INSTALLED_WORKER':
            return ast.literal_eval(node.value)
    raise AssertionError('INSTALLED_WORKER not found')


class LaunchWorker(unittest.TestCase):
    def test_unit_command_choice(self):
        launch = _launch_module()
        with tempfile.TemporaryDirectory() as home:
            b = Path(home) / 'stack/tools/frostline-resident'
            plan = {'kind': 'k'}
            self.assertIsNone(launch.resident_worker_path(plan, home))   # no binary
            b.parent.mkdir(parents=True)
            b.write_bytes(b'binary')
            self.assertEqual(launch.resident_worker_path(plan, home), str(b))
            self.assertIsNone(launch.resident_worker_path(dict(plan, flmsl={'msl_dir': '/x'}), home))   # the MSL service is Python
    def test_worker_py_checks_and_execs_the_same_descriptor(self):
        # #1184 review 2: the pin check and the exec happen in the unit's own bootstrap; every failure keeps the Python worker
        binary = worker_binary()
        if binary is None:
            self.skipTest('no Go toolchain')
        src = _python_worker_source()
        with tempfile.TemporaryDirectory() as root:
            kit = Path(root) / 'kit'
            kit.mkdir()
            b = kit / FR.NAME
            shutil.copyfile(binary, b)
            b.chmod(0o755)
            pin = Path(str(binary) + '.sha256').read_text().strip()

            def run(pin_bytes):
                if pin_bytes is None:
                    Path(str(b) + '.sha256').unlink(missing_ok=True)
                else:
                    Path(str(b) + '.sha256').write_bytes(pin_bytes)
                run_dir = Path(tempfile.mkdtemp(dir=root))
                plan = {'kind': 'frostline-installed-launch', 'argv': ['sh', '-c', 'cat /proc/$PPID/comm >&2'],
                        'env': {'PATH': '/usr/bin:/bin'}, 'timeout': 30, 'output_root': root, 'resident_worker': str(b)}
                (run_dir / 'launch.json').write_text(json.dumps(plan))
                (run_dir / 'worker.py').write_text(src)
                env = {'PATH': '/usr/bin:/bin'}
                p = subprocess.run([sys.executable, '-B', '-I', str(run_dir / 'worker.py')], cwd=run_dir, capture_output=True,
                                   text=True, timeout=60, env=env)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertTrue((run_dir / 'completion.json').is_file())
                return (run_dir / 'app.stderr').read_text().strip(), p.stderr
            name, err = run((pin + '\n').encode())
            self.assertEqual(name, COMM, err)
            self.assertNotIn('fallback', err)
            for bad in (('0' * 64 + '\n').encode(), None, b'\xff\xfe pin\n', b''):
                name, err = run(bad)
                self.assertTrue(name.startswith('python'), (bad, name))
                self.assertIn('launch worker stays Python', err)
    def test_worker_py_applies_ksm_before_the_go_exec(self) -> None:
        if not Path('/proc/self/ksm_stat').exists() or tuple(map(int, os.uname().release.split('.')[:2])) < (6, 10):
            self.skipTest('kernel without KSM exec inheritance')
        binary = worker_binary()
        if binary is None:
            self.skipTest('no Go toolchain')
        for merge in (True, False):
            with self.subTest(merge=merge), tempfile.TemporaryDirectory() as root:
                run = Path(root)
                plan = {'kind': 'frostline-installed-launch',
                        'argv': ['/bin/sh', '-c', 'cat /proc/$PPID/comm >&2; exec cat /proc/self/ksm_stat'],
                        'env': {'PATH': '/usr/bin:/bin'}, 'timeout': 30, 'output_root': root,
                        'resident_worker': str(binary), 'ksm': {'merge': merge}}
                (run / 'launch.json').write_text(json.dumps(plan))
                (run / 'worker.py').write_text(_python_worker_source())
                # Start pre-marked for the denial case so skipping the setter fails both arms.
                bootstrap = (
                    'import ctypes, runpy; '
                    f'assert ctypes.CDLL(None).prctl(67, {int(not merge)}, 0, 0, 0) == 0; '
                    'runpy.run_path("worker.py", run_name="__main__")')
                result = subprocess.run([sys.executable, '-B', '-I', '-c', bootstrap], cwd=run,
                                        env={'PATH': '/usr/bin:/bin'}, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((run / 'app.stderr').read_text().strip(), COMM)
                self.assertIn('ksm_merge_any: ' + ('yes' if merge else 'no'), (run / 'app.stdout').read_text())
                self.assertIs(json.loads((run / 'ksm.json').read_text())['applied'], True)

    def test_same_completion_as_the_python_worker(self):
        binary = worker_binary()
        if binary is None:
            self.skipTest('no Go toolchain')
        pin = Path(str(binary) + '.sha256').read_text().strip()
        src = _python_worker_source()
        for argv_tail, timeout in ((['echo {root}/launch/r/R1; echo x; exit 3'], 30), (['sleep 30 & sleep 30'], 0.5),
                                   (['echo {root}/launch/r/A; echo {root}/launch/r/B'], 30),
                                   # #1184 review: Python's escapes and line ends, and its read failure on a non-UTF-8 log
                                   (['printf "%s\\n" "{root}/launch/r/R\u00e9\U0001f600<&>"'], 30),
                                   (['printf "x\\r{root}/launch/r/C\\x0cy\\n"'], 30),
                                   (['printf "\\377{root}/launch/r/D\\n"'], 30),
                                   # #2631: only the first 64 KiB are read; the cap lands inside a 3-byte character, which
                                   # is left out rather than failing, and the second path past the cap is never seen
                                   (['p={root}/launch/r/E; echo "$p"; [ $(( (65535 - ${{#p}}) % 3 )) -eq 0 ] && printf x; '
                                     'yes \u20ac | head -n 30000 | tr -d "\\n"; echo; echo {root}/launch/r/F'], 30),
                                   # SEC-2632 F3: the cap ends on ED A0, a surrogate's first two bytes, which Python holds back
                                   (['p={root}/launch/r/G; echo "$p"; head -c $((65534 - ${{#p}} - 1)) /dev/zero | tr "\\0" x; '
                                     'printf "\\355\\240tail\\n"; echo {root}/launch/r/H'], 30)):
            outs = []
            with tempfile.TemporaryDirectory() as root:
                for kind in ('python', 'go'):
                    run = Path(root) / kind
                    run.mkdir()
                    plan = {'kind': 'frostline-installed-launch', 'argv': ['sh', '-c', argv_tail[0].format(root=root)],
                            'env': {'PATH': '/usr/bin:/bin'}, 'timeout': timeout, 'output_root': root}
                    (run / 'launch.json').write_text(json.dumps(plan, indent=2) + '\n')
                    if kind == 'python':
                        (run / 'worker.py').write_text(src)
                        cmd = [sys.executable, '-B', '-I', str(run / 'worker.py')]
                    else:
                        cmd = [str(binary), 'launch-worker', '--sha256', pin]
                    p = subprocess.run(cmd, cwd=run, capture_output=True, text=True, timeout=60, env={'PATH': '/usr/bin:/bin'})
                    done = run / 'completion.json'
                    outs.append((p.returncode, p.stdout.replace(str(run), 'RUN'),
                                 done.read_text().replace(str(run), 'RUN') if done.exists() else None,
                                 (run / 'app.stdout').read_bytes()))
            self.assertEqual(outs[0], outs[1], argv_tail)
            for first in ('E', 'G'):
                if f'/r/{first};' in argv_tail[0]:
                    self.assertEqual(outs[0][0], 0, outs[0][1])
                    self.assertTrue(outs[0][1].endswith(f'/launch/r/{first}"}}\n'), outs[0][1])


FAKE_SUPERVISOR = r'''
import fcntl, json, os, subprocess, sys, time
sys.path.insert(0, os.environ['T_TOOLS'])
import frostline_resident as FR
T = os.environ['T_DIR']
log = lambda line: open(os.path.join(T, 'events.log'), 'a').write(line + '\n')
args = sys.argv[1:]
sid = args[0]
if '--step' in args:
    ev = args[args.index('--step') + 1]
    leak = []   # #1184 review: what a step child inherits (no lock, handoff record, pidfd or inotify)
    for fd in os.listdir('/proc/self/fd'):
        try:
            target = os.readlink('/proc/self/fd/' + fd)
        except OSError:
            continue
        if 'LAUNCH.lock' in target or 'frostline-handoff' in target or 'pidfd' in target or 'inotify' in target:
            leak.append(target)
    log('step %s pid=%d ppid=%d leak=%s' % (ev, os.getpid(), os.getppid(), leak))
    if ev == os.environ.get('T_SLOW_STEP') and not (os.environ.get('T_SLOW_ONCE') and os.path.exists(os.path.join(T, 'slow.pids'))):
        slow = float(os.environ.get('T_SLOW_STEP_S', '60'))
        g = subprocess.Popen(['sleep', str(slow)])
        open(os.path.join(T, 'slow.tmp'), 'w').write('%d %d' % (os.getpid(), g.pid))
        os.rename(os.path.join(T, 'slow.tmp'), os.path.join(T, 'slow.pids'))   # there means: whole, both running
        time.sleep(slow)
    print(json.dumps({'event': ev, 'done': True, 'control': os.path.join(T, 'control')}))
    sys.exit(0)
if '--resume-fd' in args:
    rec = FR.read_sealed(int(args[args.index('--resume-fd') + 1]), args[args.index('--resume-sha256') + 1], 'supervise-resume')
    lock = int(os.environ['T_LOCK_FD'])
    try:
        held = os.readlink('/proc/self/fd/%d' % lock) == os.path.join(T, 'LAUNCH.lock')
    except OSError:
        held = False
    log('resume %s pid=%d lock=%s psave_pid=%s fl_files=%s why=%s' % (rec['event'], os.getpid(), held, rec.get('psave_pid'),
                                                          sorted((rec.get('framelogs') or {}).get('files') or {}), rec.get('why')))
    mon = FR.AdoptedChild(int(open(os.path.join(T, 'monitor.pid')).read()))
    log('monitor_signalled=%s monitor_exit=%s' % (rec.get('monitor_signalled'), mon.wait(5) if rec.get('monitor_signalled') else mon.poll()))
    oth = FR.AdoptedChild(int(open(os.path.join(T, 'other.pid')).read()))
    log('other_alive=%s' % (oth.poll() is None))
    for k in (mon, oth):
        if k.poll() is None:
            os.kill(k.pid, 9)
            k.wait()
    child = FR.AdoptedChild(int(open(os.path.join(T, 'runsh.pid')).read()))
    if rec['event'] in ('stop', 'claim-bound', 'unit-oom', 'unit-ended') and child.poll() is None:
        os.kill(child.pid, 15)
    log('runsh_exit=%s' % child.wait(10))
    sys.exit(0)
lock = os.open(os.path.join(T, 'LAUNCH.lock'), os.O_RDWR | os.O_CREAT, 0o644)
fcntl.flock(lock, fcntl.LOCK_EX)
os.set_inheritable(lock, True)
os.environ['T_LOCK_FD'] = str(lock)
# run.sh stand-in: on request (a GO file) it starts an 'app' below itself, writes the receipt, and when the app dies
# removes the receipt at once (a relaunch's auto-retry moves frames/ that fast)
runsh = subprocess.Popen(['sh', '-c', 'cd %s; while :; do if [ -e GO ]; then rm GO; sleep 2.5 & a=$!; echo $a > frames/client-pid.txt; '
                          'wait $a; rm -f frames/client-pid.txt; fi; sleep 0.05; done' % T])
open(os.path.join(T, 'runsh.pid'), 'w').write(str(runsh.pid))
# r4: a frame monitor stand-in that names itself in the run folder (pid + pidfs inode, as monitor.py does), and a process the
# file does not name
MON = os.path.join(T, 'run', 'run')
os.makedirs(MON, exist_ok=True)
mon = subprocess.Popen([sys.executable, '-c', 'import sys, time; sys.path.insert(0, sys.argv[1]); import frostline_sessions as SS; '
                        'SS.write_identity(sys.argv[2]); time.sleep(60)', os.path.dirname(FR.__file__), MON])
other = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
while not os.path.exists(os.path.join(MON, 'monitor.id')):
    time.sleep(0.01)
open(os.path.join(T, 'monitor.pid'), 'w').write(str(mon.pid))
open(os.path.join(T, 'other.pid'), 'w').write(str(other.pid))
frames = os.path.join(T, 'frames')
rec = {'sid': sid, 'stop_file': os.path.join(T, 'state', 'stop-' + sid), 'state_dir': os.path.join(T, 'state'),
       'session_key': '@solo', 'core_socket': os.environ['T_CORE_SOCKET'], 'receipt': os.path.join(frames, 'client-pid.txt'),
       'app_stderr': '', 'repair_real': '', 'timeline': os.path.join(T, 'timeline.jsonl'), 'device': False,
       'runsh_pid': runsh.pid, 'keep_fds': FR.inherited_fds(),
       'step_argv': [sys.executable, '-B', os.path.abspath(__file__), sid, '--step'],
       'framelogs': {'on': True, 'frames': frames, 'out': os.path.join(T, 'frames-logs'), 'file_cap': 64, 'total_cap': 1024,
                     'head': 32, 'period': 0.2, 'kept': 0, 'errors': [], 'files': {}},
       'psave': {'on': True, 'period': 0.5, 'next': time.time() + 0.5, 'argv': ['sh', '-c', 'echo saved "$0" >> ' + os.path.join(T, 'saves.log')],
                 'control': '', 'marker': os.path.join(T, 'appdata-marker'), 'out': os.path.join(T, 'appdata-periodic.json')},
       'exec_host': None, 'stop_monitor': MON}
if os.environ.get('T_TL_OFFSET'):
    rec['timeline_offset'] = int(os.environ['T_TL_OFFSET'])
if os.environ.get('T_DEVICE'):
    rec['device'] = True
if os.environ.get('T_APP_CARRY'):   # #1184 review 5: the bound app dies and its receipt goes during the handoff
    open(os.path.join(T, 'GO'), 'w').write('1')
    rp = os.path.join(frames, 'client-pid.txt')
    while not os.path.exists(rp):
        time.sleep(0.02)
    time.sleep(0.05)
    app = int(open(rp).read())
    st = os.stat(rp)
    afd = os.pidfd_open(app)
    ticks = int(open('/proc/%d/stat' % app).read().rsplit(')', 1)[1].split()[19])
    keep = FR.inherited_fds()
    os.set_inheritable(afd, True)
    rec.update(keep_fds=keep, app={'fd': afd, 'pid': app, 'ticks': ticks, 'sig': [st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size]})
    os.kill(app, 9)
    while os.path.exists(rp):
        time.sleep(0.01)
    log('app carried %d' % app)
if os.environ.get('T_CLAIM_BOUND'):
    rec['claim_bound_end'] = time.time() + float(os.environ['T_CLAIM_BOUND'])
if os.environ.get('T_UNIT_RECORD'):
    rec['unit_record'] = os.environ['T_UNIT_RECORD']
if os.environ.get('T_BAD_DIGEST'):
    fd, digest = FR.seal(dict(rec, kind='supervise', v=1))
    os.execv(os.environ['T_BIN'], [os.environ['T_BIN'], 'supervise', '--handoff-fd', str(fd), '--handoff-sha256', '0' * 64, '--',
                                   sys.executable, '-B', os.path.abspath(__file__), sid])
why = FR.park('supervise', rec, [sys.executable, '-B', os.path.abspath(__file__), sid], tools_dir=os.environ['T_BINDIR'])
log('not parked: %s' % why)
'''


class ParkedSupervisor(unittest.TestCase):
    def setUp(self):
        self.binary = worker_binary()
        if self.binary is None:
            self.skipTest('no Go toolchain')
        self.t = Path(tempfile.mkdtemp(prefix='fl-park-'))
        self.addCleanup(shutil.rmtree, self.t, True)
        for d in ('state', 'frames', 'control'):
            (self.t / d).mkdir()
        (self.t / 'frames' / 'notifyd.stderr').write_text('hello from notifyd\n')
        (self.t / 'appdata-marker').write_text('{}')
        self.script = self.t / 'frostline.py'   # the name supervisor_alive() looks for
        self.script.write_text(FAKE_SUPERVISOR)
        self.procs = []
        self.core = SSF.CoreSocket(str(self.t / 'core.sock'))   # the store the worker reads the session from (wire v1 _session)
        self.addCleanup(self.core.close)

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait()
        try:
            os.kill(int((self.t / 'runsh.pid').read_text()), signal.SIGKILL)
        except (OSError, ValueError):
            pass

    def start(self, **env):
        e = dict(os.environ, T_DIR=str(self.t), T_CORE_SOCKET=self.core.path, T_TOOLS=str(TOOLS), T_BINDIR=str(self.binary.parent), T_BIN=str(self.binary), **env)
        with open(self.t / 'stderr.log', 'ab') as err:
            p = subprocess.Popen([sys.executable, '-B', str(self.script), 'sid1'], env=e, stdout=subprocess.DEVNULL, stderr=err)
        self.procs.append(p)
        return p

    def events(self):
        try:
            return (self.t / 'events.log').read_text()
        except OSError:
            return ''

    def lock_free(self):
        fd = os.open(self.t / 'LAUNCH.lock', os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False
        finally:
            os.close(fd)

    def test_parks_steps_and_returns_for_stop(self):
        p = self.start()
        self.assertTrue(wait_for(lambda: comm(p.pid) == COMM), self.events() + (self.t / 'stderr.log').read_text())
        if os.geteuid():
            with self.assertRaises(PermissionError):
                os.readlink('/proc/%d/exe' % p.pid)
        argv = Path('/proc/%d/cmdline' % p.pid).read_bytes().split(b'\0')
        self.assertIn(b'sid1', argv)
        self.assertTrue(any(a.endswith(b'frostline.py') for a in argv))   # supervisor_alive() still recognises the PID
        self.assertFalse(self.lock_free(), 'the parked PID must keep the device lock')
        # frame logs follow, the periodic save runs (and never two at once)
        self.assertTrue(wait_for(lambda: (self.t / 'frames-logs' / 'notifyd.stderr').exists()))
        self.assertTrue(wait_for(lambda: (self.t / 'saves.log').exists() and 'control' in (self.t / 'saves.log').read_text()))
        # a new ms: milestone asks for a boot step; a dead app PID asks for an app-exit step
        with open(self.t / 'timeline.jsonl', 'a') as f:
            f.write(json.dumps({'event': 'marker', 'marker': 'ms:scene-connect', 'wall': time.time()}) + '\n')
        self.assertTrue(wait_for(lambda: 'step boot' in self.events(), 12), self.events())
        short = subprocess.Popen(['sleep', '0.3'])
        (self.t / 'frames' / 'client-pid.txt').write_text(str(short.pid))
        short.wait()
        self.assertTrue(wait_for(lambda: 'step app-exit pid' in self.events(), 12), self.events())   # unverified: Python reads the receipt
        self.assertIn('ppid=%d' % p.pid, self.events())
        (self.t / 'GO').write_text('1')   # an app below run.sh: verified, its death is reported with its PID
        self.assertTrue(wait_for(lambda: 'step app-exit:' in self.events(), 12), self.events())
        n = self.events().count('step app-exit')
        time.sleep(6)
        self.assertEqual(self.events().count('step app-exit'), n, 'a reported exit is not asked again without new evidence')
        # r4 sends the monitor's SIGTERM only when no periodic save is in flight at the stop (Python waits for a save first): no
        # save starts without its marker, and the stop goes once the last one has exited (12-07 flake: a save was in flight)
        (self.t / 'appdata-marker').unlink()
        period = time.monotonic() + 0.5   # psave's period: a tick that saw the marker just before the unlink has started its save
        self.assertTrue(wait_for(lambda: time.monotonic() >= period and not saves_running(p.pid), 10))
        (self.t / 'state' / 'stop-sid1').write_text('1')
        self.assertEqual(p.wait(15), 0)
        ev = self.events()
        self.assertIn('resume stop pid=%d lock=True psave_pid=0 ' % p.pid, ev)
        self.assertIn("fl_files=['notifyd.stderr']", ev)
        self.assertIn('runsh_exit=-15', ev)
        self.assertNotIn('not parked', ev)
        # r4: the worker sent stop_run's SIGTERM to the run's monitor itself (exact argv elements only)
        self.assertIn('monitor_signalled=True monitor_exit=-15', ev)
        self.assertIn('other_alive=True', ev)   # another run's monitor is never signalled

    def test_claim_bound_returns_to_python_without_a_stop_file(self) -> None:
        p = self.start(T_CLAIM_BOUND='0.5')
        self.assertEqual(p.wait(4), 0)
        self.assertIn(f"resume claim-bound pid={p.pid} lock=True", self.events())
        self.assertFalse((self.t / 'state' / 'stop-sid1').exists())

    def controller_record(self) -> Path:
        """the launch's own STATE/controller-runs/CTL/unit-cgroup.json, its folders made as launch.py makes them"""
        ctl = self.t / 'controller-runs' / 'app-h85-I-20261210T120000Z-00a1b2'
        ctl.mkdir(parents=True, mode=0o700)
        ctl.parent.chmod(0o700)
        return ctl / 'unit-cgroup.json'

    def test_a_unit_memory_kill_returns_to_python(self) -> None:
        # #2513 r2: the device's unit was killed whole (OOMPolicy=kill) while run.sh waits on its bound; its stop record says so
        unit = self.controller_record()
        p = self.start(T_UNIT_RECORD=str(unit))
        self.assertTrue(wait_for(lambda: comm(p.pid) == COMM), self.events())
        unit.write_text(json.dumps({'service_result': 'oom-kill', 'exit_code': 'killed'}))
        self.assertEqual(p.wait(15), 0)
        self.assertIn(f"resume unit-oom pid={p.pid} lock=True", self.events())
        self.assertIn('runsh_exit=-15', self.events())

    def test_a_unit_that_ended_otherwise_hands_back_as_ended_not_oom(self) -> None:
        # Python's frostline_runs.unit_ended then ends a ready session before its bound (test_cgroup_limits)
        unit = self.controller_record()
        p = self.start(T_UNIT_RECORD=str(unit))
        self.assertTrue(wait_for(lambda: comm(p.pid) == COMM), self.events())
        time.sleep(1)
        self.assertNotIn('resume', self.events())   # no record yet: the unit is running
        unit.write_text(json.dumps({'service_result': 'success'}))
        self.assertEqual(p.wait(15), 0)
        self.assertIn(f"resume unit-ended pid={p.pid}", self.events())
        self.assertEqual(self.events().count('resume '), 1)   # one hand-back: the worker never re-parks on the record
        self.assertNotIn('unit-oom', self.events())
        self.assertIn('runsh_exit=-15', self.events())

    def test_runsh_exit_returns_to_python(self):
        p = self.start()
        self.assertTrue(wait_for(lambda: comm(p.pid) == COMM))
        os.kill(int((self.t / 'runsh.pid').read_text()), signal.SIGTERM)
        self.assertEqual(p.wait(15), 0)
        self.assertIn('resume runsh-exited pid=%d lock=True' % p.pid, self.events())
        self.assertIn('runsh_exit=-15', self.events())

    def test_bad_record_goes_back_to_python(self):
        p = self.start(T_BAD_DIGEST='1')
        self.assertTrue(wait_for(lambda: 'resume stay' in self.events()), self.events())
        self.assertIn('lock=True', self.events())

    def test_steps_inherit_no_lock_record_or_pidfd(self):
        p = self.start()
        with open(self.t / 'timeline.jsonl', 'a') as f:
            f.write(json.dumps({'event': 'first-ui-frame', 'wall': time.time()}) + '\n')
        self.assertTrue(wait_for(lambda: 'step boot' in self.events(), 12), self.events())
        steps = [l for l in self.events().splitlines() if l.startswith('step ')]
        self.assertTrue(steps and all(l.endswith('leak=[]') for l in steps), steps)
        (self.t / 'state' / 'stop-sid1').write_text('1')
        self.assertEqual(p.wait(15), 0)

    def test_milestone_written_during_the_handoff_is_not_lost(self):
        # #1184 review 4: Python's last boot check read the timeline up to OFFSET; a marker after it must still ask for a step
        tl = self.t / 'timeline.jsonl'
        tl.write_text(json.dumps({'event': 'monitor-start', 'wall': time.time()}) + '\n')
        off = tl.stat().st_size
        with open(tl, 'a') as f:
            f.write(json.dumps({'event': 'marker', 'marker': 'ms:did-finish-launching', 'wall': time.time()}) + '\n')
        p = self.start(T_TL_OFFSET=str(off + 7))   # inside the marker's line: read again from that line's start
        self.assertTrue(wait_for(lambda: 'step boot' in self.events(), 8), self.events())
        (self.t / 'state' / 'stop-sid1').write_text('1')
        self.assertEqual(p.wait(15), 0)

    def test_active_cpu_move_at_handoff_follows_every_2_s(self):
        # #1184 review 4: a move already active when the worker starts is followed at once and every 2 s, with no new write. Three
        # repins with no write in between are the proof: a worker that follows only a write repins once. Each repin is a step process
        # (a Python start), run when no other step runs, so on a starved box three did not fit in 9 s (12-10: two, and the fake
        # supervisor not even parked in 9 s at 2-3 % of a CPU; the 2 s cadence held at 10-20 %). 60 s bounds a hang only.
        SSF.put(self.t / 'state', {'id': 'sid1', 'cpus': [0], 'cpu_budget': {'moved_at': time.time()}})
        p = self.start(T_DEVICE='1')
        self.assertTrue(wait_for(lambda: self.events().count('step repin') >= 3, 60), self.events())
        (self.t / 'state' / 'stop-sid1').write_text('1')
        self.assertEqual(p.wait(15), 0)

    def test_app_death_during_the_handoff_keeps_its_pid(self):
        # #1184 review 5: Python's verified pidfd goes with the record; the receipt is already gone when the worker starts
        p = self.start(T_APP_CARRY='1')
        self.assertTrue(wait_for(lambda: 'app carried' in self.events(), 10), self.events())
        app = self.events().split('app carried ')[1].split()[0]
        self.assertTrue(wait_for(lambda: 'step app-exit:%s ' % app in self.events(), 10), self.events())
        (self.t / 'state' / 'stop-sid1').write_text('1')
        self.assertEqual(p.wait(15), 0)

    def test_stop_is_not_held_behind_a_slow_step(self):
        # #1184 review 6: a step in flight does not block the stop path; it and its process group are killed and reaped
        p = self.start(T_SLOW_STEP='boot')
        self.assertTrue(wait_for(lambda: comm(p.pid) == COMM))
        with open(self.t / 'timeline.jsonl', 'a') as f:
            f.write(json.dumps({'event': 'first-ui-frame', 'wall': time.time()}) + '\n')
        self.assertTrue(wait_for(lambda: (self.t / 'slow.pids').exists(), 12), self.events())
        step, grand = map(int, (self.t / 'slow.pids').read_text().split())
        t0 = time.monotonic()
        (self.t / 'state' / 'stop-sid1').write_text('1')
        self.assertEqual(p.wait(20), 0)
        self.assertLess(time.monotonic() - t0, 10)
        self.assertIn('resume stop pid=%d lock=True' % p.pid, self.events())
        self.assertTrue(wait_for(lambda: not Path('/proc/%d' % step).exists() and not Path('/proc/%d' % grand).exists(), 5))

    def test_milestone_during_a_running_boot_step_gets_its_own_step(self):
        # #1184 re-review: a boot step already reading its inputs cannot see a milestone written after it started; the
        # worker keeps one follow-up boot request instead of dropping it while the first step runs
        p = self.start(T_SLOW_STEP='boot', T_SLOW_STEP_S='7', T_SLOW_ONCE='1')
        self.assertTrue(wait_for(lambda: comm(p.pid) == COMM))
        with open(self.t / 'timeline.jsonl', 'a') as f:
            f.write(json.dumps({'event': 'first-ui-frame', 'wall': time.time()}) + '\n')
        self.assertTrue(wait_for(lambda: (self.t / 'slow.pids').exists(), 12), self.events())
        with open(self.t / 'timeline.jsonl', 'a') as f:
            f.write(json.dumps({'event': 'marker', 'marker': 'ms:scene-connect', 'wall': time.time()}) + '\n')
        self.assertTrue(wait_for(lambda: self.events().count('step boot') >= 2, 16), self.events())
        (self.t / 'state' / 'stop-sid1').write_text('1')
        self.assertEqual(p.wait(15), 0)

    def test_panic_at_start_goes_back_to_python(self):
        p = self.start(FROSTLINE_RESIDENT_TEST_PANIC='init')
        self.assertTrue(wait_for(lambda: 'resume stay' in self.events(), 10), self.events())
        self.assertIn('panic at start', self.events())
        self.assertIn('lock=True', self.events())

    def test_panic_with_a_step_in_flight_reaps_it_and_goes_back(self):
        # after the step has said its pids: a panic as soon as the step was started reaped it before it had (12-04)
        p = self.start(FROSTLINE_RESIDENT_TEST_PANIC='step', FROSTLINE_RESIDENT_TEST_PANIC_AFTER=str(self.t / 'slow.pids'),
                       T_SLOW_STEP='boot')
        with open(self.t / 'timeline.jsonl', 'a') as f:
            f.write(json.dumps({'event': 'first-ui-frame', 'wall': time.time()}) + '\n')
        self.assertTrue(wait_for(lambda: 'resume stay' in self.events(), 15), self.events())
        ev = self.events()
        self.assertIn('why=panic: test', ev)
        self.assertIn("fl_files=['notifyd.stderr']", ev)   # the follower's state comes back with the record
        step, grand = map(int, (self.t / 'slow.pids').read_text().split())
        self.assertTrue(wait_for(lambda: not Path('/proc/%d' % step).exists() and not Path('/proc/%d' % grand).exists(), 5))

    def test_kill_9_releases_like_python(self):
        p = self.start()
        self.assertTrue(wait_for(lambda: comm(p.pid) == COMM))
        p.kill()
        p.wait()
        self.assertTrue(wait_for(self.lock_free), 'a killed worker must not keep the device lock')


if __name__ == '__main__':
    unittest.main()


FAKE_SERVE = r'''
import json, os, subprocess, sys, time
sys.path.insert(0, os.environ['T_TOOLS'])
import frostline_resident as FR
T = os.environ['T_DIR']
if '--resume-fd' in sys.argv:
    a = sys.argv
    rec = FR.read_sealed(int(a[a.index('--resume-fd') + 1]), a[a.index('--resume-sha256') + 1], 'dnssd-hold-resume')
    original = None
    if rec['event'] == 'stay':   # #1184 review 1: the worker hands back the original sealed record
        original = FR.read_sealed(int(rec['handoff_fd']), rec['handoff_sha256'], 'dnssd-hold')
        rec = dict(original, event='stay')
    child = FR.AdoptedChild(rec.get('real_child') or rec['child_pid'])
    if child.poll() is None:
        os.killpg(child.pid, 15)   # the daemon stand-in's whole group: sh -c forks its command here (dash), not exec
    open(os.path.join(T, 'resume.json'), 'w').write(json.dumps({'event': rec['event'], 'pid': os.getpid(), 'exit': child.wait(5),
                                                             'argv_kept': 'BUILD_OUT_TOKEN' in a, 'original': original is not None,
        'blocked': int([l for l in open('/proc/self/status') if l.startswith('SigBlk:')][0].split()[1], 16) & 0x4002}))
    sys.exit(0)
# its own process group, and not the test's stdout: killing only the sh left its `sleep 30` holding the pipe the test reads to
# EOF, so each case waited out the sleep and passed only by its head start on the test's 30 s timeout (12-07 flake)
child = subprocess.Popen(['sh', '-c', os.environ['T_CHILD']], stdout=subprocess.DEVNULL, process_group=0)
rec = {'record': {'errors': []}, 'child_pid': child.pid, 'deadline_monotonic': time.monotonic() + float(os.environ['T_BOUND']),
       'before': {}, 'binary': '/x', 'socket_path': '/x', 'pid_path': '/x'}
resume = [sys.executable, '-B', os.path.abspath(__file__), 'BUILD_OUT_TOKEN']
if os.environ.get('T_REFUSE'):   # a record the worker refuses (no daemon PID it can use): it must hand the original back
    rec['child_pid'], rec['real_child'] = 0, child.pid
    fd, digest = FR.seal(dict(rec, kind='dnssd-hold', v=1))
    os.execv(os.path.join(os.environ['T_BINDIR'], FR.NAME), [os.path.join(os.environ['T_BINDIR'], FR.NAME), 'dnssd-hold',
             '--handoff-fd', str(fd), '--handoff-sha256', digest, '--', *resume])
print(FR.park('dnssd-hold', rec, resume, tools_dir=os.environ['T_BINDIR']))
'''


class ParkedDnssd(unittest.TestCase):
    def run_case(self, child, bound, signal_to_send=None, refuse=False):
        binary = worker_binary()
        if binary is None:
            self.skipTest('no Go toolchain')
        with tempfile.TemporaryDirectory() as t:
            script = Path(t) / 'serve.py'
            script.write_text(FAKE_SERVE)
            env = dict(os.environ, T_DIR=t, T_TOOLS=str(TOOLS), T_BINDIR=str(binary.parent), T_CHILD=child, T_BOUND=str(bound))
            if refuse:
                env['T_REFUSE'] = '1'
            p = subprocess.Popen([sys.executable, '-B', str(script), 'BUILD_OUT_TOKEN'], env=env, stdout=subprocess.PIPE, text=True)
            if not refuse:
                self.assertTrue(wait_for(lambda: comm(p.pid) == COMM or p.poll() is not None, 10))
                self.assertIn(b'BUILD_OUT_TOKEN', Path('/proc/%d/cmdline' % p.pid).read_bytes())   # killrun's argv root still matches
            if signal_to_send is not None:
                time.sleep(0.3)   # the worker's handler is installed right after it read its record
                os.kill(p.pid, signal_to_send)
            out, _ = p.communicate(timeout=30)
            self.assertEqual(p.returncode, 0, out)
            r = json.loads((Path(t) / 'resume.json').read_text())
            self.assertEqual(r['pid'], p.pid)
            self.assertTrue(r['argv_kept'])
            self.assertEqual(r['blocked'], 0x4002, r)   # #1212 review 5: SIGINT and SIGTERM held until serve.py's handler is in
            return r

    def test_bound_reached(self):
        r = self.run_case('sleep 30', 1.0)
        self.assertEqual((r['event'], r['exit']), ('deadline', -15))

    def test_daemon_exit_before_bound(self):
        r = self.run_case('sleep 0.3; exit 4', 30)
        self.assertEqual((r['event'], r['exit']), ('exited', 4))

    def test_sigint_goes_back_to_python_for_cleanup(self):
        # #1184 review 3: Python's wait turns SIGINT into KeyboardInterrupt and stops the daemon; the parked wait must too
        r = self.run_case('sleep 30', 30, signal_to_send=signal.SIGINT)
        self.assertEqual((r['event'], r['exit']), ('interrupt', -15))

    def test_sigterm_goes_back_to_python_for_result_json(self):
        r = self.run_case('sleep 30', 30, signal_to_send=signal.SIGTERM)
        self.assertEqual((r['event'], r['exit']), ('terminate', -15))

    def test_refused_record_comes_back_whole(self):
        # #1184 review 1: a refusal hands Python its own sealed record back (cleanup context), not a bare 'stay'
        r = self.run_case('exec sleep 30', 30, refuse=True)
        self.assertEqual((r['event'], r['original'], r['exit']), ('stay', True, -15))


FAKE_RUNNER = r"""
import hashlib, json, os, socket, subprocess, sys, time
sys.path.insert(0, os.environ['T_TOOLS'])
import frostline_resident as FR
T = os.environ['T_DIR']
ctl = os.path.join(T, 'control')
if '--resume-fd' in sys.argv:
    a = sys.argv
    rec = FR.read_sealed(int(a[a.index('--resume-fd') + 1]), a[a.index('--resume-sha256') + 1], 'runner-resume')
    original = None
    if 'state_file' not in rec:   # a refusal: run.py's own sealed record comes back
        original = FR.read_sealed(int(rec['handoff_fd']), rec['handoff_sha256'], 'runner')
        rec = dict(original, event='stay', why=rec.get('why'))
    state = json.load(open(os.path.join(T, 'pids.json')))
    data = open(rec['state_file'], 'rb').read()
    out = {'event': rec['event'], 'why': rec.get('why'), 'pid': os.getpid(), 'original': original is not None,
           'argv_kept': 'RUNNER_TOKEN' in a, 'state_ok': hashlib.sha256(data).hexdigest() == rec['state_sha256'],
           'sigint_blocked': bool(int([l for l in open('/proc/self/status') if l.startswith('SigBlk:')][0].split()[1], 16) & 2),
           'run_dir': rec.get('run_dir')}
    try:   # the channel is still this process's socket, the children still unreaped children of this PID
        out['channel'] = socket.socket(fileno=os.dup(state['fd'])).type == socket.SOCK_STREAM
    except OSError:
        out['channel'] = False
    out['children'] = {}
    for k, v in state['kids'].items():   # still our child, not reaped (a zombie is fine: the generation ended)
        try:
            os.kill(v, 9)
        except OSError:
            pass
        try:
            out['children'][k] = os.waitpid(v, 0)[0] == v
        except ChildProcessError:
            out['children'][k] = False
    open(os.path.join(T, 'resume.json'), 'w').write(json.dumps(out))
    sys.exit(0)
os.mkdir(ctl, 0o700)
mine, peer = socket.socketpair()
gen = subprocess.Popen([sys.executable, '-c', 'import os, sys, time; time.sleep(float(sys.argv[2])); os.close(int(sys.argv[1]))',
                        str(peer.fileno()), os.environ.get('T_GEN', '60')], pass_fds=[peer.fileno()])
peer.close()
server = subprocess.Popen(['sh', '-c', os.environ.get('T_SERVER', 'exec sleep 60')])
zombie = subprocess.Popen(['true'])   # exited, not reaped: the worker must leave it for Python's wait
os.waitid(os.P_PID, zombie.pid, os.WEXITED | os.WNOWAIT)
os.makedirs(os.path.join(T, 'frames'))
if os.environ.get('T_MARK'):   # run.sh's teardown mark is already there
    open(os.path.join(ctl, 'teardown'), 'w').close()
state = os.path.join(ctl, 'runner-park-1.pickle')
open(state, 'wb').write(b'state')
json.dump({'fd': mine.fileno(), 'kids': {'gen': gen.pid, 'server': server.pid, 'zombie': zombie.pid}}, open(os.path.join(T, 'pids.json'), 'w'))
os.set_inheritable(mine.fileno(), True)
rec = {'state_file': state, 'state_sha256': hashlib.sha256(b'state').hexdigest(), 'state_bytes': 5,
       'channel_fd': mine.fileno() if not os.environ.get('T_BADFD') else 0, 'device_pid': gen.pid,
       'kept_server_pid': server.pid, 'generation_pid': gen.pid, 'control': ctl, 'run_dir': T,
       'deadline_monotonic': time.monotonic() + float(os.environ.get('T_BOUND', '60')),
       'wake_monotonic': time.monotonic() + float(os.environ['T_WAKE']) if os.environ.get('T_WAKE') else 0,
       'keep_fds': [], 'shader': {'frames': os.path.join(T, 'frames'), 'stderr': os.path.join(T, 'stderr.log'),
                                  'interpreter_forced': None}, 'teardown_wakes': bool(os.environ.get('T_GRACE')),
       'time_page': bool(os.environ.get('T_PAGE'))}
if os.environ.get('T_CACHES'):
    os.makedirs(os.path.join(T, 'home/Library/Caches/geod/MapTiles'))
    rec['caches'] = {'home': os.path.join(T, 'home'), 'folders': ['Library/Caches/geod', 'Library/Caches/none'],
                     'look_monotonic': time.monotonic() + 1, 'look_s': 0.5}
resume = [sys.executable, '-B', os.path.abspath(__file__), 'RUNNER_TOKEN']
print(FR.park('runner', rec, resume, tools_dir=os.environ['T_BINDIR']))
"""


class ParkedRunner(unittest.TestCase):
    """go-device-worker r2/r3: the runner personality waits and execs back for each event; it never reads the channel
    and never reaps a child"""
    def run_case(self, env_extra=None, act=None):
        """-> what the resumed runner saw. With ACT, it is called on the parked runner. An event the record itself times
        (a bound, a deferred check, a death) needs no look at the park: only a parked worker answers with it, and a loaded
        box can be later than the timer."""
        binary = worker_binary()
        if binary is None:
            self.skipTest('no Go toolchain')
        with tempfile.TemporaryDirectory() as t:
            script = Path(t) / 'run.py'
            script.write_text(FAKE_RUNNER)
            env = dict(os.environ, T_DIR=t, T_TOOLS=str(TOOLS), T_BINDIR=str(binary.parent), **(env_extra or {}))
            p = subprocess.Popen([sys.executable, '-B', str(script), 'RUNNER_TOKEN'], env=env, stdout=subprocess.PIPE, text=True)
            if act is not None:
                # a hang guard, not a speed claim: starting the interpreter and the worker took over 10 s on a loaded box
                self.assertTrue(wait_for(lambda: comm(p.pid) == COMM or p.poll() is not None, 60))
                self.assertIsNone(p.poll())
                time.sleep(0.3)
                act(p, Path(t))
            out, _ = p.communicate(timeout=30)
            self.assertEqual(p.returncode, 0, out)
            r = json.loads((Path(t) / 'resume.json').read_text())
            self.assertEqual(r['pid'], p.pid)
            self.assertTrue(r['argv_kept'] and r['state_ok'] and r['channel'], r)
            self.assertTrue(all(r['children'].values()), r)   # never reaped by the worker
            self.assertTrue(r['sigint_blocked'], r)   # #1212 review 2: run.py starts with SIGINT held
            self.assertEqual(r['run_dir'], t, r)   # the failure path's final receipt goes there
            return r

    def test_generation_end(self):
        self.assertEqual(self.run_case({'T_GEN': '0.8'})['event'], 'generation')

    def test_relaunch_request(self):
        def req(p, t):
            (t / 'control' / 'frostline-relaunch-1.req.tmp').write_text('{}')
            os.rename(t / 'control' / 'frostline-relaunch-1.req.tmp', t / 'control' / 'frostline-relaunch-1.req')
        self.assertEqual(self.run_case(act=req)['event'], 'relaunch')

    def test_a_time_page_request_wakes_only_a_runner_that_has_the_page(self) -> None:
        def ask(t: Path) -> None:
            (t / 'control' / '.frostline-time-scale-1.tmp').write_text('{"n": 2, "id": "1"}')
            os.rename(t / 'control' / '.frostline-time-scale-1.tmp', t / 'control' / 'frostline-time-scale-1.req')
        self.assertEqual(self.run_case({'T_PAGE': '1'}, act=lambda p, t: ask(t))['event'], 'time-page')
        self.assertEqual(self.run_case({'T_PAGE': '1', 'FROSTLINE_RESIDENT_TEST_NO_WATCH': '1'}, act=lambda p, t: ask(t))['event'], 'time-page')

        def ask_both(p: subprocess.Popen, t: Path) -> None:
            ask(t)
            time.sleep(0.5)   # a park that took it for its own has gone back by now
            self._request(t)
        self.assertEqual(self.run_case(act=ask_both)['event'], 'relaunch')

    def test_a_changed_cache_wakes_the_runner_once_it_has_settled(self) -> None:
        def write(p: subprocess.Popen, t: Path) -> None:
            (t / 'home/Library/Caches/geod/MapTiles/tiles').write_text('x')
        self.assertEqual(self.run_case({'T_CACHES': '1', 'T_BOUND': '30'}, act=write)['event'], 'caches')
        self.assertEqual(self.run_case({'T_CACHES': '1', 'T_BOUND': '3'})['event'], 'bound')

    def test_server_death(self):
        self.assertEqual(self.run_case({'T_SERVER': 'sleep 0.8'})['event'], 'server-died')

    def test_server_death_without_a_pidfd(self):
        # #1212 review 3: no pidfd for the kept server: its death is still seen (the PID is our unreaped child)
        self.assertEqual(self.run_case({'T_SERVER': 'sleep 0.8', 'T_BOUND': '8',
                                        'FROSTLINE_RESIDENT_TEST_NO_PIDFD': '1'})['event'], 'server-died')

    @staticmethod
    def _request(t):
        (t / 'control' / 'frostline-relaunch-1.req.tmp').write_text('{}')
        os.rename(t / 'control' / 'frostline-relaunch-1.req.tmp', t / 'control' / 'frostline-relaunch-1.req')

    def test_relaunch_request_in_a_replaced_control_folder(self):
        # #1212 review 3: the watched folder is replaced (state file moved into the new one), then a request arrives there
        def replace(p, t):
            ctl = t / 'control'
            os.rename(ctl, t / 'control.old')
            os.mkdir(ctl, 0o700)
            os.rename(t / 'control.old' / 'runner-park-1.pickle', ctl / 'runner-park-1.pickle')
            time.sleep(0.5)
            self._request(t)
        self.assertEqual(self.run_case({'T_BOUND': '8'}, act=replace)['event'], 'relaunch')

    def test_relaunch_request_without_a_watch(self):
        # #1212 review 3: no inotify watch could be set: a request is still found by the fallback scan
        self.assertEqual(self.run_case({'T_BOUND': '8', 'FROSTLINE_RESIDENT_TEST_NO_WATCH': '1'},
                                       act=lambda p, t: self._request(t))['event'], 'relaunch')

    def test_bound(self):
        self.assertEqual(self.run_case({'T_BOUND': '1'})['event'], 'bound')

    def test_deferred_check_wakes_the_runner(self):
        t0 = time.monotonic()
        self.assertEqual(self.run_case({'T_WAKE': '1.2'})['event'], 'deferred-check')
        self.assertGreaterEqual(time.monotonic() - t0, 1.2)

    def test_grace_park_wakes_for_teardown_only_when_asked(self):
        """r4: the unrequested-exit grace wait ends on run.sh's teardown mark; an ordinary park ignores the file"""
        mark = lambda p, t: (t / 'control' / 'teardown').write_text('')
        self.assertEqual(self.run_case({'T_GRACE': '1'}, act=mark)['event'], 'teardown')
        def mark_then_ask(p: subprocess.Popen, t: Path) -> None:
            mark(p, t)
            time.sleep(0.3)   # a park that honoured the mark has gone back by now, and answers `teardown`
            self._request(t)
        self.assertEqual(self.run_case(act=mark_then_ask)['event'], 'relaunch')
        self.assertEqual(self.run_case({'T_BOUND': '2', 'T_MARK': '1'})['event'], 'bound')
        self.assertEqual(self.run_case({'T_GRACE': '1', 'T_MARK': '1'})['event'], 'teardown')

    def test_sigint_goes_back(self):
        self.assertEqual(self.run_case(act=lambda p, t: os.kill(p.pid, signal.SIGINT))['event'], 'interrupt')

    def test_refusal_hands_the_original_record_back(self):
        r = self.run_case({'T_BADFD': '1'})
        self.assertEqual((r['event'], r['original']), ('stay', True))

    def test_panic_goes_back_to_python(self):
        r = self.run_case({'FROSTLINE_RESIDENT_TEST_PANIC': 'loop'})
        self.assertEqual(r['event'], 'stay')
        self.assertIn('panic', r['why'])


@unittest.skipUnless(shutil.which('go'), 'needs go')
class ClockHold(unittest.TestCase):
    """clock-hold beside a runner: a runner that dies while it holds the phone's clock leaves nothing standing still. Held against the
    Python part (run.py TimePage.WARDEN), which a kit without the helper still has"""
    RUN_PY = STACK.parents[1] / 'runtime/app-runner/run.py'
    RUNNER = r'''
import ctypes, fcntl, hashlib, io, json, os, platform, re, resource, shutil, stat, struct, sys, threading, time
from pathlib import Path
NS = dict(globals(), descendants=lambda pid: [])
exec(re.search(r'^class TimePage\b.*\n(?:(?:    .*|)\n)+', open(sys.argv[1]).read(), re.M).group(0), NS)
TP, now = NS['TimePage'], lambda: (time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME))
page = TP(Path(sys.argv[2]), 4, *now())
page.open_step_control()
page.start_warden(Path(sys.argv[3]), int(sys.argv[4]) if sys.argv[4] else None)
if sys.argv[5] == 'hold':
    page.hold(page.app(now()[0]))
    page.ctl_put(None, TP.CTL_TAKE, 1)
    page.ctl_put(None, TP.CTL_REQ, 7)
print(page.warden.pid, flush=True)
sys.stdin.readline()
page.close()
print(page.warden.returncode, flush=True)
'''

    def setUp(self) -> None:
        self.root = Path(scratch_dir(prefix='fl-clock-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.root.chmod(0o700)
        (self.root / 'r.py').write_text(self.RUNNER)
        self.note = self.root / 'control'
        self.note.mkdir(mode=0o700)
        self.page = self.root / 'r.page'

    def start(self, how: str = 'hold', helper: bool = True, program: Path | None = None) -> tuple[subprocess.Popen[bytes], int]:
        for path in (self.page, Path(f'{self.page}.step')):   # launch.py makes them
            path.unlink(missing_ok=True)
            path.touch(0o600)
        fd = os.open(program, os.O_RDONLY | os.O_CLOEXEC) if program else FR.verified_fd(worker_binary()) if helper else None
        try:
            p = subprocess.Popen([sys.executable, str(self.root / 'r.py'), str(self.RUN_PY), str(self.page), str(self.note), str(fd or ''), how],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, pass_fds=[fd] if fd else [], start_new_session=True)
        finally:
            if fd is not None:
                os.close(fd)
        assert p.stdout is not None
        warden = int(p.stdout.readline() or 0)
        self.addCleanup(lambda: self.assertTrue(wait_for(lambda: state(warden) in (None, 'Z', 'X'), 10), 'the helper outlives its phone'))
        self.addCleanup(lambda: [f.close() for f in (p.stdin, p.stdout) if f])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p, warden

    def held(self) -> bool:
        return struct.unpack_from('<2q', self.page.read_bytes(), 16) != (0, 0)

    def test_a_killed_runner_leaves_nothing_standing_still(self) -> None:
        p, warden = self.start()
        self.assertTrue(wait_for(lambda: comm(warden) == COMM, 10))
        self.assertTrue(self.held())
        before = self.page.read_bytes()
        os.killpg(p.pid, signal.SIGKILL)
        self.assertTrue(wait_for(lambda: not self.held(), 10, 0.001))
        self.assertTrue(wait_for(lambda: (self.note / 'frostline-time-page.warden.json').exists() and state(warden) in (None, 'Z', 'X'), 10))
        after, seq = self.page.read_bytes(), struct.unpack_from('<Q', before)[0]
        self.assertEqual(struct.unpack_from('<Q', after)[0], seq + 1)
        n, h_mono, a_mono, h_real, a_real = struct.unpack_from('<5q', after, 40 + 40 * ((seq + 1) & 1))
        self.assertEqual(n, 4)
        self.assertLess(abs(time.clock_gettime_ns(time.CLOCK_MONOTONIC) - h_mono), 20e9)
        self.assertLess(abs(time.clock_gettime_ns(time.CLOCK_REALTIME) - h_real), 20e9)
        note = json.loads((self.note / 'frostline-time-page.warden.json').read_text())
        self.assertLess(abs(time.time_ns() - note.pop('t_ns')), 20e9)
        self.assertEqual(note, {'clock': 'live', 'n': 4, 'held_ns': a_mono, 'display': 'released', 'runner': 'gone'})
        ctl = Path(f'{self.page}.step').read_bytes()
        self.assertEqual((struct.unpack_from('<II', ctl, 8), struct.unpack_from('<I', ctl, 32)[0]), ((8, 0), 1))

    def test_a_normal_end_changes_nothing(self) -> None:
        p, warden = self.start(how='live')
        self.assertTrue(wait_for(lambda: comm(warden) == COMM, 10))
        before = self.page.read_bytes()
        assert p.stdin is not None and p.stdout is not None
        p.stdin.write(b'\n')
        p.stdin.flush()
        self.assertEqual(p.stdout.readline(), b'0\n')
        self.assertEqual(self.page.read_bytes(), before)
        self.assertEqual(list(self.note.iterdir()), [])

    def test_no_program_starts_after_the_lock(self) -> None:
        """the clock is given back by the process that waited: until then every process of the phone stands still"""
        took = []
        for _ in range(15):
            p, warden = self.start()
            self.assertTrue(wait_for(lambda w=warden: comm(w) == COMM, 10))
            t0 = time.monotonic()
            os.kill(p.pid, signal.SIGKILL)
            self.assertTrue(wait_for(lambda: not self.held(), 10, 0.0005))
            took.append(time.monotonic() - t0)
        self.assertLess(sorted(took)[7], 0.03, took)   # a Python that starts first took 80 ms; the median: this machine may be busy

    def test_it_waits_for_the_page_to_itself(self) -> None:
        """two that wait for one page never read and write it at the same time: the lock is an exclusive one"""
        self.page.touch(0o600)
        fd, own = (os.open(self.page, os.O_RDONLY | os.O_CLOEXEC) for _ in range(2))
        self.addCleanup(os.close, own)
        fcntl.flock(own, fcntl.LOCK_SH)
        p = subprocess.Popen([str(worker_binary()), 'clock-hold', str(fd), '-1', str(fd), ''], pass_fds=[fd])
        os.close(fd)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.assertTrue(wait_for(lambda: comm(p.pid) == COMM, 10))
        with self.assertRaises(subprocess.TimeoutExpired):
            p.wait(0.5)
        fcntl.flock(own, fcntl.LOCK_UN)
        self.assertEqual(p.wait(10), 0)

    def test_it_writes_what_the_python_part_writes(self) -> None:
        source = re.search(r"^    WARDEN = r'''\n(.*?)^        '''$", self.RUN_PY.read_text(), re.M | re.S)
        assert source is not None
        python, rng = textwrap.dedent(source.group(1)), random.Random(7)
        h = time.clock_gettime_ns(time.CLOCK_MONOTONIC) - 10**10
        for i in range(24):
            seq, n = rng.choice([0, 1, 6, 2**32 + 1]), rng.choice([1, 4, 64, 0, 5000])
            pend = rng.choice([(0, 0), (h + rng.randrange(-10**9, 10**9), h + 7), (h + 5, 0), (0, h + 5)])
            magic = 0x3247415053544632 if i % 6 else 1
            slots = [rng.randrange(0, 10**15) for _ in range(10)]
            for slot in (0, 5):
                slots[slot], slots[slot + 1], slots[slot + 3] = n, h, h
            page = struct.pack('<Q4q10q', seq, magic, *pend, 10**9, *slots).ljust(4096, b'\0')
            ctl = bytearray(4096)
            struct.pack_into('<8I', ctl, 8, rng.randrange(2**32), rng.choice([0, 1, 3]), 5, 1, 9, 9, 2**32 - 1, 0)
            struct.pack_into('<I', ctl, 40, rng.choice([0, 1, 30, 1000, 1001]))
            with_ctl = i % 5 != 0
            got = []
            for name in ('python', 'go'):
                d = self.root / f'{i}-{name}'
                d.mkdir(mode=0o700)
                (d / 'page').write_bytes(page)
                (d / 'ctl').write_bytes(ctl)
                fds = [os.open(d / 'page', os.O_RDWR), os.open(d / 'ctl', os.O_RDWR) if with_ctl else -1, os.open(d / 'page', os.O_RDONLY)]
                argv = [sys.executable, '-I', '-S', '-c', python] if name == 'python' else [str(worker_binary()), 'clock-hold']
                done = subprocess.run([*argv, *map(str, fds), str(d)], pass_fds=[f for f in fds if f >= 0], timeout=60, capture_output=True, text=True)
                for f in fds:
                    f < 0 or os.close(f)
                note = d / 'frostline-time-page.warden.json'
                said = json.loads(note.read_text()) if note.exists() else {}
                words = list(struct.unpack_from('<Q14q', (d / 'page').read_bytes()))
                new = 5 + 5 * ((seq + 1) & 1)
                if said.get('clock'):   # the host's time now, twice: near each other, and nothing else may differ
                    host = (words[new + 1], words[new + 3])
                    words[new + 1] = words[new + 3] = 0
                    for value, clock in zip(host, (time.CLOCK_MONOTONIC, time.CLOCK_REALTIME), strict=True):
                        self.assertLess(abs(time.clock_gettime_ns(clock) - value), 60e9)
                    for word, pending in ((new + 2, pend[0]), (new + 4, pend[1])):
                        if pending <= 0:   # read off the running clock
                            self.assertGreater(words[word], 0)
                            words[word] = said['held_ns'] = 0
                said.pop('t_ns', None)
                got.append((done.returncode, done.stderr, words, (d / 'ctl').read_bytes(), said))
            self.assertEqual(got[0], got[1], (i, seq, n, pend))

    def test_what_cannot_be_written_is_said(self) -> None:
        (self.root / 'short').write_bytes(b'x' * 100)
        fd = os.open(self.root / 'short', os.O_RDONLY)
        self.addCleanup(os.close, fd)
        done = subprocess.run([str(worker_binary()), 'clock-hold', str(fd), '-1', str(fd), str(self.note)], pass_fds=[fd], timeout=60)
        self.assertEqual(done.returncode, 0)
        note = json.loads((self.note / 'frostline-time-page.warden.json').read_text())
        self.assertEqual((note['runner'], note['error']), ('gone', 'time page: 100 bytes: short'))

    def test_without_the_helper_python_waits_and_writes(self) -> None:
        p, warden = self.start(helper=False)
        self.assertIn(b'fcntl.flock', Path(f'/proc/{warden}/cmdline').read_bytes())
        os.kill(p.pid, signal.SIGKILL)
        self.assertTrue(wait_for(lambda: not self.held(), 20))

    def test_a_helper_this_machine_does_not_run_is_replaced_by_python(self) -> None:
        program = self.root / 'other-machine'
        program.write_bytes(b'\x7fELF' + bytes(60))
        program.chmod(0o755)
        p, warden = self.start(program=program)
        self.assertIn(b'fcntl.flock', Path(f'/proc/{warden}/cmdline').read_bytes())
        os.kill(p.pid, signal.SIGKILL)
        self.assertTrue(wait_for(lambda: not self.held(), 20))

    def test_a_phone_s_page_gets_the_helper(self) -> None:
        """what opens the page for a phone hands its warden the kit's helper, and keeps no descriptor of it"""
        found = re.search(r'^def frame_step_open\(.*\n(?:(?:    .*|)\n)+', self.RUN_PY.read_text(), re.M)
        assert found is not None
        fd, got = os.open(self.root / 'r.py', os.O_RDONLY | os.O_CLOEXEC), []
        page = types.SimpleNamespace(open_step_control=lambda grid_off: None, start_warden=lambda *a: got.append((*a, os.fstat(a[1]).st_ino)))
        ns: dict[str, object] = {'os': os, 'clock_helper': lambda: fd}
        exec(found.group(0), ns)
        frame_step_open = ns['frame_step_open']
        assert callable(frame_step_open)
        self.assertIs(frame_step_open(lambda: page, self.note, True), page)
        self.assertEqual(got, [(self.note, fd, (self.root / 'r.py').stat().st_ino)])
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_the_runner_takes_only_the_kit_s_helper(self) -> None:
        text = self.RUN_PY.read_text()
        ns: dict[str, object] = {'os': os, 'sys': sys, 'importlib': importlib}
        for name in ('_resident_module', 'clock_helper'):
            found = re.search(rf'^def {name}\(.*\n(?:(?:    .*|)\n)+', text, re.M)
            assert found is not None
            exec(found.group(0), ns)
        tools = self.root / 'kit/stack/tools'
        tools.mkdir(parents=True)
        helper = ns['clock_helper']
        assert callable(helper)
        with mock.patch.dict(os.environ, FROSTLINE_HOME=str(self.root / 'kit')), contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertIsNone(helper())   # a kit without any
            shutil.copy2(TOOLS / 'frostline_resident.py', tools / 'frostline_resident.py')
            shutil.copy2(worker_binary(), tools / FR.NAME)
            (tools / (FR.NAME + '.sha256')).write_text('0' * 64 + '\n')
            self.assertIsNone(helper())
            self.assertIn('digest does not match', said.getvalue())
            shutil.copy2(f'{worker_binary()}.sha256', tools / (FR.NAME + '.sha256'))
            fd = helper()
        assert isinstance(fd, int)
        self.addCleanup(os.close, fd)
        self.assertEqual(os.fstat(fd).st_ino, (tools / FR.NAME).stat().st_ino)


class ServeResume(unittest.TestCase):
    """serve.py's own resume path (the post-checks run in _finish, as after its in-process wait)."""
    def load(self):
        spec = importlib.util.spec_from_file_location('serve_resident_under_test', STACK.parents[1] / 'runtime/arm-dnssd/serve.py')
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def resume(self, event, child_cmd):
        serve = self.load()
        seen = {}
        serve._finish = lambda args, record, child, *rest: seen.update(record=record, exit=child.wait(5)) or record.update(lifecycle_complete=True)
        pid = os.posix_spawn('/bin/sh', ['sh', '-c', child_cmd], os.environ)
        with tempfile.NamedTemporaryFile('w', suffix='.json') as build:
            build.write('{}')
            build.flush()
            fd, digest = FR.seal({'kind': 'dnssd-hold-resume', 'v': 1, 'event': event, 'record': {'errors': []}, 'child_pid': pid,
                                  'before': {}, 'binary': '/x', 'socket_path': '/x', 'pid_path': '/x', 'deadline_monotonic': 0})
            args = type('A', (), {'resume_fd': fd, 'resume_sha256': digest, 'build_record': Path(build.name)})()
            serve._resident = lambda: FR
            serve._resume(args)
        return seen

    def test_terminate_records_it_and_finishes(self):
        # r3: SIGTERM (down) in the parked wait comes back as 'terminate': the same _finish, result.json written
        old = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, old)
        seen = self.resume('terminate', 'exit 0')
        self.assertIn('Terminated()', seen['record']['errors'])

    def test_sigterm_handler_raises_once(self):
        serve = self.load()
        old = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, old)
        with self.assertRaises(serve.Terminated):
            serve._on_sigterm(signal.SIGTERM, None)
        self.assertIs(signal.getsignal(signal.SIGTERM), serve._late_sigterm)   # a second one cannot cut the cleanup short
        src = (STACK.parents[1] / 'runtime/arm-dnssd/serve.py').read_text()
        self.assertIn("signal.signal(signal.SIGTERM, _on_sigterm)", src.split('def _finish')[0].split('def main')[1])

    def test_sigterm_during_the_real_finish_still_writes_result_json(self):
        # #1212 review 5: the first SIGTERM arrives while _finish stops the daemon (down racing a deadline end). Before, the
        # handler raised Terminated inside _finish: no result.json. The real _finish now notes it and writes the receipt.
        code = r'''
import os, signal, subprocess, sys, tempfile
from pathlib import Path
spec = __import__('importlib.util').util.spec_from_file_location('serve_f', sys.argv[1])
serve = __import__('importlib.util').util.module_from_spec(spec); spec.loader.exec_module(serve)
out = Path(sys.argv[2])
signal.signal(signal.SIGTERM, serve._on_sigterm)   # as main() installs it before the wait
child = subprocess.Popen(['sh', '-c', 'trap "kill -TERM %d; sleep 0.5; exit 0" TERM; while :; do sleep 0.05; done' % os.getpid()],
                         start_new_session=True)
import time; time.sleep(0.3)
(out / 'b.json').write_text('{}')
args = type('A', (), {'out': out, 'build_record': out / 'b.json', 'build_sha256': 'x', 'source_guard': out / 'b.json',
                      'preallocated_out_identity': None})()
record = {'errors': [], 'socket_ready': True, 'owned_deadline_reached': True}
serve._finish(args, record, child, {}, out / 'b.json', {'binary': {'sha256': 'x'}}, None, None)
'''
        with tempfile.TemporaryDirectory() as t:
            p = subprocess.run([sys.executable, '-B', '-c', code, str(STACK.parents[1] / 'runtime/arm-dnssd/serve.py'), t],
                               capture_output=True, text=True, timeout=30)
            self.assertTrue((Path(t) / 'result.json').exists(), p.stderr[-1500:])
            r = json.loads((Path(t) / 'result.json').read_text())
            self.assertEqual(r['exit'], 0)
            self.assertTrue(r.get('sigterm_during_finish'), r)

    def test_exited(self):
        seen = self.resume('exited', 'exit 4')
        self.assertEqual(seen['record'].get('exit'), 4)
        self.assertTrue(seen['record'].get('exited_before_deadline'))

    def test_stay_with_the_original_record_waits_in_python(self):
        serve = self.load()
        seen = {}
        serve._finish = lambda args, record, child, *rest: seen.update(record=record, exit=child.wait(5)) or record.update(lifecycle_complete=True)
        pid = os.posix_spawn('/bin/sh', ['sh', '-c', 'sleep 0.3; exit 4'], os.environ)
        with tempfile.NamedTemporaryFile('w', suffix='.json') as build:
            build.write('{}')
            build.flush()
            ofd, odigest = FR.seal({'kind': 'dnssd-hold', 'v': 1, 'record': {'errors': []}, 'child_pid': pid, 'before': {},
                                    'binary': '/x', 'socket_path': '/x', 'pid_path': '/x', 'deadline_monotonic': time.monotonic() + 20})
            fd, digest = FR.seal({'kind': 'dnssd-hold-resume', 'v': 1, 'event': 'stay', 'why': 'test', 'handoff_fd': ofd,
                                  'handoff_sha256': odigest})
            serve._resident = lambda: FR
            serve._resume(type('A', (), {'resume_fd': fd, 'resume_sha256': digest, 'build_record': Path(build.name)})())
        self.assertEqual(seen['record'].get('exit'), 4)
        self.assertEqual(seen['record'].get('errors'), [])

    def test_unusable_record_still_stops_the_daemon(self):
        # #1184 review 1 (MEASURED KeyError('record') before cleanup): no record at all -> the daemon is this PID's child
        # (kernel), it is stopped and the receipt is written with the reason. Runs in a child process: the children are its own.
        code = r'''
import importlib.util, json, os, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[2])
import frostline_resident as FR
spec = importlib.util.spec_from_file_location('serve_u', sys.argv[1]); serve = importlib.util.module_from_spec(spec); spec.loader.exec_module(serve)
seen = {}
def finish(args, record, child, before, binary, build, socket_path, pid_path):
    if child is not None and child.poll() is None:
        os.killpg(child.pid, 15)
    seen.update(errors=record['errors'], exit=child.wait(5) if child is not None else None, kids=record.get('resume_children'),
                build=build)
    record['lifecycle_complete'] = False
serve._finish = finish
serve._resident = lambda: FR
child = subprocess.Popen(['sleep', '30'], start_new_session=True)
fd, digest = FR.seal({'kind': 'dnssd-hold-resume', 'v': 1, 'event': 'stay', 'why': 'refused'})
rc = serve._resume(type('A', (), {'resume_fd': fd, 'resume_sha256': digest, 'build_record': Path('/nonexistent/build.json')})())
print(json.dumps(dict(seen, rc=rc, pid=child.pid)))
'''
        p = subprocess.run([sys.executable, '-B', '-c', code, str(STACK.parents[1] / 'runtime/arm-dnssd/serve.py'), str(TOOLS)],
                           capture_output=True, text=True, timeout=30)
        r = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(r['kids'], [r['pid']])
        self.assertEqual(r['exit'], -15)
        self.assertEqual(r['rc'], 1)
        self.assertIsNone(r['build'])
        self.assertTrue(any('unusable' in e for e in r['errors']), r['errors'])
        self.assertTrue(any('build record' in e for e in r['errors']), r['errors'])

    def test_deadline(self):
        seen = self.resume('deadline', 'sleep 0.2')
        self.assertTrue(seen['record'].get('owned_deadline_reached'))
        self.assertNotIn('exit', seen['record'])
