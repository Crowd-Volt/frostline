"""tooling lane: `frostline bench`, the user-space part of the performance census as a command.
Run: python3 -m unittest canon/stack/tools/tests/test_bench.py"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import frostline_bench as B  # noqa: E402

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
            o['up_s'] = self.cost['up'] - 0.2                       # ready: just before the command answers
            o['boot'] = {'first_frame': self.cost['up'] - 3.0}      # the first frame: 2.8 s before ready
            o['ms'] = (self.cost['up'] - 0.1) * 1000.0              # the command's own time; 0.1 s is around it
        elif verb == 'screenshot':
            Path(args[1]).write_bytes(b'\x89PNG')
        if verb in self.fail:
            o = {'ok': False, 'cmd': verb, 'error': self.fail[verb], 'message': 'made to fail', 'next': 'frostline status'}
        return subprocess.CompletedProcess(cmd, 0 if o['ok'] else 3, json.dumps(o).encode() + b'\n', b'')


def bench(box, busy=0.02, cls=B.BUDGET_BOX, **kw):
    return B.Bench(['frostline'], run=box.run, clock=box.clock, env={}, busy=lambda: busy, cls=cls).run(**kw)


class Rules(unittest.TestCase):
    @unittest.skipUnless(CENSUS.is_file(), 'the census budgets are not in this copy of the tree')
    def test_built_in_budgets_are_the_census_gates(self):
        for app, mine in B.BUDGETS.items():
            for scale in (3, 1):
                self.assertEqual(B.load_budgets(CENSUS, app, scale), (mine, None), (app, scale))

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
        self.assertEqual(r['metrics']['first_frame_s']['median'], 4.1)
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
        self.assertIn("argv[:1] == ['bench']", (HERE / 'frostline_core.py').read_text())
        self.assertIn("argv[0] == 'bench'", (HERE / 'frostline_client_main.py').read_text())
        self.assertEqual(B.main(['--reps', '1', '--budgets', '/nonexistent/x.json', '--json'], ['/bin/false']), 2)


class BoxClass(unittest.TestCase):
    """canon, 2026-11-18: on the 8-CPU main lab the bench failed the launch budgets written on the 4-CPU census box"""

    def test_launch_budgets_are_for_the_census_box_only(self):
        slow = {'up': 13.0}                                   # the main lab's 13.04 s against the 11.0 s budget
        r = bench(FakeBox(cost=slow))
        self.assertEqual((r['ok'], r['error'], r['failed']), (False, 'budget', ['launch_wall_s', 'first_frame_s']))
        r = bench(FakeBox(cost=slow), cls='aarch64-8cpu')
        self.assertEqual((r['ok'], r['failed']), (True, []))
        self.assertEqual(r['box']['class'], 'aarch64-8cpu')
        for n in B.LAUNCH_CELLS:
            m = r['metrics'][n]
            self.assertEqual((m['pass'], m['budget'], m['n']), (None, None, 5))          # measured, not judged
            self.assertIn('no budget for this box (aarch64-8cpu)', m['budget_note'])
        self.assertIn('no launch budget for this box class', r['box_note'])
        self.assertIn('no budget for this box', '\n'.join(B.text(r)))
        r = bench(FakeBox(cost={'ui-tree': 2.0}), cls='aarch64-8cpu')                    # the input cells hold on every box
        self.assertEqual((r['error'], r['failed']), ('budget', ['tree_ms']))

    def test_a_budgets_file_names_its_box(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, 'b.json')
            rule = {'mode': 'gate', 'app': 'Settings', 'scale': 3, 'metrics': {'launch_wall_s': {'median_max': 1.0}}}
            f.write_text(json.dumps({'rules': [rule]}))                                   # no class: the caller's box
            self.assertEqual(bench(FakeBox(), reps=1, budgets_file=str(f), cls='x86_64-64cpu')['failed'], ['launch_wall_s'])
            f.write_text(json.dumps({'box_class': 'aarch64-8cpu', 'rules': [rule]}))
            self.assertEqual(bench(FakeBox(), reps=1, budgets_file=str(f), cls='x86_64-64cpu')['failed'], [])
            self.assertEqual(bench(FakeBox(), reps=1, budgets_file=str(f), cls='aarch64-8cpu')['failed'], ['launch_wall_s'])

    def test_the_class_of_this_box(self):
        self.assertEqual(B.box_class(8, 'aarch64'), 'aarch64-8cpu')
        with mock.patch.dict(os.environ, {'FROSTLINE_BOX_CLASS': 'team-box'}):
            self.assertEqual(B.box_class(8, 'aarch64'), 'team-box')


class Cells(unittest.TestCase):
    def test_only_the_asked_cells_are_judged(self):
        box = FakeBox(cost={'up': 20.0})                      # far over the launch budgets
        r = bench(box, cells={'tap_ms', 'tree_ms', 'screenshot_ms'})
        self.assertEqual((r['ok'], r['failed'], r['cells']), (True, [], ['screenshot_ms', 'tap_ms', 'tree_ms']))
        self.assertEqual(r['metrics']['launch_wall_s']['budget_note'], 'not judged (--cells)')
        self.assertEqual(r['metrics']['launch_wall_s']['n'], 5)                           # still measured
        r = bench(FakeBox(cost={'up': 20.0, 'tap-label': 3.0}), cells={'tap_ms', 'tree_ms', 'screenshot_ms'})
        self.assertEqual((r['error'], r['failed']), ('budget', ['tap_ms']))

    def test_the_option(self):
        import contextlib
        import io
        out = io.StringIO()   # main's usage refusals are the typed JSON answer (r25 T7), exit 2, not argparse's SystemExit
        with contextlib.redirect_stdout(out):
            rc = B.main(['--cells', 'tap,nosuch', '--json'], ['frostline'])
        self.assertEqual(rc, 2)
        answer = json.loads(out.getvalue())
        self.assertEqual((answer['ok'], answer['error']), (False, 'usage'))
        self.assertIn('nosuch', answer['message'])


class FirstFrame(unittest.TestCase):
    def test_first_frame_is_the_first_frame_not_the_ready_screen(self):
        r = bench(FakeBox())                                  # up 7.0 s: first frame 4.0 in the launch, ready 6.8, 0.1 s around
        self.assertEqual(r['metrics']['first_frame_s']['median'], 4.1)
        self.assertEqual(r['metrics']['launch_wall_s']['median'], 7.0)
        self.assertEqual(r['ready_s'], [6.8] * 5)

    def test_a_kit_without_the_boot_record_keeps_frame_unmeasured(self):
        box = FakeBox()
        run = box.run

        def old(cmd, **kw):
            p = run(cmd, **kw)
            o = json.loads(p.stdout)
            o.pop('boot', None)
            return subprocess.CompletedProcess(cmd, p.returncode, json.dumps(o).encode() + b'\n', b'')
        box.run = old
        result = bench(box)
        self.assertIsNone(result['metrics']['first_frame_s']['median'])
        self.assertIsNone(result['metrics']['first_frame_s']['pass'])
        self.assertEqual(result['ready_s'], [6.8] * 5)


class Quiet(unittest.TestCase):
    def test_cpu_in_use_now_not_the_load_average(self):
        r = bench(FakeBox(), busy=0.6, reps=1)
        self.assertEqual(r['box']['quiet'], False)
        self.assertIn('60% of', r['box']['why'])
        self.assertTrue(bench(FakeBox(), busy=0.1, reps=1)['box']['quiet'])
        self.assertTrue(bench(FakeBox(), busy=None, reps=1)['box']['quiet'])              # /proc/stat unreadable: not a reason

    def test_the_sample(self):
        seq = iter([(1000, 900), (1400, 1000)])               # 400 ticks, 100 of them idle
        self.assertAlmostEqual(B.cpu_busy(0, read=lambda: next(seq), sleep=lambda s: None), 0.75)
        self.assertIsNone(B.cpu_busy(0, read=lambda: (5, 5), sleep=lambda s: None))


if __name__ == '__main__':
    unittest.main()
