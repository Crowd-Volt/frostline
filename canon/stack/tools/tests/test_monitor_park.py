"""go-device-worker r4 (DESIGN 9.2): monitor.py parks in the Go worker after the first UI frame and writes the same timeline.

Each case drives the same fake launch (prefix frames, the launch's own stderr.log, a tracked process) through monitor.py
twice: without a worker binary and with the worker built for this host (skipped without `go`), and compares the
rows. Run: python3 -m unittest canon/stack/tools/tests/test_monitor_park.py"""
from _scratch import scratch_dir
import ctypes
import hashlib
import json
import math
import os
import select
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-monpark-'))

from test_resident_worker import worker_binary   # noqa: E402

SIZE = (402, 874)
FRAME = SIZE[0] * SIZE[1] * 4


def frame(b, size: tuple[int, int] = SIZE):
    return bytes(b) * (size[0] * size[1])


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


UNIT = 'ios-linux-app-h85-I-20261211T120000Z-0cafe0'   # the launch unit the supervisor named

class Launch:
    """A fake launch for monitor.py: PREFIX/frames, RUN/launch.stdout -> controller -> app.stdout -> stderr.log."""
    def __init__(self, d, bound, go, extra_env=None, size: tuple[int, int] = SIZE, first: 'bytes | None' = None):
        self.d, self.size = d, size
        self.prefix, self.out = d / 'dn-0000cafe/p', d / 'x/run'
        (self.prefix / 'frames').mkdir(parents=True)
        self.out.mkdir(parents=True)
        # the launch's own controller, from the unit the supervisor named (FROSTLINE_LAUNCH_UNIT; d is the state root)
        ctl, self.apprun = d / 'controller-runs' / ('app-h85-I-' + UNIT.rsplit('-I-', 1)[1]), d / 'apprun'
        ctl.mkdir(parents=True, mode=0o700)
        ctl.parent.chmod(0o700)   # as launch.py makes them (SEC-2703 N-1)
        self.apprun.mkdir()
        (self.out / 'launch.stdout').write_text(json.dumps({'controller': str(ctl), 'unit': UNIT}) + '\n')
        (ctl / 'app.stdout').write_text(str(self.apprun) + '\n')
        self.stderr = self.apprun / 'stderr.log'
        self.stderr.write_text('frostline-milestone name=did-finish-launching\n')
        self.seq = 1
        self.present()
        self.set_frame(first or frame(b'\x11\x22\x33\xff', size))
        env = dict(os.environ, FROSTLINE_STATE=str(d), FROSTLINE_DEVICE='d1', FROSTLINE_UI_MARKER='ms:did-finish-launching',
                   FROSTLINE_LAUNCH_UNIT=UNIT)
        env.pop('FROSTLINE_MONITOR_FRAMES', None)
        env.pop('FROSTLINE_FIXTURE', None)
        if go:
            env['FROSTLINE_RESIDENT_DIR'] = str(go.parent)
        env.update(extra_env or {})
        self.err = open(d / 'monitor.stderr', 'wb')
        self.p = subprocess.Popen([sys.executable, '-B', str(TOOLS / 'monitor.py'), str(self.prefix), str(self.out),
                                   str(bound)], env=env, stdout=subprocess.DEVNULL, stderr=self.err)
        self.kids = []

    def present(self):
        self.seq += 1
        (self.prefix / 'frames/display.present').write_bytes(struct.pack('<IIQQQddIIII', 0x52504c46, 1, self.seq, self.seq, 0, 0, 0, *self.size, 0, 0))

    def set_frame(self, raw):
        tmp = self.prefix / 'frames/.rgba'
        tmp.write_bytes(raw)
        os.replace(tmp, self.prefix / 'frames/display.rgba')
        self.present()

    def log(self, text):
        with self.stderr.open('a') as f:
            f.write(text)

    def rows(self):
        try:
            return [json.loads(l) for l in (self.out / 'timeline.jsonl').read_text().splitlines()]
        except OSError:
            return []

    def has(self, pred):
        return any(pred(r) for r in self.rows())

    def first_ui(self):
        """the UI marker opens detection; the next new frame is the first UI frame"""
        assert wait_for(lambda: self.has(lambda r: r.get('marker') == 'ms:did-finish-launching')), self.rows()
        self.set_frame(frame(b'\x01\x02\x03\xff', self.size))
        return wait_for(lambda: self.has(lambda r: r['event'] == 'first-ui-frame'))

    def tracked(self):
        """a process named mldr from its exec on, as a real one is. Named later (prctl after the interpreter started), a scan
        that landed in between read python3, and the scanner looks at a wrong name again only while the process is younger than
        3 s: an idle monitor scans every 5 s, so that one look decided it, and it was never tracked (no cpu row,
        test_rows_are_python_json_byte_for_byte, 12-08). A loaded box widened the gap."""
        mldr = self.d / 'mldr'
        mldr.symlink_to(sys.executable)
        k = subprocess.Popen([str(mldr), '-c', 'import time; time.sleep(30)', str(self.prefix) + '/bin/DisplayHost'])
        self.kids.append(k)
        return k

    def close(self):
        for k in self.kids + [self.p]:
            if k.poll() is None:
                k.kill()
                k.wait()
        self.err.close()


def scenario(go):
    """first UI -> (parked) stderr markers + bootstrap counts, a tracked process, two frame changes, release"""
    with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
        L = Launch(Path(td), 60, go)
        try:
            assert L.first_ui(), L.rows()
            assert (L.out / 'first-presented.rgba').read_bytes() == frame(b'\x11\x22\x33\xff')
            if go:
                assert wait_for(lambda: comm(L.p.pid) == 'frostline-resid'), (Path(td) / 'monitor.stderr').read_text()
            L.log('bootstrap-reply service=com.apple.diagnosticd a\nbootstrap-reply service=b\nother line\n'
                  'frostline-milestone name=home-shown\n[RCTMultipartDataTask] GET http://127.0.0.1:18083/index.bundle\n'
                  'bootstrap-reply service=com.apple.diagnosticd partial')
            assert wait_for(lambda: L.has(lambda r: r.get('marker') == 'ms:home-shown'))
            k = L.tracked()
            assert wait_for(lambda: L.has(lambda r: r['event'] == 'proc' and r['pid'] == k.pid), timeout=10)
            assert wait_for(lambda: L.has(lambda r: r['event'] == 'cpu' and r['pid'] == k.pid), timeout=10)
            L.set_frame(frame(b'\x44\x55\x66\xff'))
            assert wait_for(lambda: L.has(lambda r: r['event'] == 'frame' and r['index'] == 2))
            L.set_frame(frame(b'\x11\x22\x33\xff'))
            assert wait_for(lambda: L.has(lambda r: r['event'] == 'frame-repeat'))
            L.log(' end\n')
            assert wait_for(lambda: L.has(lambda r: r['event'] == 'bootstrap-count' and r['diagnosticd'] == 2))
            parked = comm(L.p.pid)
            (L.out / 'release').write_text('1')
            L.p.wait(timeout=10)
            return L.rows(), parked, L.p.returncode, k.pid, (Path(td) / 'monitor.stderr').read_text()
        finally:
            L.close()


def shape(rows, kid):
    """the rows without times, cpu amounts and stderr chunking"""
    out = []
    for r in rows:
        r = {k: v for k, v in r.items() if k not in ('t', 'wall', 'since_eval', 'mono', 'wall_now')}
        ev = r['event']
        if ev == 'bootstrap-count':
            continue
        if ev in ('cpu', 'proc'):
            if r['pid'] != kid:
                continue
            if ev == 'cpu':
                r = {'event': 'cpu', 'pid': 'kid', 'comm': r['comm']}
            else:
                r = dict(r, pid='kid', started_epoch=None, since_monitor_s=None,
                         cmdline=r['cmdline'].split('/dn-0000cafe/', 1)[-1])
        if ev == 'stderr-open':
            r['path'] = Path(r['path']).name
        if ev == 'monitor-start':
            r['prefix'] = None
        if ev == 'monitor-end':
            r['ui_before_ui_s'] = None
        if ev == 'cpu' and r in out:   # a sample per pass: when and how often one lands among the other rows is the clock's
            continue
        out.append(r)
    return out


class Passes:
    """Counts the monitor's loop passes. Both arms read frames/display.present once a pass (present_key's pread), and each
    read is an IN_ACCESS on it. Context switches counted the Go runtime's own threads too: resting, the parked worker
    switched 40 to 64 times a second on a box at load 30 to 55 (12-10), and 134 at the 80 ms period, against a bound of 55"""
    IN_ACCESS = 0x1

    def __init__(self, path: Path) -> None:
        libc = ctypes.CDLL('libc.so.6', use_errno=True)
        self.fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        assert self.fd >= 0 and libc.inotify_add_watch(self.fd, os.fsencode(str(path)), self.IN_ACCESS) >= 0, ctypes.get_errno()
        self.n = 0

    def sleep(self, seconds: float) -> None:
        """sleeps, reading each event as it comes: inotify merges an event into an identical one still unread"""
        end = time.monotonic() + seconds
        p = select.poll()
        p.register(self.fd, select.POLLIN)
        while (left := end - time.monotonic()) > 0:
            if p.poll(math.ceil(left * 1000)):
                buf, off = os.read(self.fd, 65536), 0
                while off < len(buf):
                    _, mask, _, name_len = struct.unpack_from('iIII', buf, off)
                    off += 16 + name_len
                    self.n += bool(mask & self.IN_ACCESS)

    def close(self) -> None:
        os.close(self.fd)


def log_for(launch: "Launch", seconds: float, passes: Passes) -> None:
    """one diagnostic line every half second, as an idle device writes them"""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        launch.log('frostline-tick t=1\n')
        passes.sleep(0.5)


@unittest.skipIf(worker_binary() is None, 'no Go toolchain')
class ParkedMonitor(unittest.TestCase):
    maxDiff = None
    def test_same_rows_both_arms(self):
        go_rows, parked, rc1, kid1, err1 = scenario(worker_binary())
        py_rows, _, rc0, kid0, err0 = scenario(None)
        self.assertEqual(parked, 'frostline-resid', err1)
        self.assertNotIn('resumed', err0)
        self.assertEqual((rc1, rc0), (0, 0))
        self.assertIn('monitor resumed (end)', err1)
        a, b = shape(go_rows, kid1), shape(py_rows, kid0)
        self.assertEqual(a, b)
        end = [r for r in go_rows if r['event'] == 'monitor-end'][0]
        self.assertEqual((end['reason'], end['unique_frames'], end['eval_seen']), ('explicit-keepalive-release', 3, True))
        last = [r for r in go_rows if r['event'] == 'bootstrap-count'][-1]
        self.assertEqual((last['diagnosticd'], last['replies']), (2, 3))

    def test_a_screen_of_any_size(self) -> None:
        for name, size in (('iPhone 17', SIZE), ('iPhone 17 Pro Max', (440, 956)), ('iPad', (820, 1180))):
            for go in (None, worker_binary()):
                with self.subTest(name, go=go is not None), tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
                    self.follows(Path(td), size, go)

    def follows(self, d: Path, size: tuple[int, int], go: "Path | None") -> None:
        """the empty picture, also under a status bar, is not the app's first one; what comes after the first is followed"""
        def sha(raw: bytes) -> str:
            return hashlib.sha256(raw).hexdigest()
        empty, app = frame(b'\0\0\0\0', size), frame(b'\x01\x02\x03\xff', size)
        bar = frame(b'\xff\xff\xff\xff', (size[0], 60))
        bar += empty[len(bar):]
        L = Launch(d, 60, go, size=size, first=empty)

        def said(event: str, raw: bytes) -> bool:
            return wait_for(lambda: L.has(lambda r: r['event'] == event and r['sha256'] == sha(raw)))
        try:
            self.assertTrue(said('frame', empty), L.rows())
            L.set_frame(bar)
            self.assertTrue(said('frame', bar), L.rows())
            self.assertTrue(L.first_ui(), L.rows())
            first = [(r['event'], r['sha256']) for r in L.rows() if r['event'] in ('first-frame', 'first-ui-frame')]
            self.assertEqual(first, [('first-frame', sha(app)), ('first-ui-frame', sha(app))])
            self.assertEqual((L.out / 'first-presented.rgba').read_bytes(), app)
            if go:
                self.assertTrue(wait_for(lambda: comm(L.p.pid) == 'frostline-resid'), (d / 'monitor.stderr').read_text())
            L.set_frame(empty)
            L.size = (size[0] + 200, size[1])   # a phone that unfolds
            for raw in (frame(b'\x44\x55\x66\xff', L.size), frame(b'\0\0\0\0', L.size)):
                L.set_frame(raw)
                self.assertTrue(said('frame', raw), L.rows())
            frames = {r['sha256']: (r['known'], r['bytes']) for r in L.rows() if r['event'] == 'frame'}
            self.assertEqual({frames[sha(x)] for x in (empty, bar)}, {('blank', len(empty))})
            self.assertEqual(frames[sha(raw)], ('blank', len(raw)))
        finally:
            L.close()

    def test_an_idle_device_that_only_logs_lets_the_monitor_rest(self) -> None:
        """density 12-04: new stderr counted as activity, and an idle device logs about two diagnostic lines a second, so the
        monitor passed every 80 ms for as long as the device lived. Its stderr watch still reads each line at once"""
        with self.subTest(go=True):
            self.rests_while_logged(worker_binary())
        with self.subTest(go=False):
            self.rests_while_logged(None)

    def rests_while_logged(self, go: "Path | None") -> None:
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
            L = Launch(Path(td), 60, go)
            passes = Passes(L.prefix / 'frames/display.present')
            try:
                self.assertTrue(L.first_ui(), L.rows())
                if go:
                    self.assertTrue(wait_for(lambda: comm(L.p.pid) == 'frostline-resid'), (Path(td) / 'monitor.stderr').read_text())
                log_for(L, 6.5, passes)   # past the 5 s after the last new frame
                before, t0 = passes.n, time.monotonic()
                log_for(L, 4, passes)
                self.assertGreater(passes.n, before)   # the count sees passes at all
                # resting: a pass a log line, 2 a second (12-10: 2.0 in both arms). At the 80 ms period: 12 to 12.5
                self.assertLess((passes.n - before) / (time.monotonic() - t0), 6)
                L.log('frostline-milestone name=late-line\n')
                self.assertTrue(wait_for(lambda: L.has(lambda r: r.get('marker') == 'ms:late-line'), timeout=0.6, step=0.02))
            finally:
                passes.close()
                L.close()

    def test_rows_are_python_json_byte_for_byte(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
            L = Launch(Path(td), 60, worker_binary())
            try:
                self.assertTrue(L.first_ui())
                self.assertTrue(wait_for(lambda: comm(L.p.pid) == 'frostline-resid'))
                L.log('frostline-milestone name=caf\xe9-x\nfrostline-milestone name=ok-two \n')
                k = L.tracked()
                self.assertTrue(wait_for(lambda: L.has(lambda r: r['event'] == 'cpu' and r['pid'] == k.pid), timeout=10))
                lines = (L.out / 'timeline.jsonl').read_text().splitlines()
                for line in lines:
                    self.assertEqual(line, json.dumps(json.loads(line), sort_keys=True))
                self.assertTrue(L.has(lambda r: r.get('marker') == 'ms:ok-two'))
            finally:
                L.close()

    def test_bound_ends_in_python(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
            # the bound counts from the monitor's start, and the first UI and the park have to fit into it: 4 s did not on a
            # loaded box (12-03). That it parked is read from what it said on coming back, not caught between two polls
            L = Launch(Path(td), 20, worker_binary())
            try:
                self.assertTrue(L.first_ui())
                L.p.wait(timeout=60)
                self.assertIn('monitor resumed (end)', (Path(td) / 'monitor.stderr').read_text())
                end = [r for r in L.rows() if r['event'] == 'monitor-end']
                self.assertEqual(len(end), 1)
                self.assertEqual(end[0]['reason'], 'bound')
                self.assertEqual(L.p.returncode, 0)
            finally:
                L.close()

    def test_sigterm_exits_like_python(self):
        """Both arms drain stderr and log the terminated monitor before exiting."""
        for go in (worker_binary(), None):
            with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
                L = Launch(Path(td), 60, go)
                try:
                    self.assertTrue(L.first_ui())
                    if go:
                        self.assertTrue(wait_for(lambda: comm(L.p.pid) == 'frostline-resid'))
                    else:
                        time.sleep(0.5)
                    t = time.monotonic()
                    L.p.send_signal(signal.SIGTERM)
                    L.p.wait(timeout=10)
                    self.assertLess(time.monotonic() - t, 3.0)
                    self.assertEqual(L.p.returncode, 0, go)
                    ends = [r['reason'] for r in L.rows() if r['event'] == 'monitor-end']
                    self.assertEqual(ends, ['terminated'], go)
                finally:
                    L.close()

    def test_a_killed_supervisor_ends_the_run(self) -> None:
        """Nothing else would: its processes stayed until the next `up` or `down` of that name. The monitor's end is the run's
        (run.sh saves the app's data, stops the launch unit and takes the mounts away), and it says why."""
        import frostline_sessions as SS
        for go in (worker_binary(), None):
            with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td, \
                    subprocess.Popen(['sleep', '60']) as supervisor:
                L = Launch(Path(td), 60, go, {'FROSTLINE_SUPERVISOR': f'{supervisor.pid} {SS.pidfs_inode(supervisor.pid)}'})
                try:
                    self.assertTrue(L.first_ui())
                    if go:
                        self.assertTrue(wait_for(lambda pid=L.p.pid: comm(pid) == 'frostline-resid'))
                    time.sleep(1.5)
                    self.assertIsNone(L.p.poll(), 'a supervisor that lives ends nothing')
                    supervisor.kill()   # not taken in yet: a process that has ended and whose parent has not asked is gone too
                    self.assertEqual(L.p.wait(timeout=20), 0)
                    self.assertEqual([r['reason'] for r in L.rows() if r['event'] == 'monitor-end'], ['supervisor-gone'], go)
                finally:
                    supervisor.kill()
                    L.close()

    def test_a_supervisor_is_judged_by_what_names_it(self) -> None:
        """Another process that got its number is not it; a run nobody supervises and a kernel without pidfs inodes are not judged."""
        import frostline_sessions as SS
        me, mine = os.getpid(), SS.pidfs_inode(os.getpid())
        if not mine:
            self.skipTest('no pidfs inodes on this kernel')
        for named, ends in ((f'{me} {mine + 1}', True), (f'{me} 0', False), ('', False), ('x', False)):
            for go in (worker_binary(), None):
                with self.subTest(named=named, go=bool(go)), tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
                    L = Launch(Path(td), 60, go, {'FROSTLINE_SUPERVISOR': named})
                    try:
                        if ends:
                            self.assertEqual(L.p.wait(timeout=20), 0)
                        else:
                            self.assertTrue(L.first_ui())
                            time.sleep(1.5)
                            self.assertIsNone(L.p.poll())
                    finally:
                        L.close()

    def test_refused_record_and_panics_stay_in_python(self):
        for how in ('init', 'loop'):
            with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
                L = Launch(Path(td), 60, worker_binary(), {'FROSTLINE_RESIDENT_TEST_PANIC': how})
                try:
                    self.assertTrue(L.first_ui())
                    err = Path(td) / 'monitor.stderr'
                    self.assertTrue(wait_for(lambda: 'monitor resumed (stay' in err.read_text()), err.read_text())
                    L.log('frostline-milestone name=after-stay\n')
                    self.assertTrue(wait_for(lambda: L.has(lambda r: r.get('marker') == 'ms:after-stay')))
                    self.assertEqual(comm(L.p.pid), 'python3')
                    (L.out / 'release').write_text('1')
                    L.p.wait(timeout=10)
                    end = [r for r in L.rows() if r['event'] == 'monitor-end']
                    self.assertEqual([e['reason'] for e in end], ['explicit-keepalive-release'])
                    marks = [r['marker'] for r in L.rows() if r['event'] == 'marker']
                    self.assertEqual(len(marks), len(set(marks)), marks)   # the state came back: nothing read twice
                finally:
                    L.close()

    def test_frame_files_do_not_park(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as td:
            L = Launch(Path(td), 60, worker_binary(), {'FROSTLINE_MONITOR_FRAMES': 'png'})
            try:
                self.assertTrue(L.first_ui())
                time.sleep(0.6)
                self.assertEqual(comm(L.p.pid), 'python3')
            finally:
                L.close()


if __name__ == '__main__':
    unittest.main()
