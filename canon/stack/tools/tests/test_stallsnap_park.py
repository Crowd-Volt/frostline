"""go-device-worker r4 (DESIGN 9.3): stallsnap.py parks its 1 s wait in the Go worker and takes the same snapshots.

Each case runs the helper as this (unprivileged) user on a fake state root, twice: FROSTLINE_GO_WORKER=0 (all Python) and
with the worker built for this host (skipped without `go`). The root path (sudo, the effective ids dropped in the worker,
the root-owned binary check) is proven live on a lab VM. Run: python3 -m unittest canon/stack/tools/tests/test_stallsnap_park.py"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-sspark-'))

import frostline_resident as FR  # noqa: E402
from test_resident_worker import worker_binary  # noqa: E402


def comm(pid):
    try:
        return Path('/proc/%d/comm' % pid).read_text().strip()
    except OSError:
        return None


def wait_for(pred, timeout=15.0, step=0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = pred()
        if v:
            return v
        time.sleep(step)
    return pred()


class Helper:
    def __init__(self, td, go, deadline=120, env=None, setup=None):
        self.state = Path(os.path.realpath(td))
        self.prefix = self.state / 'dn-0123abcd/p'
        (self.prefix / 'frames').mkdir(parents=True)
        (self.prefix / 'private/var/run').mkdir(parents=True)
        self.run = self.state / 'runs/agent-1'
        (self.run / 'run').mkdir(parents=True)
        self.app = self.state / 'demoapp-launch/r/20261122T000000Z-ab12'
        self.app.mkdir(parents=True)
        self.ctl = self.state / 'control' / self.app.name
        self.ctl.mkdir(parents=True)
        (self.run / 'run/timeline.jsonl').write_text(
            json.dumps({'event': 'stderr-open', 'path': str(self.app / 'stderr.log'), 'own': True}) + '\n')
        if setup:
            setup(self)
        self.runsh = subprocess.Popen(['sleep', '120'])
        e = dict(os.environ, SUDO_UID=str(os.getuid()), SUDO_GID=str(os.getgid()), FROSTLINE_STALLSNAP_TEST_STATE=str(self.state),
                 FROSTLINE_GO_WORKER='1' if go else '0')
        if go:
            e['FROSTLINE_RESIDENT_DIR'] = str(go.parent)
        e.update(env or {})
        self.log = open(self.state / 'stallsnap.log', 'wb')
        flag = ['--no-go-worker'] if (env or {}).get('T_FLAG') else []
        self.p = subprocess.Popen([sys.executable, '-B', str(TOOLS / 'stallsnap.py'), *flag, str(self.prefix), str(self.run),
                                   str(deadline), str(self.runsh.pid)], env=e, stdout=self.log, stderr=subprocess.STDOUT)

    def snaps(self):
        d = self.run / 'stallsnap'
        return sorted(x.name for x in d.iterdir() if (x / 'done').exists()) if d.is_dir() else []

    def text(self):
        return (self.state / 'stallsnap.log').read_text()

    def parked(self):
        return comm(self.p.pid) == 'frostline-resid'

    def stays_parked(self, seconds=2.5):
        """parked at every sample: the worker does not go back to Python each second for a trigger Python refuses"""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if not self.parked():
                return False
            time.sleep(0.02)
        return True

    def close(self):
        for k in (self.p, self.runsh):
            if k.poll() is None:
                k.kill()
                k.wait()
        self.log.close()


def both():
    return [('go', worker_binary()), ('py', None)]


@unittest.skipIf(worker_binary() is None, 'no Go toolchain')
class ParkedStallsnap(unittest.TestCase):
    def test_requests_capture_and_repark(self):
        for arm, go in both():
            with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
                h = Helper(td, go)
                try:
                    if go:
                        self.assertTrue(wait_for(h.parked), h.text())
                    else:
                        time.sleep(1.2)
                    (h.run / 'stallsnap.req').write_text(json.dumps({'trigger': 'text-timeout!'}))
                    self.assertTrue(wait_for(lambda: h.snaps() == ['1-text-timeout'], timeout=10), (arm, h.snaps(), h.text()))
                    self.assertFalse((h.run / 'stallsnap.req').exists())
                    if go:
                        self.assertTrue(wait_for(h.parked), h.text())
                    for i in range(3):
                        (h.run / 'stallsnap.req').write_text('')
                        self.assertTrue(wait_for(lambda: len(h.snaps()) == min(2 + i, 3), timeout=10), (arm, h.snaps()))
                    if go:   # the cap: the 4th request stays where it is, and the worker does not bounce on it
                        self.assertTrue(wait_for(h.parked))
                        self.assertTrue(h.stays_parked(), h.text())
                    else:
                        time.sleep(2.5)
                    self.assertEqual(h.snaps(), ['1-text-timeout', '2-request', '3-request'], arm)
                    self.assertTrue((h.run / 'stallsnap.req').exists())
                    summ = json.loads((h.run / 'stallsnap/1-text-timeout/summary.json').read_text())
                    self.assertEqual((summ['n'], summ['trigger'], summ['detail']), (1, 'text-timeout', {'trigger': 'text-timeout!'}))
                    if go:
                        self.assertTrue(wait_for(h.parked))
                        self.assertNotIn('resumed', h.text())
                    else:
                        self.assertIn('stays in Python: FROSTLINE_GO_WORKER=0', h.text())
                    h.runsh.kill()
                    h.runsh.wait()
                    t = time.monotonic()
                    h.p.wait(timeout=5)
                    self.assertLess(time.monotonic() - t, 2.5)
                    self.assertEqual(h.p.returncode, 0, arm)
                finally:
                    h.close()

    def test_each_automatic_trigger_alone(self):
        """the worker itself goes back for each trigger (here no other trigger makes Python look)"""
        def first_ui(h):
            (h.run / 'run/phases.jsonl').write_text(json.dumps({'phase': 'launch-start', 't': time.time() - 100}) + '\n')

        def relaunch(h):
            (h.run / 'run/phases.jsonl').write_text(json.dumps({'phase': 'launch-start', 't': time.time()}) + '\n')
            (h.prefix / 'frames/client-pid.txt').write_text(f'{os.getpid()}\n')  # a stale same-UID PID does not identify the app
            taken = h.ctl / 'frostline-relaunch-3.taken'
            taken.write_text('')
            os.utime(taken, (time.time() - 40, time.time() - 40))
        for setup, want in ((first_ui, ['1-no-first-ui-90s']), (relaunch, ['1-relaunch-no-app-35s'])):
            with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
                h = Helper(td, worker_binary())
                try:   # the condition appears only once the helper is parked: the worker must see it itself
                    self.assertTrue(wait_for(h.parked), h.text())
                    setup(h)
                    self.assertTrue(wait_for(lambda: h.snaps() == want, timeout=15), (want, h.snaps(), h.text()))
                    self.assertTrue(wait_for(h.parked), h.text())
                    self.assertTrue(h.stays_parked(), h.text())
                finally:
                    h.close()

    def test_no_first_ui_and_relaunch_without_app(self):
        def setup(h):
            with (h.run / 'run/phases.jsonl').open('w') as f:
                f.write(json.dumps({'phase': 'launch-start', 't': time.time() - 100}) + '\n')
            (h.prefix / 'frames/client-pid.txt').write_text('999999999\n')
            taken = h.ctl / 'frostline-relaunch-7.taken'
            taken.write_text('')
            os.utime(taken, (time.time() - 40, time.time() - 40))
        for arm, go in both():
            with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
                h = Helper(td, go, setup=setup)
                try:
                    self.assertTrue(wait_for(lambda: h.snaps() == ['1-no-first-ui-90s', '2-relaunch-no-app-35s'],
                                             timeout=20), (arm, h.snaps(), h.text()))
                    summ = json.loads((h.run / 'stallsnap/2-relaunch-no-app-35s/summary.json').read_text())
                    self.assertEqual(summ['detail'], {'request': 'frostline-relaunch-7.taken'})
                    time.sleep(2.5)
                    self.assertEqual(len(h.snaps()), 2, arm)
                    if go:
                        self.assertTrue(wait_for(h.parked), h.text())
                finally:
                    h.close()

    def test_quiet_launch_takes_nothing(self):
        """A live app bound to this prefix keeps a taken request quiet in both arms."""
        app = None
        def setup(h):
            nonlocal app
            code = 'import ctypes, time; ctypes.CDLL(None).prctl(15, b"mldr", 0, 0, 0); time.sleep(30)'
            app = subprocess.Popen(['DemoAppDev.app/DemoAppDev', '-c', code], executable=sys.executable,
                                   cwd=h.prefix, env=dict(os.environ, __mldr_vchroot=str(h.prefix)))
            self.assertTrue(wait_for(lambda: comm(app.pid) == 'mldr'))
            (h.run / 'run/phases.jsonl').write_text(json.dumps({'phase': 'launch-start', 't': time.time() - 100}) + '\n')
            with (h.run / 'run/timeline.jsonl').open('a') as f:
                f.write(json.dumps({'event': 'first-ui-frame', 'sha256': 'x'}) + '\n')
            (h.prefix / 'frames/client-pid.txt').write_text(f'{app.pid}\n')
            taken = h.ctl / 'frostline-relaunch-1.taken'
            taken.write_text('')
            os.utime(taken, (time.time() - 40, time.time() - 40))
        for arm, go in both():
            with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
                h = Helper(td, go, setup=setup)
                try:
                    if go:
                        self.assertTrue(wait_for(h.parked), h.text())
                        self.assertTrue(h.stays_parked(3.5), h.text())
                    else:
                        time.sleep(3.5)
                    self.assertEqual(h.snaps(), [], arm)
                    # a bad phases line turns the first-UI check off for good, in both arms
                    with (h.run / 'run/phases.jsonl').open('a') as f:
                        f.write('not json\n')
                finally:
                    h.close()
                    app.terminate()
                    app.wait()

    def test_deadline_and_failures(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
            h = Helper(td, worker_binary(), deadline=3)
            try:
                self.assertTrue(wait_for(h.parked))
                h.p.wait(timeout=8)
                self.assertEqual(h.p.returncode, 0)
            finally:
                h.close()
        for how in ('init', 'loop'):
            with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
                h = Helper(td, worker_binary(), env={'FROSTLINE_RESIDENT_TEST_PANIC': how})
                try:
                    self.assertTrue(wait_for(lambda: 'stallsnap resumed (stay' in h.text()), h.text())
                    (h.run / 'stallsnap.req').write_text('')
                    self.assertTrue(wait_for(lambda: h.snaps() == ['1-request'], timeout=10), h.text())
                    self.assertEqual(comm(h.p.pid), 'python3')
                finally:
                    h.close()

    def test_switch_reaches_the_root_helper_as_an_argument(self):
        """sudo passes no environment to a root helper: the supervisor adds --no-go-worker for FROSTLINE_GO_WORKER=0"""
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
            h = Helper(td, worker_binary(), env={'T_FLAG': '1'})
            try:
                self.assertTrue(wait_for(lambda: 'stays in Python: FROSTLINE_GO_WORKER=0' in h.text()), h.text())
                self.assertEqual(comm(h.p.pid), 'python3')
            finally:
                h.close()
        src = (TOOLS / 'frostline_core.py').read_text()
        self.assertIn("no_go = ['--no-go-worker'] if os.environ.get('FROSTLINE_GO_WORKER', '1') == '0' else []", src)
        self.assertIn("str(CANON / 'tools/stallsnap.py'), *no_go, prefix", src)

    def test_root_needs_a_root_owned_binary(self):
        go = worker_binary()
        with self.assertRaises(OSError) as c:
            os.close(FR.verified_fd(go, root_owned=True))
        if os.getuid() != 0:
            self.assertIn('root-owned', str(c.exception))
        os.close(FR.verified_fd(go))

    def test_refuses_forged_resume_fds_in_stdio(self):
        # #1219 review B2: sudo keeps fds 0-2, so stallsnap.py must refuse any resume/handoff/state fd <= 2.
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
            state = Path(os.path.realpath(td))
            run = state / 'runs/agent-1'
            run.mkdir(parents=True)
            env = dict(os.environ, SUDO_UID=str(os.getuid()), SUDO_GID=str(os.getgid()),
                       FROSTLINE_STALLSNAP_TEST_STATE=str(state), FROSTLINE_GO_WORKER='0')
            base_st = {'auto': 0, 'req': 0, 'n': 0, 'seen_first_ui_check': False, 'seen_relaunch': [],
                       'deadline': time.time() + 10, 'next_tick_mono': time.monotonic(),
                       'prefix': '/forged/prefix', 'run': str(run), 'pfd': 1, 'rfd': 2, 'runsh_fd': 1,
                       'uid': os.getuid(), 'gid': os.getgid(), 'drop': False}
            # 1) forged resume record passed on stdin (fd 0)
            mfd, digest = FR.seal({'kind': 'stallsnap-resume', 'v': 1, 'event': 'tick', 'state': base_st})
            try:
                p = subprocess.run([sys.executable, '-B', str(TOOLS / 'stallsnap.py'),
                                    '--resume-fd', '0', '--resume-sha256', digest],
                                   stdin=mfd, env=env, capture_output=True, text=True, timeout=10)
            finally:
                os.close(mfd)
            self.assertEqual(p.returncode, 2, (p.stdout, p.stderr))
            self.assertIn('refused', p.stderr)

            # 2) forged handoff_fd=0 inside a >2 resume record
            hfd, hdig = FR.seal({'kind': 'stallsnap', 'v': 1, 'state': base_st})
            rfd, rdig = FR.seal({'kind': 'stallsnap-resume', 'v': 1, 'event': 'stay', 'why': 'forged',
                                 'handoff_fd': 0, 'handoff_sha256': hdig})
            try:
                p = subprocess.run([sys.executable, '-B', str(TOOLS / 'stallsnap.py'),
                                    '--resume-fd', str(rfd), '--resume-sha256', rdig],
                                   stdin=hfd, pass_fds=(rfd,), env=env, capture_output=True, text=True, timeout=10)
            finally:
                os.close(hfd)
                os.close(rfd)
            self.assertEqual(p.returncode, 2, (p.stdout, p.stderr))
            self.assertIn('refused', p.stderr)

            # 3) forged pfd/rfd/runsh_fd <= 2 inside a >2 resume record
            for bad_field in ('pfd', 'rfd', 'runsh_fd'):
                st = dict(base_st, pfd=10, rfd=11, runsh_fd=12)
                st[bad_field] = 0
                rfd, rdig = FR.seal({'kind': 'stallsnap-resume', 'v': 1, 'event': 'tick', 'state': st})
                try:
                    p = subprocess.run([sys.executable, '-B', str(TOOLS / 'stallsnap.py'),
                                        '--resume-fd', str(rfd), '--resume-sha256', rdig],
                                       pass_fds=(rfd,), env=env, capture_output=True, text=True, timeout=10)
                finally:
                    os.close(rfd)
                self.assertEqual(p.returncode, 2, (bad_field, p.stdout, p.stderr))
                self.assertIn('refused', p.stderr, bad_field)

    def test_fifo_at_control_path_does_not_block_parked_worker(self):
        # #1219 review B3: ctl comes from timeline.jsonl; a planted FIFO must not hang the Go stallsnap loop in open(2).
        def plant_fifo(h):
            h.ctl.rmdir()
            os.mkfifo(h.ctl)
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
            h = Helper(td, worker_binary(), setup=plant_fifo)
            try:
                self.assertTrue(wait_for(h.parked), h.text())
                time.sleep(1.5)   # let at least one tick evaluate relaunchWithoutApp on the FIFO
                h.runsh.kill()
                h.runsh.wait()
                t = time.monotonic()
                h.p.wait(timeout=5)
                self.assertLess(time.monotonic() - t, 2.5, h.text())
                self.assertEqual(h.p.returncode, 0, h.text())
            finally:
                h.close()


if __name__ == '__main__':
    unittest.main()
