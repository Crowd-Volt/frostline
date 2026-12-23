"""lab 4 t82: L4-0242 (the frame monitor tracks only its own launch's processes; idle cadence after first UI) and L4-0245 (`up`
refuses at once when the box is full, naming who holds which device; re-pinning keeps a device's CPUs where it can and locks
the session file it rewrites). Run: python3 -m unittest canon/stack/tools/tests/test_idle_capacity_t82.py"""
import ctypes
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.dont_write_bytecode = True
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-t82-'))


class MonitorOwnProcesses(unittest.TestCase):
    """L4-0242: with N devices each monitor followed every device's mldr/darlingserver/DisplayHost (O(N^2) cpu rows, foreign
    processes in the run's timeline and doctor). Only processes naming this PREFIX or in this launch's units are tracked."""

    def nap(self, comm, *argv):
        code = ('import ctypes, time; ctypes.CDLL(None).prctl(15, %r, 0, 0, 0); time.sleep(120)' % comm.encode())
        return subprocess.Popen([sys.executable, '-c', code] + list(argv))

    def test_foreign_mldr_not_tracked(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            prefix, out = d / 'dn-0000aaaa' / 'p', d / 'run'
            (prefix / 'frames').mkdir(parents=True)
            out.mkdir()
            (out / 'launch.stdout').write_text(json.dumps({'unit': 'ios-linux-app-h85-I-test-nonexistent'}) + '\n')
            own = self.nap('mldr', str(prefix) + '/bin/DisplayHost')
            other = self.nap('mldr', str(d / 'dn-0000bbbb' / 'p') + '/bin/DisplayHost')
            try:
                time.sleep(0.3)
                env = dict(os.environ, FROSTLINE_STATE=str(d), FROSTLINE_DEVICE='d1')
                # ended once it has sampled its own process, which a scan finds beside any other it would take: with a
                # 2 s bound a loaded box ended the monitor before its first scan
                monitor = subprocess.Popen([sys.executable, '-B', str(TOOLS / 'monitor.py'), str(prefix), str(out), '60'],
                                           env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.addCleanup(monitor.wait)
                self.addCleanup(monitor.kill)
                timeline = out / 'timeline.jsonl'
                while monitor.poll() is None and not (timeline.exists() and '"event": "cpu"' in timeline.read_text()):
                    time.sleep(0.05)
                monitor.terminate()
                monitor.wait(timeout=30)
            finally:
                for p in (own, other):
                    p.kill()
                    p.wait()
            rows = [json.loads(l) for l in (out / 'timeline.jsonl').read_text().splitlines()]
            procs = {r['pid'] for r in rows if r['event'] == 'proc'}
            cpus = {r['pid'] for r in rows if r['event'] == 'cpu'}
            self.assertIn(own.pid, procs)
            self.assertNotIn(other.pid, procs)
            self.assertNotIn(other.pid, cpus)

    def test_idle_cadence_after_first_ui(self):
        src = (TOOLS / 'monitor.py').read_text()
        self.assertIn('SCAN_S, IDLE_SCAN_S, FULL_FRAME_S, PRESENT_FALLBACK_S, CPU_IDLE_S, CPU_FAST_S, ACTIVE_S, IDLE_SLEEP_S = (', src)
        self.assertIn('1.0, 5.0, 1.0, 2.0, 5.0, 60.0, 5.0, 1.0)', src)
        self.assertIn("key = present_key() if ui_first is not None else None", src)   # before first UI: every loop, as before
        self.assertIn("wait_s = IDLE_SLEEP_S if ui_first is not None and now - last_change > ACTIVE_S else 0.08", src)
        self.assertIn("deadline = time.monotonic() + wait_s", src)   # the wake floor shares this deadline (r2 review)
        self.assertIn("_WATCH.wait(armed_timeout=left", src)


class MonitorWakeFloor(unittest.TestCase):
    """active density r2: after the first UI, stderr writes wake the monitor at most once per LOOP_MIN_S (0.08 s); every line is
    still read (the byte count reaches the end of the file). FROSTLINE_MONITOR_MIN_PERIOD_S=0 wakes on every write, as before."""

    def passes(self, floor):
        import threading
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            prefix, out = d / 'dn-0000cccc' / 'p', d / 'run'
            (prefix / 'frames').mkdir(parents=True)
            out.mkdir()
            run = d / 'launch' / 'r' / time.strftime('%Y%m%dT%H%M%SZ-test', time.gmtime())
            run.mkdir(parents=True)
            log = run / 'stderr.log'
            log.write_bytes(b'evaluateJavaScript() with JS bundle\n')
            stop = threading.Event()

            def seen(event: str) -> bool:
                try:
                    lines = (out / 'timeline.jsonl').read_text().splitlines()
                except OSError:
                    return False
                for line in lines:
                    try:
                        if json.loads(line)['event'] == event:
                            return True
                    except (ValueError, KeyError):   # the monitor is writing this line right now
                        pass
                return False

            def passes_after_ui() -> int:
                try:
                    rows = [json.loads(line) for line in (out / 'timeline.jsonl').read_text().splitlines()[:-1]]   # the last may be half written
                except (OSError, ValueError):
                    return 0
                ui = next((r['wall'] for r in rows if r.get('event') == 'first-ui-frame'), None)
                return 0 if ui is None else sum(1 for r in rows if r.get('event') == 'bootstrap-count' and r['wall'] > ui)

            def until(event: str) -> None:
                end = time.monotonic() + 90
                while not stop.is_set() and time.monotonic() < end and not seen(event):
                    time.sleep(0.02)

            # The old test slept 0.5 s, wrote the frame, slept 0.5 s and wrote for 1.5 s, with the monitor bounded to 3.2 s from ITS
            # start: a monitor that took longer than 0.5 s to start (Python under load) found the frame already there as its
            # first frame, not as a new one after the UI marker, and no first-ui-frame was ever recorded ("False is not true", every
            # run on a busy box). Each step now waits for what the monitor has done, and the run ends when the writes do.
            def writer():   # ~400 short lines a second, as an animating device's DisplayHost and app do
                until('marker')   # the UI marker in the log was read
                (prefix / 'frames' / 'display.rgba').write_bytes(os.urandom(402 * 874 * 4))   # an unknown frame after it: the first UI
                until('first-ui-frame')
                # 1.5 s of writes, and on until the monitor has made 6 passes after the first UI: the median gap needs passes, and
                # with this thread starved the writes woke only 4 in 1.5 s (12-04, 12-06: "3 not greater than 3")
                end, bound, checked = time.monotonic() + 1.5, time.monotonic() + 90, 0.0
                with log.open('ab', buffering=0) as f:
                    while not stop.is_set() and time.monotonic() < bound:
                        f.write(b'linux-display line\n')
                        time.sleep(0.0025)
                        if time.monotonic() >= max(end, checked + 0.1):
                            checked = time.monotonic()
                            if passes_after_ui() >= 6:
                                break
                (out / 'release').write_text('1')   # the monitor reads what is written and ends
            t = threading.Thread(target=writer)
            t.start()
            env = dict(os.environ, FROSTLINE_STATE=str(d), FROSTLINE_MONITOR_MIN_PERIOD_S=floor)
            env.pop('FROSTLINE_DEVICE', None)
            try:
                subprocess.run([sys.executable, '-B', str(TOOLS / 'monitor.py'), str(prefix), str(out), '120'], env=env,
                               timeout=150, capture_output=True)
            finally:
                stop.set()
                t.join()
            rows = [json.loads(l) for l in (out / 'timeline.jsonl').read_text().splitlines()]
            self.assertTrue(any(r['event'] == 'first-ui-frame' for r in rows))
            counts = [r for r in rows if r['event'] == 'bootstrap-count']
            ui = next(r['wall'] for r in rows if r['event'] == 'first-ui-frame')
            after = [r['wall'] for r in counts if r['wall'] > ui]
            gaps = [b - a for a, b in zip(after, after[1:], strict=False)]
            return len(counts), counts[-1]['stderr_bytes'], log.stat().st_size, gaps

    def test_floor_bounds_passes_and_reads_everything(self):
        # The two runs are compared, so they run at the same time and meet the same load.
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(2) as pool:
            floored, every = pool.submit(self.passes, '0.08'), pool.submit(self.passes, '0')
            (n_floor, read, size, floor_gaps), (_, _, _, every_gaps) = floored.result(), every.result()
        self.assertLessEqual(n_floor, 40)            # ~2 s of writes at <= 12.5 passes a second
        # What the floor promises is the SPACING of passes, which load can only widen (a count of passes also follows how fast the
        # writer thread got to write: "27 not greater than 28" when it was starved). With the floor the passes after the first UI
        # keep the floor's spacing (the median gap between passes after the first UI is the floor, 0.08 s, or longer: the first
        # few gaps are the switch to the floor and may be shorter); without it a write wakes a pass at once, so some pass
        # follows another by well under it.
        self.assertGreater(len(floor_gaps), 3)
        self.assertGreaterEqual(sorted(floor_gaps)[len(floor_gaps) // 2], 0.06, sorted(floor_gaps))
        self.assertLess(min(every_gaps), 0.05, sorted(every_gaps)[:5])
        self.assertEqual(read, size)                 # every byte written before the monitor ended was read (r2 review)


class _Fl(unittest.TestCase):
    def setUp(self):
        import frostline_core as FL
        self.FL = FL
        self.p = [mock.patch.object(FL, 'host_cpus', lambda: list(range(8))), mock.patch.object(FL, 'DEVICE', 'd9'),
                  mock.patch.object(FL, '_mem_available_gb', lambda: 20.0),
                  mock.patch.object(FL.FC, 'team_box', lambda unreadable=True: False), mock.patch.dict(os.environ, {}, clear=False)]
        for x in self.p:
            x.start()
        os.environ.pop('FROSTLINE_MAX_DEVICES', None)
        self.td = tempfile.TemporaryDirectory()

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.td.cleanup()

    def sessions(self, n, owners=None, cpus=None):
        out = []
        for i in range(n):
            dd = Path(self.td.name) / 'devices' / ('d%d' % (i + 1))
            dd.mkdir(parents=True, exist_ok=True)
            x = {'device': 'd%d' % (i + 1), 'id': 's%d' % i, 'state': 'ready', 't_up': time.time() - 60,
                 'app': {'app_name': 'Preferences.app'}, 'cpus': (cpus or [[0, 1]] * n)[i], 'cpu_budget': {'mode': 'auto'}}
            out.append((dd.name, x))
        return out


class CapacityRefusal(_Fl):
    """DESIGN-density-6-admission PR 3: the core's `_admit` decides (the count, the memory floor, the start pace, the CPU knee);
    the runtime refuses at once only for what no wait fixes soon (memory, the administrator's count) and waits in line on the rest."""

    ADMIT_ARGS = frozenset(a['name'] for a in json.loads((TOOLS / 'verbs.json').read_text())['operations']['_admit']['args'])

    def admit(self, *answers: str | dict | OSError | None):
        """the core's `_admit` answers, in turn (the last repeats): None admits, a reason waits, a dict is the reply as sent, an
        OSError is raised; the calls' args are in self.asked"""
        import frostline_corecall as CC
        self.asked, seq = [], list(answers)

        def call(verb: str, args: dict, store: str, what: str) -> dict:
            self.assertEqual(verb, '_admit')
            self.assertLessEqual(set(args), self.ADMIT_ARGS)   # lab 8 12-14: the core refuses an argument the catalog does not name
            self.asked.append(args)
            r = seq.pop(0) if len(seq) > 1 else seq[0]
            if isinstance(r, OSError):
                raise r
            if isinstance(r, dict):
                return r
            return {'ok': True, 'admit': True} if r is None else {'ok': True, 'admit': False, 'reason': r, 'why': 'held by ' + r}
        return mock.patch.object(CC, 'core_call', call)

    def test_the_core_decides_and_names_the_app(self) -> None:
        app = {'bundle_id': 'org.example.app', 'receipt_sha256': 'a' * 64}
        with self.admit(None), mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(11)):
            b = self.FL.capacity_check(app=app)
            self.assertIsNone(b['admit'])
            self.FL.capacity_check()
        self.assertEqual(self.asked, [{'for_device': self.FL.DEVICE, 'bundle': 'org.example.app', 'build': 'a' * 64}, {'for_device': self.FL.DEVICE}])

    def test_an_up_in_line_is_judged_by_its_app(self) -> None:
        """2026-12-23: the line asked with no app, so the 29th device of an app known to take 0.5 GiB was refused as one of 1.5 GiB"""
        from frostline_commands.up_effects import app_in_line
        app = Path(self.td.name) / 'Any.app'
        app.mkdir()
        host, a = mock.Mock(H=self.FL.H), mock.Mock(app=str(app), xct=None)
        self.assertIsNone(app_in_line(a, host))   # no Info.plist: priced as an unknown app; staging says what is wrong with it
        (app / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': 'org.example.app'}))
        with self.admit('cpu', None), mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)), \
                mock.patch.object(self.FL.time, 'sleep'):
            self.FL.admit_wait(app_in_line(a, host))
            self.FL.admit_wait(app_in_line(mock.Mock(app=None, xct={'bundle_id': 'org.example.test', 'receipt_sha256': 'b' * 64}), host))
            self.FL.admit_wait(app_in_line(mock.Mock(app=None, xct=None), host))
        line = {'for_device': self.FL.DEVICE, 'hold': True}
        self.assertEqual(self.asked, [{**line, 'bundle': 'org.example.app'}] * 2 + [{**line, 'bundle': 'org.example.test', 'build': 'b' * 64}, line])

    def test_a_free_standby_yields_only_when_the_app_itself_does_not_fit(self) -> None:
        held = self.sessions(2)
        held[0][1]['standby'] = {'state': 'free'}
        with self.admit(None), mock.patch.object(self.FL, '_sessions_reserving', lambda: held), mock.patch.object(self.FL, '_free_standby', lambda x: 'standby' in x), \
                mock.patch.object(self.FL, '_pool_evict_for_capacity', side_effect=AssertionError('stopped')):
            self.FL.capacity_check(app={'bundle_id': 'org.example.app'}, uncached=True)
        self.assertEqual({(x.get('bundle'), x.get('uncached')) for x in self.asked}, {('org.example.app', True)})

    def test_memory_and_the_count_refuse_at_once_with_holders(self) -> None:
        for reason in ('memory', 'devices'):
            with self.admit(reason), mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(13)):
                t0 = time.monotonic()
                with self.assertRaises(self.FL.Fail) as e:
                    self.FL.capacity_check()
                self.assertLess(time.monotonic() - t0, 1)
            f = e.exception
            self.assertEqual((f.kind, self.FL.EXIT['full']), ('full', 4))
            self.assertIn('held by ' + reason, f.message)
            self.assertEqual((f.extra['limit']['name'], len(f.extra['holders'])), (reason, 12))
            self.assertEqual(f.extra['next'], f.extra['next_options'][0])   # L4-0254: one command; the alternatives in next_options
            self.assertTrue(any('frostline device list' in n for n in f.extra['next_options']))
            self.assertNotIn('raise', f.extra)   # no 1x/1.5x/2x knob to raise any more

    def test_the_cpu_knee_and_the_start_pace_wait_never_refuse_at_once(self) -> None:
        for reason in ('cpu', 'starting'):
            with self.admit(reason), mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)):
                self.assertEqual(self.FL.capacity_check()['admit']['reason'], reason)   # the early check lets it on to the line
                with self.assertRaises(self.FL.Fail):
                    self.FL.capacity_check(hard=False)

    def test_an_up_waits_in_line_then_starts(self) -> None:
        with self.admit('starting', 'cpu', None), mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)), \
                mock.patch.object(self.FL.time, 'sleep') as slept:
            self.FL.admit_wait()
        self.assertEqual((len(self.asked), slept.call_count), (3, 2))   # SEC-3049 F4: the ask that admits is the answer
        self.assertTrue(all(x.get('hold') for x in self.asked))   # an admitted up keeps its place in the core (the burst race)

    def test_an_up_in_line_says_so_after_two_seconds_and_when_the_reason_changes(self) -> None:
        """2026-12-23: an up waited 89 s in line without a word and was taken for a hang"""
        import io
        now, err = [0.0], io.StringIO()

        def nap(s: float) -> None:
            now[0] += s
        for answers, want in (((None,), []), (('cpu', None), ['cpu), 2 s']),   # let in at once: no word
                              (('starting', 'starting', 'starting', 'cpu', 'cpu', 'starting', None), ['starting), 2 s', 'cpu), 6 s', 'starting), 10 s'])):
            now[0] = 0.0
            err.seek(0)
            err.truncate()
            with self.subTest(answers=answers), self.admit(*answers), mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)), \
                    mock.patch.object(self.FL.time, 'sleep', nap), mock.patch.object(self.FL.time, 'monotonic', lambda: now[0]), \
                    mock.patch.object(self.FL.sys, 'stderr', err):
                self.FL.admit_wait()
                self.assertEqual(err.getvalue().splitlines(), [f'frostline up: waiting in line ({w} so far, at most 600 s: held by {w.split(")")[0]}' for w in want])
        # an ask takes the core's second: the word still comes after 2 s, not 3
        now[0] = 0.0
        err.seek(0)
        err.truncate()
        with self.admit('starting', None), mock.patch.object(self.FL, '_holders', lambda: nap(1.0) or []), mock.patch.object(self.FL.time, 'sleep', nap), \
                mock.patch.object(self.FL.time, 'monotonic', lambda: now[0]), mock.patch.object(self.FL.sys, 'stderr', err):
            self.FL.admit_wait()
        self.assertEqual(err.getvalue(), 'frostline up: waiting in line (starting), 2 s so far, at most 600 s: held by starting\n')

    def test_a_burst_of_20_ups_is_granted_in_waves_none_refused(self) -> None:
        """§9d: 20 ups at once on a box with room for 4 active devices, each running briefly: all 20 start, in waves, never
        more than 4 at once, and none is refused (the deadline refusal is the only failure path)"""
        import frostline_corecall as CC
        lock, live, granted, peak, refused = threading.Lock(), {}, [], [0], []
        nap = time.sleep

        def call(verb: str, args: dict, store: str, what: str) -> dict:
            with lock:
                now, me = time.monotonic(), threading.current_thread().name
                for k in [k for k, end in live.items() if end <= now and k != me]:
                    del live[k]
                if me not in live and len(live) >= 4:
                    return {'ok': True, 'admit': False, 'reason': 'cpu', 'why': 'over the knee'}
                if me not in live:
                    live[me] = now + 0.05   # the device runs 50 ms, then goes down
                    granted.append(me)
                peak[0] = max(peak[0], len(live))
                return {'ok': True, 'admit': True}

        def up() -> None:
            try:
                self.FL.admit_wait()
            except self.FL.Fail as e:
                refused.append(e.message)

        with mock.patch.object(CC, 'core_call', call), mock.patch.object(self.FL, '_sessions_reserving', list), \
                mock.patch.object(self.FL.time, 'sleep', lambda _s: nap(0.005)):
            ups = [threading.Thread(target=up) for _ in range(20)]
            for t in ups:
                t.start()
            for t in ups:
                t.join(30)
        self.assertEqual((refused, len(set(granted))), ([], 20))
        self.assertLessEqual(peak[0], 4)   # waves: never past the room, however slowly the threads run

    def test_the_line_has_a_deadline_and_says_what_held_it(self) -> None:
        clock = iter(range(0, 10000, 100))
        with self.admit('cpu'), mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)), \
                mock.patch.object(self.FL.time, 'sleep'), mock.patch.object(self.FL.time, 'monotonic', lambda: next(clock)):
            with self.assertRaises(self.FL.Fail) as e:
                self.FL.admit_wait(wait_s=250)
        self.assertRegex(e.exception.message, r'held by cpu \(waited \d+ s in line\)')
        self.assertEqual(e.exception.extra['limit']['name'], 'cpu')
        self.assertEqual(self.FL.ADMIT_WAIT_MAX_S, 1800)   # §9c: at most 1800 s whatever the caller asks

    def test_a_core_that_cannot_answer_admits(self) -> None:
        import frostline_corecall as CC
        with mock.patch.object(CC, 'core_call', side_effect=CC.CoreCallError(5, 'no core')), \
                mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)):
            self.assertIsNone(self.FL.capacity_check(hard=False)['admit'])

    def test_a_core_that_refuses_the_call_stops_the_up(self) -> None:
        """lab 8 12-14: the core refused a misnamed argument and the up admitted on it, so no up ever waited in line"""
        import frostline_corecall as CC
        refused = CC.CoreCallError(5, 'the load reader refused admit: unknown field')
        refused.wire_code = 'usage'
        with mock.patch.object(CC, 'core_call', side_effect=refused), \
                mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)):
            with self.assertRaises(self.FL.Fail) as e:
                self.FL.capacity_check(hard=False)
        self.assertEqual((e.exception.kind, e.exception.message), ('internal', str(refused)))

    @staticmethod
    def unanswered(cause: OSError) -> OSError:
        import frostline_corecall as CC
        e = CC.CoreCallError(5, f'the load reader (frostline-core) did not answer: {cause}')
        e.__cause__ = cause
        return e

    def test_an_opt_in_runtime_asks_the_core_uncached(self) -> None:
        # the core prices the device: up --runtime has no shared cache, and only the ask tells the core so
        with self.admit(None), mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(1)):
            self.FL.capacity_check(evict=False)
            self.FL.capacity_check(evict=False, uncached=True)
            self.FL.admit_wait(uncached=True)
        self.assertEqual([a.get('uncached') for a in self.asked], [None, True, True])

    def test_a_reply_that_is_no_decision_stops_the_up(self) -> None:
        """SEC-3049 P1/F3: only `admit: true` starts; a reply without a decision was an admit"""
        for reply in ({}, {'ok': True}, {'ok': True, 'admit': None, 'reason': None}, {'ok': True, 'admit': False}):
            with self.subTest(reply=reply), self.admit(reply), mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)):
                with self.assertRaises(self.FL.Fail) as e:
                    self.FL.capacity_check(hard=False)
                self.assertEqual(e.exception.kind, 'internal')

    def test_a_core_that_does_not_answer_leaves_the_box_its_own_memory_floor(self) -> None:
        """SEC-3049 P2/F1: a timeout (and a core that is not there) admitted with no memory floor at all; main's floor decides"""
        for cause in (TimeoutError('timed out'), ConnectionRefusedError(111, 'refused'), FileNotFoundError(2, 'no socket')):
            with self.subTest(cause=cause), self.admit(self.unanswered(cause)), mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)):
                with mock.patch.object(self.FL, '_mem_available_gb', lambda: 0.1), self.assertRaises(self.FL.Fail) as e:
                    self.FL.capacity_check(evict=False)   # the check under CPUS.lock
                self.assertEqual((e.exception.kind, e.exception.extra['limit']['name']), ('full', 'memory'))
                self.assertIn('did not answer', e.exception.message)
                self.assertIsNone(self.FL.capacity_check(evict=False)['admit'])   # 20 GB free: the floor lets it start

    def test_a_core_that_does_not_answer_still_keeps_the_administrators_count(self) -> None:
        """SEC-3049 D2: main enforced FROSTLINE_MAX_DEVICES itself; the no-answer fallback keeps it"""
        os.environ['FROSTLINE_MAX_DEVICES'] = '3'
        with self.admit(self.unanswered(TimeoutError('timed out'))), mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)):
            with self.assertRaises(self.FL.Fail) as e:
                self.FL.capacity_check(evict=False)
            self.assertEqual((e.exception.kind, e.exception.extra['limit']['name'], e.exception.extra['limit']['value']), ('full', 'devices', 3))
        with self.admit(self.unanswered(TimeoutError('timed out'))), mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(2)):
            self.assertIsNone(self.FL.capacity_check(evict=False)['admit'])

    def test_an_unanswered_ask_in_line_waits_and_asks_again(self) -> None:
        """SEC-3049 P3/F1: one reset in line admitted at once"""
        with self.admit('cpu', self.unanswered(ConnectionResetError(104, 'reset')), 'cpu', None), \
                mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)), \
                mock.patch.object(self.FL, '_mem_available_gb', lambda: 0.1), mock.patch.object(self.FL.time, 'sleep') as slept:
            self.FL.admit_wait()
        self.assertEqual((len(self.asked), slept.call_count), (4, 3))   # the core's admit decides, not the floor (0.1 GB)

    def test_an_admitted_up_is_not_asked_again(self) -> None:
        """SEC-3049 P4/F4: cpu, admit, cpu refused `full` with the line's 600 s left"""
        with self.admit('cpu', None, 'cpu'), mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)), \
                mock.patch.object(self.FL.time, 'sleep'):
            self.assertIsNone(self.FL.admit_wait()['admit'])
        self.assertEqual(len(self.asked), 2)

    def test_the_box_pressure_alone_delays_a_start_at_most_a_minute_with_a_warning(self) -> None:
        """root's SEC-3049 F5 ruling: a CPU hog on the box (any account's) with the caller's own demand low never refuses; the
        up waits at most PRESSURE_WAIT_S, then starts with one warning line naming the pressure"""
        import io
        clock = iter(range(0, 10000, 7))
        err = io.StringIO()
        with self.admit({'ok': True, 'admit': False, 'reason': 'pressure', 'why': 'psi cpu some 97.00 (knee 83.00)'}), \
                mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)), mock.patch.object(self.FL.time, 'sleep'), \
                mock.patch.object(self.FL.time, 'monotonic', lambda: next(clock)), mock.patch.object(self.FL.sys, 'stderr', err):
            b = self.FL.admit_wait()
        self.assertEqual(b['admit']['reason'], 'pressure')
        self.assertLessEqual(len(self.asked), self.FL.PRESSURE_WAIT_S // 7 + 2)   # a minute, not the line's 600 s
        self.assertEqual(self.FL.PRESSURE_WAIT_S, 60)
        said, *lines = err.getvalue().splitlines()
        self.assertRegex(said, r'^frostline up: waiting in line \(pressure\), \d+ s so far, at most 60 s: psi cpu some 97.00')
        self.assertEqual(len(lines), 1)
        self.assertIn('psi cpu some 97', lines[0])
        with self.admit({'ok': True, 'admit': False, 'reason': 'pressure', 'why': 'psi'}), \
                mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)):
            self.assertEqual(self.FL.capacity_check(hard=False)['admit']['reason'], 'pressure')   # nor at the line's end

    def test_full_box_human_output_has_one_next_line(self):
        # lab 4 L4-0254 (4.36 review): the human renderer printed next as a Python list ("['frostline ...', ...]")
        import frostline_human as H
        import frostline_ui as UIM
        with self.admit('memory'), mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(13)):
            with self.assertRaises(self.FL.Fail) as e:
                self.FL.capacity_check()
        f = e.exception
        lines = H.failure(UIM.UI(json_out=False), 'up', f.kind, f.message, f.extra)
        text = '\n'.join(lines)
        self.assertNotIn("['", text)
        self.assertEqual(sum('Next:' in x for x in lines), 1)
        self.assertTrue(any(('Or:' in x or 'Next:' in x) and 'frostline device list' in x for x in lines), text)

    def test_status_reports_only_the_administrators_count(self) -> None:
        # DESIGN-limits-usage L4: `status` config.resources carries the cap `up` enforces: no fixed count without FROSTLINE_MAX_DEVICES
        r = self.FL.cmd_status_config()['resources']
        self.assertEqual((r['max_devices'], r['max_from']), (None, 'load'))
        for env, want in (('7', (7, 'FROSTLINE_MAX_DEVICES')), ('1.5x', (None, 'load')), ('2x', (None, 'load'))):
            with mock.patch.dict(os.environ, {'FROSTLINE_MAX_DEVICES': env}):
                b = self.FL.device_budget()
            self.assertEqual((b['max_devices'], b['max_from']), want, env)

    def test_a_team_box_leaves_memory_to_the_share_check(self) -> None:
        # DESIGN-team-mem F1: on a team box MemAvailable is low while a borrower fills it; an owner's device inside its share must
        # reach the namespace service's share check (frostline_arbiter.check_room), which decides. The CPU knee still holds.
        # SEC-2510-12 MED-1 / REV-2510-12 N1: the core hands that check its own figure for the device (FROSTLINE_ADMIT_RESERVE, the
        # unit's supervise --reserve): the device's need, its own devices still starting, and its build; tagged when uncached.
        os.environ.pop('FROSTLINE_ADMIT_RESERVE', None)
        with mock.patch.object(self.FL.FC, 'team_box', lambda unreadable=True: True), \
                mock.patch.object(self.FL, '_sessions_reserving', lambda: self.booting(2)), self.admit('memory'):
            with mock.patch.object(self.FL, 'INSTALLED', True), mock.patch.object(self.FL, '_bg_building', lambda: False), \
                    mock.patch.object(self.FL, '_admitted_shared_cache', lambda: 'k' * 64):
                self.assertIsNone(self.FL.capacity_check(hard=False)['admit'])
                self.assertEqual(os.environ['FROSTLINE_ADMIT_RESERVE'], str(4 << 30))   # 1.5 + 1.0 + 2 x 0.75 GiB
                self.FL.capacity_check(hard=False, uncached=True)   # an opt-in runtime's up runs uncached
                self.assertEqual(os.environ['FROSTLINE_ADMIT_RESERVE'], f'{int(8.5 * 2**30)}:uncached')
                self.assertEqual(self.FL.device_budget(uncached=True)['device_ram_gb'], self.FL.UNCACHED_DEVICE_RAM_GB)
            with mock.patch.object(self.FL, 'INSTALLED', True), mock.patch.object(self.FL, '_bg_building', lambda: False), \
                    mock.patch.object(self.FL, '_admitted_shared_cache', lambda: None):
                self.FL.capacity_check()
                self.assertEqual(os.environ['FROSTLINE_ADMIT_RESERVE'], f'{int(8.5 * 2**30)}:uncached')   # 2.5 + 1.0 + 2 x 2.5
        with mock.patch.object(self.FL.FC, 'team_box', lambda unreadable=True: True), self.admit('cpu'), \
                mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)):
            with self.assertRaises(self.FL.Fail) as e:
                self.FL.capacity_check(hard=False)
        self.assertEqual(e.exception.extra['limit']['name'], 'cpu')

    def test_a_namespace_record_that_cannot_be_read_keeps_the_cores_memory_test(self) -> None:
        # SEC-2510-12 LOW-1: on a box of one account a corrupt record read "team" and turned off its only memory gate
        import frostline_config as FCONF
        team_box = next(vars(x)['temp_original'] for x in self.p if vars(x).get('attribute') == 'team_box')   # setUp stubs it
        with tempfile.TemporaryDirectory() as d:
            rec = Path(d, 'userns.json')
            rec.write_text('{not json')
            real = Path

            def at(p: str, *rest: str) -> Path:
                return rec if str(p) == '/etc/frostline/userns.json' and not rest else real(p, *rest)
            with mock.patch.object(FCONF, 'Path', at):
                self.assertTrue(team_box())   # a stricter check on a team box still fails closed
                self.assertFalse(team_box(unreadable=False))
        with mock.patch.object(self.FL.FC, 'team_box', lambda unreadable=True: unreadable), self.admit('memory'), \
                mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(1)):
            with self.assertRaises(self.FL.Fail) as e:
                self.FL.capacity_check()
        self.assertEqual(e.exception.extra['limit']['name'], 'memory')

    def booting(self, n: int, ready: int = 0) -> list:
        ss = self.sessions(n + ready)
        for _, x in ss[:n]:
            x['state'] = 'launching'
        return ss

    def test_unit_memory_is_anon_and_shmem(self) -> None:
        # REV-2322-opus r2 2: page cache still counts as MemAvailable (a team box's reserve counts what a unit has not taken yet)
        d = Path(self.td.name) / 'bg.service'
        d.mkdir()
        (d / 'memory.stat').write_text('anon 1073741824\nfile 4294967296\nshmem 536870912\n')
        with mock.patch.object(self.FL.FC, '_unit_cgroup_dir', lambda: Path(self.td.name)):
            self.assertAlmostEqual(self.FL._unit_gb({'unit': 'bg'}), 1.5)
            self.assertEqual(self.FL._unit_gb({'unit': 'gone'}), 0.0)

    def test_the_lab_route_counts_no_cache_and_no_build(self) -> None:
        with mock.patch.object(self.FL, 'INSTALLED', False), \
                mock.patch.object(self.FL, '_admitted_shared_cache', side_effect=AssertionError('read')), \
                mock.patch.object(self.FL, '_bg_building', side_effect=AssertionError('read')), \
                mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)), self.admit(None):
            self.assertEqual(self.FL.capacity_check()['device_ram_gb'], self.FL.DEVICE_RAM_GB)

    def test_internal_devices_are_never_checked(self) -> None:
        for d in (self.FL.BG_DEVICE, self.FL.LS_DEVICE):
            with mock.patch.object(self.FL, 'DEVICE', d), self.admit('memory'):
                self.assertIsNone(self.FL.capacity_check())

    def test_checked_in_up_before_and_under_the_cpu_lock(self):
        src = (TOOLS / 'frostline_commands/up_effects.py').read_text()
        # lab 3 v197: the early check may stop warm-pool standbys first; the one under CPUS.lock never does
        self.assertRegex(src, r'(?s)host\.admit_wait\([^\n]*\n\s*app_in_line\(a, host\),.{0,200}?evict=not getattr\(a, "standby", False\)')
        lock = src.index("fcntl.LOCK_EX", src.index("cpu_fd = os.open"))
        self.assertLess(src.index("host.admit_wait("), lock)   # the line is waited in before the count's lock, never under it
        cap = src.index("evict=False", lock)
        self.assertLess(cap, src.index("host.allocate_cpus", lock))
        self.assertRegex(src[lock:cap + len("evict=False")], r'host\.capacity_check\(\s*evict=False')


class RepinKeepsCpus(_Fl):
    def test_moved_devices_shrink_in_place(self):
        cur = [[5, 6, 7], [2, 3, 4], [0, 1, 2]]
        ss = self.sessions(3, cpus=cur)
        moved = {}
        with mock.patch.object(self.FL, '_sessions_reserving', lambda: ss), \
                mock.patch.object(self.FL, 'repin_device', lambda path, x, b, n: moved.setdefault(x['device'], b) and {}):
            pick, rec = self.FL.allocate_cpus('auto', 0)
        for i, d in enumerate(('d1', 'd2', 'd3')):
            self.assertTrue(set(moved[d]) <= set(cur[i]), (d, moved[d], cur[i]))   # a subset: no thread moves to a new CPU
        self.assertEqual(pick, [4, 5])


if __name__ == '__main__':
    unittest.main()


def _monitor_fixture(d, lines=b'evaluateJavaScript() with JS bundle\n', floor=None):
    d = Path(d)
    prefix, out = d / 'dn-0000dddd' / 'p', d / 'run'
    (prefix / 'frames').mkdir(parents=True)
    out.mkdir()
    run = d / 'launch' / 'r' / time.strftime('%Y%m%dT%H%M%SZ-test', time.gmtime())
    run.mkdir(parents=True)
    log = run / 'stderr.log'
    log.write_bytes(lines)
    env = dict(os.environ, FROSTLINE_STATE=str(d))
    env.pop('FROSTLINE_DEVICE', None)
    env.pop('FROSTLINE_MONITOR_MIN_PERIOD_S', None)
    if floor is not None:
        env['FROSTLINE_MONITOR_MIN_PERIOD_S'] = floor
    return prefix, out, log, env


def _rows(out):
    return [json.loads(l) for l in (out / 'timeline.jsonl').read_text().splitlines()]


def _wait_row(out, event, limit=10.0):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        try:
            if any(r['event'] == event for r in _rows(out)):
                return True
        except (OSError, ValueError):
            pass
        time.sleep(0.003)
    return False


class MonitorReviewFixes(unittest.TestCase):
    """active density r2 review of #1178: the wake floor must not cost the final batch, reorder markers, take the monitor down on
    a typo, or stretch the frame sampling interval."""

    def test_the_last_reply_before_release_is_counted(self):
        # a diagnostic reply written after the first UI frame and before the release marker. Before the fix the pass that saw
        # `release` broke out of the loop before it read stderr.log, so the reply stayed unread (0 replies, 36 of 85 bytes).
        with tempfile.TemporaryDirectory() as d:
            prefix, out, log, env = _monitor_fixture(d)
            p = subprocess.Popen([sys.executable, '-B', str(TOOLS / 'monitor.py'), str(prefix), str(out), '20'], env=env,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                # not time.sleep(0.4): a monitor that started later than that found the frame already there as its first frame,
                # not a new one after the UI marker, and no first-ui-frame came (busy box)
                self.assertTrue(_wait_row(out, 'marker', 60.0))
                (prefix / 'frames' / 'display.rgba').write_bytes(os.urandom(402 * 874 * 4))
                self.assertTrue(_wait_row(out, 'first-ui-frame', 60.0))
                with log.open('ab', buffering=0) as f:
                    f.write(b'linux-display bootstrap-reply service=com.apple.diagnosticd status=0\n')
                    f.write(b'linux-display bootstrap-reply service=com.apple.other status=0\n')
                    f.write(b'bootstrap-reply service=com.apple.diagnosticd split-half')   # no newline yet: not a line
                (out / 'release').write_text('')
                p.wait(timeout=15)
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
            rows = _rows(out)
            counts = [r for r in rows if r['event'] == 'bootstrap-count']
            self.assertEqual(counts[-1]['stderr_bytes'], log.stat().st_size)    # every byte written before release was read
            self.assertEqual((counts[-1]['diagnosticd'], counts[-1]['replies']), (1, 2))   # complete lines only
            self.assertEqual(rows[-1]['event'], 'monitor-end')
            self.assertEqual(rows[-1]['reason'], 'explicit-keepalive-release')

    def test_markers_come_out_in_file_order_across_both_matchers(self):
        # a milestone line, then the bundle GET, then evaluateJavaScript, all in one read. Before the fix the plain markers were
        # emitted first, whatever their offsets, so the milestones came last.
        lines = (b'frostline-milestone name=app-ready \n'
                 b'[RCTMultipartDataTask] GET http://127.0.0.1:18083/index.bundle\n'
                 b'evaluateJavaScript() with JS bundle\n'
                 b'frostline-milestone name=home-drawn \n')
        with tempfile.TemporaryDirectory() as d:
            prefix, out, log, env = _monitor_fixture(d, lines)
            subprocess.run([sys.executable, '-B', str(TOOLS / 'monitor.py'), str(prefix), str(out), '1.2'], env=env, timeout=30,
                           capture_output=True)
            order = [r['marker'] for r in _rows(out) if r['event'] == 'marker']
            self.assertEqual(order, ['ms:app-ready', 'bundle-GET', 'evaluateJavaScript', 'ms:home-drawn'])

    def test_a_malformed_period_is_the_default_and_the_monitor_runs(self):
        import ast
        tree = ast.parse((TOOLS / 'monitor.py').read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_loop_min_s')
        ns = {}
        exec(compile(ast.Module([fn], []), 'monitor.py', 'exec'), ns)
        f = ns['_loop_min_s']
        for bad in (None, '', 'abc', 'nan', 'inf', '-inf', '-0.5', '0.08s'):
            self.assertEqual(f(bad), 0.08, bad)
        self.assertEqual(f('0'), 0.0)
        self.assertEqual(f('0.25'), 0.25)
        self.assertEqual(f('9'), 1.0)
        with tempfile.TemporaryDirectory() as d:   # and a typo in the environment no longer ends the monitor before it starts
            prefix, out, log, env = _monitor_fixture(d, floor='fast')
            r = subprocess.run([sys.executable, '-B', str(TOOLS / 'monitor.py'), str(prefix), str(out), '1'], env=env, timeout=30,
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr[-500:])
            self.assertEqual(_rows(out)[0]['event'], 'monitor-start')
            self.assertEqual(_rows(out)[-1]['event'], 'monitor-end')

    def test_frame_sampling_keeps_its_interval_with_the_floor(self):
        # frames that change every 120 ms must each be seen: the quiet active loop samples every 0.08 s, the floor sleep is
        # charged to that same deadline. With the sleep added to the wait the period was ~0.16 s and many coalesced.
        import threading
        with tempfile.TemporaryDirectory() as d:
            prefix, out, log, env = _monitor_fixture(d)
            changes = 20

            def painter():
                _wait_row(out, 'marker', 60.0)   # the monitor has read the UI marker (it was bounded to 4.2 s from ITS start, and the
                (prefix / 'frames' / 'display.rgba').write_bytes(os.urandom(402 * 874 * 4))   # first UI frame came late when it started late)
                _wait_row(out, 'first-ui-frame', 60.0)
                time.sleep(0.6)
                for _ in range(changes):
                    (prefix / 'frames' / 'display.rgba.new').write_bytes(os.urandom(402 * 874 * 4))
                    os.replace(prefix / 'frames' / 'display.rgba.new', prefix / 'frames' / 'display.rgba')
                    time.sleep(0.12)
                time.sleep(0.3)
                (out / 'release').write_text('')   # the monitor ends when the painting does
            t = threading.Thread(target=painter)
            t.start()
            try:
                subprocess.run([sys.executable, '-B', str(TOOLS / 'monitor.py'), str(prefix), str(out), '120'], env=env, timeout=150,
                               capture_output=True)
            finally:
                t.join()
            frames = [r for r in _rows(out) if r['event'] == 'frame']
            self.assertGreaterEqual(len(frames), 1 + int(changes * 0.9))   # the first UI frame plus nearly every change

    def test_sigterm_ends_the_pass_and_drains(self):
        with tempfile.TemporaryDirectory() as d:
            prefix, out, log, env = _monitor_fixture(d)
            self.assertEqual(out.name, 'run')   # SIGTERM handling is the device-run monitor's
            p = subprocess.Popen([sys.executable, '-B', str(TOOLS / 'monitor.py'), str(prefix), str(out), '20'], env=env,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                # not time.sleep(0.4): a monitor that started later than that found the frame already there as its first frame,
                # not a new one after the UI marker, and no first-ui-frame came (busy box)
                self.assertTrue(_wait_row(out, 'marker', 60.0))
                (prefix / 'frames' / 'display.rgba').write_bytes(os.urandom(402 * 874 * 4))
                self.assertTrue(_wait_row(out, 'first-ui-frame', 60.0))
                with log.open('ab', buffering=0) as f:
                    f.write(b'bootstrap-reply service=com.apple.diagnosticd status=0\n')
                p.terminate()
                self.assertEqual(p.wait(timeout=10), 0)
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
            rows = _rows(out)
            self.assertEqual(rows[-1]['event'], 'monitor-end')
            self.assertEqual(rows[-1]['reason'], 'terminated')
            counts = [r for r in rows if r['event'] == 'bootstrap-count']
            self.assertEqual(counts[-1]['stderr_bytes'], log.stat().st_size)
