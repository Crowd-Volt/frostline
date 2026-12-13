"""lab 4 t82: L4-0242 (the frame monitor tracks only its own launch's processes; idle cadence after first UI) and L4-0245 (`up`
refuses at once when the box is full, naming who holds which device; re-pinning keeps a device's CPUs where it can and locks
the session file it rewrites). Run: python3 -m unittest canon/stack/tools/tests/test_idle_capacity_t82.py"""
import ctypes
import json
import os
import subprocess
import sys
import tempfile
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
            run = d / 'demoapp-launch' / 'r' / time.strftime('%Y%m%dT%H%M%SZ-test', time.gmtime())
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
                  mock.patch.object(FL, '_mem_available_gb', lambda: 20.0), mock.patch.object(FL, '_mem_total_gb', lambda: 31.3),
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
    def test_under_budget_passes(self):
        with mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(11)):
            b = self.FL.capacity_check()
        self.assertEqual(b['max_devices'], 12)   # 8 CPUs, 31 GiB: 1.5 devices per CPU

    def test_default_is_one_and_a_half_per_cpu_up_to_what_memory_holds(self) -> None:
        # min(floor(1.5 x CPUs), floor((GiB - 2) / 1.5)), at least 1
        for cpus, gib, limit, source in ((8, 31.3, 12, 'cpus'), (4, 15.6, 6, 'cpus'), (16, 62.8, 24, 'cpus'), (8, 15.6, 9, 'memory'),
                                         (16, 15.6, 9, 'memory'), (8, 7.7, 3, 'memory'), (2, 7.7, 3, 'cpus'), (2, 3.4, 1, 'memory'), (1, 31.3, 1, 'cpus'),
                                         (3, 31.3, 4, 'cpus'), (8, 1.0, 1, 'memory')):
            with mock.patch.object(self.FL, 'host_cpus', return_value=list(range(cpus))), \
                    mock.patch.object(self.FL, '_mem_total_gb', return_value=gib):
                b = self.FL.device_budget()
            self.assertEqual((b['max_devices'], b['max_from']), (limit, source), (cpus, gib))

    def test_the_per_cpu_setting_takes_1x_or_2x_and_memory_still_caps_it(self) -> None:
        # root 12-12: FROSTLINE_MAX_DEVICES=2x is two devices a CPU, 1x one; any other ratio is the 1.5 default
        for env, gib, limit, source in (('2x', 31.3, 16, 'cpus'), ('1x', 31.3, 8, 'cpus'), ('1.5x', 31.3, 12, 'cpus'),
                                        ('2x', 15.6, 9, 'memory'), ('3x', 31.3, 12, 'cpus'), ('0.5x', 31.3, 12, 'cpus')):
            with mock.patch.dict(os.environ, {'FROSTLINE_MAX_DEVICES': env}), mock.patch.object(self.FL, '_mem_total_gb', return_value=gib):
                b = self.FL.device_budget()
            self.assertEqual((b['max_devices'], b['max_from']), (limit, source), (env, gib))

    def test_status_reports_the_device_cap_it_enforces(self) -> None:
        # DESIGN-limits-usage L4: `status` config.resources carries device_budget's cap and its source, not a second formula
        with mock.patch.object(self.FL, 'host_cpus', return_value=list(range(16))), \
                mock.patch.object(self.FL, '_mem_total_gb', return_value=15.6):
            r = self.FL.cmd_status_config()['resources']
        self.assertEqual((r['max_devices'], r['max_from']), (9, 'memory'))

    def test_a_box_full_by_its_memory_says_so(self):
        with mock.patch.object(self.FL, '_mem_total_gb', lambda: 7.7), \
                mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)):
            with self.assertRaises(self.FL.Fail) as e:
                self.FL.capacity_check()
        self.assertIn('takes 3 devices (its memory)', e.exception.message)

    def test_full_box_refused_at_once_with_holders(self):
        with mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(13)):   # d1-d13 less this call's own d9
            t0 = time.monotonic()
            with self.assertRaises(self.FL.Fail) as e:
                self.FL.capacity_check()
            self.assertLess(time.monotonic() - t0, 1)
        f = e.exception
        self.assertEqual(f.kind, 'full')
        self.assertEqual(self.FL.EXIT['full'], 4)
        self.assertEqual(len(f.extra['holders']), 12)
        self.assertIsInstance(f.extra['next'], str)   # L4-0254: one command; the alternatives in next_options
        self.assertEqual(f.extra['next'], f.extra['next_options'][0])
        self.assertTrue(any('frostline device list' in n for n in f.extra['next_options']))
        self.assertIn('takes 12 devices (8 CPUs at 1.5 a CPU)', f.message)
        # the refusal names the limit it hit and how an administrator raises it
        self.assertEqual(f.extra['limit'], {'name': 'devices', 'scope': 'box', 'value': 12, 'used': 12})
        self.assertIn('FROSTLINE_MAX_DEVICES=2x', f.extra['raise'])

    def test_full_box_human_output_has_one_next_line(self):
        # lab 4 L4-0254 (4.36 review): the human renderer printed next as a Python list ("['frostline ...', ...]")
        import frostline_human as H
        import frostline_ui as UIM
        with mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(13)):   # d1-d13 less this call's own d9
            with self.assertRaises(self.FL.Fail) as e:
                self.FL.capacity_check()
        f = e.exception
        lines = H.failure(UIM.UI(json_out=False), 'up', f.kind, f.message, f.extra)
        text = '\n'.join(lines)
        self.assertNotIn("['", text)
        self.assertEqual(sum('Next:' in x for x in lines), 1)
        self.assertTrue(any(('Or:' in x or 'Next:' in x) and 'frostline device list' in x for x in lines), text)


    def test_low_memory_refused(self):
        with mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(1)), \
                mock.patch.object(self.FL, '_mem_available_gb', lambda: 1.2):
            with self.assertRaises(self.FL.Fail) as e:
                self.FL.capacity_check()
        self.assertIn('memory', e.exception.message)
        self.assertEqual((e.exception.extra['limit']['name'], e.exception.extra['limit']['used']), ('memory', 1.2))
        self.assertNotIn('raise', e.exception.extra)   # free memory is raised by stopping something, which next says

    def test_a_team_box_leaves_memory_to_the_share_check(self) -> None:
        # DESIGN-team-mem F1: on a team box MemAvailable is low while a borrower fills it; an owner's device inside its share must
        # reach the namespace service's share check (frostline_arbiter.check_room), which decides. The device count still holds.
        # SEC-2510-12 MED-1 / REV-2510-12 N1: the core hands that check its own figure for the device (FROSTLINE_ADMIT_RESERVE, the
        # unit's supervise --reserve): the device's need, its own devices still starting, and its build; tagged when uncached.
        os.environ.pop('FROSTLINE_ADMIT_RESERVE', None)
        with mock.patch.object(self.FL.FC, 'team_box', lambda unreadable=True: True), \
                mock.patch.object(self.FL, '_sessions_reserving', lambda: self.booting(2)), \
                mock.patch.object(self.FL, '_mem_available_gb', lambda: 1.2):
            with mock.patch.object(self.FL, 'INSTALLED', True), mock.patch.object(self.FL, '_bg_building', lambda: False), \
                    mock.patch.object(self.FL, '_admitted_shared_cache', lambda: 'k' * 64):
                self.assertEqual(self.FL.capacity_check()['mem_available_gb'], 1.2)
                self.assertEqual(os.environ['FROSTLINE_ADMIT_RESERVE'], str(4 << 30))   # 1.5 + 1.0 + 2 x 0.75 GiB
            with mock.patch.object(self.FL, 'INSTALLED', True), mock.patch.object(self.FL, '_bg_building', lambda: False), \
                    mock.patch.object(self.FL, '_admitted_shared_cache', lambda: None):
                self.FL.capacity_check()
                self.assertEqual(os.environ['FROSTLINE_ADMIT_RESERVE'], f'{int(8.5 * 2**30)}:uncached')   # 2.5 + 1.0 + 2 x 2.5
            with mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(13)):   # d1-d13 less this call's own d9
                with self.assertRaises(self.FL.Fail) as e:
                    self.FL.capacity_check()
        self.assertIn('takes 12 devices (8 CPUs at 1.5 a CPU)', e.exception.message)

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
        with mock.patch.object(self.FL.FC, 'team_box', lambda unreadable=True: unreadable), \
                mock.patch.object(self.FL, '_mem_available_gb', lambda: 1.2):
            with self.assertRaises(self.FL.Fail) as e:
                self.FL.capacity_check()
        self.assertEqual(e.exception.extra['limit']['name'], 'memory')

    def booting(self, n: int, ready: int = 0) -> list:
        ss = self.sessions(n + ready)
        for _, x in ss[:n]:
            x['state'] = 'launching'
        return ss

    def test_devices_still_starting_reserve_their_memory(self) -> None:
        # BUG-cache-build-under-load: a burst of `up`s all saw 30 GB free at admission, before any of them had used memory
        with mock.patch.object(self.FL, '_sessions_reserving', lambda: self.booting(5)), \
                mock.patch.object(self.FL, '_mem_available_gb', lambda: 6.0):
            with self.assertRaises(self.FL.Fail) as e:
                self.FL.capacity_check()   # 6.0 - 5 x 0.75 = 2.25 < 1.5 + 1.0 (a cached device still starting reserves 0.75)
        self.assertIn('after what 5 starting devices will take', e.exception.message)
        self.assertEqual(e.exception.extra['limit']['name'], 'memory')
        with mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(5)), \
                mock.patch.object(self.FL, '_mem_available_gb', lambda: 6.0):
            self.assertEqual(self.FL.capacity_check()['ram_coming_gb'], 0)   # ready devices already show in MemAvailable

    def test_a_launch_without_the_shared_cache_is_counted_as_uncached(self) -> None:
        # MEASURED lab 10: 2.27-2.31 GB a device uncached, 0.59-0.63 GB cached; 16 uncached launches thrashed a 31 GB box
        with mock.patch.object(self.FL, 'INSTALLED', True), mock.patch.object(self.FL, '_bg_building', lambda: False), \
                mock.patch.object(self.FL, '_sessions_reserving', lambda: self.booting(7)):
            with mock.patch.object(self.FL, '_admitted_shared_cache', lambda: 'k' * 64):
                self.assertEqual(self.FL.capacity_check()['device_ram_gb'], self.FL.DEVICE_RAM_GB)   # 20 - 7 x 0.75 = 14.75
            with mock.patch.object(self.FL, '_admitted_shared_cache', lambda: None):
                with self.assertRaises(self.FL.Fail) as e:
                    self.FL.capacity_check()   # 20 - 7 x 2.5 = 2.5 < 2.5 + 1.0
                self.assertFalse(e.exception.extra['next'].startswith('frostline wait'))   # no build runs: nothing to wait for
                with mock.patch.object(self.FL, '_bg_building', lambda: True), mock.patch.object(self.FL, '_mem_available_gb', lambda: 26.0), \
                        mock.patch.object(self.FL.SS, 'read', lambda d: {'unit': 'bg', 'state': 'ready'}), mock.patch.object(self.FL, 'supervisor_alive', lambda s: True), \
                        mock.patch.object(self.FL, '_unit_gb', lambda s: 0.0):
                    with self.assertRaises(self.FL.Fail) as e:
                        self.FL.capacity_check()   # 26 - 7 x 2.5 - 6 (a build that has taken nothing yet) = 2.5
        f = e.exception
        self.assertIn('a device without the shared cache needs about 3.5 GB', f.message)
        self.assertTrue(f.extra['next'].startswith('frostline wait --for cache-ready'), f.extra['next'])
        self.assertEqual(f.extra['budget']['device_ram_gb'], self.FL.UNCACHED_DEVICE_RAM_GB)

    def test_a_running_shared_cache_build_reserves_only_what_its_unit_has_not_taken(self) -> None:
        # REV-2322-opus 1: what the build holds already shows in MemAvailable; at its peak it reserves almost nothing more
        build = {'unit': 'bgcache-unit', 'state': 'ready'}
        with mock.patch.object(self.FL, 'INSTALLED', True), mock.patch.object(self.FL, '_admitted_shared_cache', lambda: 'k' * 64), \
                mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(2)), \
                mock.patch.object(self.FL, '_mem_available_gb', lambda: 8.0), mock.patch.object(self.FL.SS, 'read', lambda d: build), \
                mock.patch.object(self.FL, 'supervisor_alive', lambda s: True):
            with mock.patch.object(self.FL, '_bg_building', lambda: False):
                self.FL.capacity_check()
            with mock.patch.object(self.FL, '_bg_building', lambda: True):
                with mock.patch.object(self.FL, '_unit_gb', lambda s: 1.0), mock.patch.object(self.FL, '_mem_available_gb', lambda: 7.0):
                    with self.assertRaises(self.FL.Fail) as e:
                        self.FL.capacity_check()   # 7 - (6 - 1) = 2 < 1.5 + 1.0
                self.assertIn('after what the shared-cache build will take', e.exception.message)
                with mock.patch.object(self.FL, '_unit_gb', lambda s: 5.4):
                    self.assertAlmostEqual(self.FL.capacity_check()['ram_coming_gb'], 0.6)   # at its peak
                with mock.patch.object(self.FL.SS, 'read', lambda d: {'state': 'booting'}):   # waiting its turn: no unit yet
                    self.assertEqual(self.FL.capacity_check()['ram_coming_gb'], 0.0)

    def test_unit_memory_is_anon_and_shmem_and_a_dead_build_reserves_nothing(self) -> None:
        # REV-2322-opus r2 2 and 3: page cache still counts as MemAvailable; a build whose supervisor is gone holds nothing
        d = Path(self.td.name) / 'bg.service'
        d.mkdir()
        (d / 'memory.stat').write_text('anon 1073741824\nfile 4294967296\nshmem 536870912\n')
        with mock.patch.object(self.FL.FC, '_unit_cgroup_dir', lambda: Path(self.td.name)):
            self.assertAlmostEqual(self.FL._unit_gb({'unit': 'bg'}), 1.5)
            self.assertEqual(self.FL._unit_gb({'unit': 'gone'}), 0.0)
        with mock.patch.object(self.FL, 'INSTALLED', True), mock.patch.object(self.FL, '_admitted_shared_cache', lambda: 'k' * 64), \
                mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(2)), mock.patch.object(self.FL, '_bg_building', lambda: True), \
                mock.patch.object(self.FL.SS, 'read', lambda d: {'unit': 'bg', 'state': 'ready'}), mock.patch.object(self.FL, 'supervisor_alive', lambda s: False):
            self.assertEqual(self.FL.capacity_check()['ram_coming_gb'], 0.0)

    def test_a_starting_device_reserves_only_what_it_has_not_taken(self) -> None:
        # REV-2322-opus 3: an uncached device near its first screen already holds most of its 2.5 GB
        ss = self.booting(7)
        with mock.patch.object(self.FL, 'INSTALLED', True), mock.patch.object(self.FL, '_bg_building', lambda: False), \
                mock.patch.object(self.FL, '_admitted_shared_cache', lambda: None), mock.patch.object(self.FL, '_sessions_reserving', lambda: ss):
            with mock.patch.object(self.FL, '_unit_gb', lambda s: 2.0):
                b = self.FL.capacity_check()   # 20 - 7 x 0.5 = 16.5
            self.assertAlmostEqual(b['ram_coming_gb'], 3.5)
            self.assertEqual(self.FL._holders()[0]['mem_gb'], 0.0)   # outside a launch unit: nothing held yet

    def test_the_lab_route_counts_no_cache_and_no_build(self) -> None:
        with mock.patch.object(self.FL, 'INSTALLED', False), \
                mock.patch.object(self.FL, '_admitted_shared_cache', side_effect=AssertionError('read')), \
                mock.patch.object(self.FL, '_bg_building', side_effect=AssertionError('read')), \
                mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(3)):
            self.assertEqual(self.FL.capacity_check()['device_ram_gb'], self.FL.DEVICE_RAM_GB)

    def test_env_override_and_internal_devices_ignored(self):
        os.environ['FROSTLINE_MAX_DEVICES'] = '7'
        ss = self.sessions(6)
        ss.append((Path(self.td.name) / 'bg.json', {'device': self.FL.BG_DEVICE, 'state': 'ready', 't_up': 0}))
        with mock.patch.object(self.FL, '_sessions_reserving', lambda: ss):
            self.assertEqual(self.FL.capacity_check()['max_devices'], 7)
        os.environ.pop('FROSTLINE_MAX_DEVICES')

    def test_checked_in_up_before_and_under_the_cpu_lock(self):
        src = (TOOLS / 'frostline_commands/up_effects.py').read_text()
        # lab 3 v197: the early check may stop warm-pool standbys first; the one under CPUS.lock never does
        self.assertRegex(src, r'host\.capacity_check\(\s*evict=not getattr\(a, "standby", False\)')
        lock = src.index("fcntl.LOCK_EX", src.index("cpu_fd = os.open"))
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
    run = d / 'demoapp-launch' / 'r' / time.strftime('%Y%m%dT%H%M%SZ-test', time.gmtime())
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
