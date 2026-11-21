"""tooling lane: `frostline bench`, the user-space part of the performance census as a command.
Run: python3 -m unittest canon/stack/tools/tests/test_bench.py"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import frostline_bench as B   # noqa: E402

CENSUS = HERE.parents[1] / 'valtools/perf-census/budgets.json'


class FakeBox:
    """answers the CLI calls of one bench: each call costs what `cost` says (seconds) on a fake clock"""

    def __init__(self, cost=None, fail=None, live=(), background=None):
        self.t, self.calls, self.fail, self.live, self.background = 0.0, [], fail or {}, list(live), background
        self.cost = dict({'up': 7.0, '--version': 0.04, 'ui-tree': 0.6, 'screenshot': 0.07, 'tap-label': 1.2}, **(cost or {}))

    def clock(self):
        return self.t

    def run(self, cmd, **kw):
        args = [x for x in cmd[1:] if x != '--json']
        if args[:1] == ['--device']:
            args = args[2:]
        verb = args[0]
        self.calls.append(verb)
        self.t += self.cost.get(verb, 0.01)
        o = {'ok': True, 'cmd': verb}
        if verb == 'version':
            o.update(kit_content='abc123', release='canon 9.9')
        elif verb == 'status':
            o['background'] = {'running': bool(self.background), 'job': self.background}
        elif verb == 'devices':
            o['devices'] = [{'device': d, 'state': 'ready'} for d in self.live]
        elif verb == 'up':
            o['up_s'] = self.cost['up'] - 1.5
        elif verb == 'screenshot':
            Path(args[1]).write_bytes(b'\x89PNG')
        if verb in self.fail:
            o = {'ok': False, 'cmd': verb, 'error': self.fail[verb], 'message': 'made to fail', 'next': 'frostline status'}
        return subprocess.CompletedProcess(cmd, 0 if o['ok'] else 3, json.dumps(o).encode() + b'\n', b'')


def bench(box, **kw):
    return B.Bench(['frostline'], run=box.run, clock=box.clock, env={}).run(**kw)


class Rules(unittest.TestCase):
    @unittest.skipUnless(CENSUS.is_file(), 'the census budgets are not in this copy of the tree')
    def test_built_in_budgets_are_the_census_gates(self):
        for app, mine in B.BUDGETS.items():
            for scale in (3, 1):
                self.assertEqual(B.load_budgets(CENSUS, app, scale), mine, (app, scale))

    def test_profiles(self):
        self.assertEqual([B.profile_of(x) for x in ('settings', 'PerfHello', 'Hello', 'PerfT3', 'SampleApp')], ['Settings', 'Hello', 'Hello', 'T3Code', None])
        self.assertEqual(B.profile_of('SampleApp', 'T3Code'), 'T3Code')

    def test_judge(self):
        m, failed = B.judge({'tree_ms': [700, 800, 720, 760, 740], 'launch_wall_s': [8, 9, 10, 16, 9], 'screenshot_ms': [], 'tap_ms': [5000]},
                            B.BUDGETS['Settings'])
        self.assertEqual((m['tree_ms']['median'], m['tree_ms']['pass']), (740, True))
        self.assertEqual((m['launch_wall_s']['pass'], m['screenshot_ms']['pass'], m['tap_ms']['pass']), (False, None, False))   # one launch above max
        self.assertEqual(failed, ['launch_wall_s', 'tap_ms'])


class Run(unittest.TestCase):
    def test_pass(self):
        box = FakeBox()
        r = bench(box)
        self.assertTrue(r['ok'], r)
        self.assertEqual((r['launches'], r['kit'], r['profile'], r['failed']), (5, 'abc123', 'Settings', []))
        self.assertEqual(r['metrics']['launch_wall_s']['n'], 5)
        self.assertEqual(r['metrics']['startup_probe_ms']['n'], 25)
        self.assertAlmostEqual(r['metrics']['screenshot_ms']['median'], 70.0, places=3)
        self.assertEqual(r['metrics']['first_frame_s']['median'], 5.5)
        self.assertEqual((box.calls.count('up'), box.calls.count('down')), (5, 5))
        self.assertIn('bench PASS', B.text(r)[0])

    def test_over_budget_is_a_failure_that_names_the_metric(self):
        r = bench(FakeBox(cost={'--version': 0.3}))
        self.assertEqual((r['ok'], r['error'], r['failed']), (False, 'budget', ['startup_probe_ms']))
        self.assertIn('startup_probe_ms (median 300.0, budget 235)', r['message'])
        self.assertIn('OVER', '\n'.join(B.text(r)))

    def test_quick_is_one_launch_and_says_so(self):
        r = bench(FakeBox(), reps=1)
        self.assertTrue(r['ok'])
        self.assertIn('a first look', r['note'])

    def test_an_app_without_a_budget_row(self):
        r = bench(FakeBox(), app='SampleApp', reps=1)
        self.assertEqual((r['ok'], r['metrics']['tree_ms']['pass'], r['metrics']['screenshot_ms']['pass']), (True, None, True))
        self.assertEqual(r['metrics']['tap_ms']['n'], 0)
        self.assertIn('--as Hello', r['note'])

    def test_a_failed_step_stops_it_and_the_device_goes_down(self):
        box = FakeBox(fail={'ui-tree': 'gone'})
        r = bench(box)
        self.assertEqual((r['ok'], r['error'], r['failed_step'], r['launches']), (False, 'gone', 'ui-tree', 0))
        self.assertEqual(box.calls.count('down'), 1)
        self.assertIn('stopped at `ui-tree`', r['message'])

    def test_busy_box(self):
        r = bench(FakeBox(live=['d1']))
        self.assertEqual((r['ok'], r['error']), (False, 'busy'))
        self.assertIn('frostline down --all --wait', r['next'])
        box = FakeBox(live=['d1'], background='load-order pass')
        r = bench(box, allow_busy=True, reps=1)
        self.assertTrue(r['ok'])
        self.assertEqual(r['box']['quiet'], False)
        self.assertIn('background load-order pass', r['box']['why'])
        self.assertIn('not quiet', '\n'.join(B.text(r)))
        self.assertEqual(bench(FakeBox(live=['bench']))['error'], 'busy')

    def test_budgets_file(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, 'b.json')
            f.write_text(json.dumps({'rules': [{'mode': 'gate', 'app': 'Settings', 'scale': 3, 'metrics': {'tree_ms': {'median_max': 100}, 'idle_total_pct': {'median_max': 1}}}]}))
            r = bench(FakeBox(), reps=1, budgets_file=str(f))
            self.assertEqual((r['error'], r['failed']), ('budget', ['tree_ms']))
            self.assertEqual(bench(FakeBox(), reps=1, budgets_file=os.path.join(d, 'none.json'))['error'], 'usage')

    def test_the_verb_is_wired(self):
        self.assertIn("argv[:1] == ['bench']", (HERE / 'frostline.py').read_text())
        self.assertIn("argv[0] == 'bench'", (HERE / 'frostline_client_main.py').read_text())
        self.assertEqual(B.main(['--reps', '1', '--budgets', '/nonexistent/x.json', '--json'], ['/bin/false']), 2)


if __name__ == '__main__':
    unittest.main()
