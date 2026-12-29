"""go-device-worker r2/r3: the runner state a parked run.py hands over (runtime/app-runner/run.py _ParkPickler,
_park_unpickle, IntegrityRevoke, the sleeping base-layer check). Loads run.py as the installed entrypoint does."""
from _names import STATE_RUN_DIR
from _scratch import scratch_dir
import argparse
import contextlib
import importlib.util
import io
import json
import os
import pickle
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from types import ModuleType, SimpleNamespace
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
REPO = TOOLS.parents[2]

# A hang guard for one case: the helper's start to the resumed runner's exit (two Python starts, two loads of run.py, the
# teardown); the cases assert outcomes, not time. MEASURED 12-10 (grace cases, slowest): 1.1-1.4 s idle; 2.4-2.65 s on a loaded
# check runner, 0.37 s of it CPU; 13.5-16.8 s under a 5 % CPU quota and 18-27 s under 3 %. The old 10 s was outlasted by both grace
# cases in a check-pool run (12-10, checkpool on 197ed3ebe).
PARK_HANG_GUARD = 30
sys.path.insert(0, str(TOOLS))
sys.dont_write_bytecode = True
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-park-state-'))


def runner():
    spec = importlib.util.spec_from_file_location('frostline_provider_runner', REPO / 'runtime/app-runner/run.py')
    mod = importlib.util.module_from_spec(spec)
    sys.modules['frostline_provider_runner'] = mod
    spec.loader.exec_module(mod)
    return mod


def handover(m, state):
    buf = io.BytesIO()
    pickle.dump({n: (p, d) for n, (p, d, _) in m._LOADED.items()}, buf, protocol=4)
    m._ParkPickler(buf).dump(state)
    return buf.getvalue()

RESUME_FAIL = r"""
import json, os, signal, subprocess, sys, time
sys.path.insert(0, os.environ['T_TOOLS'])
import frostline_resident as FR
T = os.environ['T_DIR']
kids = [subprocess.Popen(['sleep', '60'], start_new_session=True).pid,            # the kept server / device host: own groups
        subprocess.Popen(['sh', '-c', 'trap "" TERM; sleep 60 & wait'], start_new_session=True).pid]   # ignores SIGTERM
open(os.path.join(T, 'kids.json'), 'w').write(json.dumps(kids))
open(os.path.join(T, 'result.json'), 'w').write(json.dumps({'status': 'running', 'launch': {'pid': 1}}))
state = os.path.join(T, 'runner-park-1.pickle')
if os.environ.get('T_STATE') == 'wrong':
    os.close(os.open(state, os.O_WRONLY | os.O_CREAT, 0o600)); open(state, 'wb').write(b'not the state')
rec = {'kind': 'runner-resume', 'v': 1, 'event': 'generation', 'state_file': state, 'state_sha256': 'ab' * 32,
       'run_dir': T}
fd, sha = FR.seal(rec)
os.execv(sys.executable, [sys.executable, '-B', os.environ['T_RUNPY'], '--resume-fd', str(fd), '--resume-sha256', sha])
"""


def _park_L(channel: int) -> dict:
    return {'device': SimpleNamespace(pid=1, returncode=None, _pidfd=None, channel=SimpleNamespace(fileno=lambda: channel)), 'start': 0.0,
            'kept_server': SimpleNamespace(proc=SimpleNamespace(pid=2, returncode=None, _pidfd=None), argv=['x'], exec_dir='/x', prefix='/p'),
            'proc': SimpleNamespace(pid=3, ticks=0, gen=1)}


def _load_guest_policy() -> ModuleType:
    spec = importlib.util.spec_from_file_location('guest_policy_park_locks', REPO / 'runtime/arm-cpu-query/guest_policy.py')
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# a stand-in run, handed over and resumed: run.py itself, or (T_LOOP) its loop in this process
RESUMED_RUN = r"""
import argparse, hashlib, io, json, os, pickle, signal, socket, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, os.environ['T_TOOLS'])
import frostline_resident as FR
T = Path(os.environ['T_DIR'])
run = T / 'run'
prefix = T / 'prefix'
ctl = T / 'control'
for d in (run, prefix / 'frames', prefix / 'private/var/log', ctl):
    d.mkdir(parents=True, exist_ok=True)
(run / 'stdout.log').write_bytes(b'')
(run / 'stderr.log').write_bytes(b'')
(run / 'server.log').write_bytes(b'')
(T / 'app').mkdir(exist_ok=True)
hmod_path = T / 'fake_h.py'
hmod_path.write_text('''
import os, signal
from pathlib import Path
class Server:
    def stop(self):
        Path(self.exec_dir, 'kept_stopped').write_text(str(self.proc.pid))
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except OSError:
                try:
                    os.kill(self.proc.pid, signal.SIGTERM)
                except OSError:
                    pass
            try:
                self.proc.wait(timeout=5)
            except Exception:
                pass
    def __enter__(self):   # the frozen harness's own start, which the runner replaces (guest_server_patch checks its shape)
        self.log = open(os.path.join(self.exec_dir, "server.log"), "xb")
        return self
SOCKET = 'var/run/darlingserver.sock'
class Refused(Exception):
    pass
def kill_session(pid):
    pass
''')
spec = __import__('importlib.util').util.spec_from_file_location('frostline_provider_runner', os.environ['T_RUNPY'])
m = __import__('importlib.util').util.module_from_spec(spec)
sys.modules['frostline_provider_runner'] = m
spec.loader.exec_module(m)
hmod = m.load('fake_harness', hmod_path)
kept = subprocess.Popen(['sleep', '60'], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
dev = subprocess.Popen(['sleep', '60'], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
gen = subprocess.Popen(['sleep', '60'], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
mine, peer = socket.socketpair()
os.set_inheritable(mine.fileno(), True)
(T / 'pids.json').write_text(json.dumps({'kept': kept.pid, 'dev': dev.pid, 'gen': gen.pid}))
ticks = int(Path('/proc/%d/stat' % gen.pid).read_text().rsplit(')', 1)[1].split()[19])
args = argparse.Namespace(
    relaunch_requests=True, relaunch_keep_server=True, device_host=True, seconds=3600 if os.environ.get('T_LOOP') else 60,
    textinputui_input=None, full_record=False, software_display=False,
    uis_initialization=False, runtime_base_layer_cache=None,
    core_record='', core_sha256='', runtime_composition='', runtime_receipt='',
)
record = {'status': 'running', 'launch': {'pid': gen.pid, 'kept_server_pid': kept.pid, 'generations': [{'generation': 1}]}, 'steps': []}
now_m = time.monotonic()
S = {
    'SRC': Path(os.environ['T_REPO']) / 'runtime',
    'args': args, 'app': T / 'app', 'app_copy': T / 'app', 'control': ctl, 'h': hmod,
    'prefix': str(prefix), 'receipt': {'executable': 'App'}, 'record': record, 'run': run,
    'LIMITS': [], 'launch_secrets': None, 'xct': False, 'integrity': {'revoked': None, 'app_session': gen.pid},
    'seeded': {}, 'servers': [], 'snapshots': [1, 2, 3, 4], 'base_layer': None, 'dns_process': None,
    'resource_view': None, 'additions': None, 'base_layer_cache': None,
    'base_layer_module': None, 'bootstrap': None, 'build': {'artifacts': {}}, 'cache_view': None,
    'dyld_cache': None, 'dyld_cache_pending': None, 'env': {}, 'generation': 1, 'geo_dir': None,
    'guest_policy': None, 'guest_roots': [], 'nonce': '', 'plistlib': None, 'relaunch': None,
    'start': now_m, 'users': None, 'users_seed': None, 'verdict_module': None,
    'view_binding': None, 'workspace': None, 'INFRA': None, 'argv': [],
}
L = {
    'generation': 1, 'start': now_m, 'snapshots': [1, 2, 3, 4], 'servers': [], 'prev_request': None,
    'gen_start': now_m, 'policy_offset': 0, 'policy_checked': True, 'killed_app': None, 'gen_hang': False,
    'dev_app': None, 'dev_exe': 'App', 'dev_registered': set(), 'live_receipts': {}, 'gen_reg_key': None,
    'dyld_cache_pending': None, 'server_dir': run, 'asked_at': now_m - 400, 'gen_apps': {},
}
state = {
    'sleepers': [], 'S': S, 'L': L,
    'loaded': {n: (p, d) for n, (p, d, _) in m._LOADED.items()}, 'verdicts': None,
    'gen': {'pid': gen.pid, 'ticks': ticks, 'gen': 1},
    'device': {'pid': dev.pid, 'fd': mine.fileno(), 'pidfd': m.park_pidfd(dev)},
    'server': {'pid': kept.pid, 'argv': ['sleep', '60'], 'exec_dir': str(run), 'prefix': str(prefix),
               'pidfd': m.park_pidfd(kept), 'kept': True},
    'self_sha256': m.sha(os.environ['T_RUNPY']),
}
if os.environ.get('T_GRACE'):
    state.update(at='grace', grace=now_m + 2)
if os.environ.get('T_SLEEPS'):   # the core's word (hostfacts/sleep_linux.go, tellLaunchScript)
    (ctl / 'sleeps-between-calls').write_text('{}')
buf = io.BytesIO()
pickle.dump({n: (p, d) for n, (p, d, _) in m._LOADED.items()}, buf, protocol=4)
m._ParkPickler(buf).dump(state)
data = buf.getvalue()
sfile = ctl / 'runner-park-1.pickle'
fd_s = os.open(sfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd_s, 'wb') as f:
    f.write(data)
rec = {'kind': 'runner-resume', 'v': 1, 'event': os.environ['T_EVENT'],
       'state_file': str(sfile), 'state_sha256': hashlib.sha256(data).hexdigest(), 'state_bytes': len(data),
       'run_dir': str(run)}
rfd, rsha = FR.seal(rec)
if os.environ.get('T_PENDING_SIGINT'):
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
    os.kill(os.getpid(), signal.SIGINT)
if not os.environ.get('T_LOOP'):
    os.execv(sys.executable, [sys.executable, '-B', os.environ['T_RUNPY'], '--resume-fd', str(rfd), '--resume-sha256', rsha])


class Clock:   # run.py's clock, which each pass of its loop finds moved on
    ahead = 0.0

    def __getattr__(self, name):
        return getattr(time, name)

    def monotonic(self):
        return time.monotonic() + self.ahead


clock, ages, asks, moves = Clock(), [], [], [10, 20, 10, 10, 10, 0]   # s between two passes; longer than PAUSED_S is a pause of the device


def ready(S, L, grace=False):
    ages.append(round(clock.monotonic() - L['asked_at']))
    asks.append(L['relaunched'])
    if len(ages) > len(moves):
        (T / 'ages.json').write_text(json.dumps([ages, asks]))
        raise KeyboardInterrupt
    clock.ahead += moves[len(ages) - 1]
    (ctl / ('pass%d' % len(ages))).touch()   # the loop's watch of this folder wakes it
    return 'busy: test'


asked = []


def take(control):
    asked.append(1)
    return {'request': 'r', 'taken_wall': time.time(), 'body': {'app_only': True, 'app': '/a'}} if len(asked) == 6 else None


m.time, m.runner_park_ready, m.relaunch_take = clock, ready, take
m.app_only_start, m.app_only_poll = lambda *a, **k: ('requested', None), lambda *a, **k: {'cycle': None}
sys.argv = [os.environ['T_RUNPY'], '--resume-fd', str(rfd), '--resume-sha256', rsha]
m.runner_resume_main(*m.runner_resume_state())
"""


class ParkState(unittest.TestCase):
    def test_the_lab_chain_admission_flags_still_parse(self) -> None:
        """The main lab's frozen launcher chain passes --incremental-admission(-sha256) to the runner: they parse, unread."""
        parser = self.m.launch_parser(self.m.DEFAULT_CONFIG)
        args = parser.parse_args(['--core-record', 'core.json', '--core-sha256', 'a' * 64, '--app-directory', 'test.app',
                                  '--runtime-composition', 'runtime', '--runtime-receipt', 'b' * 64,
                                  '--incremental-admission', 'admission-B.json', '--incremental-admission-sha256', 'c' * 64])
        self.assertEqual(args.incremental_admission_sha256, 'c' * 64)

    def test_down_verifies_a_full_record_run_by_its_compact_form(self) -> None:
        """--full-record keeps every per-entry list in result.json (17.4 and 19.5 MB, MEASURED lab 2), over `down`'s 4 MiB
        read cap: a 20 MB record verifies by its compact form, and without that form it is refused, not read."""
        from unittest.mock import patch

        import frostline_shutdown

        parser = self.m.launch_parser(self.m.DEFAULT_CONFIG)
        required = ['--core-record', 'core.json', '--core-sha256', 'a' * 64, '--app-directory', 'test.app',
                    '--runtime-composition', 'runtime', '--runtime-receipt', 'b' * 64]
        secret = 'secret-value-0123456789'
        key = 'c' * 64
        for flags in ([], ['--full-record']):
            with self.subTest(flags=flags), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                run = state / STATE_RUN_DIR / 'r/20261127T000000Z-aaaa'
                run.mkdir(parents=True)
                prefix = str(state / 'dn-12345678/p')
                links = [f'/System/Library/{secret}/{n:06d}/' + 'x' * 800 for n in range(26679)]
                record = dict(view_cache=dict(key=key, state='reused'), resource_view=dict(
                    view_root=prefix + '/runtime-resources', base_layer_links=links,
                    view_generation=dict(key=key, home=str(state / 'protected/views' / key))))
                save = self.m.record_writer(record, parser.parse_args(required + flags), run,
                                            {'redact': [('fixture', secret)]}, lambda run=run: run)[3]
                save()
                self.assertEqual((run / 'result.json').stat().st_size > 20 * 1000 * 1000, bool(flags))
                self.assertEqual((run / 'result.compact.json').exists(), bool(flags))
                for written in run.glob('result*.json'):
                    self.assertNotIn(secret, written.read_text(), written.name)
                with patch.object(frostline_shutdown, 'mount_census', return_value=[]):
                    out = frostline_shutdown.inspect(state, dict(prefix=prefix, app_run=str(run)), run, True)
                self.assertEqual((out['cleanup_verified'], out['errors']), (True, []))
                if flags:   # an aliased or broken compact record never falls back to the full one
                    compact = run / 'result.compact.json'
                    for damage in (lambda c=compact, r=run: c.symlink_to(r / 'result.json'), lambda c=compact: c.write_text('{')):
                        compact.unlink()
                        damage()
                        with patch.object(frostline_shutdown, 'mount_census', return_value=[]):
                            out = frostline_shutdown.inspect(state, dict(prefix=prefix, app_run=str(run)), run, True)
                        self.assertFalse(out['cleanup_verified'])
                    compact.unlink()   # only the 20 MB record is left: over the cap, so refused
                    with patch.object(frostline_shutdown, 'mount_census', return_value=[]):
                        out = frostline_shutdown.inspect(state, dict(prefix=prefix, app_run=str(run)), run, True)
                    self.assertEqual((out['cleanup_verified'], out['errors']),
                                     (False, ['run-receipt-or-cache-identity-unverified']))

    def test_parking_reports_which_session_requirement_is_missing(self) -> None:
        from unittest.mock import patch
        mod = runner()
        active = {'kept_server': object(), 'device': object()}
        app = {'args': SimpleNamespace(relaunch_requests=True, no_park=False)}
        no_relaunch = {'args': SimpleNamespace(relaunch_requests=False, no_park=False)}
        self.assertEqual(mod.runner_park_ready(app, {}), 'busy: the app is starting')   # no device host: no reason to stay, only no app yet
        self.assertIn('omit norelaunch', mod.runner_park_ready(no_relaunch, active))
        self.assertIn('XCTest', mod.runner_park_ready(dict(app, xct=True), active))
        every = mod.runner_park_ready(dict(app, xct=True, launch_secrets={'env': {'K': 'v'}}), {})
        self.assertEqual([part.split()[0] for part in every.split('; ')], ['XCTest', 'launch'])
        with patch.object(mod, '_park_threads_idle', return_value=None) as threads_idle:
            self.assertIsNone(mod.runner_park_ready(app, active, grace=True))
            threads_idle.assert_called_once_with(app)

    def setUp(self):
        env = mock.patch.dict(os.environ, {'FROSTLINE_HOME': str(TOOLS.parents[1])})   # the kit root: stack/tools under it
        env.start()
        self.addCleanup(env.stop)
        self.m = runner()
        self.blc = self.m.load('runtime_base_layer_cache', REPO / 'runtime/ui-runtime-inputs/base_layer_cache.py')

    def test_parking_off_is_named_by_its_switch_before_any_other_reason(self) -> None:
        """variant nopark (the caller's) and /etc/frostline/park (the box admin's): the runner stays and says which; an XCTest
        run or a session that is not idle yet is named by the switch, not the other reason"""
        from unittest.mock import patch
        mod = runner()
        active = {'kept_server': object(), 'device': object()}
        nopark = {'args': SimpleNamespace(relaunch_requests=True, no_park=True), 'xct': True}
        app = {'args': SimpleNamespace(relaunch_requests=True, no_park=False)}
        self.assertEqual(mod.runner_park_ready(nopark, {}), 'parking off (variant nopark)')
        with patch.object(mod, '_resident_module', return_value=SimpleNamespace(park_box_off=lambda: 'parking off (admin)')):
            self.assertEqual([mod.runner_park_ready(app, {}), mod.runner_park_ready(app, active, grace=True)],
                             ['parking off (admin)'] * 2)
        args = mod.launch_parser(mod.DEFAULT_CONFIG).parse_args
        base = ['--core-record', 'c.json', '--core-sha256', 'a' * 64, '--app-directory', 't.app', '--runtime-composition', 'r',
                '--runtime-receipt', 'b' * 64]
        self.assertEqual([args(base).no_park, args(base + ['--no-park']).no_park], [False, True])

    def test_an_adopted_child_takes_popen_s_signals(self) -> None:
        """after a resume a carried Popen is an AdoptedChild: every Popen call the runner makes on a child works on it, through
        the pidfd the park carried, which closes when the child is reaped"""
        from unittest.mock import patch
        FR = self.m._resident_module_any()
        for name in ('poll', 'wait', 'send_signal', 'terminate', 'kill'):
            self.assertTrue(callable(getattr(FR.AdoptedChild, name, None)), name)
        for stop, sig in (('terminate', 15), ('kill', 9), ('send_signal', 2)):
            child = subprocess.Popen(['sleep', '30'])
            self.addCleanup(lambda c=child: c.poll() is None and (c.kill(), c.wait()))
            fd = os.pidfd_open(child.pid)
            adopted = FR.AdoptedChild(child.pid, pidfd=fd)
            getattr(adopted, stop)(*((sig,) if stop == 'send_signal' else ()))
            self.assertEqual(adopted.wait(timeout=10), -sig, stop)
            self.assertRaises(OSError, os.fstat, fd)   # closed on reap
            with patch.object(FR.signal, 'pidfd_send_signal') as sent, patch.object(FR.os, 'kill') as kill:
                adopted.send_signal(15)   # ended: nothing is signalled
            sent.assert_not_called()
            kill.assert_not_called()

    def test_an_adopted_child_never_signals_a_reused_pid(self) -> None:
        """the pidfd pins the process the park carried: when it has been reaped and its number names another process (a
        live child of this process here, as a reuse would), at adoption or after, that process is never signalled or reaped"""
        FR = self.m._resident_module_any()
        gone = subprocess.Popen(['true'])
        fd = os.pidfd_open(gone.pid)   # opened at the park, while it was unreaped
        gone.wait(timeout=10)   # reaped elsewhere: the adopted object does not know
        other = subprocess.Popen(['sleep', '30'])
        self.addCleanup(lambda: other.poll() is None and (other.kill(), other.wait()))
        adopted = FR.AdoptedChild(other.pid, pidfd=fd)   # the number names the other process at adoption
        adopted.terminate()
        adopted.kill()
        self.assertEqual(adopted.poll(), 0)
        self.assertRaises(OSError, os.fstat, fd)
        time.sleep(0.3)
        self.assertIsNone(other.poll(), 'the process now at the number was signalled or reaped')

    def test_a_child_with_no_pidfd_is_never_signalled(self) -> None:
        """adopted without a pidfd from the park, a child is polled and waited for, and a signal is refused with one line"""
        import contextlib
        FR = self.m._resident_module_any()
        other = subprocess.Popen(['sleep', '30'])
        self.addCleanup(lambda: other.poll() is None and (other.kill(), other.wait()))
        adopted = FR.AdoptedChild(other.pid)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            adopted.terminate()
            adopted.kill()
            adopted.send_signal(2)
        self.assertIsNone(adopted.poll())
        time.sleep(0.3)
        self.assertIsNone(other.poll(), 'an unverified PID was signalled')
        self.assertEqual(err.getvalue().count('refused: no pidfd from the park pins it'), 1, err.getvalue())

    def test_the_park_carries_only_its_pidfds_and_none_stays_open(self) -> None:
        """a park makes only the pidfds it carries inheritable (one per live, verified child); the runner adopts each, and each
        closes when its child is reaped: the runner's open fds come back to what they were"""
        m = self.m
        FR = m._resident_module_any()

        def fds() -> dict[int, bool]:
            return {int(n): os.get_inheritable(int(n)) for n in os.listdir('/proc/self/fd') if self._fd_alive(int(n))}
        before = fds()
        live, plain = subprocess.Popen(['sleep', '30']), subprocess.Popen(['sleep', '30'])
        for c in (live, plain):
            self.addCleanup(lambda c=c: c.poll() is None and (c.kill(), c.wait()))
        verified = FR.AdoptedChild(plain.pid, pidfd=os.pidfd_open(plain.pid))
        unverified = FR.AdoptedChild(live.pid)
        reaped = FR.AdoptedChild(1, returncode=-9)
        m._PARK_PIDFDS.clear()
        data = handover(m, {'S': {'kids': [live, verified, unverified, reaped]}, 'sleepers': []})
        carried = list(m._PARK_PIDFDS)
        self.assertEqual(len(carried), 2, 'one per live verified child: the Popen and the adopted one with a pidfd')
        new = {fd: inh for fd, inh in fds().items() if fd not in before}
        self.assertEqual({fd for fd, inh in new.items() if inh}, set(carried), 'only the carried pidfds lose CLOEXEC')
        m._PARK_PIDFDS.clear()   # the exec hands them to the resumed image, which adopts them
        kids = m._park_unpickle(data)['S']['kids']
        self.assertEqual([k._pidfd for k in kids[:2]], carried)
        self.assertEqual([k._pidfd for k in kids[2:]], [None, None])
        self.assertFalse([fd for fd in carried if os.get_inheritable(fd)], 'adopted pidfds are private again')
        for k in kids[:2]:
            k.kill()
            self.assertEqual(k.wait(timeout=10), -9)
        verified.poll()   # the original's own pidfd closes too: its child was reaped through the copy
        live.wait(timeout=10)
        plain.wait(timeout=10)
        self.assertEqual(fds(), before)

    @staticmethod
    def _fd_alive(fd: int) -> bool:
        try:
            os.fstat(fd)
            return True
        except OSError:
            return False

    def test_round_trip_keeps_identity_children_and_revoke(self):
        m = self.m
        record = {'steps': [], 'runtime_base_layer_cache': {'background': {'state': 'deferred'}}}
        integrity = {'revoked': None, 'app_session': None}
        child = subprocess.Popen(['sleep', '30'])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        adopted = m._resident_module_any().AdoptedChild(child.pid)   # r3 live: a child adopted on an earlier resume
        reaped = m._resident_module_any().AdoptedChild(1)
        reaped.returncode = -9
        state = {'S': {'record': record, 'integrity': integrity, 'path': Path('/x/y'), 'base_layer_cache': self.blc,
                       'kids': [child, adopted, reaped]},
                 'sleepers': [{'status': record['runtime_base_layer_cache']['background'],
                               'revoke': m.IntegrityRevoke(integrity, record), 'custody_path': Path('/x/c'),
                               'wake_monotonic': 1.0, 'recheck_s': 3600.0, 'record': {}, 'directory': '/x'}]}
        back = m._park_unpickle(handover(m, state))
        S = back['S']
        self.assertIs(back['sleepers'][0]['status'], S['record']['runtime_base_layer_cache']['background'])
        rv = back['sleepers'][0]['revoke']
        self.assertIs(rv.record, S['record'])
        self.assertIs(rv.integrity, S['integrity'])
        self.assertEqual([k.pid for k in S['kids']], [child.pid, child.pid, 1])
        self.assertEqual(S['kids'][2].returncode, -9)   # reaped before: never waited for again
        self.assertIsNone(S['kids'][1].poll())
        self.assertTrue(hasattr(S['base_layer_cache'], 'rearm'))
        self.assertEqual(S['path'], Path('/x/y'))

    def test_a_verdict_store_in_use_goes_over_as_data_and_reopens(self) -> None:
        """PARK-PICKLE: every launch passes --verdict-cache, and since #1669 its content table held a lock and, after one lookup, a
        sqlite3 connection, so every park was refused. The store crosses as data; a verdict from before the park is a hit after it."""
        m = self.m
        V = m.load('runtime_verdicts', REPO / 'runtime/ui-runtime-inputs/verdicts.py')
        root = Path(scratch_dir(prefix='fl-park-verdicts-'))
        (root / 'store').mkdir(mode=0o700)
        (root / 'f').write_text('x' * 4096)
        with mock.patch.object(V, 'RACY_S', -1.0):   # a file written now counts as settled
            store = V.Store(root / 'store', [])
            dev = (root / 'f').stat().st_dev
            store._types[(os.major(dev), os.minor(dev))] = 'ext4'   # verdicts are kept on local file systems only (a test box's /tmp may be zfs)
            digest = store.sha(root / 'f')
            self.assertEqual(store.recorded, 1)
            store.flush()
            store.sha(root / 'f')   # a lookup: the table's connection is open
            self.assertIsNotNone(store._files._db)
            back = m._park_unpickle(handover(m, {'verdicts': store}))['verdicts']
            self.assertEqual(type(back).__qualname__, 'Store')
            self.assertEqual((back._new, back._files._db), ({}, None))   # flushed before: the hit below is the table's
            self.assertEqual((back.sha(root / 'f'), back.hits), (digest, store.hits + 1))   # reopened on use, the verdict is there
            self.assertIsNotNone(back._files._db)
            fanout = self.blc._RevokeFanout(None)   # the same rule for the base layer's shared revoke (its own __getstate__)
            self.assertEqual(m._park_unpickle(handover(m, {'f': fanout}))['f'].callbacks, [])

    def test_the_handed_over_record_counts_its_parks(self) -> None:
        # PARK-PICKLE 12-13 lab 5: the count was set after the state was pickled, so the runner execed back counted from 0 and
        # every park said parks 1
        m = self.m
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        counted = []

        class Worker:
            def inherited_fds(self) -> list[int]:
                return []

            def park(self, personality: str, rec: dict, *args: object, **kwargs: object) -> str:
                counted.append(m._park_unpickle(Path(rec['state_file']).read_bytes())['S']['record']['runner_park']['parks'])
                return 'stayed'

        S = {'record': {}, 'run': tmp, 'control': tmp, 'prefix': tmp, 'args': argparse.Namespace(seconds=60), 'save': lambda: None}
        L = {'device': SimpleNamespace(pid=1, returncode=None, _pidfd=None, channel=SimpleNamespace(fileno=lambda: r)), 'start': 0.0,
             'kept_server': SimpleNamespace(proc=SimpleNamespace(pid=2, returncode=None, _pidfd=None), argv=['x'], exec_dir='/x', prefix='/p'),
             'proc': SimpleNamespace(pid=3, ticks=0, gen=1)}
        for _ in range(2):
            self.assertEqual(m._runner_park(S, L, Worker(), [], grace=5.0), 'stayed')
        self.assertEqual(counted, [1, 2])

    def park_with_caches(self, late: str | None = None) -> tuple[dict, dict, Path]:
        """one park of a run that has map caches in its home, LATE written in the second of the park:
        (what the helper gets, the state that was handed over, the device's store)"""
        m = self.m
        top = Path(scratch_dir(prefix='fl-park-caches-'))
        home, store = top / 'home', top / 'store'
        tiles = home / m.DEVICE_CACHES['geod']
        for d in (tiles, store):
            d.mkdir(parents=True)
        (tiles / 'old').write_text('an old tile')
        minute_ago = time.time() - 60
        os.utime(tiles / 'old', (minute_ago, minute_ago))
        if late:
            (tiles / late).write_text('a tile of this second')
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        got: list[tuple[dict, dict]] = []

        class Worker:
            def inherited_fds(self) -> list[int]:
                return []

            def park(self, personality: str, rec: dict, *args: object, **kwargs: object) -> str:
                got.append((rec, m._park_unpickle(Path(rec['state_file']).read_bytes())))
                return 'stayed'

        S = {'record': {}, 'run': top, 'control': top, 'prefix': top, 'args': argparse.Namespace(seconds=60), 'save': lambda: None,
             'users': home, 'geo_dir': store}
        self.assertEqual(m._runner_park(S, dict(_park_L(r), asked_at=123.5), Worker(), []), 'stayed')
        return *got[0], store

    def test_a_park_saves_the_caches_and_gives_their_folders_to_the_helper(self) -> None:
        t0 = time.time()
        rec, state, store = self.park_with_caches()
        self.assertEqual((store / 'geod/old').read_text(), 'an old tile', '`down` ends a parked runner without a save')
        self.assertEqual(rec['caches']['folders'], [str(p) for p in self.m.DEVICE_CACHES.values()])
        self.assertTrue(rec['caches']['home'].endswith('/home'))
        self.assertTrue(t0 <= rec['caches']['saved_unix'] <= time.time(), rec['caches'])
        self.assertEqual(state['L']['asked_at'], 123.5, 'when somebody last asked for the app goes along')

    def test_a_park_whose_save_left_a_file_says_so_to_the_helper(self) -> None:
        # the reader of #135: the save skips a file younger than 2 s for the next save, and a parked runner has none by itself
        rec, _, store = self.park_with_caches(late='late')
        self.assertEqual(sorted(p.name for p in (store / 'geod').iterdir()), ['old'])
        self.assertEqual(rec['caches']['saved_unix'], 0)

    def test_a_save_says_when_it_left_something(self) -> None:
        m = self.m
        top = Path(scratch_dir(prefix='fl-park-left-'))
        tiles, store = top / 'home' / m.DEVICE_CACHES['geod'], top / 'store'
        for d in (tiles, store):
            d.mkdir(parents=True)
        (tiles / 'a').write_text('x')
        minute_ago = time.time() - 60
        os.utime(tiles / 'a', (minute_ago, minute_ago))

        def left(**limits: float) -> bool:
            out: list[bool] = []
            with mock.patch.dict(vars(m), {'DEVICE_CACHE_MAX_DEPTH': 8, **limits}):
                m.geo_caches(top / 'home', store, seed=False, left=out)
            return bool(out)
        self.assertTrue(left(DEVICE_CACHE_MAX_SECONDS=-1.0), 'cut off by its time')
        self.assertTrue(left(DEVICE_CACHE_MAX_BYTES=0), 'cut off by its bytes')
        self.assertFalse(left(DEVICE_CACHE_QUOTA=0), 'a store that is full takes it at no later save either')
        self.assertFalse(left(), 'all of it saved')
        self.assertFalse(left(), 'nothing new')
        (tiles / 'a').write_text('xy')
        self.assertTrue(left(), 'a file of this second')

    def test_the_loop_counts_a_relaunch_and_a_pause_as_asked(self) -> None:
        # 10 s later the same; 20 s between two passes is a pause of the whole device; the fourth pass after it takes a relaunch
        ages, relaunched = self.loop_ages()
        self.assertEqual([a // 10 for a in ages], [40, 41, 0, 1, 2, 0, 0], ages)
        self.assertEqual(relaunched, [False] * 5 + [True] * 2, 'a pause is a start, not a relaunch')

    def test_the_loop_counts_no_sleep_between_calls_as_asked(self) -> None:
        # the same loop in a device that the core puts to sleep between calls: the gap is a sleep, and the runner still comes to rest
        ages, relaunched = self.loop_ages(T_SLEEPS='1')
        self.assertEqual([a // 10 for a in ages], [40, 41, 43, 44, 45, 0, 0], ages)
        self.assertEqual(relaunched, [False] * 5 + [True] * 2)

    def loop_ages(self, **more: str) -> tuple[list[int], list[bool]]:
        # run.py's own loop, resumed 400 s after somebody last asked; each number is that age as a pass of the loop judges it
        t = Path(scratch_dir(prefix='fl-park-loop-'))
        (t / 'helper.py').write_text(RESUMED_RUN)
        env = dict(os.environ, T_DIR=str(t), T_TOOLS=str(TOOLS), T_REPO=str(REPO), T_RUNPY=str(REPO / 'runtime/app-runner/run.py'),
                   FROSTLINE_HOME=str(TOOLS.parents[1]), T_EVENT='generation', T_LOOP='1', **more)
        try:
            with open(t / 'out', 'w') as out:
                subprocess.run([sys.executable, '-B', str(t / 'helper.py')], env=env, stdout=out, stderr=out, timeout=PARK_HANG_GUARD, check=False)
            self.assertTrue((t / 'ages.json').exists(), (t / 'out').read_text()[-2000:])
            ages, relaunched = json.loads((t / 'ages.json').read_text())
            return ages, relaunched
        finally:
            for pid in json.loads((t / 'pids.json').read_text()).values():
                with contextlib.suppress(OSError):
                    os.killpg(pid, 9)

    def test_a_park_refusal_is_named_in_the_record_and_in_status(self) -> None:
        """PARK-PICKLE: the refusal was one stderr line. It is in result.json and in the host-owned control folder, whose copy
        `frostline status` shows; a link planted at its name is not followed."""
        from frostline_commands import status as ST
        control = Path(scratch_dir(prefix='fl-park-note-'))
        S = {'record': {}, 'control': control}
        self.m.runner_park_note(S, parked=False, stays="state: TypeError(\"cannot pickle 'sqlite3.Connection' object\")")
        self.m.runner_park_note(S, parks=1, parked=True, stays=None)
        self.m.runner_park_note(S, parked=False, resumed='generation', stays=None)
        self.assertEqual({k: S['record']['runner_park'][k] for k in ('parks', 'parked', 'resumed')}, {'parks': 1, 'parked': False, 'resumed': 'generation'})
        from frostline_commands.host import Host
        host = Host({'control_dir': lambda run: (os.open(control, os.O_RDONLY | os.O_DIRECTORY), control)})
        self.assertEqual(ST.runner_park(host, {'app_run': '/r/x'}), S['record']['runner_park'])
        said = io.StringIO()
        with mock.patch.dict(self.m.RUNNER_PARK, why=None), contextlib.redirect_stderr(said):
            for why in (None, 'busy: the app is starting', 'busy: the app is starting', 'launch secrets'):
                self.m.runner_park_stays(S, why)
                self.assertEqual(ST.runner_park(host, {'app_run': '/r/x'})['stays'], why)   # the five quiet minutes too
        self.assertEqual(said.getvalue(), 'frostline-resident: runner stays in Python: launch secrets\n', 'what goes away by itself is not logged')
        (control / 'runner-park.json').unlink()
        (control / 'runner-park.json').symlink_to(control / 'elsewhere.json')
        (control / 'elsewhere.json').write_text('{"parked": true}')
        with self.assertRaises(OSError):   # status leaves the field out
            ST.runner_park(host, {'app_run': '/r/x'})

    def test_no_class_a_runner_can_hand_over_holds_process_resources(self) -> None:
        """PARK-PICKLE guard, whatever variant built the state: an object of run.py's or a module it loads goes over by its
        attributes, so a class that keeps a lock, a connection or a thread primitive defines its own data-only __getstate__ and
        __setstate__. The frame-step worker never crosses: its page is busy while a take runs."""
        import ast
        never_parked = {('run.py', 'FrameStep'),
                        ('base_layer_cache.py', '_Pacer')}   # the last lives in a custody walk's forked workers only
        held = ('Lock', 'RLock', 'Condition', 'Event', 'Semaphore', 'BoundedSemaphore', 'connect', 'socket', 'open')
        missing = []
        for path in [REPO / 'runtime/app-runner/run.py', *sorted((REPO / 'runtime/ui-runtime-inputs').glob('*.py'))]:
            if path.name.startswith('test_'):
                continue
            for cls in ast.walk(ast.parse(path.read_text())):
                if not isinstance(cls, ast.ClassDef) or (path.name, cls.name) in never_parked:
                    continue
                methods = {f.name for f in cls.body if isinstance(f, ast.FunctionDef)}
                keeps = any(isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                            and getattr(n.value.func, 'attr', getattr(n.value.func, 'id', None)) in held
                            and any(isinstance(t, ast.Attribute) and getattr(t.value, 'id', None) == 'self'
                                    for t in ast.walk(ast.Tuple(elts=n.targets)))
                            for f in cls.body if isinstance(f, ast.FunctionDef) and f.name == '__init__' for n in ast.walk(f))
                if keeps and not {'__getstate__', '__setstate__'} <= methods:
                    missing.append(f'{path.name} {cls.name}')
        self.assertEqual(missing, [])

    def test_cache_hit_record_survives_the_handover_and_its_post_check(self):
        # #1212 review 1: a cache hit returns base_layer_cache._LazyEntries (a dict subclass whose entries load on first use);
        # the handover must keep its mapping and lazy entries, and the production after() must accept the record it brings back
        m, blc = self.m, self.blc
        root = Path(scratch_dir(prefix='fl-park-lazy-'))
        layer, cache = root / 'layer', root / 'cache'
        (layer / 'RuntimeRoot' / 'a').mkdir(parents=True)
        (layer / 'RuntimeRoot' / 'a' / 'f').write_text('x')
        (layer / 'receipt.json').write_text('{}')
        (layer / 'inventory.jsonl.xz').write_bytes(b'')
        mod_path = root / 'base_layer.py'
        mod_path.write_text('def verify(directory, digest):\n'
                            '    return {"directory": str(directory), "receipt_sha256": digest, "stat_digest": "s1", "entries": [1, 2]}\n'
                            'def after(record):\n'
                            '    return dict(record, unchanged_after=True)\n')
        module = m.load('fake_base_layer', mod_path)
        with mock.patch.object(blc, '_background', lambda *a, **k: False):
            first, info1 = blc.verify(module, mod_path, layer, 'd' * 64, cache)
            hit, info2 = blc.verify(module, mod_path, layer, 'd' * 64, cache)
        self.assertEqual((info1['cache'], info2['cache']), ('miss', 'hit'))
        self.assertIsInstance(hit, blc._LazyEntries)
        back = m._park_unpickle(handover(m, {'S': {'base_layer': hit}}))['S']['base_layer']
        self.assertEqual(type(back).__qualname__, '_LazyEntries')   # the resumed runner's own load of the module
        self.assertEqual(dict(back), dict(hit))
        self.assertNotIn('entries', dict.keys(back))   # still lazy after the trip
        self.assertEqual(back['entries'], [1, 2])
        done = blc.after(module, mod_path, back, cache)
        self.assertEqual(done['directory'], str(layer))
        self.assertTrue(done['unchanged_after'])

    def resume_fails(self, **env):
        t = Path(scratch_dir(prefix='fl-park-fail-'))
        (t / 'helper.py').write_text(RESUME_FAIL)
        e = dict(os.environ, T_DIR=str(t), T_TOOLS=str(TOOLS), T_RUNPY=str(REPO / 'runtime/app-runner/run.py'),
                 FROSTLINE_HOME=str(TOOLS.parents[1]), **env)
        with open(t / 'out', 'w+') as out, open(t / 'err', 'w+') as err:
            p = subprocess.run([sys.executable, '-B', str(t / 'helper.py')], env=e, stdout=out, stderr=err, timeout=60)
        p.stdout, p.stderr = (t / 'out').read_text(), (t / 'err').read_text()
        kids = json.loads((t / 'kids.json').read_text())
        for k in kids:   # ended and reaped by the runner (a process that exits leaves no zombie to us: gone from /proc)
            self.assertFalse(Path('/proc/%d' % k).exists() and open('/proc/%d/stat' % k).read().rsplit(')', 1)[1].split()[0] != 'Z',
                             (k, p.stderr[-2000:]))
        res = json.loads((t / 'result.json').read_text())
        return p, res

    def test_resume_without_its_state_file_ends_the_children_and_writes_the_receipt(self):
        # #1212 review 2: before, a missing state file raised in main() before anything owned the children or wrote result.json
        p, res = self.resume_fails()
        self.assertEqual(p.returncode, 1, p.stderr[-2000:])
        self.assertEqual(res['status'], 'blocked')
        self.assertTrue(res['resume_failed'])
        self.assertEqual(len(res['resume_stopped_children']), 2)
        self.assertIn('cannot resume', p.stderr)

    def test_resume_with_a_changed_state_file_ends_the_children_and_writes_the_receipt(self):
        p, res = self.resume_fails(T_STATE='wrong')
        self.assertEqual(p.returncode, 1, p.stderr[-2000:])
        self.assertEqual(res['status'], 'blocked')
        self.assertIn('digest', res['error'])

    @staticmethod
    def frozen_harness() -> "SimpleNamespace":
        """a harness module whose Server starts as the frozen copy does (server.log opened by path), as guest_server_patch expects"""
        class Server:
            exec_dir = ''

            def __enter__(self) -> "Server":
                self.log = open(os.path.join(self.exec_dir, "server.log"), "xb")
                return self
        return SimpleNamespace(Server=Server, SOCKET='var/run/darlingserver.sock', Refused=RuntimeError)

    def test_a_stay_latches_the_run_in_python(self):
        # #1212 review 2: a 'stay' (the worker failed) must not park the same, still eligible generation again
        m = self.m
        S = {'record': {}, 'args': mock.Mock(), 'run': Path('/x'), 'prefix': '/p', 'launch_secrets': None, 'LIMITS': [],
             'h': self.frozen_harness()}   # the harness, its Server patched again on resume
        seen = {}
        with mock.patch.object(m, 'record_writer', return_value=(None, None, None, lambda: None)), \
                mock.patch.object(m, '_generations', lambda S: seen.update(ready=m.runner_park_ready(S, {}))), \
                mock.patch.object(m, '_runner_end', lambda S: None), \
                mock.patch.dict(m.RUNNER_PARK, {'latched': None}):
            m.runner_resume_main({'S': S, 'verdicts': None}, {'event': 'stay', 'why': 'panic: test'})
        self.assertEqual(seen['ready'], 'go worker failed: panic: test')

    def test_the_runner_lock_crosses_a_park_and_is_private_again_on_resume(self) -> None:
        # 12-07: retention reads a free runner.lock as a runner gone; the Go worker the runner execs in place, and the runner it
        # execs back, must hold it too, and no child of theirs may
        m = self.m
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        lock = os.open(os.path.join(tmp, 'runner.lock'), os.O_WRONLY | os.O_CREAT | os.O_CLOEXEC, 0o600)
        import fcntl
        fcntl.flock(lock, fcntl.LOCK_EX)   # as take_runner_lock holds it: how the park finds it
        r, w = os.pipe()
        for fd in (lock, r, w):
            self.addCleanup(os.close, fd)
        seen = {}

        class Worker:
            def inherited_fds(self) -> list[int]:
                return []

            def park(self, *args: object, **kwargs: object) -> str:
                seen['lock'] = os.get_inheritable(lock)
                return 'stayed'

        S = {'record': {}, 'run': Path(tmp), 'control': tmp, 'prefix': tmp, 'args': argparse.Namespace(seconds=60), 'save': lambda: None,
             'runner_lock': lock}
        L = {'device': SimpleNamespace(pid=1, returncode=None, _pidfd=None, channel=SimpleNamespace(fileno=lambda: r)), 'start': 0.0,
             'kept_server': SimpleNamespace(proc=SimpleNamespace(pid=2, returncode=None, _pidfd=None), argv=['x'], exec_dir='/x', prefix='/p'),
             'proc': SimpleNamespace(pid=3, ticks=0, gen=1)}
        self.assertEqual(m._runner_park(S, L, Worker(), [], grace=5.0), 'stayed')
        self.assertTrue(seen['lock'], 'inheritable across the exec')
        self.assertFalse(os.get_inheritable(lock), 'private again once the park did not happen')
        os.set_inheritable(lock, True)   # as the runner execed back finds it
        S = {'record': {}, 'args': mock.Mock(), 'run': Path(tmp), 'prefix': '/p', 'launch_secrets': None, 'LIMITS': [], 'runner_lock': lock,
             'park_fds': [lock]}
        with mock.patch.object(m, 'record_writer', return_value=(None, None, None, lambda: None)), \
                mock.patch.object(m, '_generations', lambda S: None), mock.patch.object(m, '_runner_end', lambda S: None):
            m.runner_resume_main({'S': S, 'verdicts': None}, {'event': 'generation'})
        self.assertFalse(os.get_inheritable(lock))

    def test_a_park_hands_over_every_lock_the_runner_holds_and_a_concurrent_sweep_keeps_its_folder(self) -> None:
        # PARK-LOCKS 12-13 (lab 5): the DisplayHost copy's .lock was not in the park's hand list, the exec dropped it, and the next
        # launch's sweep_bootstrap_dirs removed the parked run's DisplayHost. The park reads the held locks from the kernel: an
        # exclusive and a shared flock and an OFD lock all cross, an fd without a lock does not; while the process holding them
        # lives a sweep leaves the folder, and once it is gone the folder goes.
        import fcntl
        m = self.m
        gp = _load_guest_policy()
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        folder = root / (gp.BOOTSTRAP_PREFIX + 'parked')
        folder.mkdir()
        boot = gp.hold_bootstrap_dir(str(folder))
        shared = os.open(root / 'lease', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        fcntl.flock(shared, fcntl.LOCK_SH)
        ofd = os.open(root / 'ofd', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        fcntl.fcntl(ofd, fcntl.F_OFD_SETLK, struct.pack('hhqqi', fcntl.F_WRLCK, 0, 0, 0, 0))   # the whole file
        plain = os.open(root / 'plain', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        live = open(root / '.sr-live-0123abcd', 'a')   # noqa: SIM115 - held for the run, as run.py's attach_stable holds it
        fcntl.flock(live, fcntl.LOCK_SH)
        self.addCleanup(live.close)
        self.enterContext(mock.patch.dict(m.__dict__, _STABLE_LIVE_LOCKS=[live]))
        r, w = os.pipe()
        fds = {'boot': boot, 'shared': shared, 'ofd': ofd, 'plain': plain}
        for fd in (r, w):
            self.addCleanup(os.close, fd)
        seen, worker = {}, []

        class Worker:
            def inherited_fds(self) -> list[int]:
                return []

            def park(self, *args: object, **kwargs: object) -> str:
                seen.update({k: os.get_inheritable(fd) for k, fd in fds.items()}, live=os.get_inheritable(live.fileno()))
                # the exec's stand-in: a process holding what the exec keeps, while this one lets its own copies go
                worker.append(subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], close_fds=False))
                return 'stayed'

        S = {'record': {}, 'run': root, 'control': str(root), 'prefix': str(root), 'args': argparse.Namespace(seconds=60),
             'save': lambda: None, 'bootstrap_lock': boot, 'dyld_cache_leases': [shared, ofd]}
        try:
            self.assertEqual(m._runner_park(S, _park_L(r), Worker(), [], grace=5.0), 'stayed')
        finally:
            for fd in fds.values():
                os.close(fd)   # this process's copies go; the stand-in for the parked worker holds the kept ones
        self.addCleanup(worker[0].wait)
        self.addCleanup(worker[0].kill)
        self.assertEqual(seen, {'boot': True, 'shared': True, 'ofd': True, 'plain': False, 'live': True})
        self.assertIn('park_fds', m._PARK_S_KEYS, 'the runner execed back makes them private again')
        self.assertEqual(gp.sweep_bootstrap_dirs(str(root), grace_s=0), [], 'a concurrent launch keeps the parked folder')
        self.assertTrue((folder / '.lock').exists())
        worker[0].kill()
        worker[0].wait()
        self.assertEqual(gp.sweep_bootstrap_dirs(str(root), grace_s=0), [folder.name], 'the run ended: its folder goes')

    def test_a_lock_outside_the_park_set_refuses_the_park_by_its_path(self) -> None:
        # PARK-LOCKS: carrying every held lock would also carry one taken by accident (a store or cache lock held a moment
        # before the park would then stall every other run for the whole park): the set is named, anything else refuses
        import fcntl
        m = self.m
        self.assertEqual(m._PARK_LOCKS, ('runner_lock', 'dyld_cache_leases', 'bootstrap_lock', 'park_fds'), 'a new carried lock is a decision')
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        runner = os.open(root / 'runner.lock', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        stray = os.open(root / 'store.lock', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        r, w = os.pipe()
        for fd in (runner, stray, r, w):
            self.addCleanup(os.close, fd)
        fcntl.flock(runner, fcntl.LOCK_EX)
        fcntl.flock(stray, fcntl.LOCK_EX)

        class Worker:
            def inherited_fds(self) -> list[int]:
                return []

            def park(self, *args: object, **kwargs: object) -> str:
                raise AssertionError('parked with a lock outside the set')

        S = {'record': {}, 'run': root, 'control': str(root), 'prefix': str(root), 'args': argparse.Namespace(seconds=60),
             'save': lambda: None, 'runner_lock': runner}
        self.assertEqual(m._runner_park(S, _park_L(r), Worker(), [], grace=5.0), f'a lock outside the park set: {root / "store.lock"}')
        self.assertFalse(os.get_inheritable(runner) or os.get_inheritable(stray), 'nothing was handed over')

    def test_a_resumed_runner_adopts_its_locks_without_taking_them_again(self) -> None:
        # PARK-LOCKS: the runner execed back makes the inherited locks private and never takes them again (a second open of the
        # folder's .lock would block on its own lock); the lock goes with the process, and the next launch's sweep takes the folder
        m = self.m
        gp = _load_guest_policy()
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        folder = root / (gp.BOOTSTRAP_PREFIX + 'resumed')
        folder.mkdir()
        boot = gp.hold_bootstrap_dir(str(folder))
        self.addCleanup(os.close, boot)
        os.set_inheritable(boot, True)   # as the runner execed back finds it
        before = m.held_lock_fds()
        S = {'record': {}, 'args': mock.Mock(), 'run': root, 'prefix': '/p', 'launch_secrets': None, 'LIMITS': [],
             'park_fds': [boot], 'bootstrap': folder / 'DisplayHost'}
        with mock.patch.object(m, 'record_writer', return_value=(None, None, None, lambda: None)), \
                mock.patch.object(m, '_generations', lambda S: None), mock.patch.object(m, '_runner_end', lambda S: None):
            m.runner_resume_main({'S': S, 'verdicts': None}, {'event': 'generation'})
        self.assertFalse(os.get_inheritable(boot))
        self.assertEqual(m.held_lock_fds(), before, 'the same locks, none taken again')
        self.assertEqual(gp.sweep_bootstrap_dirs(str(root), grace_s=0), [], 'still held by the resumed runner')

    def test_a_woken_runner_stays_for_the_relaunch_that_was_announced(self) -> None:
        m = self.m
        control = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, control, True)
        word, request = control / 'frostline-wake-relaunch.req', control / 'frostline-relaunch-2.req'

        def resumed(event: str) -> float:
            word.write_text('{}')
            request.write_text('{}')
            state = {'S': {'record': {}, 'args': mock.Mock(), 'run': control, 'prefix': '/p', 'launch_secrets': None, 'LIMITS': [], 'control': control},
                     'L': {'asked_at': 1.5}, 'verdicts': None}
            with mock.patch.object(m, 'record_writer', return_value=(None, None, None, lambda: None)), mock.patch.object(m, 'end_on_term'), \
                    mock.patch.object(m, '_generations', lambda S: None), mock.patch.object(m, '_runner_end', lambda S: None):
                m.runner_resume_main(state, {'event': event})
            self.assertFalse(word.exists(), 'read once, whatever woke the runner: the next park would end at once')
            self.assertTrue(request.exists(), 'the loop takes the request, not the resume')
            return state['L']['asked_at']

        before = time.monotonic()
        self.assertGreaterEqual(resumed('wake'), before, 'it does not park again before the request comes')
        self.assertEqual(resumed('deferred-check'), 1.5)

    def test_the_runner_lock_is_held_before_it_has_its_name(self) -> None:
        # REV-2277: retention reads a free runner.lock as a runner gone, so the name must never point at an unlocked file
        import fcntl
        m = self.m
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)

        def free(path: Path) -> bool:
            fd = os.open(path, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                return True
            except OSError:
                return False
            finally:
                os.close(fd)

        seen = []
        rename = os.rename

        def checked_rename(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
            seen.append(free(Path(src)))
            rename(src, dst)

        with mock.patch.object(m.os, 'rename', checked_rename):
            fd = m.take_runner_lock(tmp)
        self.assertEqual(seen, [False], 'locked when it takes its name')
        self.assertEqual(sorted(p.name for p in tmp.iterdir()), [m.RUNNER_LOCK])
        self.assertFalse(os.get_inheritable(fd), 'no child of the runner may hold it')
        self.assertFalse(free(tmp / m.RUNNER_LOCK))
        os.close(fd)
        self.assertTrue(free(tmp / m.RUNNER_LOCK), 'the runner gone, the lock is free')
        self.assertIn('runner_lock', m._PARK_S_KEYS, 'the runner execed back must make it private again')

    def test_adopt_keeps_a_reaped_generations_pid(self):
        # #1212 review 4: the DeviceHost reaped the generation while the runner was parked; its exit packet is on the
        # channel. The verified PID stays the generation's identity (history, kill_session); no pidfd, so no signal by it.
        import socket
        dc = self.m.load('device_channel', REPO / 'runtime/app-runner/device_channel.py')
        gone = subprocess.Popen(['true'])
        gone.wait()
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        b.send(b'E 3 0\n')
        gen = dc.DeviceGeneration.adopt(a, os.getpid(), 3, gone.pid, 12345)
        self.assertEqual((gen.pid, gen.pidfd), (gone.pid, None))
        self.assertEqual(gen.wait(5), 0)
        self.assertEqual(gen.tree(), [])

    def test_the_state_manifest_is_data_only_and_stdmod_imports_nothing(self):
        # review 1212 (handoff integrity): no class in the manifest; a persistent ID cannot import a module
        m = self.m
        data = io.BytesIO()
        pickle.dump({'x': Path('/x')}, data, protocol=4)
        with self.assertRaises(pickle.UnpicklingError):
            m._park_unpickle(data.getvalue())
        data = io.BytesIO()
        pickle.dump({}, data, protocol=4)

        class P(pickle.Pickler):
            def persistent_id(self, obj):
                return ('stdmod', 'antigravity') if obj == 'M' else None
        P(data, protocol=4).dump({'m': 'M'})
        sys.modules.pop('antigravity', None)
        with self.assertRaises(pickle.UnpicklingError):
            m._park_unpickle(data.getvalue())
        self.assertNotIn('antigravity', sys.modules)

    def test_revoke_object_records_and_stops_sessions(self):
        m = self.m
        sess = subprocess.Popen(['sleep', '30'], start_new_session=True)
        integrity, record = {'revoked': None, 'app_session': sess.pid}, {}
        m.IntegrityRevoke(integrity, record)('changed')
        self.assertEqual(sess.wait(5), -15)
        self.assertEqual((integrity['revoked'], record['integrity_revoked']['reason']), ('changed', 'changed'))

    def test_classes_outside_the_allow_list_are_refused(self):
        m = self.m

        class Evil:
            def __reduce__(self):
                return (os.system, ('true',))
        data = io.BytesIO()
        pickle.dump({}, data, protocol=4)
        pickle.dump({'x': Evil()}, data, protocol=4)
        with self.assertRaises(pickle.UnpicklingError):
            m._park_unpickle(data.getvalue())

    def test_a_changed_module_is_refused(self):
        m = self.m
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / 'mod.py'
            p.write_text('X = 1\n')
            mod = m.load('park_test_mod', p)
            data = handover(m, {'mod': mod})
            p.write_text('X = 2\n')
            with self.assertRaises(RuntimeError):
                m._park_unpickle(data)
            m._LOADED.pop('park_test_mod', None)

    def test_a_second_park_drops_the_previous_resume_args(self):
        # r3 live: the second park handed the stale --resume-fd pair back first and the next resume read the old fd
        argv = ['-B', 'run.py', '--x', '1', '--resume-fd', '10', '--resume-sha256', 'ab' * 32]
        self.assertEqual(self.m._without_resume_args(argv), ['-B', 'run.py', '--x', '1'])

    def test_resume_restores_the_watchers_clock_before_watching_a_dead_server(self):
        # r3 live (kill -9 darlingserver while parked): the watcher ran with start=None, died with a TypeError and the
        # run read app-exited instead of server-died. The resumed generation and start must be set before server_watch.
        import inspect
        src = inspect.getsource(self.m._generations)
        resumed = src.index('resumed_server = _adopt_server(')
        self.assertLess(src.index("generation, start = R['L']['generation'], R['L']['start']", resumed),
                        src.index('server_watch(resumed_server)', resumed))

    def test_park_ready_ignores_a_sleeping_custody_check_only(self):
        m, blc = self.m, self.blc
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / 'c.marshal'
            rec = {'fingerprint': 'f', 'established': time.time()}
            blc._store(path, rec)
            status = blc._background_check(t, rec, path, None, fingerprint_fn=lambda: ('f', 1), delay_override=30)
            deadline = time.monotonic() + 5
            while not blc.sleeping_idents() and time.monotonic() < deadline:
                time.sleep(0.01)
            S = {'base_layer_cache': blc}
            self.assertEqual(len(m._sleeping_checks(S)), 1)
            entries = blc.park_sleepers({m.CUSTODY_CHECK_THREAD})
            self.assertEqual(entries[0]['status'], status)
            blc.release_sleepers()

    def test_pending_sigint_and_grace_interrupt_raise_after_adoption_and_stop_kept_child(self):
        # #1219 review B1: pending SIGINT must stay blocked until kept_server, device host and generation are adopted,
        # and grace resume must honour S['_interrupt'] and unblock SIGINT after adoption (before _GraceResume).
        helper = RESUMED_RUN
        cases = (
            ('normal-pending-sigint', {'T_EVENT': 'generation', 'T_PENDING_SIGINT': '1'}),
            ('grace-pending-sigint', {'T_EVENT': 'teardown', 'T_GRACE': '1', 'T_PENDING_SIGINT': '1'}),
            ('grace-interrupt-event', {'T_EVENT': 'interrupt', 'T_GRACE': '1'}),
        )
        for label, extra in cases:
            with self.subTest(case=label):
                t = Path(scratch_dir(prefix='fl-park-b1-'))
                (t / 'helper.py').write_text(helper)
                env = dict(os.environ, T_DIR=str(t), T_TOOLS=str(TOOLS), T_REPO=str(REPO),
                           T_RUNPY=str(REPO / 'runtime/app-runner/run.py'),
                           FROSTLINE_HOME=str(TOOLS.parents[1]), **extra)
                pids = {}
                try:
                    with open(t / 'out', 'w+') as out, open(t / 'err', 'w+') as err:
                        # PARK_HANG_GUARD bounds a hang only: the cases assert outcomes, not time
                        p = subprocess.run([sys.executable, '-B', str(t / 'helper.py')], env=env,
                                           stdout=out, stderr=err, timeout=PARK_HANG_GUARD)
                    p_out, p_err = (t / 'out').read_text(), (t / 'err').read_text()
                    pids = json.loads((t / 'pids.json').read_text())
                    self.assertNotEqual(p.returncode, 0, (label, p_out, p_err))
                    self.assertIn('KeyboardInterrupt', p_err, (label, p_err[-2000:]))
                    self.assertTrue((t / 'run' / 'kept_stopped').exists(), (label, 'kept_server.stop not called', p_err[-2000:]))
                    res = json.loads((t / 'run' / 'result.json').read_text())
                    self.assertIn('finished_utc', res, (label, res))
                    kept_pid = pids['kept']
                    alive = Path('/proc/%d/stat' % kept_pid).exists() and \
                        Path('/proc/%d/stat' % kept_pid).read_text().rsplit(')', 1)[1].split()[0] != 'Z'
                    self.assertFalse(alive, (label, 'kept child still alive', kept_pid))
                finally:
                    if not pids and (t / 'pids.json').exists():
                        pids = json.loads((t / 'pids.json').read_text())
                    for k in pids.values():
                        try:
                            os.killpg(k, 9)
                        except OSError:
                            try:
                                os.kill(k, 9)
                            except OSError:
                                pass



PARKED_PLAIN = r"""
import importlib.util, json, os, signal, subprocess, sys, time
from pathlib import Path
T = Path(os.environ['T_DIR'])
run, prefix, ctl = T / 'run', T / 'prefix', T / 'control'
spec = importlib.util.spec_from_file_location('frostline_provider_runner', os.environ['T_RUNPY'])
m = sys.modules['frostline_provider_runner'] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
if '--resume-fd' in sys.argv:
    state, rec = m.runner_resume_state()
    (T / 'event').write_text(rec['event'])
    m.verify_app = lambda *a: {}   # the app is a shell here
    sys.exit(m.runner_resume_main(state, rec))
for d in (run, prefix / 'frames', prefix / 'Users/runner', prefix / 'private/var/log', ctl, T / 'app', T / 'ui-runtime-inputs'):
    d.mkdir(parents=True)
(T / 'ui-runtime-inputs/inputs.py').touch()   # the end's check of the runtime: nothing to check here
for name in ('stdout.log', 'stderr.log', 'server.log'):
    (run / name).touch()
h = m.load('fake_harness', T / 'fake_h.py')
LIMITS = json.loads(os.environ['T_LIMITS'])
m.harness_ready(h, run, LIMITS, 1024)
server = h.Server(str(run), None, str(prefix))
server.proc = subprocess.Popen(['sh', '-c', os.environ.get('T_SERVER', 'exec sleep 60')], start_new_session=True)
reap_r, reap_w = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK)
app = subprocess.Popen(['sh', '-c', os.environ['T_APP'].replace('REAP', str(reap_w)).replace('CLIENT', str(prefix / 'frames/client-pid.txt'))], start_new_session=True, pass_fds=(reap_w,))
os.close(reap_w)
app.stage_reap_fd = reap_r
(T / 'pids.json').write_text(json.dumps([server.proc.pid, app.pid]))
args = m.launch_parser(m.DEFAULT_CONFIG).parse_args(['--core-record', str(T / 'fake_h.py'), '--core-sha256', m.sha(T / 'fake_h.py'), '--app-directory',
    str(T / 'app'), '--runtime-composition', 'r', '--runtime-receipt', 'b' * 64, '--relaunch-requests', '--seconds', '60'])
record = {'status': 'running', 'launch': {'pid': app.pid, 'argv': [], 'generations': []}, 'steps': [], 'darlingserver_nofile': {'soft': 1024}}
now = time.monotonic()
S = {'SRC': Path(os.environ['T_REPO']) / 'runtime', 'args': args, 'app': T / 'app', 'app_copy': T / 'app', 'control': ctl, 'h': h, 'prefix': str(prefix),
     'users': prefix / 'Users/runner', 'receipt': {'executable': 'App'}, 'record': record, 'run': run, 'LIMITS': LIMITS, 'xct': False, 'integrity': {'revoked': None, 'app_session': app.pid},
     'seeded': {}, 'build': {'artifacts': {'server': {'path': h.PYTHON, 'sha256': m.sha(h.PYTHON)}}}, 'env': dict(os.environ), 'INFRA': T, 'guest_roots': [], 'nonce': '', 'argv': ['sh', '-c', 'exec sleep 1'], 'save': lambda: None, 'prefix_id': m.prefix_identity(prefix)}
L = {'generation': 1, 'start': now, 'snapshots': [1, 2, 3, 4], 'servers': [], 'prev_request': None, 'gen_start': now, 'policy_offset': 0,
     'policy_checked': True, 'killed_app': None, 'gen_hang': False, 'gen_apps': {'apps': [], 'stages': []}, 'dev_app': None, 'dev_exe': 'App',
     'dev_registered': set(), 'live_receipts': {}, 'gen_reg_key': None, 'dyld_cache_pending': None, 'server_dir': run,
     'device': None, 'kept_server': None, 'server': server, 'proc': app, 'asked_at': now - 400, 'relaunched': False}
if (why := m.runner_park_ready(S, L)) is None:
    why = m.runner_park(S, L)
print('did not park:', why)
"""


PARKED_PAGE = r"""
import argparse, fcntl, importlib.util, io, json, os, socket, struct, subprocess, sys, time
from pathlib import Path
from types import SimpleNamespace
T = Path(os.environ['T_DIR'])
spec = importlib.util.spec_from_file_location('frostline_provider_runner', os.environ['T_RUNPY'])
m = sys.modules['frostline_provider_runner'] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
ctl, path = T / 'control', T / 'pages/device'
if '--resume-fd' in sys.argv:
    state, rec = m.runner_resume_state()
    page, record = state['time_page'], state['S']['record']
    m._ARCHIVE_IDS.update(state['archive_ids'])
    page.unmapped_settled = lambda: []   # no device here: every process follows the clock
    before = page.app(time.clock_gettime_ns(time.CLOCK_MONOTONIC))
    page.poll(ctl, record, io.BytesIO(), lambda: None)
    other = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        locked = False
    except BlockingIOError:
        locked = True
    page.ctl_put(None, page.CTL_SAMPLE_BOUND, 7)   # through the new mapping, into the file every process maps
    out = {'event': rec['event'], 'warden': [page.warden.pid, page.warden.poll()], 'locked': locked, 'n': page.n, 'state': page.state,
           'forward': page.app(time.clock_gettime_ns(time.CLOCK_MONOTONIC)) >= before,
           'step_word': struct.unpack_from('<I', (T / 'pages/device.step').read_bytes(), page.CTL_SAMPLE_BOUND)[0],
           'private': not any(os.get_inheritable(fd) for fd in page.park_fds()), 'one_list': record['time_scale']['segments'] is page.segments,
           'segments': len(page.segments), 'helpers': page.LAUNCH_HELPERS, 'archives': list(m._ARCHIVE_IDS.values()),
           'freezes': [[str(p), t.saved_take] for p, t in page.freeze_frames], 'busy': page.park_busy()}
    page.close()
    out['warden_after'] = page.warden.poll()
    (T / 'resume.json').write_text(json.dumps(out))
    os._exit(0)
for d in (ctl, T / 'pages', T / 'frames'):
    d.mkdir(mode=0o700)
for name in ('device', 'device.step'):
    (T / 'pages' / name).touch(0o600)
page = m.TimePage(path, 1, time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME), core_supports_live_time=True)
page.open_step_control()
page.start_warden(ctl)
page.LAUNCH_HELPERS[7] = '70'
page.freeze_frames = [(T / 'frames', SimpleNamespace(saved_take=9))]
m._ARCHIVE_IDS[('/p', 'Users/runner.g1')] = (1, 2)
m.TIME_PAGE['page'] = page
record = {'time_scale': {'segments': page.segments}}
page.poll(ctl, record, io.BytesIO(), lambda: None)
mine, peer = socket.socketpair()
kids = [subprocess.Popen(['sleep', '60'], pass_fds=[peer.fileno()]) for _ in range(3)]   # the channel's other end lives with them
(T / 'pids.json').write_text(json.dumps({'warden': page.warden.pid, 'kids': [k.pid for k in kids]}))
S = {'record': record, 'run': T, 'control': str(ctl), 'prefix': str(T), 'args': argparse.Namespace(seconds=60), 'save': lambda: None}
L = {'start': time.monotonic(), 'device': kids[0], 'proc': SimpleNamespace(pid=kids[1].pid, ticks=0, gen=1),
     'kept_server': SimpleNamespace(proc=kids[2], argv=['x'], exec_dir='/x', prefix='/p')}
L['device'].channel = mine
print(m._runner_park(S, L, m._resident_module(), []))
"""


class ParkedPlainPhone(unittest.TestCase):
    """a phone without the device host: its app is the runner's own child and its darlingserver the generation's own. Parked for real
    into the Go worker and back, to the run's end."""
    HARNESS = """
import os, signal, sys
SOCKET, SERVER, PYTHON = 'darlingserver.sock', 'server', os.path.realpath(sys.executable)
class Refused(Exception):
    pass
def limits():   # as the tree's harness has them: for a lab of its own, the tools by their paths
    return ['/usr/bin/taskset', '-c', '0', '/usr/bin/prlimit', '--as=12884901888', '--', '/usr/bin/nice', '-n', '10']
def kill_session(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        pass
class Server:
    def __init__(self, exec_dir, build, prefix):
        self.exec_dir, self.prefix = exec_dir, prefix
        self.argv = limits() + [PYTHON, '-c', 'import sys, time; open(sys.argv[1], "x"); time.sleep(60)', os.path.join(prefix, SOCKET)]
    def __enter__(self):
        self.log = open(os.path.join(self.exec_dir, "server.log"), "xb")
        return self
    def stop(self):
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)
            self.proc.wait(timeout=5)
        self.log.close()
        return self.proc.returncode
    def __exit__(self, *exc):
        died = self.proc.poll()
        self.record = {'argv': self.argv, 'pid': self.proc.pid, 'status_after_stop': self.stop(), 'died_before_stop': died is not None}
        return False
"""

    LIMITS = ['taskset', '-c', str(min(os.sched_getaffinity(0))), 'prlimit', '--as=12884901888', '--', 'nice', '-n', '3']   # the launch's

    def parked(self, ask: bool = False, **extra: str) -> tuple[str, dict, list[int], Path]:
        """ASK: relaunch it once it is parked. (the event that brought the runner back, its final result, [server, app] pids, the test's folder)"""
        from test_resident_worker import COMM, comm, wait_for, worker_binary
        binary = worker_binary()
        if binary is None:
            self.skipTest('no Go toolchain')
        t = Path(scratch_dir(prefix='fl-park-plain-'))
        (t / 'park.py').write_text(PARKED_PLAIN)
        (t / 'fake_h.py').write_text(self.HARNESS)
        kit = t / 'kit/stack/tools'
        kit.mkdir(parents=True)
        for f in TOOLS.glob('*.py'):
            (kit / f.name).symlink_to(f)
        for src in (binary, Path(str(binary) + '.sha256')):
            shutil.copy2(src, kit / src.name)
        env = dict(os.environ, T_DIR=str(t), T_REPO=str(REPO), T_RUNPY=str(REPO / 'runtime/app-runner/run.py'), FROSTLINE_HOME=str(t / 'kit'),
                   T_LIMITS=json.dumps(self.LIMITS), **extra)
        with open(t / 'out', 'w') as out:
            p = subprocess.Popen([sys.executable, '-B', str(t / 'park.py')], env=env, stdout=out, stderr=out)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        if ask:   # once it is parked
            self.assertTrue(wait_for(lambda: comm(p.pid) == COMM or p.poll() is not None, PARK_HANG_GUARD))
            (t / 'control/.ask').write_text('{}')
            os.rename(t / 'control/.ask', t / 'control/frostline-relaunch-1.req')
        p.wait(PARK_HANG_GUARD)
        said = (t / 'out').read_text()
        pids = json.loads((t / 'pids.json').read_text())
        for pid in pids:
            self.addCleanup(lambda pid=pid: subprocess.run(['kill', '-9', '--', f'-{pid}'], stderr=subprocess.DEVNULL))
        self.assertTrue((t / 'event').exists(), said)
        return (t / 'event').read_text(), json.loads((t / 'run/result.json').read_text()), pids, t

    def ended(self, pid: int) -> bool:
        try:
            return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0] == 'Z'
        except OSError:
            return True

    def test_an_app_that_ends_while_parked_ends_the_run_with_its_own_exit(self) -> None:
        event, result, (server, app), t = self.parked(T_APP='sleep 1; echo "5 5 300 0" >&REAP; exit 3')
        self.assertEqual((event, result.get('traceback')), ('generation', None), result.get('traceback'))
        self.assertEqual([(g['pid'], g['exit']) for g in result['launch']['generations']], [(app, 3)])
        self.assertEqual((result['server']['pid'], result['server']['died_before_stop']), (server, False))
        self.assertTrue(self.ended(server) and self.ended(app))
        self.assertNotIn('server_death', result)
        rows = json.loads((t / 'control/stage-reaps.json').read_text())['generations']   # the pipe came along too
        self.assertEqual([(r['leader'], r['status']) for r in rows], [(app, '300')])

    def test_a_relaunch_of_a_parked_phone_starts_a_server_and_an_app_of_its_own(self) -> None:
        event, result, (server, app), t = self.parked(ask=True, T_APP='sh -c "sleep 60 & echo \\$! > CLIENT; wait" & wait')
        self.assertEqual((event, result.get('traceback')), ('relaunch', None), result.get('traceback'))
        first, second = result['launch']['generations']
        self.assertEqual((first['pid'], first['relaunch_request'], second['generation'], second['exit']), (app, 'frostline-relaunch-1.req', 2, 0))
        self.assertTrue(self.ended(server) and self.ended(app))
        self.assertEqual((result['server']['pid'], len(result['launch']['servers'])), (server, 1))
        self.assertNotEqual(result['launch']['servers'][0]['pid'], server)
        at = self.LIMITS.index('prlimit') + 1   # its server has this launch's limits, though the harness was loaded anew
        self.assertEqual(result['launch']['servers'][0]['argv'][:len(self.LIMITS) + 1], [*self.LIMITS[:at], '--nofile=1024:', *self.LIMITS[at:]])

    def test_a_server_that_dies_while_parked_is_named_and_takes_its_app_along(self) -> None:
        event, result, (server, app), _ = self.parked(T_APP='exec sleep 60', T_SERVER='sleep 1; exit 9')
        self.assertEqual((event, result.get('traceback')), ('server-died', None), result.get('traceback'))
        self.assertEqual((result['server_death']['pid'], result['server_death']['exit_status'], result['server_death']['kept']), (server, 9, False))
        self.assertTrue(self.ended(app))


class ParkedTimePage(unittest.TestCase):
    """the live time page of a parked runner: the helper holds its files, the runner that comes back is its writer again"""
    def setUp(self) -> None:
        self.enterContext(mock.patch.dict(os.environ, {'FROSTLINE_HOME': str(TOOLS.parents[1])}))

    def parked(self) -> tuple[subprocess.Popen, Path, dict]:
        from test_resident_worker import COMM, comm, wait_for, worker_binary
        binary = worker_binary()
        if binary is None:
            self.skipTest('no Go toolchain')
        t = Path(scratch_dir(prefix='fl-park-page-'))
        tools = t / 'home/stack/tools'
        tools.mkdir(parents=True)
        for src in (binary, Path(str(binary) + '.sha256'), TOOLS / 'frostline_resident.py'):
            shutil.copy2(src, tools / src.name)
        (t / 'runner.py').write_text(PARKED_PAGE)
        env = dict(os.environ, T_DIR=str(t), T_RUNPY=str(REPO / 'runtime/app-runner/run.py'), FROSTLINE_HOME=str(t / 'home'))
        with open(t / 'out', 'w') as out:   # a file: the stand-in's children would hold a pipe open
            p = subprocess.Popen([sys.executable, '-B', str(t / 'runner.py')], env=env, stdout=out, stderr=out)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        if not wait_for(lambda: comm(p.pid) == COMM or p.poll() is not None, 60) or p.poll() is not None:
            self.fail((t / 'out').read_text())
        pids = json.loads((t / 'pids.json').read_text())
        self.addCleanup(lambda: [os.kill(k, 9) for k in pids['kids'] if Path(f'/proc/{k}').exists()])
        return p, t, pids

    def test_a_clock_request_brings_the_runner_back_as_the_pages_writer(self) -> None:
        p, t, pids = self.parked()
        (t / 'control/.r.tmp').write_text('{"n": 4, "id": "a"}')
        os.rename(t / 'control/.r.tmp', t / 'control/frostline-time-scale-a.req')
        self.assertEqual(p.wait(timeout=PARK_HANG_GUARD), 0, (t / 'out').read_text())
        got = json.loads((t / 'resume.json').read_text())
        self.assertEqual(got, {'event': 'time-page', 'warden': [pids['warden'], None], 'locked': True, 'n': 4, 'state': 'live', 'forward': True,
                               'step_word': 7, 'private': True, 'one_list': True, 'segments': 2, 'helpers': {'7': '70'}, 'archives': [[1, 2]],
                               'freezes': [[str(t / 'frames'), 9]], 'busy': True, 'warden_after': 0})
        self.assertTrue(json.loads((t / 'control/frostline-time-scale-a.json').read_text())['ok'])

    def test_the_resumed_run_has_its_page_its_archives_and_its_count_again(self) -> None:
        m, page = runner(), object()
        t = Path(scratch_dir(prefix='fl-park-resume-'))
        S = {'record': {'runner_park': {'parks': 3, 'cache_saves': 1}}, 'args': mock.Mock(), 'run': t, 'prefix': '/p', 'launch_secrets': None,
             'LIMITS': [], 'control': t, 'h': None}
        seen = {}
        with mock.patch.object(m, 'record_writer', return_value=(None, None, None, lambda: None)), mock.patch.object(m, '_runner_end', lambda S: None), \
                mock.patch.object(m, 'end_on_term'), mock.patch.object(m, 'harness_ready'), \
                mock.patch.object(m, '_generations', lambda S: seen.update(m.TIME_PAGE, ids=dict(m._ARCHIVE_IDS))):
            m.runner_resume_main({'S': S, 'verdicts': None, 'time_page': page, 'archive_ids': {('/p', 'frames.g1'): (1, 2)}}, {'event': 'caches'})
        self.assertEqual(seen, {'page': page, 'ids': {('/p', 'frames.g1'): (1, 2)}})
        note = json.loads((t / 'runner-park.json').read_text())
        self.assertEqual({k: note[k] for k in ('parks', 'cache_saves', 'resumed', 'parked')}, {'parks': 3, 'cache_saves': 2, 'resumed': 'caches', 'parked': False})

    def test_a_killed_helper_lets_the_warden_go(self) -> None:
        import fcntl

        from test_resident_worker import wait_for
        p, t, pids = self.parked()
        with open(t / 'pages/device') as page:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(page, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue(Path(f'/proc/{pids["warden"]}').exists())
            p.kill()
            p.wait()

            def gone() -> bool:
                try:
                    return Path(f'/proc/{pids["warden"]}/stat').read_text().rsplit(')', 1)[1].split()[0] == 'Z'
                except OSError:
                    return True
            self.assertTrue(wait_for(gone, 20), 'the owner lock went with the helper, so the warden did its work and ended')
            fcntl.flock(page, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_every_attribute_of_the_page_is_handed_over_or_made_again(self) -> None:
        m = runner()
        t = Path(scratch_dir(prefix='fl-park-attr-'))
        t.chmod(0o700)
        for name in ('p', 'p.step'):
            (t / name).touch(0o600)
        page = m.TimePage(t / 'p', 1, 1, 1)
        self.addCleanup(page.close)
        page.open_step_control()
        page.start_warden(t)
        (t / 'frostline-time-scale-b.req').write_text('{"n": 0}')
        page.poll(t, {}, io.BytesIO(), lambda: None)
        page.unmapped(pids=[])
        keeps, remakes = set(page.PARK_KEEPS), set(page.PARK_REMAKES)
        self.assertEqual(set(vars(page)) - keeps - remakes, set(), 'a new attribute: hand it over (PARK_KEEPS) or make it again (PARK_REMAKES)')
        self.assertEqual(keeps & remakes, set())
        self.assertEqual([k for k in keeps | remakes if not hasattr(page, k)], [], 'a name no page has')

    def test_a_page_somebody_uses_keeps_its_runner(self) -> None:
        m = runner()
        t = Path(scratch_dir(prefix='fl-park-busy-'))
        t.chmod(0o700)
        (t / 'p').touch(0o600)
        page = m.TimePage(t / 'p', 1, 1, 1)
        self.addCleanup(page.close)
        self.assertFalse(page.park_busy())
        quiet = m.PARK_QUIET_S + 1
        for change in ({'take': object()}, {'state': 'held'}, {'state': 'unknown'}, {'page_slice': page.slice}, {'fd': None},
                       {'touched_at': time.monotonic()}):
            with mock.patch.dict(vars(page), change):
                self.assertTrue(page.park_busy(), change)
        with mock.patch.dict(vars(page), touched_at=time.monotonic() - quiet):
            self.assertFalse(page.park_busy())
        S = {'args': SimpleNamespace(relaunch_requests=True, no_park=False), 'prefix': str(t)}
        L = {'kept_server': object(), 'device': object(), 'policy_checked': True, 'snapshots': [1, 2, 3, 4], 'generation': 1,
             'proc': SimpleNamespace(pidfd=3, returncode=None), 'asked_at': time.monotonic() - quiet, 'relaunched': True}
        with mock.patch.dict(m.TIME_PAGE, page=page), mock.patch.object(m, '_park_threads_idle', return_value=None):
            self.assertIsNone(m.runner_park_ready(S, L))
            icons = {'set': 'x'}   # the runtime's drawn icons (run.py icons_look): a parked runner keeps none
            self.assertEqual(m.runner_park_ready(S, {**L, 'record': {'icons': icons}}), 'busy: its drawn icons are being kept')
            self.assertIsNone(m.runner_park_ready(S, {**L, 'record': {'icons': {**icons, 'done': True}}}))
            self.assertEqual(m.runner_park_ready(S, L, grace=True), 'busy: the app has just ended', 'a minute at most, and often a relaunch in it')
            self.assertEqual(m.runner_park_ready(S, dict(L, asked_at=time.monotonic())),
                             'busy: the app was relaunched or frozen less than 5 minutes ago, or is frozen', 'just relaunched')
            for age, relaunched, parks in ((m.PARK_FIRST_S - 5, False, False), (m.PARK_FIRST_S + 5, False, True),
                                           (m.PARK_FIRST_S + 5, True, False), (quiet, True, True)):
                why = m.runner_park_ready(S, dict(L, asked_at=time.monotonic() - age, relaunched=relaunched))
                self.assertEqual(why is None, parks, (age, relaunched, why))
            self.assertEqual(m.runner_park_ready(S, dict(L, asked_at=time.monotonic(), relaunched=False)),
                             'busy: the app was started less than 30 s ago')
            self.assertGreater(m.PARK_FIRST_S, 20, 'the last look at a start')
            dead = threading.Event()
            self.assertIsNone(m.runner_park_ready(S, {**L, 'server_dead': dead}))
            dead.set()
            self.assertEqual(m.runner_park_ready(S, {**L, 'server_dead': dead}), 'busy: the app is ending', 'its server has died')
            page.take = object()
            self.assertIn('or is frozen', m.runner_park_ready(S, L))
            page.take = None
            self.assertEqual(m.runner_park_ready(S, dict(L, snapshots=[1])), 'busy: the app is starting')
        self.assertEqual([m.asked_since_pause(10.0, last, 400.0) for last in (395.0, 399.9, 20.0)], [10.0, 10.0, 400.0], 'a pause ends as a request')


if __name__ == '__main__':
    unittest.main()
