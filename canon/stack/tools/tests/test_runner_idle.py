"""tooling r32: runner python idle wakeups and event-driven waits (pidfd/inotify, monitor idle cadence, flmslc serve)."""
import fcntl
import importlib.util
import io
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
REPO = TOOLS.parents[2]
sys.path.insert(0, str(TOOLS))
sys.dont_write_bytecode = True
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-idle-'))


def _vcs(pid):
    for line in Path('/proc/%d/status' % pid).read_text().splitlines():
        if line.startswith('voluntary_ctxt_switches:'):
            return int(line.split()[1])
    return 0


class BlockingWaits(unittest.TestCase):
    def test_serve_wait_child_blocks_without_50ms_poll(self):
        spec = importlib.util.spec_from_file_location('arm_dnssd_serve_r32', REPO / 'runtime/arm-dnssd/serve.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        # Normal exit
        child = subprocess.Popen([sys.executable, '-c', 'import sys; sys.exit(7)'])
        self.assertEqual(mod._wait_child(child, 5.0), 7)
        # Timeout raises subprocess.TimeoutExpired
        sleeper = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
        try:
            with self.assertRaises(subprocess.TimeoutExpired):
                mod._wait_child(sleeper, 0.15)
        finally:
            sleeper.kill()
            sleeper.wait()
        # No 20 Hz polling while blocked waiting on a child
        helper = (
            'import importlib.util, subprocess, sys\n'
            'spec = importlib.util.spec_from_file_location("s", %r)\n'
            'm = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n'
            'c = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])\n'
            'print("waiting", flush=True)\n'
            'try: m._wait_child(c, 10.0)\n'
            'finally: c.kill(); c.wait()\n'
        ) % str(REPO / 'runtime/arm-dnssd/serve.py')
        p = subprocess.Popen([sys.executable, '-B', '-c', helper], stdout=subprocess.PIPE, text=True)
        assert p.stdout is not None
        self.addCleanup(p.stdout.close)
        try:
            # not time.sleep(0.25): Python under load was still importing (blocking reads count as voluntary switches) when the
            # window began. The helper says when it is about to wait; a polling wait is 20 a second (30 in the window), a
            # blocking one a handful at most, so 8 separates them on a busy box too (4 were seen, with a limit of 3).
            self.assertEqual(p.stdout.readline().strip(), 'waiting')
            time.sleep(0.1)
            v0 = _vcs(p.pid)
            time.sleep(1.5)
            v1 = _vcs(p.pid)
            self.assertLessEqual(v1 - v0, 8, 'expected blocking wait, saw %d vcs in 1.5s' % (v1 - v0))
        finally:
            p.kill()
            p.wait()

    def test_device_channel_wait_uses_select_not_sleep_poll(self):
        spec = importlib.util.spec_from_file_location('dev_chan_r32', REPO / 'runtime/app-runner/device_channel.py')
        dc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dc)
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        gen = object.__new__(dc.DeviceGeneration)
        gen.channel, gen.gen, gen.pid, gen.pidfd, gen.ticks, gen.returncode = ours, 1, None, None, None, None
        with self.assertRaises(subprocess.TimeoutExpired):
            gen.wait(timeout=0.1)
        theirs.send(b'E 1 0')
        t0 = time.monotonic()
        self.assertEqual(gen.wait(timeout=2.0), 0)
        self.assertLess(time.monotonic() - t0, 1.0)   # the answer wakes it; the timeout is 2 s (0.2 s failed on a busy box)

    def test_device_channel_eof_closes_pidfd(self):
        spec = importlib.util.spec_from_file_location('dev_chan_eof_r32', REPO / 'runtime/app-runner/device_channel.py')
        dc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dc)
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(ours.close)
        rfd, wfd = os.pipe()
        self.addCleanup(lambda: os.close(wfd))
        gen = object.__new__(dc.DeviceGeneration)
        gen.channel, gen.gen, gen.pid, gen.pidfd, gen.ticks, gen.returncode = ours, 1, None, rfd, None, None
        theirs.close()
        self.assertEqual(gen.poll(), 99)
        self.assertIsNone(gen.pidfd)
        with self.assertRaises(OSError):
            os.fstat(rfd)

    def test_poll_fds_works_above_fd_1024(self):
        import resource

        import frostline_watch as FW
        soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft <= 1030:
            self.skipTest('RLIMIT_NOFILE too low for fd >= 1024 test')
        rfd, wfd = os.pipe()
        hi = 1028
        try:
            os.dup2(rfd, hi)
            os.write(wfd, b'x')
            self.assertEqual(FW.poll_fds([hi], 0.5), [hi])
        finally:
            for fd in (rfd, wfd, hi):
                try:
                    os.close(fd)
                except OSError:
                    pass

    def test_flmslc_serve_idles_with_inotify_and_drops_malformed_json_without_busy_loop(self):
        with tempfile.TemporaryDirectory() as td:
            os.chmod(td, 0o700)
            p = subprocess.Popen([sys.executable, '-B', str(REPO / 'runtime/indium-metal/msl/flmslc.py'), 'serve', td,
                                  '--plugin', '/nonexistent/flmsl-plugin.so'],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                end = time.monotonic() + 60   # serve makes its request folder when it is up: wait for that, not for 0.25 s
                while time.monotonic() < end and not (Path(td) / 'req').is_dir():
                    time.sleep(0.02)
                self.assertTrue((Path(td) / 'req').is_dir(), 'flmslc serve did not start')
                time.sleep(0.1)
                v0 = _vcs(p.pid)
                time.sleep(1.2)
                v1 = _vcs(p.pid)
                self.assertLessEqual(v1 - v0, 8, 'flmslc serve woke %d times in 1.2s while idle' % (v1 - v0))   # a poll is 24 or more
                # A malformed request (untrusted input): consumed, no result written for it, and NOT a busy loop
                key = 'de' * 32
                bad = Path(td) / 'req' / (key + '.json')
                bad.write_text('{not valid json')
                # serve claims (removes) the request, parses it in a forked worker, then logs BADREQ: wait for that line, not
                # for 0.3 s, which a loaded runner outlasts between the claim and the log. 60 s only bounds a hang.
                log, end = Path(td) / 'serve.log', time.monotonic() + 60
                while time.monotonic() < end and 'BADREQ' not in log.read_text():
                    time.sleep(0.02)
                self.assertIn('BADREQ', log.read_text())
                self.assertFalse(bad.exists(), 'malformed request was not consumed')
                self.assertFalse((Path(td) / (key + '.err')).exists())
                st0 = Path('/proc/%d/stat' % p.pid).read_text().rsplit(')', 1)[-1].split()
                t0 = int(st0[11]) + int(st0[12])
                time.sleep(1.0)
                st1 = Path('/proc/%d/stat' % p.pid).read_text().rsplit(')', 1)[-1].split()
                t1 = int(st1[11]) + int(st1[12])
                self.assertLessEqual(t1 - t0, 2, 'malformed request caused %d CPU ticks in 1s' % (t1 - t0))
            finally:
                p.kill()
                p.wait()

    def test_path_watch_returns_immediately_on_arm_transition_50ms_fixture(self):
        import frostline_watch as FW
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / 'late-dir'
            w = FW.PathWatch([(target, FW.IN_CREATE | FW.IN_MOVED_TO)])
            try:
                self.assertFalse(w.armed)
                # Directory and persistent request appear after scan and before wait() arms the watch
                target.mkdir()
                (target / 'req.json').write_text('{}')
                t0 = time.monotonic()
                w.wait(armed_timeout=0.3, unarmed_timeout=0.05)
                dt = time.monotonic() - t0
                self.assertTrue(w.armed)
                self.assertLess(dt, 0.05, 'arm transition waited %.3fs instead of returning to scan' % dt)
            finally:
                w.close()

    def test_flmslc_holds_its_lock_from_before_the_claim_to_the_result(self) -> None:
        """a request is one service's alone once it is claimed, whichever phone asked: the lock says that its phone has to run on"""
        spec = importlib.util.spec_from_file_location('flmslc_lock_test', REPO / 'runtime/indium-metal/msl/flmslc.py')
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as td, open(Path(td) / 'serve.log', 'a') as log, open(Path(td) / 'serve.log', 'a') as other:
            fcntl.flock(other, fcntl.LOCK_SH)   # another phone's service is at work too: none waits for it

            def locked() -> bool:
                return 'FLOCK' in Path(f'/proc/self/fdinfo/{log.fileno()}').read_text()
            seen, claim = [], mod._claim
            with mock.patch.object(mod, '_claim', side_effect=lambda *a: (seen.append(('claim', locked())), claim(*a))[1]), \
                    mock.patch.object(mod, '_serve_data', side_effect=lambda *a: seen.append(('compile', locked()))):
                req = Path(td) / 'req'
                req.mkdir(mode=0o700)
                name = mod.request_key('kernel void f() {}', {}) + '.json'
                (req / name).write_text(json.dumps({'source': 'kernel void f() {}'}))
                fd = os.open(req, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    self.assertTrue(mod.serve_one(-1, fd, log, name, td))
                    self.assertFalse(locked(), 'a service without work holds nothing')
                    self.assertTrue(mod.serve_one(-1, fd, io.StringIO(), name, td), 'a log that cannot be locked stops nothing')
                finally:
                    os.close(fd)
            self.assertEqual(seen[:2], [('claim', True), ('compile', True)])

    def test_flmslc_never_waits_for_its_lock(self) -> None:
        """whoever holds the log's lock alone holds no phone's shaders up"""
        spec = importlib.util.spec_from_file_location('flmslc_wait_test', REPO / 'runtime/indium-metal/msl/flmslc.py')
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as td, open(Path(td) / 'serve.log', 'a') as log, open(Path(td) / 'serve.log', 'a') as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            with mock.patch.object(mod, '_serve_one', return_value=True):
                work = threading.Thread(target=mod.serve_one, args=(-1, -1, log, 'x.json', td), daemon=True)
                work.start()
                work.join(5)
                waits = work.is_alive()
                fcntl.flock(other, fcntl.LOCK_UN)
                work.join(5)
            self.assertFalse(waits)

    def test_flmslc_unlink_error_counts_no_progress_and_waits(self):
        spec = importlib.util.spec_from_file_location('flmslc_unlink_test', REPO / 'runtime/indium-metal/msl/flmslc.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as td:
            os.chmod(td, 0o700)
            req = Path(td) / 'req'
            req.mkdir(mode=0o700)
            (req / (mod.request_key('kernel void f() {}', {}) + '.json')).write_text(json.dumps({'source': 'kernel void f() {}'}))
            compiles = []
            waits = []

            class FakeWatch:
                def drain(self):
                    return False, False

                def wait(self, **kw):
                    waits.append(1)
                    raise StopIteration('waited')

                def close(self):
                    pass

            class FakeWM:
                IN_CREATE = 0x100
                IN_MOVED_TO = 0x80

                def PathWatch(self, targets):
                    return FakeWatch()

            with mock.patch.object(mod, '_load_watch_module', return_value=FakeWM()), \
                    mock.patch.object(mod, 'compile_msl', side_effect=lambda *a, **k: (compiles.append(1), (b'LIB', {}, []))[1]), \
                    mock.patch.object(mod.os, 'unlink', side_effect=PermissionError('denied')), \
                    mock.patch.dict(os.environ), mock.patch.object(mod.tempfile, 'tempdir', None):
                with self.assertRaises(StopIteration):
                    mod.serve(td, '/kit/flmsl-plugin.so')
            # #1514 F1: a request is removed before it is compiled; one that cannot be removed is never compiled (a later
            # service would replay it) and is skipped until it changes, without a busy loop
            self.assertEqual(len(compiles), 0, 'a request that could not be claimed was compiled')
            self.assertEqual(len(waits), 1)

    def test_install_sh_fails_install_on_custody_refresh_error(self):
        src = (REPO / 'canon/stack/kit/install.sh').read_text()
        line = next((l for l in src.splitlines() if '--refresh-custody' in l), '')
        self.assertIn('doit "Base-layer custody"', line)
        self.assertNotIn('|| true', line)


class MonitorIdleAndRelease(unittest.TestCase):
    def test_monitor_release_wakes_immediately_and_captures_late_frame_with_frozen_present(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            prefix, out = d / 'dn-00001111/p', d / 'run'
            (prefix / 'frames').mkdir(parents=True)
            out.mkdir()
            unit = 'ios-linux-app-h85-I-20261211T120000Z-011110'   # the launch unit the supervisor named; d is the state root
            ctl, apprun = d / 'controller-runs' / 'app-h85-I-20261211T120000Z-011110', d / 'apprun'
            ctl.mkdir(parents=True, mode=0o700)
            ctl.parent.chmod(0o700)   # as launch.py makes them (SEC-2703 N-1)
            apprun.mkdir()
            (out / 'launch.stdout').write_text(json.dumps({'controller': str(ctl), 'unit': unit}) + '\n')
            (ctl / 'app.stdout').write_text(str(apprun) + '\n')
            (apprun / 'stderr.log').write_text('frostline-milestone name=did-finish-launching\n')
            (prefix / 'frames/display.present').write_bytes(struct.pack('<IIQQ', 0x52504c46, 1, 2, 1) + b'\0' * 48)
            (prefix / 'frames/display.rgba').write_bytes(b'\x11\x22\x33\xff' * (402 * 874))
            env = dict(os.environ, FROSTLINE_HOME=str(TOOLS.parent), FROSTLINE_STATE=str(d),
                       FROSTLINE_DEVICE='d1', FROSTLINE_UI_MARKER='ms:did-finish-launching', FROSTLINE_LAUNCH_UNIT=unit)
            p = subprocess.Popen([sys.executable, '-B', str(TOOLS / 'monitor.py'), str(prefix), str(out), '30'],
                                 env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            import hashlib

            def seen(sha: str) -> bool:
                """whether the monitor has put a timeline row for this frame: it has READ the frame, which is what moves its last
                change (a started process says nothing: Python under load can take seconds before its first pass)"""
                try:
                    lines = (out / 'timeline.jsonl').read_text().splitlines()
                except OSError:
                    return False
                for line in lines:
                    try:
                        if json.loads(line).get('sha256') == sha:
                            return True
                    except ValueError:      # the monitor is writing this line right now
                        pass
                return False

            def wait_for(cond: Callable[[], object], what: str, s: float = 90.0) -> None:
                end = time.monotonic() + s
                while time.monotonic() < end:
                    if cond():
                        return
                    self.assertIsNone(p.poll(), 'the monitor ended before: ' + what)
                    time.sleep(0.02)
                self.fail('timed out waiting for ' + what)
            try:
                # The old test slept fixed times from the start of the process (0.4 s, then 5.8 s past ACTIVE_S) and read the
                # monitor's wakeups after that: a monitor that started late was still in its fast cadence and "woke too
                # often" (265 in 2.2 s). Every step now waits for what the monitor has DONE.
                wait_for(lambda: seen(hashlib.sha256(b'\x11\x22\x33\xff' * (402 * 874)).hexdigest()), 'the first frame to be read')
                (prefix / 'frames/display.present').write_bytes(struct.pack('<IIQQ', 0x52504c46, 1, 4, 2) + b'\0' * 48)
                (prefix / 'frames/display.rgba').write_bytes(b'\x44\x55\x66\xff' * (402 * 874))
                wait_for(lambda: seen(hashlib.sha256(b'\x44\x55\x66\xff' * (402 * 874)).hexdigest()), 'the changed frame to be read')
                changed = time.monotonic()   # the monitor's last change is at or before this moment
                # past ACTIVE_S (5 s) from the last change, so the monitor is in its idle cadence (its loop passes every 0.08 s
                # until then): 1 s of margin for a pass that is late
                time.sleep(max(0.0, changed + 5.0 + 1.0 - time.monotonic()))
                v0 = _vcs(p.pid)
                time.sleep(2.2)
                v1 = _vcs(p.pid)
                # Idle passes are 1 s apart and cost a few voluntary switches each (2 to 5 a second, MEASURED on a busy box); the
                # fast cadence (a pass every 0.08 s) is 12 or more a second and was 44 to 200 when the monitor had not gone idle.
                # 8 a second tells them apart; 2.5 was inside the idle monitor's own range under load.
                self.assertLessEqual((v1 - v0) / 2.2, 8.0, 'monitor woke too often while idle: %d in 2.2s' % (v1 - v0))
                # Mutate display.rgba while display.present stays frozen, then release -> late frame must be in timeline
                late_raw = b'\x77\x88\x99\xff' * (402 * 874)
                # The release must land just after a wake: the monitor is then at the start of its 1 s idle sleep, so a monitor
                # that did NOT wake on the release would take most of that second (a release at a random moment of the sleep
                # could be "answered at once" by luck, and was). The late frame is written after that wake, so that only the
                # release's own pass can be the one that reads it.
                wake = _vcs(p.pid)
                wait_for(lambda: _vcs(p.pid) != wake, 'an idle wake of the monitor', s=10.0)
                (prefix / 'frames/display.rgba').write_bytes(late_raw)
                t0 = time.monotonic()
                (out / 'release').write_text('1')
                p.wait(timeout=30.0)
                # woken by the release: the monitor's exit work only (0.6 s on a box at load 60 to 100). Not woken: the rest of
                # its 1 s idle sleep, about 0.95 s from this wake. 0.9 s sits between them (0.5 s failed at 0.6 and 0.8 at 0.804
                # under load).
                self.assertLess(time.monotonic() - t0, 0.9, 'inotify release wakeup was slow')
                late_sha = hashlib.sha256(late_raw).hexdigest()
                rows = [json.loads(l) for l in (out / 'timeline.jsonl').read_text().splitlines()]
                self.assertTrue(any(r.get('sha256') == late_sha for r in rows), 'late frame with frozen display.present was missed')
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()


class SupervisorIdle(unittest.TestCase):
    def test_boot_id_is_cached_and_repin_follow_reads_the_record_once_per_timer(self):
        import frostline_core as F
        b1 = F._boot_id()
        self.assertIsNotNone(b1)
        self.assertEqual(F._boot_id(), b1)
        # _repin_follow asks the store for the record when its 2 s timer is due, never between
        st = {}
        calls = []
        old_read = F.read_session
        try:
            F.read_session = lambda: (calls.append(1), {'id': 's1', 'cpus': [0, 1]})[1]
            F._repin_follow('s1', state=st)
            F._repin_follow('s1', state=st)   # the timer is not due
            self.assertEqual(len(calls), 1)
            st['t'] = 0
            F._repin_follow('s1', state=st)
            self.assertEqual(len(calls), 2)
        finally:
            F.read_session = old_read

    def test_supervise_tail_stop_file_wakes_immediately_even_after_dir_replacement(self):
        import frostline_core as F
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            state_dir = d / 'state'; state_dir.mkdir()
            run = d / 'run'; run.mkdir()
            stop_file = state_dir / 'stop-s1'
            proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
            s = {'id': 's1', 'state': 'ready', 't_up': time.time(), 'run': str(run), 'app_run': str(run), 'boot': {}}
            stopped = []
            try:
                old_stop, old_reap, old_fin = F.stop_run, F.reap_leftovers, F._frame_logs_finish
                F.stop_run = lambda sess, p: (stopped.append(time.monotonic()), p.terminate())
                F.reap_leftovers = lambda sess: ([], [])
                F._frame_logs_finish = lambda: {}
                try:
                    import threading
                    t_create = []

                    def trigger():
                        time.sleep(0.3)
                        # Replace the watched state directory (IN_MOVE_SELF) before writing stop-s1
                        state_dir.rename(d / 'state.old')
                        state_dir.mkdir()
                        time.sleep(0.15)
                        t_create.append(time.monotonic())
                        stop_file.write_text('1')

                    th = threading.Thread(target=trigger, daemon=True)
                    th.start()
                    F.supervise_tail(s, proc, stop_file, lambda **kw: s.update(kw), run, None)
                    th.join(timeout=3)
                    self.assertTrue(stopped)
                    self.assertLess(stopped[0] - t_create[0], 0.9, 'stop_file after dir replacement took too long')
                finally:
                    F.stop_run, F.reap_leftovers, F._frame_logs_finish = old_stop, old_reap, old_fin
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

    def test_supervise_tail_rebinds_app_pidfd_on_receipt_change_and_leaks_no_fd(self):
        import frostline_core as F
        import frostline_runs as FRU
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            run = d / 'run'; run.mkdir()
            frames = d / 'frames'; frames.mkdir()
            stop_file = d / 'stop-s2'
            proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
            app1 = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
            app2 = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])   # ended by the test, once it is bound
            (frames / 'client-pid.txt').write_text('%d\n' % app1.pid)
            s = {'id': 's2', 'state': 'ready', 't_up': time.time(), 'run': str(run), 'app_run': str(run),
                 'frames': str(frames), 'boot': {}}
            fds_before = len(os.listdir('/proc/self/fd'))
            try:
                old_stop, old_reap, old_fin, old_raw, old_below = (
                    F.stop_run, F.reap_leftovers, F._frame_logs_finish, F.read_session_raw, FRU.below_session)
                F.stop_run = lambda sess, p: p.terminate()
                F.reap_leftovers = lambda sess: ([], [])
                F._frame_logs_finish = lambda: {}
                F.read_session_raw = lambda: dict(s)
                FRU.below_session = lambda sess, pid: pid in (app1.pid, app2.pid)
                try:
                    import threading

                    def bound(pid: int) -> bool:
                        """whether this process holds a pidfd of PID (its fdinfo names the process)"""
                        for fd in os.listdir('/proc/self/fd'):
                            try:
                                if f'\nPid:\t{pid}\n' in '\n' + Path('/proc/self/fdinfo/' + fd).read_text():
                                    return True
                            except OSError:
                                pass
                        return False

                    problems = []

                    def exited_pid() -> object:
                        rec = s.get('app_exit')
                        return rec.get('pid') if isinstance(rec, dict) else None

                    def until(cond: Callable[[], object], what: str) -> bool:
                        end = time.monotonic() + 60
                        while time.monotonic() < end and not cond():
                            time.sleep(0.01)
                        if not cond():
                            problems.append(what)
                        return not problems

                    def swap_and_stop() -> None:
                        # Every step waits for what the supervisor has done. The old test slept 0.2 s, swapped the receipt, and let app2
                        # end on its own 0.4 s timer: on a busy box app2 was gone before the supervisor looked at the new receipt (9 of
                        # 90 runs at load 55), and no exit of app2 was ever recorded.
                        try:
                            if until(lambda: bound(app1.pid), 'the supervisor never bound the first app'):
                                # Swap receipt to app2 while app1 stays alive; wait for the rebind, end app2, wait for its exit record
                                (frames / 'client-pid.txt').write_text('%d\n' % app2.pid)
                            if until(lambda: bound(app2.pid), 'the supervisor never rebound to the new receipt'):
                                app2.terminate()
                                app2.wait(timeout=30)
                                until(lambda: exited_pid() == app2.pid, 'the exit of the new app was never recorded')
                        finally:
                            stop_file.write_text('1')   # whatever happened, the supervisor is told to stop

                    th = threading.Thread(target=swap_and_stop, daemon=True)
                    th.start()
                    F.supervise_tail(s, proc, stop_file, lambda **kw: s.update(kw), run, None)
                    th.join(timeout=60)
                    self.assertEqual(problems, [])
                    self.assertEqual((s.get('app_exit') or {}).get('pid'), app2.pid, s)
                finally:
                    F.stop_run, F.reap_leftovers, F._frame_logs_finish, F.read_session_raw, FRU.below_session = (
                        old_stop, old_reap, old_fin, old_raw, old_below)
            finally:
                for p in (proc, app1, app2):
                    if p.poll() is None:
                        p.kill()
                        p.wait()
            self.assertLessEqual(len(os.listdir('/proc/self/fd')), fds_before, 'supervise_tail leaked an fd')


if __name__ == '__main__':
    unittest.main()
