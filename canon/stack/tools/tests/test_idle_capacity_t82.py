"""lab 4 t82: L4-0242 (the frame monitor tracks only its own launch's processes; idle cadence after first UI) and L4-0245 (`up`
refuses at once when the box is full, naming who holds which device; re-pinning keeps a device's CPUs where it can and locks
the session file it rewrites). Run: python3 -m unittest canon/stack/tools/tests/test_idle_capacity_t82.py"""
from _scratch import scratch_dir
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

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.dont_write_bytecode = True
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-t82-'))


class MonitorOwnProcesses(unittest.TestCase):
    """L4-0242: with N devices each monitor followed every device's mldr/darlingserver/DisplayHost (O(N^2) cpu rows, foreign
    processes in the run's timeline and doctor). Only processes naming this PREFIX or in this launch's units are tracked."""

    def nap(self, comm, *argv):
        code = ('import ctypes, time; ctypes.CDLL(None).prctl(15, %r, 0, 0, 0); time.sleep(8)' % comm.encode())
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
                subprocess.run([sys.executable, '-B', str(TOOLS / 'monitor.py'), str(prefix), str(out), '2'], env=env,
                               timeout=30, capture_output=True)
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
        self.assertIn("_WATCH.wait(armed_timeout=wait_s", src)


class _Fl(unittest.TestCase):
    def setUp(self):
        import frostline as FL
        self.FL = FL
        self.p = [mock.patch.object(FL, 'host_cpus', lambda: list(range(8))), mock.patch.object(FL, 'DEVICE', 'd9'),
                  mock.patch.object(FL, '_mem_available_gb', lambda: 20.0), mock.patch.dict(os.environ, {}, clear=False)]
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
            dd = Path(self.td.name) / ('d%d' % (i + 1))
            dd.mkdir(exist_ok=True)
            if owners:
                (dd / 'owner.json').write_text(json.dumps({'user': owners[i]}))
            x = {'device': 'd%d' % (i + 1), 'id': 's%d' % i, 'state': 'ready', 't_up': time.time() - 60,
                 'app': {'app_name': 'Preferences.app'}, 'cpus': (cpus or [[0, 1]] * n)[i], 'cpu_budget': {'mode': 'auto'}}
            out.append((dd / 'session.json', x))
        return out


class CapacityRefusal(_Fl):
    def test_under_budget_passes(self):
        with mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(4)):
            b = self.FL.capacity_check()
        self.assertEqual(b['max_devices'], 5)   # 8 CPUs: 5 (MEASURED t81: 5 Settings devices fine on 8 CPUs)

    def test_full_box_refused_at_once_with_holders(self):
        with mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(5, owners=['alice', 'bob', 'alice', 'carol', 'bob'])):
            t0 = time.monotonic()
            with self.assertRaises(self.FL.Fail) as e:
                self.FL.capacity_check()
            self.assertLess(time.monotonic() - t0, 1)
        f = e.exception
        self.assertEqual(f.kind, 'full')
        self.assertEqual(self.FL.EXIT['full'], 4)
        self.assertEqual([h['owner'] for h in f.extra['holders']], ['alice', 'bob', 'alice', 'carol', 'bob'])
        self.assertIsInstance(f.extra['next'], str)   # L4-0254: one command; the alternatives in next_options
        self.assertEqual(f.extra['next'], f.extra['next_options'][0])
        self.assertTrue(any('frostline devices' in n for n in f.extra['next_options']))
        self.assertIn('takes 5 devices', f.message)

    def test_full_box_human_output_has_one_next_line(self):
        # lab 4 L4-0254 (4.36 review): the human renderer printed next as a Python list ("['frostline ...', ...]")
        import frostline_human as H
        import frostline_ui as UIM
        with mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(5, owners=['alice', 'bob', 'alice', 'carol', 'bob'])):
            with self.assertRaises(self.FL.Fail) as e:
                self.FL.capacity_check()
        f = e.exception
        lines = H.failure(UIM.UI(json_out=False), 'up', f.kind, f.message, f.extra)
        text = '\n'.join(lines)
        self.assertNotIn("['", text)
        self.assertEqual(sum('Next:' in x for x in lines), 1)
        self.assertTrue(any(('Or:' in x or 'Next:' in x) and 'frostline devices' in x for x in lines), text)

    def test_caller_without_device_gets_a_command(self):
        with mock.patch.dict(os.environ, {'SUDO_USER':'nobody'}), mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(5, owners=['alice']*5)):
            with self.assertRaises(self.FL.Fail) as e:
                self.FL.capacity_check()
        self.assertTrue(e.exception.extra['next'].startswith('frostline devices'))
        self.assertIn('ask alice', e.exception.message)
        self.assertTrue(all(n.startswith('frostline ') for n in e.exception.extra['next_options']))

    def test_low_memory_refused(self):
        with mock.patch.object(self.FL, '_sessions_reserving', lambda: self.sessions(1)), \
                mock.patch.object(self.FL, '_mem_available_gb', lambda: 1.2):
            with self.assertRaises(self.FL.Fail) as e:
                self.FL.capacity_check()
        self.assertIn('memory', e.exception.message)

    def test_env_override_and_internal_devices_ignored(self):
        os.environ['FROSTLINE_MAX_DEVICES'] = '7'
        ss = self.sessions(6)
        ss.append((Path(self.td.name) / 'bg.json', {'device': self.FL.BG_DEVICE, 'state': 'ready', 't_up': 0}))
        with mock.patch.object(self.FL, '_sessions_reserving', lambda: ss):
            self.assertEqual(self.FL.capacity_check()['max_devices'], 7)
        os.environ.pop('FROSTLINE_MAX_DEVICES')

    def test_checked_in_up_before_and_under_the_cpu_lock(self):
        src = (TOOLS / 'frostline.py').read_text()
        self.assertIn('    capacity_check()   # lab 4 L4-0245: answer at once', src)
        self.assertIn('            capacity_check()   # L4-0245: two `up`s racing', src)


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

    def test_session_rewrite_locked_on_both_sides(self):
        src = (TOOLS / 'frostline.py').read_text()
        self.assertIn('with session_lock(path):   # L4-0245', src)
        self.assertIn('with session_lock(SESSION):', src)


if __name__ == '__main__':
    unittest.main()
